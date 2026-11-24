import json
import math
import urllib.parse
from datetime import datetime, timedelta

from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import (
    BusinessCategory,
    OperationType,
    CustomerProfile,
    Business,
    BusinessLink,
    BusinessSchedule,
    SpecialClosure,
    OperatingLog,
    ProductCategory,
    Product,
    Order,
    OrderItem,
    Promotion,
    AdBanner,
    AnalyticsEvent,
    geocode_physical_address,
)


# ==============================================================================
# UTILIDADES INTERNAS (Haversine + Factor Urbano 1.3x, Multi-Local y Anuncios)
# ==============================================================================
def _haversine_km(lat1, lon1, lat2, lon2):
    try:
        R = 6371.0
        d_lat = math.radians(float(lat2) - float(lat1))
        d_lon = math.radians(float(lon2) - float(lon1))
        a = (
            math.sin(d_lat / 2.0) ** 2
            + math.cos(math.radians(float(lat1)))
            * math.cos(math.radians(float(lat2)))
            * math.sin(d_lon / 2.0) ** 2
        )
        c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
        return R * c
    except (TypeError, ValueError):
        return None


def _format_distance_metrics(dist_km):
    if dist_km is None:
        return None, None, None
    label = f"{int(round(dist_km * 1000))} m" if dist_km < 1.0 else f"{dist_km:.1f} km"
    urban_km = dist_km * 1.3
    walk_mins = max(1, int(round((urban_km / 4.8) * 60)))
    drive_mins = max(1, int(round((urban_km / 28.0) * 60)))
    return label, walk_mins, drive_mins


def _ensure_business_coordinates(business):
    if business.address and (business.latitude is None or business.longitude is None):
        lat, lon = geocode_physical_address(business.address, business.commune or 'Hualpén')
        if lat is not None and lon is not None:
            business.latitude = lat
            business.longitude = lon
            business.last_gps_update = timezone.now()
            business.save(update_fields=['latitude', 'longitude', 'last_gps_update'])


def _extract_user_coords(request):
    lat_raw = (request.GET.get('lat') or '').strip()
    lng_raw = (request.GET.get('lng') or '').strip()
    try:
        if lat_raw and lng_raw:
            return float(lat_raw), float(lng_raw), lat_raw, lng_raw, True
    except ValueError:
        pass
    return None, None, '', '', False


def _user_can_access_panel(user):
    """
    Valida si el usuario autenticado corresponde a un locatario o administrador:
    - Superusuario o staff.
    - Perfil con rol 'comerciante' o 'admin'.
    - Dueño de al menos un comercio activo.
    """
    if user.is_superuser or user.is_staff:
        return True
    profile = getattr(user, 'profile', None)
    if profile and profile.role in ('comerciante', 'admin'):
        return True
    return Business.objects.filter(owner=user, is_active=True).exists()


def _get_user_businesses(user):
    if user.is_superuser:
        return Business.objects.filter(is_active=True).order_by('name')
    return Business.objects.filter(owner=user, is_active=True).order_by('name')


def _get_owner_business(request):
    if not _user_can_access_panel(request.user):
        return None, Business.objects.none()

    businesses = _get_user_businesses(request.user)
    if not businesses.exists():
        return None, businesses

    requested_id = request.GET.get('business_id') or request.POST.get('business_id')
    active_id = requested_id or request.session.get('active_business_id')

    if active_id:
        selected = businesses.filter(id=active_id).first()
        if selected:
            request.session['active_business_id'] = str(selected.id)
            return selected, businesses

    first_business = businesses.first()
    request.session['active_business_id'] = str(first_business.id)
    return first_business, businesses


def _get_segmented_ad(business=None, commune=None):
    if business and not business.shows_ads:
        return None

    now = timezone.now()
    qs = AdBanner.objects.filter(is_active=True, valid_until__gte=now)

    target_commune = (business.commune if business else commune) or ''
    if target_commune:
        commune_qs = qs.filter(
            Q(target_commune__iexact=target_commune)
            | Q(target_commune__isnull=True)
            | Q(target_commune='')
        )
        if commune_qs.exists():
            qs = commune_qs

    if business and business.business_category:
        cat = business.business_category
        qs = qs.exclude(excluded_categories=cat)
        qs = qs.filter(Q(target_categories__isnull=True) | Q(target_categories=cat)).distinct()

    return qs.order_by('?').first()


def _parse_search_tags(raw_tags):
    if not raw_tags:
        return []
    return [tag.strip() for tag in raw_tags.split(',') if tag.strip()]


# ==============================================================================
# AUTENTICACIÓN / CIERRE DE SESIÓN
# ==============================================================================
@require_POST
def user_logout(request):
    """Cierra la sesión activa, limpia el local seleccionado y vuelve al directorio."""
    request.session.pop('active_business_id', None)
    logout(request)
    return redirect('explore_directory')


# ==============================================================================
# 1. CAPA PÚBLICA: DIRECTORIO HIPERLOCAL (/ y /explorar/)
# ==============================================================================
def explore_directory(request):
    q = (request.GET.get('q') or '').strip()
    category_filter = (request.GET.get('category') or '').strip()
    only_open = request.GET.get('open') == '1'
    radius_km = (request.GET.get('radius') or '').strip()
    user_lat, user_lng, user_lat_raw, user_lng_raw, has_gps = _extract_user_coords(request)

    max_radius = None
    try:
        if radius_km:
            max_radius = float(radius_km)
    except ValueError:
        max_radius = None

    qs = (
        Business.objects.filter(is_active=True, is_approved=True)
        .select_related('business_category', 'operation_type', 'membership_plan')
        .prefetch_related('schedules', 'special_closures')
    )

    if category_filter:
        if category_filter == 'food_truck':
            qs = qs.filter(
                Q(business_category__slug='food_truck')
                | Q(category='food_truck')
                | Q(operation_mode='mobile_truck')
                | Q(operation_type__is_mobile=True)
            )
        else:
            qs = qs.filter(
                Q(business_category__slug=category_filter) | Q(category=category_filter)
            )

    if q:
        qs = qs.filter(
            Q(name__icontains=q)
            | Q(description__icontains=q)
            | Q(search_tags__icontains=q)
            | Q(commune__icontains=q)
            | Q(location_reference__icontains=q)
            | Q(business_category__name__icontains=q)
            | Q(products__name__icontains=q, products__is_available=True)
            | Q(products__description__icontains=q, products__is_available=True)
        ).distinct()

    state_priority = {
        'open': 0,
        'closing_soon': 1,
        'opening_soon': 2,
        'closed': 3,
    }

    businesses_enriched = []
    for b in qs:
        _ensure_business_coordinates(b)
        live = b.live_status
        b.computed_live = live
        b.tags_list = _parse_search_tags(b.search_tags)[:5]

        if only_open and live['state'] not in ('open', 'closing_soon'):
            continue

        dist_km = None
        if has_gps and b.latitude is not None and b.longitude is not None:
            dist_km = _haversine_km(user_lat, user_lng, b.latitude, b.longitude)
            if max_radius is not None and dist_km is not None and dist_km > max_radius:
                continue

        b.distance_km = dist_km
        b.distance_label, b.walk_mins, b.drive_mins = _format_distance_metrics(dist_km)
        businesses_enriched.append(b)

    businesses_enriched.sort(
        key=lambda x: (
            state_priority.get(x.computed_live['state'], 3),
            0 if x.is_featured else 1,
            x.distance_km if x.distance_km is not None else 99999.0,
            x.name.lower(),
        )
    )

    now = timezone.now()
    promos_qs = (
        Promotion.objects.filter(
            is_active=True,
            valid_from__lte=now,
            valid_until__gte=now,
            business__is_active=True,
            business__is_approved=True,
        )
        .select_related('business', 'business__membership_plan', 'business__business_category', 'product')
        .order_by('valid_until')
    )

    active_promotions = []
    for promo in promos_qs:
        if not promo.is_currently_valid or not promo.business.has_active_promos:
            continue
        if category_filter:
            cat_slug = promo.business.business_category.slug if promo.business.business_category else ''
            if cat_slug != category_filter and promo.business.category != category_filter:
                continue

        dist_km = None
        if has_gps and promo.business.latitude is not None and promo.business.longitude is not None:
            dist_km = _haversine_km(user_lat, user_lng, promo.business.latitude, promo.business.longitude)
            if max_radius is not None and dist_km is not None and dist_km > max_radius:
                continue

        promo.distance_label, promo.walk_mins, promo.drive_mins = _format_distance_metrics(dist_km)
        active_promotions.append(promo)

    dynamic_categories = BusinessCategory.objects.filter(is_active=True)
    ad_banner = _get_segmented_ad()

    return render(request, 'explorar.html', {
        'businesses': businesses_enriched,
        'active_promotions': active_promotions[:12],
        'dynamic_categories': dynamic_categories,
        'ad_banner': ad_banner,
        'q': q,
        'category_filter': category_filter,
        'only_open': only_open,
        'radius_km': radius_km,
        'user_lat': user_lat_raw,
        'user_lng': user_lng_raw,
        'has_gps': has_gps,
    })


# ==============================================================================
# 2. CAPA PÚBLICA: FICHA DEL LOCAL Y CARTA DIGITAL QR
# ==============================================================================
def business_profile(request, slug):
    business = get_object_or_404(
        Business.objects.select_related('business_category', 'operation_type', 'membership_plan'),
        slug=slug,
        is_active=True,
    )
    _ensure_business_coordinates(business)

    user_lat, user_lng, user_lat_raw, user_lng_raw, has_gps = _extract_user_coords(request)
    dist_km = None
    if has_gps and business.latitude is not None and business.longitude is not None:
        dist_km = _haversine_km(user_lat, user_lng, business.latitude, business.longitude)
    distance_label, walk_mins, drive_mins = _format_distance_metrics(dist_km)

    schedules = business.schedules.all().order_by('day', 'opening_time')
    now = timezone.now()

    active_promotions = []
    if business.has_active_promos:
        active_promotions = [
            p for p in business.promotions.filter(
                is_active=True, valid_from__lte=now, valid_until__gte=now
            ).select_related('product')
            if p.is_currently_valid
        ]

    social_links = business.external_links.filter(link_group='social', is_active=True)
    delivery_links = business.external_links.filter(link_group='delivery', is_active=True)

    ad_banner = _get_segmented_ad(business=business)
    source = request.GET.get('src', 'web')
    AnalyticsEvent.objects.create(
        business=business,
        event_type='qr_scan' if source == 'qr' else 'web_view',
        source=source,
    )

    return render(request, 'perfil_publico.html', {
        'business': business,
        'schedules': schedules,
        'active_promotions': active_promotions,
        'social_links': social_links,
        'delivery_links': delivery_links,
        'search_tags_list': _parse_search_tags(business.search_tags),
        'ad_banner': ad_banner,
        'source': source,
        'distance_label': distance_label,
        'walk_mins': walk_mins,
        'drive_mins': drive_mins,
        'user_lat': user_lat_raw,
        'user_lng': user_lng_raw,
    })


def public_menu(request, slug):
    business = get_object_or_404(
        Business.objects.select_related('business_category', 'operation_type', 'membership_plan'),
        slug=slug,
        is_active=True,
    )
    _ensure_business_coordinates(business)

    if not business.has_active_catalog:
        return redirect('business_profile', slug=business.slug)

    user_lat, user_lng, user_lat_raw, user_lng_raw, has_gps = _extract_user_coords(request)
    dist_km = None
    if has_gps and business.latitude is not None and business.longitude is not None:
        dist_km = _haversine_km(user_lat, user_lng, business.latitude, business.longitude)
    distance_label, walk_mins, drive_mins = _format_distance_metrics(dist_km)

    categories = business.product_categories.all().order_by('display_order', 'name')
    products = list(
        business.products.all().select_related('category').order_by('-is_available', '-is_star_item', 'name')
    )
    now = timezone.now()

    active_promotions = []
    if business.has_active_promos:
        active_promotions = [
            p for p in business.promotions.filter(
                is_active=True, valid_from__lte=now, valid_until__gte=now
            ).select_related('product', 'product__category')
            if p.is_currently_valid
        ]

    promo_by_product = {}
    for promo in active_promotions:
        if promo.product_id:
            existing = promo_by_product.get(promo.product_id)
            if not existing or promo.promo_price < existing.promo_price:
                promo_by_product[promo.product_id] = promo

    for prod in products:
        prod.active_promo = promo_by_product.get(prod.id)

    ad_banner = _get_segmented_ad(business=business)
    source = request.GET.get('src', 'web')
    AnalyticsEvent.objects.create(
        business=business,
        event_type='qr_scan' if source == 'qr' else 'web_view',
        source=source,
    )

    return render(request, 'menu_publico.html', {
        'business': business,
        'categories': categories,
        'products': products,
        'active_promotions': active_promotions,
        'ad_banner': ad_banner,
        'source': source,
        'distance_label': distance_label,
        'walk_mins': walk_mins,
        'drive_mins': drive_mins,
        'user_lat': user_lat_raw,
        'user_lng': user_lng_raw,
    })


# ==============================================================================
# 3. CAPA DEL LOCATARIO: PANEL MULTI-LOCAL DE 4 PESTAÑAS (/panel/)
# ==============================================================================
@login_required
def owner_dashboard(request):
    business, user_businesses = _get_owner_business(request)
    active_tab = request.GET.get('tab', 'operacion')

    if not business:
        return render(request, 'panel_locatario.html', {
            'business': None,
            'user_businesses': user_businesses,
            'active_tab': active_tab,
        })

    categories = business.product_categories.all().order_by('display_order', 'name')
    products = business.products.all().select_related('category').order_by('-is_star_item', 'name')
    promotions = business.promotions.all().select_related('product').order_by('-created_at')
    external_links = business.external_links.all()

    day_labels = [
        (1, 'Lunes'), (2, 'Martes'), (3, 'Miércoles'),
        (4, 'Jueves'), (5, 'Viernes'), (6, 'Sábado'), (7, 'Domingo')
    ]
    existing_schedules = {
        s.day: s for s in business.schedules.all().order_by('day', 'opening_time')
    }
    weekly_schedule = []
    for day_num, label in day_labels:
        sched = existing_schedules.get(day_num)
        weekly_schedule.append({
            'day': day_num,
            'label': label,
            'opening_time': sched.opening_time.strftime('%H:%M') if (sched and sched.opening_time) else '09:00',
            'closing_time': sched.closing_time.strftime('%H:%M') if (sched and sched.closing_time) else '20:00',
            'is_closed': sched.is_closed if sched else False,
        })

    today = timezone.localdate()
    upcoming_closures = business.special_closures.filter(date__gte=today).order_by('date')

    seven_days_ago = timezone.now() - timedelta(days=7)
    recent_events = business.analytics_events.filter(created_at__gte=seven_days_ago)
    stats = {
        'qr_scans': recent_events.filter(event_type='qr_scan').count(),
        'web_views': recent_events.filter(event_type='web_view').count(),
        'whatsapp_clicks': recent_events.filter(event_type='click_whatsapp').count(),
        'orders_count': business.orders.filter(created_at__gte=seven_days_ago).count(),
    }

    qr_target_route = 'public_menu' if business.has_active_catalog else 'business_profile'
    public_url_qr = request.build_absolute_uri(reverse(qr_target_route, args=[business.slug])) + '?src=qr'
    public_url_web = request.build_absolute_uri(reverse('business_profile', args=[business.slug])) + '?src=web'

    return render(request, 'panel_locatario.html', {
        'business': business,
        'user_businesses': user_businesses,
        'active_tab': active_tab,
        'categories': categories,
        'products': products,
        'promotions': promotions,
        'external_links': external_links,
        'link_platforms': BusinessLink.PLATFORM_CHOICES,
        'weekly_schedule': weekly_schedule,
        'upcoming_closures': upcoming_closures,
        'today_iso': today.isoformat(),
        'stats': stats,
        'public_url_qr': public_url_qr,
        'public_url_web': public_url_web,
        'business_categories': BusinessCategory.objects.filter(is_active=True),
        'operation_types': OperationType.objects.filter(is_active=True),
    })


@login_required
@require_POST
def switch_active_business(request):
    business_id = request.POST.get('business_id')
    current_tab = request.POST.get('current_tab', 'operacion')
    if _user_can_access_panel(request.user):
        businesses = _get_user_businesses(request.user)
        if business_id and businesses.filter(id=business_id).exists():
            request.session['active_business_id'] = str(business_id)
    return redirect(f"{reverse('owner_dashboard')}?tab={current_tab}")


@login_required
@require_POST
def update_status(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    new_status = request.POST.get('status') or request.POST.get('action')
    now = timezone.localtime()

    if new_status == 'open':
        close_time_str = (request.POST.get('closing_time') or '').strip()
        location_ref = request.POST.get('location_reference')

        if close_time_str:
            try:
                parsed_time = datetime.strptime(close_time_str[:5], '%H:%M').time()
                ends_at = timezone.make_aware(datetime.combine(now.date(), parsed_time))
                if ends_at <= now:
                    ends_at += timedelta(days=1)
                business.current_shift_ends_at = ends_at
            except ValueError:
                pass

        if location_ref is not None:
            business.location_reference = location_ref.strip()

        business.current_status = 'open'
        business.save()
        OperatingLog.objects.create(business=business)

    elif new_status in ('closed', 'close'):
        business.current_status = 'closed'
        business.current_shift_ends_at = None
        business.save()

        last_log = business.operating_logs.filter(closed_at__isnull=True).last()
        if last_log:
            last_log.closed_at = now
            last_log.save()

    return redirect(f"{reverse('owner_dashboard')}?tab=operacion")


@login_required
@require_POST
def update_gps(request):
    business, _ = _get_owner_business(request)
    if not business:
        return JsonResponse({'ok': False, 'error': 'Sin comercio asignado'}, status=400)

    try:
        payload = json.loads(request.body.decode('utf-8'))
        lat = round(float(payload.get('latitude')), 7)
        lon = round(float(payload.get('longitude')), 7)
        ref = (payload.get('location_reference') or '').strip()

        business.latitude = lat
        business.longitude = lon
        if ref:
            business.location_reference = ref
        business.last_gps_update = timezone.now()
        business.save()

        return JsonResponse({
            'ok': True,
            'latitude': str(business.latitude),
            'longitude': str(business.longitude),
            'updated_at': timezone.localtime(business.last_gps_update).strftime('%d/%m %H:%M'),
        })
    except Exception:
        return JsonResponse({'ok': False, 'error': 'Coordenadas inválidas'}, status=400)


@login_required
@require_POST
def geocode_address_view(request):
    business, _ = _get_owner_business(request)
    if not business:
        return JsonResponse({'ok': False, 'error': 'Sin comercio asignado'}, status=400)

    try:
        payload = json.loads(request.body.decode('utf-8'))
        address = (payload.get('address') or '').strip()
        commune = (payload.get('commune') or business.commune or 'Hualpén').strip()
        ref = (payload.get('location_reference') or '').strip()

        if not address:
            return JsonResponse({'ok': False, 'error': 'Ingresa una dirección física válida.'})

        lat, lon = geocode_physical_address(address, commune)
        if lat is None or lon is None:
            return JsonResponse({
                'ok': False,
                'error': 'No pudimos ubicar esa dirección exacta. Intenta con calle y número o usa el GPS del celular.',
            })

        business.address = address
        business.commune = commune
        if ref:
            business.location_reference = ref
        business.latitude = lat
        business.longitude = lon
        business.last_gps_update = timezone.now()
        business.save()

        return JsonResponse({
            'ok': True,
            'address': f"{business.address}, {business.commune}",
            'latitude': str(business.latitude),
            'longitude': str(business.longitude),
            'updated_at': timezone.localtime(business.last_gps_update).strftime('%d/%m %H:%M'),
        })
    except Exception:
        return JsonResponse({'ok': False, 'error': 'Error al procesar la dirección.'}, status=400)


@login_required
@require_POST
def save_automation_and_schedule(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    business.auto_open = request.POST.get('auto_open') == 'on'
    business.auto_close = request.POST.get('auto_close') == 'on'
    business.save()

    for day_num in range(1, 8):
        is_closed = request.POST.get(f'closed_{day_num}') == 'on'
        open_str = (request.POST.get(f'open_{day_num}') or '').strip()
        close_str = (request.POST.get(f'close_{day_num}') or '').strip()

        opening_time = closing_time = None
        try:
            if open_str:
                opening_time = datetime.strptime(open_str[:5], '%H:%M').time()
            if close_str:
                closing_time = datetime.strptime(close_str[:5], '%H:%M').time()
        except ValueError:
            pass

        sched = business.schedules.filter(day=day_num).first()
        if sched:
            sched.opening_time = opening_time
            sched.closing_time = closing_time
            sched.is_closed = is_closed
            sched.save()
        else:
            BusinessSchedule.objects.create(
                business=business,
                day=day_num,
                opening_time=opening_time,
                closing_time=closing_time,
                is_closed=is_closed,
            )

    return redirect(f"{reverse('owner_dashboard')}?tab=operacion")


@login_required
@require_POST
def add_special_closure(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    date_str = (request.POST.get('date') or '').strip()
    reason = (request.POST.get('reason') or '').strip() or 'Cerrado por feriado / fecha especial'
    if date_str:
        try:
            target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
            SpecialClosure.objects.update_or_create(
                business=business,
                date=target_date,
                defaults={'reason': reason},
            )
        except ValueError:
            pass

    return redirect(f"{reverse('owner_dashboard')}?tab=operacion")


@login_required
@require_POST
def delete_special_closure(request, closure_id):
    business, _ = _get_owner_business(request)
    if business:
        SpecialClosure.objects.filter(id=closure_id, business=business).delete()
    return redirect(f"{reverse('owner_dashboard')}?tab=operacion")


# ==============================================================================
# 4. GESTIÓN DE CARTA (Categorías y Productos)
# ==============================================================================
@login_required
@require_POST
def add_category(request):
    business, _ = _get_owner_business(request)
    name = (request.POST.get('name') or '').strip()
    if business and name:
        ProductCategory.objects.create(business=business, name=name)
    return redirect(f"{reverse('owner_dashboard')}?tab=carta")


@login_required
@require_POST
def edit_category(request, category_id):
    business, _ = _get_owner_business(request)
    name = (request.POST.get('name') or '').strip()
    if business and name:
        ProductCategory.objects.filter(id=category_id, business=business).update(name=name)
    return redirect(f"{reverse('owner_dashboard')}?tab=carta")


@login_required
@require_POST
def delete_category(request, category_id):
    business, _ = _get_owner_business(request)
    if business:
        ProductCategory.objects.filter(id=category_id, business=business).delete()
    return redirect(f"{reverse('owner_dashboard')}?tab=carta")


@login_required
@require_POST
def add_product(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    name = (request.POST.get('name') or '').strip()
    price_raw = request.POST.get('price')
    category_id = request.POST.get('category_id') or None
    description = (request.POST.get('description') or '').strip()
    is_star_item = request.POST.get('is_star_item') == 'on'
    image = request.FILES.get('image')

    if name and price_raw:
        category = None
        if category_id:
            category = ProductCategory.objects.filter(id=category_id, business=business).first()

        Product.objects.create(
            business=business,
            category=category,
            name=name,
            price=max(0, int(price_raw)),
            description=description,
            is_star_item=is_star_item,
            image=image,
        )

    return redirect(f"{reverse('owner_dashboard')}?tab=carta")


@login_required
@require_POST
def edit_product(request, product_id):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    product = get_object_or_404(Product, id=product_id, business=business)
    name = (request.POST.get('name') or '').strip()
    price_raw = request.POST.get('price')
    category_id = request.POST.get('category_id') or None

    if name:
        product.name = name
    if price_raw:
        product.price = max(0, int(price_raw))
    product.description = (request.POST.get('description') or '').strip()
    product.is_star_item = request.POST.get('is_star_item') == 'on'
    product.category = (
        ProductCategory.objects.filter(id=category_id, business=business).first()
        if category_id else None
    )
    if request.FILES.get('image'):
        product.image = request.FILES.get('image')
    product.save()

    return redirect(f"{reverse('owner_dashboard')}?tab=carta")


@login_required
@require_POST
def toggle_product_status(request, product_id):
    business, _ = _get_owner_business(request)
    if not business:
        return JsonResponse({'ok': False}, status=400)

    product = get_object_or_404(Product, id=product_id, business=business)
    field = request.POST.get('field', 'is_available')

    if field == 'is_star_item':
        product.is_star_item = not product.is_star_item
    else:
        product.is_available = not product.is_available
    product.save()

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({
            'ok': True,
            'is_available': product.is_available,
            'is_star_item': product.is_star_item,
        })

    return redirect(f"{reverse('owner_dashboard')}?tab=carta")


@login_required
@require_POST
def delete_product(request, product_id):
    business, _ = _get_owner_business(request)
    if business:
        Product.objects.filter(id=product_id, business=business).delete()
    return redirect(f"{reverse('owner_dashboard')}?tab=carta")


# ==============================================================================
# 5. PROMOCIONES, PERFIL, PREFERENCIAS Y ENLACES DINÁMICOS (REDES / DELIVERY)
# ==============================================================================
@login_required
@require_POST
def add_promotion(request):
    business, _ = _get_owner_business(request)
    if not business or not business.can_use_promos:
        return redirect(f"{reverse('owner_dashboard')}?tab=promos")

    title = (request.POST.get('title') or '').strip()
    promo_type = request.POST.get('promo_type', 'daily_deal')
    product_id = request.POST.get('product_id') or None
    orig_price = int(request.POST.get('original_price') or 0)
    discount_pct = int(request.POST.get('discount_pct') or 20)
    stock_limit = int(request.POST.get('stock_limit') or 5)
    duration_hours = int(request.POST.get('duration_hours') or 3)

    if title:
        product = (
            Product.objects.filter(id=product_id, business=business).first()
            if product_id else None
        )
        now = timezone.now()
        Promotion.objects.create(
            business=business,
            product=product,
            promo_type=promo_type,
            title=title,
            original_price=orig_price,
            discount_pct=discount_pct,
            stock_limit=stock_limit,
            valid_from=now,
            valid_until=now + timedelta(hours=duration_hours),
        )

    return redirect(f"{reverse('owner_dashboard')}?tab=promos")


@login_required
@require_POST
def toggle_promotion(request, promo_id):
    business, _ = _get_owner_business(request)
    if business:
        promo = get_object_or_404(Promotion, id=promo_id, business=business)
        promo.is_active = not promo.is_active
        promo.save()
    return redirect(f"{reverse('owner_dashboard')}?tab=promos")


@login_required
@require_POST
def delete_promotion(request, promo_id):
    business, _ = _get_owner_business(request)
    if business:
        Promotion.objects.filter(id=promo_id, business=business).delete()
    return redirect(f"{reverse('owner_dashboard')}?tab=promos")


@login_required
@require_POST
def update_business_profile(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    name = (request.POST.get('name') or '').strip()
    if name:
        business.name = name

    business.phone_whatsapp = (request.POST.get('phone_whatsapp') or '').strip() or None
    business.show_whatsapp = request.POST.get('show_whatsapp') == 'on'

    business.phone_call = (request.POST.get('phone_call') or '').strip() or None
    business.show_phone = request.POST.get('show_phone') == 'on'

    business.website = (request.POST.get('website') or '').strip() or None
    business.show_website = request.POST.get('show_website') == 'on'

    business.address = (request.POST.get('address') or '').strip()
    business.commune = (request.POST.get('commune') or 'Hualpén').strip()
    business.description = (request.POST.get('description') or '').strip()

    if request.FILES.get('logo'):
        business.logo = request.FILES['logo']
    if request.FILES.get('cover_photo'):
        business.cover_photo = request.FILES['cover_photo']

    business.save()
    return redirect(f"{reverse('owner_dashboard')}?tab=mas")


@login_required
@require_POST
def update_business_preferences(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    business.show_catalog = request.POST.get('show_catalog') == 'on'
    business.show_prices = request.POST.get('show_prices') == 'on'
    business.show_promos = request.POST.get('show_promos') == 'on'
    business.search_tags = (request.POST.get('search_tags') or '').strip()

    business.accepts_dine_in = request.POST.get('accepts_dine_in') == 'on'
    business.accepts_pickup = request.POST.get('accepts_pickup') == 'on'
    business.accepts_delivery = request.POST.get('accepts_delivery') == 'on'

    business.accepts_cash = request.POST.get('accepts_cash') == 'on'
    business.accepts_transfer = request.POST.get('accepts_transfer') == 'on'
    business.accepts_debit = request.POST.get('accepts_debit') == 'on'
    business.accepts_credit = request.POST.get('accepts_credit') == 'on'

    business.save()
    return redirect(f"{reverse('owner_dashboard')}?tab=mas")


@login_required
@require_POST
def add_business_link(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    platform = (request.POST.get('platform') or 'instagram').strip()
    url = (request.POST.get('url') or '').strip()
    label = (request.POST.get('label') or '').strip() or None

    delivery_platforms = {'ubereats', 'pedidosya', 'rappi', 'didifood', 'justo', 'other_delivery'}
    link_group = 'delivery' if platform in delivery_platforms else 'social'

    if url:
        if not url.startswith(('http://', 'https://')):
            url = 'https://' + url
        BusinessLink.objects.create(
            business=business,
            link_group=link_group,
            platform=platform,
            label=label,
            url=url,
            is_active=True,
        )

    return redirect(f"{reverse('owner_dashboard')}?tab=mas")


@login_required
@require_POST
def toggle_business_link(request, link_id):
    business, _ = _get_owner_business(request)
    if business:
        link = get_object_or_404(BusinessLink, id=link_id, business=business)
        link.is_active = not link.is_active
        link.save()
    return redirect(f"{reverse('owner_dashboard')}?tab=mas")


@login_required
@require_POST
def delete_business_link(request, link_id):
    business, _ = _get_owner_business(request)
    if business:
        BusinessLink.objects.filter(id=link_id, business=business).delete()
    return redirect(f"{reverse('owner_dashboard')}?tab=mas")


# ==============================================================================
# 6. APIs INTERNAS: VIGÍA 5s (4 ESTADOS), TELEMETRÍA Y CHECKOUT ORDER-FIRST
# ==============================================================================
def api_check_status(request, business_id):
    business = Business.objects.filter(id=business_id, is_active=True).first()
    if not business:
        return JsonResponse({'state': 'error'}, status=404)

    live = business.live_status
    response = JsonResponse({
        'state': live['state'],
        'closes_at': live['closes_at'].strftime('%H:%M') if live.get('closes_at') else None,
        'opens_at': live['opens_at'].strftime('%H:%M') if live.get('opens_at') else None,
        'opens_next': live.get('opens_next'),
        'closure_reason': live.get('closure_reason'),
    })
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    return response


@csrf_exempt
@require_POST
def api_record_telemetry(request, business_id):
    business = Business.objects.filter(id=business_id, is_active=True).first()
    if not business:
        return JsonResponse({'ok': False}, status=404)

    try:
        payload = json.loads(request.body.decode('utf-8')) if request.body else {}
        event_type = payload.get('event_type', 'web_view')
        source = payload.get('source', 'web')
        product_id = payload.get('product_id')

        product = Product.objects.filter(id=product_id, business=business).first() if product_id else None
        AnalyticsEvent.objects.create(
            business=business,
            event_type=event_type,
            source=source,
            product=product,
        )
        return JsonResponse({'ok': True})
    except Exception:
        return JsonResponse({'ok': False}, status=400)


@csrf_exempt
@require_POST
def api_create_order(request, business_id):
    business = Business.objects.filter(id=business_id, is_active=True).first()
    if not business:
        return JsonResponse({'ok': False, 'error': 'Comercio no encontrado.'}, status=404)

    if not business.has_active_prices or not business.can_use_orders:
        return JsonResponse({
            'ok': False,
            'error': 'Este local solo permite consultas directas y no recibe pedidos desde la carta.',
        }, status=403)

    try:
        payload = json.loads(request.body.decode('utf-8'))
    except Exception:
        return JsonResponse({'ok': False, 'error': 'Formato JSON inválido.'}, status=400)

    items_data = payload.get('items') or []
    if not items_data:
        return JsonResponse({'ok': False, 'error': 'Tu pedido está vacío.'}, status=400)

    customer_name = (payload.get('customer_name') or 'Cliente MarketCity').strip()
    customer_phone = (payload.get('customer_phone') or '').strip()
    delivery_type = payload.get('delivery_type', 'pickup')
    table_number = (payload.get('table_number') or '').strip()
    delivery_address = (payload.get('delivery_address') or '').strip()
    delivery_reference = (payload.get('delivery_reference') or '').strip()
    payment_method = payload.get('payment_method', 'cash')
    payment_amount_raw = payload.get('payment_amount')
    notes = (payload.get('notes') or '').strip()

    if delivery_type == 'dine_in' and not table_number:
        return JsonResponse({'ok': False, 'error': 'Ingresa tu número de mesa.'}, status=400)
    if delivery_type == 'delivery' and not delivery_address:
        return JsonResponse({'ok': False, 'error': 'Ingresa la dirección para el delivery.'}, status=400)

    payment_amount = None
    if payment_method == 'cash' and payment_amount_raw:
        try:
            payment_amount = max(0, int(payment_amount_raw))
        except (ValueError, TypeError):
            payment_amount = None

    customer_profile = None
    if customer_phone:
        customer_profile, created = CustomerProfile.objects.get_or_create(
            phone=customer_phone,
            defaults={'name': customer_name},
        )
        if not created and customer_name and customer_profile.name != customer_name:
            customer_profile.name = customer_name
            customer_profile.save(update_fields=['name', 'updated_at'])

    order = Order.objects.create(
        business=business,
        customer=customer_profile,
        customer_name=customer_name,
        customer_phone=customer_phone or None,
        delivery_type=delivery_type,
        table_number=table_number or None,
        delivery_address=delivery_address or None,
        delivery_reference=delivery_reference or None,
        payment_method=payment_method,
        payment_amount=payment_amount,
        notes=notes or None,
        status='pending',
    )

    total_amount = 0
    lines_whatsapp = []
    for item in items_data:
        qty = max(1, int(item.get('qty') or 1))
        name = (item.get('name') or 'Producto').strip()
        unit_price = max(0, int(item.get('price') or 0))
        product_id = item.get('product_id')

        product = None
        if product_id:
            product = Product.objects.filter(id=product_id, business=business).first()

        order_item = OrderItem.objects.create(
            order=order,
            product=product,
            product_name=name,
            quantity=qty,
            unit_price=unit_price,
        )
        total_amount += order_item.subtotal
        lines_whatsapp.append(f"• {qty}x {name} (${order_item.subtotal:,})".replace(',', '.'))

    order.total_amount = total_amount
    order.save(update_fields=['total_amount'])

    AnalyticsEvent.objects.create(
        business=business,
        event_type='click_whatsapp',
        source=payload.get('source', 'web'),
    )

    modality_labels = {
        'dine_in': f"🍽️ Para servir en local (Mesa N° {table_number})",
        'pickup': "🛍️ Retiro en local",
        'delivery': f"🛵 Delivery propio ({delivery_address}" + (f" - Ref: {delivery_reference}" if delivery_reference else "") + ")",
    }

    if payment_method == 'transfer':
        payment_line = "🏦 Medio de pago: Transferencia (Esperando confirmación de stock para transferir)"
    elif payment_method == 'cash':
        if payment_amount and payment_amount >= total_amount:
            vuelto = payment_amount - total_amount
            payment_line = (
                f"💵 Medio de pago: Efectivo (Paga con ${payment_amount:,} · Vuelto: ${vuelto:,})"
                .replace(',', '.')
            )
        else:
            payment_line = "💵 Medio de pago: Efectivo (Monto exacto)"
    elif payment_method == 'debit':
        payment_line = "💳 Medio de pago: Tarjeta Débito"
    else:
        payment_line = "💳 Medio de pago: Tarjeta Crédito"

    msg_parts = [
        f"Hola *{business.name}* 👋",
        f"Envío *Solicitud de Reserva* (Ref: *{order.order_code}*)",
        f"👤 Cliente: {customer_name}",
        modality_labels.get(delivery_type, "🛍️ Retiro en local"),
        "",
        "*Detalle del pedido:*",
        *lines_whatsapp,
        "",
        f"💰 *Total estimado: ${total_amount:,} CLP*".replace(',', '.'),
        payment_line,
    ]
    if notes:
        msg_parts.append(f"📝 Nota: {notes}")

    wa_text = "\n".join(msg_parts)
    clean_phone = ''.join(ch for ch in (business.phone_whatsapp or '') if ch.isdigit())
    whatsapp_url = f"https://wa.me/{clean_phone}?text={urllib.parse.quote(wa_text)}" if clean_phone else ""

    return JsonResponse({
        'ok': True,
        'order_code': order.order_code,
        'total_amount': total_amount,
        'change_due': order.change_due,
        'whatsapp_url': whatsapp_url,
    })