import json
import math
import re
import uuid
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db import transaction
from django.db.models import Q, Sum, Count
from django.http import JsonResponse
from django.shortcuts import render, get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import (
    Business,
    BusinessCategory,
    OperationType,
    MembershipPlan,
    BusinessSchedule,
    SpecialClosure,
    OperatingLog,
    ProductCategory,
    Product,
    Promotion,
    PromotionItem,
    BusinessLink,
    AdBanner,
    AnalyticsEvent,
    CustomerProfile,
    Order,
    OrderItem,
    geocode_physical_address,
)


# ==============================================================================
# UTILIDADES INTERNAS: Multi-Local, Haversine y Helpers de Seguridad
# ==============================================================================
def _is_superadmin(user):
    return user.is_authenticated and (user.is_superuser or user.is_staff)


def _get_user_businesses_queryset(user):
    if user.is_superuser:
        return Business.objects.filter(is_active=True).order_by('name')
    return Business.objects.filter(owner=user, is_active=True).order_by('name')


def _get_owner_business(request):
    qs = _get_user_businesses_queryset(request.user)
    requested_id = request.GET.get('business_id') or request.POST.get('active_business_id')
    if requested_id:
        selected = qs.filter(id=requested_id).first()
        if selected:
            request.session['active_business_id'] = str(selected.id)
            return selected

    session_id = request.session.get('active_business_id')
    if session_id:
        selected = qs.filter(id=session_id).first()
        if selected:
            return selected

    first_biz = qs.first()
    if first_biz:
        request.session['active_business_id'] = str(first_biz.id)
    return first_biz


def _extract_user_coords(request):
    lat_raw = (request.GET.get('lat') or '').strip()
    lng_raw = (request.GET.get('lng') or '').strip()
    try:
        if lat_raw and lng_raw:
            return float(lat_raw), float(lng_raw), lat_raw, lng_raw, True
    except ValueError:
        pass
    return None, None, '', '', False


def _haversine_km(lat1, lon1, lat2, lon2):
    try:
        r = 6371.0
        phi1 = math.radians(float(lat1))
        phi2 = math.radians(float(lat2))
        d_phi = math.radians(float(lat2) - float(lat1))
        d_lambda = math.radians(float(lon2) - float(lon1))
        a = (
            math.sin(d_phi / 2.0) ** 2
            + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
        )
        c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
        return r * c
    except (TypeError, ValueError):
        return None


def _format_minutes_human(mins):
    if mins is None:
        return None
    mins = max(1, int(round(mins)))
    if mins < 60:
        return f"{mins} min"
    hours = mins // 60
    rem = mins % 60
    return f"{hours} h {rem} min" if rem else f"{hours} h"


def _format_distance_metrics(dist_km):
    if dist_km is None:
        return None, None, None
    urban_km = dist_km * 1.25
    walk_str = _format_minutes_human((urban_km / 4.5) * 60.0)
    drive_str = _format_minutes_human((urban_km / 28.0) * 60.0)
    if dist_km < 1.0:
        dist_label = f"{int(round(dist_km * 1000))} m"
    else:
        dist_label = f"{dist_km:.1f} km"
    return dist_label, walk_str, drive_str


def _parse_search_tags(raw_tags):
    if not raw_tags:
        return []
    return [t.strip().lstrip('#') for t in raw_tags.split(',') if t.strip()]


def _ensure_business_coordinates(business):
    if business.latitude is not None and business.longitude is not None:
        return
    if business.address or business.commune:
        try:
            lat, lon = geocode_physical_address(business.address or '', business.commune or 'Hualpén')
            if lat is not None and lon is not None:
                business.latitude, business.longitude = lat, lon
                business.save(update_fields=['latitude', 'longitude'])
        except Exception:
            pass


def _get_segmented_ad(commune=None, category_slug=None):
    now = timezone.now()
    qs = AdBanner.objects.filter(is_active=True, valid_until__gte=now)
    if commune:
        local_ad = qs.filter(target_commune__iexact=commune).first()
        if local_ad:
            return local_ad
    if category_slug:
        cat_ad = qs.filter(target_category__slug=category_slug).first()
        if cat_ad:
            return cat_ad
    return qs.first()


def _get_effective_product_price(business, product, now):
    """
    Fuente única de verdad en servidor para el precio unitario de un producto.
    """
    base_price = int(product.price or 0)
    active_promo = (
        Promotion.objects.filter(
            business=business,
            product=product,
            is_active=True,
            valid_from__lte=now,
            valid_until__gte=now,
        )
        .order_by('-discount_pct', '-created_at')
        .first()
    )

    if active_promo:
        if active_promo.stock_limit is not None and active_promo.stock_limit <= 0:
            return base_price, None
        if active_promo.promo_price is not None and active_promo.promo_price > 0:
            return int(active_promo.promo_price), active_promo
        if active_promo.discount_pct:
            discounted = round(base_price * (100 - active_promo.discount_pct) / 100)
            return int(discounted), active_promo

    return base_price, None


# ==============================================================================
# 1. CAPA PÚBLICA: DIRECTORIO HIPERLOCAL (/ y /explorar/) Y FICHAS QR
# ==============================================================================
def explore_directory(request):
    q = (request.GET.get('q') or '').strip()
    category_filter = (request.GET.get('category') or '').strip()
    only_open = request.GET.get('open') == '1'
    radius_raw = (request.GET.get('radius') or '').strip()
    user_lat, user_lng, user_lat_raw, user_lng_raw, has_gps = _extract_user_coords(request)

    # Radio predeterminado: 10 km | 1..50 km | 'all' = sin límite
    if radius_raw == 'all':
        max_radius = None
        radius_slider_val = 51
        radius_km_out = 'all'
    elif radius_raw:
        try:
            parsed_r = int(float(radius_raw))
            if 1 <= parsed_r <= 50:
                max_radius = float(parsed_r)
                radius_slider_val = parsed_r
                radius_km_out = str(parsed_r)
            else:
                max_radius = None
                radius_slider_val = 51
                radius_km_out = 'all'
        except ValueError:
            max_radius = 10.0
            radius_slider_val = 10
            radius_km_out = '10'
    else:
        max_radius = 10.0
        radius_slider_val = 10
        radius_km_out = '10'

    now = timezone.now()
    Promotion.objects.filter(is_active=True, valid_until__lt=now).update(is_active=False)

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

    promos_qs = (
        Promotion.objects.filter(
            is_active=True,
            valid_from__lte=now,
            valid_until__gte=now,
            business__is_active=True,
            business__is_approved=True,
        )
        .select_related('business', 'business__membership_plan', 'business__business_category', 'product')
        .prefetch_related('items__product')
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
        'radius_km': radius_km_out,
        'radius_slider_val': radius_slider_val,
        'user_lat': user_lat_raw,
        'user_lng': user_lng_raw,
        'has_gps': has_gps,
    })


def business_profile(request, slug):
    business = get_object_or_404(Business, slug=slug, is_active=True)
    _ensure_business_coordinates(business)
    schedules = business.schedules.all().order_by('day', 'opening_time')
    links = business.links.filter(is_active=True)

    user_lat, user_lng, user_lat_raw, user_lng_raw, has_gps = _extract_user_coords(request)
    dist_km = None
    if has_gps and business.latitude is not None and business.longitude is not None:
        dist_km = _haversine_km(user_lat, user_lng, business.latitude, business.longitude)
    dist_label, walk_mins, drive_mins = _format_distance_metrics(dist_km)

    now = timezone.now()
    active_promotions = []
    if business.has_active_promos:
        promos_qs = business.promotions.filter(
            is_active=True,
            valid_from__lte=now,
            valid_until__gte=now,
        ).select_related('product').prefetch_related('items__product')
        active_promotions = [p for p in promos_qs if p.is_currently_valid]

    cat_slug = business.business_category.slug if business.business_category else None
    ad_banner = None
    if not (business.membership_plan and business.membership_plan.hide_ads):
        ad_banner = _get_segmented_ad(commune=business.commune, category_slug=cat_slug)

    return render(request, 'perfil_publico.html', {
        'business': business,
        'schedules': schedules,
        'links': links,
        'active_promotions': active_promotions,
        'ad_banner': ad_banner,
        'distance_label': dist_label,
        'walk_mins': walk_mins,
        'drive_mins': drive_mins,
        'user_lat': user_lat_raw,
        'user_lng': user_lng_raw,
        'has_gps': has_gps,
    })


def public_menu(request, slug):
    business = get_object_or_404(Business, slug=slug, is_active=True)
    if not business.has_active_catalog:
        return redirect('business_profile', slug=business.slug)

    now = timezone.now()
    categories = business.product_categories.all().prefetch_related('products')
    products = list(business.products.all().select_related('category'))

    active_promotions = []
    promo_by_product = {}
    if business.has_active_promos:
        promos_qs = business.promotions.filter(
            is_active=True,
            valid_from__lte=now,
            valid_until__gte=now,
        ).select_related('product').prefetch_related('items__product')
        for p in promos_qs:
            if p.is_currently_valid:
                active_promotions.append(p)
                if p.product_id and p.product_id not in promo_by_product:
                    promo_by_product[p.product_id] = p

    for prod in products:
        prod.active_promo = promo_by_product.get(prod.id)

    for cat in categories:
        for prod in cat.products.all():
            prod.active_promo = promo_by_product.get(prod.id)

    cat_slug = business.business_category.slug if business.business_category else None
    ad_banner = None
    if not (business.membership_plan and business.membership_plan.hide_ads):
        ad_banner = _get_segmented_ad(commune=business.commune, category_slug=cat_slug)

    return render(request, 'menu_publico.html', {
        'business': business,
        'categories': categories,
        'products': products,
        'active_promotions': active_promotions,
        'ad_banner': ad_banner,
    })


@require_POST
def user_logout(request):
    request.session.pop('active_business_id', None)
    logout(request)
    return redirect('explore_directory')


# ==============================================================================
# 2. PANEL DEL LOCATARIO (MULTI-LOCAL)
# ==============================================================================
@login_required
def owner_dashboard(request):
    user_businesses = _get_user_businesses_queryset(request.user)
    business = _get_owner_business(request)
    if not business:
        return render(request, 'panel_locatario.html', {'business': None, 'user_businesses': []})

    active_tab = request.GET.get('tab', 'operacion')
    categories = business.product_categories.all()
    products = business.products.all().select_related('category')
    promotions = business.promotions.all().select_related('product').prefetch_related('items__product')[:20]
    schedules = business.schedules.all().order_by('day', 'opening_time')
    special_closures = business.special_closures.filter(end_date__gte=timezone.localdate()).order_by('start_date')
    links = business.links.all()
    orders = business.orders.all().prefetch_related('items')[:30]

    week_ago = timezone.now() - timedelta(days=7)
    events_7d = business.analytics_events.filter(created_at__gte=week_ago)
    stats = {
        'qr_scans': events_7d.filter(event_type='qr_scan').count(),
        'web_views': events_7d.filter(event_type='web_view').count(),
        'whatsapp_clicks': events_7d.filter(event_type='click_whatsapp').count(),
        'map_clicks': events_7d.filter(event_type='click_map').count(),
    }

    public_url_qr = request.build_absolute_uri(f"/t/{business.slug}/?src=qr")
    public_url_web = request.build_absolute_uri(f"/t/{business.slug}/?src=web")

    return render(request, 'panel_locatario.html', {
        'business': business,
        'user_businesses': user_businesses,
        'active_tab': active_tab,
        'categories': categories,
        'products': products,
        'promotions': promotions,
        'schedules': schedules,
        'special_closures': special_closures,
        'links': links,
        'orders': orders,
        'stats': stats,
        'public_url_qr': public_url_qr,
        'public_url_web': public_url_web,
        'dynamic_categories': BusinessCategory.objects.filter(is_active=True),
        'operation_types': OperationType.objects.filter(is_active=True),
    })


@login_required
@require_POST
def switch_active_business(request):
    target_id = request.POST.get('business_id')
    qs = _get_user_businesses_queryset(request.user)
    if target_id and qs.filter(id=target_id).exists():
        request.session['active_business_id'] = str(target_id)
    next_tab = request.POST.get('next_tab', 'operacion')
    return redirect(f"/panel/?tab={next_tab}")


@login_required
@require_POST
def update_status(request):
    business = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    new_status = request.POST.get('status')
    closing_time_str = (request.POST.get('closing_time') or '').strip()
    location_ref = (request.POST.get('location_reference') or '').strip()
    now = timezone.localtime()

    if location_ref:
        business.location_reference = location_ref

    if new_status in ['open', 'transit']:
        business.current_status = new_status
        if closing_time_str:
            try:
                parsed_time = datetime.strptime(closing_time_str, '%H:%M').time()
                shift_end = timezone.make_aware(datetime.combine(now.date(), parsed_time))
                if shift_end <= now:
                    shift_end += timedelta(days=1)
                business.current_shift_ends_at = shift_end
            except ValueError:
                pass

        if not business.operating_logs.filter(closed_at__isnull=True).exists():
            OperatingLog.objects.create(
                business=business,
                scheduled_closing=business.current_shift_ends_at.time() if business.current_shift_ends_at else None,
            )

    elif new_status == 'closed':
        business.current_status = 'closed'
        business.current_shift_ends_at = None
        for log in business.operating_logs.filter(closed_at__isnull=True):
            log.closed_at = now
            log.save()

    business.save()
    return redirect('/panel/?tab=operacion')


@login_required
@require_POST
def update_gps(request):
    business = _get_owner_business(request)
    if not business:
        return JsonResponse({'ok': False, 'error': 'Sin comercio asignado'}, status=403)

    try:
        data = json.loads(request.body.decode('utf-8'))
        lat = data.get('latitude')
        lng = data.get('longitude')
        reference = (data.get('location_reference') or '').strip()
        if lat is not None and lng is not None:
            business.latitude = round(float(lat), 7)
            business.longitude = round(float(lng), 7)
            business.last_gps_update = timezone.now()
            if reference:
                business.location_reference = reference
            business.save()
            return JsonResponse({
                'ok': True,
                'latitude': str(business.latitude),
                'longitude': str(business.longitude),
                'reference': business.location_reference or '',
                'updated_at': timezone.localtime(business.last_gps_update).strftime('%H:%M hrs'),
            })
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)

    return JsonResponse({'ok': False, 'error': 'Coordenadas inválidas'}, status=400)


@login_required
@require_POST
def geocode_address_view(request):
    business = _get_owner_business(request)
    if not business:
        return JsonResponse({'ok': False, 'error': 'Sin comercio asignado'}, status=403)

    try:
        data = json.loads(request.body.decode('utf-8'))
        address = (data.get('address') or business.address or '').strip()
        commune = (data.get('commune') or business.commune or 'Hualpén').strip()
        coords = geocode_chile_address(address, commune)
        if coords:
            business.address = address
            business.commune = commune
            business.latitude, business.longitude = coords
            business.last_gps_update = timezone.now()
            business.save()
            return JsonResponse({
                'ok': True,
                'latitude': str(business.latitude),
                'longitude': str(business.longitude),
            })
        return JsonResponse({'ok': False, 'error': 'No se pudo ubicar esa dirección.'}, status=404)
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)


@login_required
@require_POST
def save_automation_and_schedule(request):
    business = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    business.auto_open_enabled = request.POST.get('auto_open_enabled') == 'on'
    business.auto_close_enabled = request.POST.get('auto_close_enabled') == 'on'
    business.save()

    day = request.POST.get('day')
    open_t = (request.POST.get('opening_time') or '').strip()
    close_t = (request.POST.get('closing_time') or '').strip()
    if day not in (None, '') and open_t and close_t:
        try:
            o_time = datetime.strptime(open_t, '%H:%M').time()
            c_time = datetime.strptime(close_t, '%H:%M').time()
            BusinessSchedule.objects.update_or_create(
                business=business,
                day=int(day),
                defaults={'opening_time': o_time, 'closing_time': c_time, 'is_closed_all_day': False},
            )
        except ValueError:
            pass

    messages.success(request, 'Horarios y automatización guardados.')
    return redirect('/panel/?tab=operacion')


@login_required
@require_POST
def add_special_closure(request):
    business = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    start_date = request.POST.get('start_date')
    end_date = request.POST.get('end_date') or start_date
    reason = (request.POST.get('reason') or 'Cierre especial').strip()[:150]
    if start_date:
        SpecialClosure.objects.create(
            business=business,
            start_date=start_date,
            end_date=end_date,
            reason=reason,
        )
    return redirect('/panel/?tab=operacion')


@login_required
@require_POST
def delete_special_closure(request, closure_id):
    business = _get_owner_business(request)
    closure = get_object_or_404(SpecialClosure, id=closure_id, business=business)
    closure.delete()
    return redirect('/panel/?tab=operacion')


# --- Pedidos en Panel Locatario ---
@login_required
@require_POST
def update_order_status(request, order_id):
    business = _get_owner_business(request)
    order = get_object_or_404(Order, id=order_id, business=business)
    new_status = request.POST.get('status')
    if new_status in ('pending', 'confirmed', 'preparing', 'ready', 'completed', 'cancelled'):
        order.status = new_status
        order.save(update_fields=['status'])
    return redirect('/panel/?tab=pedidos')


@login_required
@require_POST
def edit_order(request, order_id):
    business = _get_owner_business(request)
    order = get_object_or_404(Order, id=order_id, business=business)
    order.notes = (request.POST.get('notes') or order.notes).strip()[:400]
    order.save(update_fields=['notes'])
    return redirect('/panel/?tab=pedidos')


@login_required
@require_POST
def toggle_order_paid(request, order_id):
    business = _get_owner_business(request)
    order = get_object_or_404(Order, id=order_id, business=business)
    if hasattr(order, 'is_paid'):
        order.is_paid = not order.is_paid
        order.save(update_fields=['is_paid'])
    return redirect('/panel/?tab=pedidos')


# --- Gestión de Carta ---
@login_required
@require_POST
def add_category(request):
    business = _get_owner_business(request)
    name = (request.POST.get('name') or '').strip()
    if business and business.can_use_catalog and name:
        ProductCategory.objects.create(
            business=business,
            name=name,
            display_order=business.product_categories.count() + 1,
        )
    return redirect('/panel/?tab=carta')


@login_required
@require_POST
def edit_category(request, category_id):
    business = _get_owner_business(request)
    category = get_object_or_404(ProductCategory, id=category_id, business=business)
    new_name = (request.POST.get('name') or '').strip()
    if new_name:
        category.name = new_name
        category.save()
    return redirect('/panel/?tab=carta')


@login_required
@require_POST
def delete_category(request, category_id):
    business = _get_owner_business(request)
    category = get_object_or_404(ProductCategory, id=category_id, business=business)
    category.delete()
    return redirect('/panel/?tab=carta')


@login_required
@require_POST
def add_product(request):
    business = _get_owner_business(request)
    if not business or not business.can_use_catalog:
        return redirect('/panel/?tab=carta')

    name = (request.POST.get('name') or '').strip()
    price_raw = (request.POST.get('price') or '0').strip()
    description = (request.POST.get('description') or '').strip()
    category_id = (request.POST.get('category_id') or '').strip()
    is_star = request.POST.get('is_star_item') == 'on'
    image = request.FILES.get('image')

    try:
        price = max(0, int(price_raw.replace('.', '').replace('$', '')))
    except ValueError:
        price = 0

    category = ProductCategory.objects.filter(id=category_id, business=business).first() if category_id else None
    if name and price > 0:
        Product.objects.create(
            business=business,
            category=category,
            name=name,
            description=description,
            price=price,
            image=image,
            is_star_item=is_star,
            is_available=True,
        )
    return redirect('/panel/?tab=carta')


@login_required
@require_POST
def edit_product(request, product_id):
    business = _get_owner_business(request)
    product = get_object_or_404(Product, id=product_id, business=business)

    name = (request.POST.get('name') or '').strip()
    price_raw = (request.POST.get('price') or '').strip()
    description = (request.POST.get('description') or '').strip()
    category_id = (request.POST.get('category_id') or '').strip()

    if name:
        product.name = name
    if price_raw:
        try:
            product.price = max(0, int(price_raw.replace('.', '').replace('$', '')))
        except ValueError:
            pass

    product.description = description
    product.is_star_item = request.POST.get('is_star_item') == 'on'
    product.category = ProductCategory.objects.filter(id=category_id, business=business).first() if category_id else None
    if request.FILES.get('image'):
        product.image = request.FILES['image']
    product.save()
    return redirect('/panel/?tab=carta')


@login_required
@require_POST
def toggle_product_status(request, product_id):
    business = _get_owner_business(request)
    product = get_object_or_404(Product, id=product_id, business=business)
    field = request.POST.get('field', 'is_available')
    if field == 'is_star_item':
        product.is_star_item = not product.is_star_item
    else:
        product.is_available = not product.is_available
    product.save()
    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({'ok': True, 'is_available': product.is_available, 'is_star_item': product.is_star_item})
    return redirect('/panel/?tab=carta')


@login_required
@require_POST
def delete_product(request, product_id):
    business = _get_owner_business(request)
    product = get_object_or_404(Product, id=product_id, business=business)
    product.delete()
    return redirect('/panel/?tab=carta')


# --- Promociones ---
@login_required
@require_POST
def add_promotion(request):
    business = _get_owner_business(request)
    if not business or not business.can_use_promos:
        return redirect('/panel/?tab=promos')

    promo_type = request.POST.get('promo_type', 'daily_deal')
    title = (request.POST.get('title') or '').strip()
    product_id = (request.POST.get('product_id') or '').strip()
    original_price_raw = (request.POST.get('original_price') or '0').strip()
    discount_pct_raw = (request.POST.get('discount_pct') or '20').strip()
    stock_limit_raw = (request.POST.get('stock_limit') or '5').strip()
    duration_hours_raw = (request.POST.get('duration_hours') or '3').strip()

    product = Product.objects.filter(id=product_id, business=business).first() if product_id else None
    try:
        original_price = int(original_price_raw) if original_price_raw else (product.price if product else 0)
    except ValueError:
        original_price = product.price if product else 0

    try:
        discount_pct = min(100, max(5, int(discount_pct_raw)))
    except ValueError:
        discount_pct = 20

    try:
        stock_limit = max(1, int(stock_limit_raw))
    except ValueError:
        stock_limit = 5

    try:
        duration_hours = max(1, int(duration_hours_raw))
    except ValueError:
        duration_hours = 3

    if not title and product:
        title = f"{discount_pct}% Dto. en {product.name}"

    if title and original_price > 0:
        now = timezone.now()
        Promotion.objects.create(
            business=business,
            product=product,
            promo_type=promo_type,
            title=title,
            original_price=original_price,
            discount_pct=discount_pct,
            stock_limit=stock_limit,
            valid_from=now,
            valid_until=now + timedelta(hours=duration_hours),
            is_active=True,
        )
    return redirect('/panel/?tab=promos')


@login_required
@require_POST
def edit_promotion(request, promo_id):
    business = _get_owner_business(request)
    promo = get_object_or_404(Promotion, id=promo_id, business=business)
    title = (request.POST.get('title') or '').strip()
    if title:
        promo.title = title
    promo.save()
    return redirect('/panel/?tab=promos')


@login_required
@require_POST
def toggle_promotion(request, promo_id):
    business = _get_owner_business(request)
    promo = get_object_or_404(Promotion, id=promo_id, business=business)
    promo.is_active = not promo.is_active
    promo.save()
    return redirect('/panel/?tab=promos')


@login_required
@require_POST
def delete_promotion(request, promo_id):
    business = _get_owner_business(request)
    promo = get_object_or_404(Promotion, id=promo_id, business=business)
    promo.delete()
    return redirect('/panel/?tab=promos')


# --- Perfil, Preferencias (Capa 3 Blindada), Enlaces y QR Imprimible ---
@login_required
@require_POST
def update_business_profile(request):
    business = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    business.name = (request.POST.get('name') or business.name).strip()
    business.phone_whatsapp = (request.POST.get('phone_whatsapp') or business.phone_whatsapp or '').strip()
    business.address = (request.POST.get('address') or business.address or '').strip()
    business.commune = (request.POST.get('commune') or business.commune or 'Hualpén').strip()
    business.description = (request.POST.get('description') or business.description or '').strip()
    if 'operation_mode' in request.POST:
        business.operation_mode = request.POST.get('operation_mode', business.operation_mode)

    if request.FILES.get('logo'):
        business.logo = request.FILES['logo']
    if request.FILES.get('cover_photo'):
        business.cover_photo = request.FILES['cover_photo']

    business.save()
    messages.success(request, 'Datos del comercio actualizados.')
    return redirect('/panel/?tab=mas')


@login_required
@require_POST
def update_business_preferences(request):
    """
    Guardado seguro de preferencias del locatario (Capa 3) y modalidades.
    - Capa 3 es SOLO un interruptor de apagado voluntario.
    - Si Capa 1 (Plan) y Capa 2 (SuperAdmin) no otorgan el permiso, se fuerza a False.
    """
    business = _get_owner_business(request)
    if not business:
        messages.error(request, 'No tienes un comercio activo asignado.')
        return redirect('owner_dashboard')

    can_catalog = bool(getattr(business, 'can_use_catalog', False))
    can_promos = bool(getattr(business, 'can_use_promos', False))
    can_orders = bool(getattr(business, 'can_use_orders', False))

    business.show_catalog = can_catalog and (request.POST.get('show_catalog') == 'on')
    business.show_prices = can_catalog and (request.POST.get('show_prices') == 'on')
    business.show_promos = can_promos and (request.POST.get('show_promos') == 'on')

    wants_orders = request.POST.get('show_orders') == 'on'
    business.show_orders = can_orders and business.show_catalog and business.show_prices and wants_orders

    business.show_whatsapp = request.POST.get('show_whatsapp') == 'on'
    business.show_phone = request.POST.get('show_phone') == 'on'
    business.show_website = request.POST.get('show_website') == 'on'

    business.accepts_dine_in = request.POST.get('accepts_dine_in') == 'on'
    business.accepts_pickup = request.POST.get('accepts_pickup') == 'on'
    business.accepts_delivery = request.POST.get('accepts_delivery') == 'on'

    if 'search_tags' in request.POST:
        business.search_tags = request.POST.get('search_tags', '').strip()[:300]

    business.save()
    messages.success(request, 'Configuración de visibilidad y módulos actualizada correctamente.')
    return redirect('/panel/?tab=mas')


# Alias por compatibilidad si alguna ruta o vista lo llama por ese nombre
update_storefront_preferences = update_business_preferences


@login_required
@require_POST
def add_business_link(request):
    business = _get_owner_business(request)
    title = (request.POST.get('title') or '').strip()[:80]
    url = (request.POST.get('url') or '').strip()
    link_type = (request.POST.get('link_type') or 'other').strip()
    if business and title and url:
        BusinessLink.objects.create(business=business, title=title, url=url, link_type=link_type)
    return redirect('/panel/?tab=mas')


@login_required
@require_POST
def toggle_business_link(request, link_id):
    business = _get_owner_business(request)
    link = get_object_or_404(BusinessLink, id=link_id, business=business)
    link.is_active = not link.is_active
    link.save()
    return redirect('/panel/?tab=mas')


@login_required
@require_POST
def delete_business_link(request, link_id):
    business = _get_owner_business(request)
    link = get_object_or_404(BusinessLink, id=link_id, business=business)
    link.delete()
    return redirect('/panel/?tab=mas')


@login_required
def printable_qr_view(request):
    business = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')
    public_url_qr = request.build_absolute_uri(f"/t/{business.slug}/?src=qr")
    return render(request, 'qr_imprimible.html', {
        'business': business,
        'public_url_qr': public_url_qr,
    })


# ==============================================================================
# 3. PANEL VISUAL SUPERADMIN
# ==============================================================================
@login_required
@user_passes_test(_is_superadmin)
def superadmin_dashboard(request):
    businesses = Business.objects.all().select_related('owner', 'membership_plan', 'business_category').order_by('-created_at')
    plans = MembershipPlan.objects.all().order_by('id')
    categories = BusinessCategory.objects.all().order_by('name')
    operations = OperationType.objects.all().order_by('name')
    banners = AdBanner.objects.all().order_by('-created_at')
    promotions = Promotion.objects.all().select_related('business').order_by('-created_at')[:40]
    orders = Order.objects.all().select_related('business').order_by('-created_at')[:40]

    return render(request, 'panel_superadmin.html', {
        'businesses': businesses,
        'plans': plans,
        'categories': categories,
        'operations': operations,
        'banners': banners,
        'promotions': promotions,
        'orders': orders,
        'total_businesses': businesses.count(),
        'active_businesses': businesses.filter(is_active=True, is_approved=True).count(),
        'total_orders': Order.objects.count(),
        'active_promos_count': Promotion.objects.filter(is_active=True).count(),
    })


@login_required
@user_passes_test(_is_superadmin)
@require_POST
def superadmin_business_action(request, business_id):
    business = get_object_or_404(Business, id=business_id)
    action = request.POST.get('action', 'update_modules')

    if action == 'toggle_approved':
        business.is_approved = not business.is_approved
    elif action == 'toggle_active':
        business.is_active = not business.is_active
    elif action == 'toggle_featured':
        business.is_featured = not business.is_featured
    else:
        plan_id = request.POST.get('membership_plan')
        if plan_id:
            business.membership_plan = MembershipPlan.objects.filter(id=plan_id).first()
        elif plan_id == '':
            business.membership_plan = None

        business.admin_show_catalog = request.POST.get('admin_show_catalog') == 'on'
        business.admin_show_promos = request.POST.get('admin_show_promos') == 'on'
        business.admin_show_orders = request.POST.get('admin_show_orders') == 'on'
        business.is_approved = request.POST.get('is_approved') == 'on'
        business.is_active = request.POST.get('is_active') == 'on'
        business.is_featured = request.POST.get('is_featured') == 'on'

    business.save()
    messages.success(request, f"Comercio {business.name} actualizado.")
    return redirect('/superadmin/?tab=comercios')


@login_required
@user_passes_test(_is_superadmin)
@require_POST
def superadmin_order_action(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    action = request.POST.get('action')
    if action == 'delete':
        order.delete()
    elif action in ('pending', 'confirmed', 'completed', 'cancelled'):
        order.status = action
        order.save(update_fields=['status'])
    return redirect('/superadmin/?tab=pedidos')


@login_required
@user_passes_test(_is_superadmin)
@require_POST
def superadmin_promo_action(request, promo_id):
    promo = get_object_or_404(Promotion, id=promo_id)
    action = request.POST.get('action')
    if action == 'delete':
        promo.delete()
    else:
        promo.is_active = not promo.is_active
        promo.save(update_fields=['is_active'])
    return redirect('/superadmin/?tab=promos')


@login_required
@user_passes_test(_is_superadmin)
@require_POST
def superadmin_banner_create(request):
    advertiser = (request.POST.get('advertiser_name') or '').strip()
    title = (request.POST.get('title') or '').strip()
    target_url = (request.POST.get('target_url') or '').strip()
    days = int(request.POST.get('days') or 30)
    if advertiser and title and target_url:
        AdBanner.objects.create(
            advertiser_name=advertiser,
            title=title,
            target_url=target_url,
            image=request.FILES.get('image'),
            valid_until=timezone.now() + timedelta(days=max(1, days)),
            is_active=True,
        )
    return redirect('/superadmin/?tab=catalogos')


@login_required
@user_passes_test(_is_superadmin)
@require_POST
def superadmin_banner_action(request, banner_id):
    banner = get_object_or_404(AdBanner, id=banner_id)
    if request.POST.get('action') == 'delete':
        banner.delete()
    else:
        banner.is_active = not banner.is_active
        banner.save(update_fields=['is_active'])
    return redirect('/superadmin/?tab=catalogos')


@login_required
@user_passes_test(_is_superadmin)
@require_POST
def superadmin_plan_save(request):
    plan_id = request.POST.get('plan_id')
    name = (request.POST.get('name') or '').strip()
    if not name:
        return redirect('/superadmin/?tab=catalogos')

    defaults = {
        'name': name,
        'default_catalog': request.POST.get('default_catalog') == 'on',
        'default_promos': request.POST.get('default_promos') == 'on',
        'default_orders': request.POST.get('default_orders') == 'on',
        'hide_ads': request.POST.get('hide_ads') == 'on',
    }
    if plan_id:
        MembershipPlan.objects.filter(id=plan_id).update(**defaults)
    else:
        MembershipPlan.objects.create(**defaults)
    return redirect('/superadmin/?tab=catalogos')


@login_required
@user_passes_test(_is_superadmin)
@require_POST
def superadmin_plan_delete(request, plan_id):
    MembershipPlan.objects.filter(id=plan_id).delete()
    return redirect('/superadmin/?tab=catalogos')


@login_required
@user_passes_test(_is_superadmin)
@require_POST
def superadmin_category_save(request):
    cat_id = request.POST.get('category_id')
    name = (request.POST.get('name') or '').strip()
    slug = (request.POST.get('slug') or '').strip()
    icon = (request.POST.get('icon') or '🏪').strip()
    if name and slug:
        if cat_id:
            BusinessCategory.objects.filter(id=cat_id).update(name=name, slug=slug, icon=icon, is_active=True)
        else:
            BusinessCategory.objects.create(name=name, slug=slug, icon=icon, is_active=True)
    return redirect('/superadmin/?tab=catalogos')


@login_required
@user_passes_test(_is_superadmin)
@require_POST
def superadmin_category_delete(request, category_id):
    BusinessCategory.objects.filter(id=category_id).delete()
    return redirect('/superadmin/?tab=catalogos')


@login_required
@user_passes_test(_is_superadmin)
@require_POST
def superadmin_operation_save(request):
    op_id = request.POST.get('operation_id')
    name = (request.POST.get('name') or '').strip()
    is_mobile = request.POST.get('is_mobile') == 'on'
    if name:
        if op_id:
            OperationType.objects.filter(id=op_id).update(name=name, is_mobile=is_mobile, is_active=True)
        else:
            OperationType.objects.create(name=name, is_mobile=is_mobile, is_active=True)
    return redirect('/superadmin/?tab=catalogos')


@login_required
@user_passes_test(_is_superadmin)
@require_POST
def superadmin_operation_delete(request, operation_id):
    OperationType.objects.filter(id=operation_id).delete()
    return redirect('/superadmin/?tab=catalogos')


# ==============================================================================
# 4. APIs INTERNAS: AUTOCOMPLETADO DIRECCIONES, VIGÍA, TELEMETRÍA Y PEDIDOS BLINDADOS
# ==============================================================================
def api_geocode_suggest(request):
    q = (request.GET.get('q') or '').strip()
    if len(q) < 3:
        return JsonResponse({'results': []})

    try:
        query = f"{q}, Chile" if 'chile' not in q.lower() else q
        url = (
            "https://nominatim.openstreetmap.org/search?"
            + urllib.parse.urlencode({
                'q': query,
                'format': 'json',
                'addressdetails': 1,
                'limit': 5,
                'countrycodes': 'cl',
            })
        )
        req = urllib.request.Request(url, headers={'User-Agent': 'MarketCityChile/1.0'})
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = json.loads(resp.read().decode('utf-8'))

        results = []
        for item in raw:
            addr = item.get('address', {})
            road = addr.get('road') or addr.get('pedestrian') or ''
            house = addr.get('house_number') or ''
            commune = addr.get('city') or addr.get('town') or addr.get('suburb') or addr.get('municipality') or ''
            street_line = f"{road} {house}".strip() or item.get('display_name', '').split(',')[0]
            results.append({
                'display_name': item.get('display_name', ''),
                'address': street_line,
                'commune': commune,
                'latitude': item.get('lat'),
                'longitude': item.get('lon'),
            })
        return JsonResponse({'results': results})
    except Exception:
        return JsonResponse({'results': []})


def api_check_status(request, business_id):
    business = get_object_or_404(Business, id=business_id)
    live = business.live_status
    closes_at_str = live['closes_at'].strftime('%H:%M') if live.get('closes_at') else None

    response = JsonResponse({
        'state': live['state'],
        'closes_at': closes_at_str,
        'opens_next': live.get('opens_next'),
        'location_reference': business.location_reference or '',
        'latitude': str(business.latitude) if business.latitude else None,
        'longitude': str(business.longitude) if business.longitude else None,
    })
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    return response


@csrf_exempt
@require_POST
def api_record_telemetry(request, business_id):
    business = Business.objects.filter(id=business_id).first()
    if not business:
        return JsonResponse({'ok': False}, status=404)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except Exception:
        data = request.POST

    event_type = data.get('event_type', 'web_view')
    source = data.get('source', 'web')
    valid_events = dict(AnalyticsEvent.EVENT_TYPES).keys()
    if event_type in valid_events:
        AnalyticsEvent.objects.create(
            business=business,
            event_type=event_type,
            source=str(source)[:20],
        )
    return JsonResponse({'ok': True})


@require_POST
def api_create_order(request, business_id):
    """
    Endpoint blindado de creación de pedidos / reservas pre-WhatsApp:
    - Valida matriz de permisos de 3 capas (Plan OR Excepción SuperAdmin) AND Preferencia Locatario.
    - Valida semáforo en vivo (rechaza si cerrado o por abrir).
    - Valida modalidad de entrega activa en el comercio.
    - Recalcula subtotales, promociones y total exclusivamente desde la BD.
    """
    business = get_object_or_404(Business, id=business_id, is_active=True, is_approved=True)

    # 1. Validación estricta de Jerarquía de 3 Capas + Precios Públicos
    has_orders_permission = bool(
        getattr(business, 'can_use_orders', False)
        and getattr(business, 'show_orders', False)
        and getattr(business, 'has_active_prices', True)
    )
    if not has_orders_permission:
        return JsonResponse(
            {
                'ok': False,
                'error': 'Este comercio opera en modo vitrina informativa y no recibe pedidos en línea.',
                'code': 'ORDERS_DISABLED',
            },
            status=403,
        )

    # 2. Validación del Semáforo en Vivo
    live = business.live_status
    if live.get('state') not in ('open', 'closing_soon'):
        return JsonResponse(
            {
                'ok': False,
                'error': 'El local se encuentra cerrado en este momento y no recibe pedidos.',
                'code': 'BUSINESS_CLOSED',
            },
            status=409,
        )

    try:
        payload = json.loads(request.body.decode('utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'Formato de solicitud inválido.'}, status=400)

    # 3. Validación de Modalidad de Atención
    delivery_type = (payload.get('delivery_type') or '').strip()
    allowed_modalities = {
        'dine_in': getattr(business, 'accepts_dine_in', False),
        'pickup': getattr(business, 'accepts_pickup', False),
        'delivery': getattr(business, 'accepts_delivery', False),
    }
    if delivery_type not in allowed_modalities or not allowed_modalities[delivery_type]:
        return JsonResponse(
            {
                'ok': False,
                'error': 'La modalidad de atención seleccionada no está disponible en este comercio.',
                'code': 'INVALID_DELIVERY_TYPE',
            },
            status=400,
        )

    customer_name = (payload.get('customer_name') or '').strip()[:120]
    customer_phone = (payload.get('customer_phone') or '').strip()[:30]
    table_number = (payload.get('table_number') or '').strip()[:20]
    delivery_address = (payload.get('delivery_address') or '').strip()[:250]
    notes = (payload.get('notes') or '').strip()[:400]

    if not customer_name:
        return JsonResponse({'ok': False, 'error': 'Debes ingresar tu nombre para el pedido.'}, status=400)
    if delivery_type == 'dine_in' and not table_number:
        return JsonResponse({'ok': False, 'error': 'Debes indicar el número de mesa.'}, status=400)
    if delivery_type == 'delivery' and not delivery_address:
        return JsonResponse({'ok': False, 'error': 'Debes ingresar la dirección de entrega.'}, status=400)

    payment_method = (payload.get('payment_method') or 'cash').strip()
    if payment_method not in ('cash', 'transfer', 'card'):
        return JsonResponse({'ok': False, 'error': 'Medio de pago no válido.'}, status=400)

    raw_items = payload.get('items')
    if not isinstance(raw_items, list) or len(raw_items) == 0:
        return JsonResponse({'ok': False, 'error': 'El carrito está vacío.'}, status=400)

    # 4. Recálculo Blindado en Base de Datos (Cero confianza en precios del cliente)
    now = timezone.now()
    aggregated_quantities = {}
    for entry in raw_items:
        if not isinstance(entry, dict):
            return JsonResponse({'ok': False, 'error': 'Ítem inválido en el carrito.'}, status=400)
        prod_id = str(entry.get('product_id') or entry.get('id') or '').strip()
        try:
            qty = int(entry.get('quantity', 0))
        except (TypeError, ValueError):
            qty = 0

        if not prod_id or qty <= 0 or qty > 50:
            return JsonResponse({'ok': False, 'error': 'Cantidad o producto inválido.'}, status=400)

        aggregated_quantities[prod_id] = aggregated_quantities.get(prod_id, 0) + qty

    products_qs = Product.objects.filter(
        business=business,
        id__in=list(aggregated_quantities.keys()),
        is_available=True,
    )
    products_map = {str(p.id): p for p in products_qs}

    if len(products_map) != len(aggregated_quantities):
        return JsonResponse(
            {
                'ok': False,
                'error': 'Uno o más productos ya no están disponibles o no pertenecen a este local.',
                'code': 'PRODUCT_UNAVAILABLE',
            },
            status=400,
        )

    validated_lines = []
    calculated_total = 0

    for prod_id, qty in aggregated_quantities.items():
        product = products_map[prod_id]
        unit_price, applied_promo = _get_effective_product_price(business, product, now)
        line_subtotal = unit_price * qty
        calculated_total += line_subtotal
        validated_lines.append({
            'product': product,
            'quantity': qty,
            'unit_price': unit_price,
            'subtotal': line_subtotal,
            'promo': applied_promo,
        })

    payment_amount = None
    change_due = 0
    if payment_method == 'cash' and payload.get('payment_amount') not in (None, ''):
        try:
            payment_amount = int(payload.get('payment_amount'))
        except (TypeError, ValueError):
            return JsonResponse({'ok': False, 'error': 'Monto de pago en efectivo inválido.'}, status=400)
        if payment_amount < calculated_total:
            return JsonResponse(
                {'ok': False, 'error': 'El monto en efectivo debe ser mayor o igual al total del pedido.'},
                status=400,
            )
        change_due = payment_amount - calculated_total

    # 5. Persistencia Atómica en Base de Datos
    with transaction.atomic():
        if customer_phone:
            CustomerProfile.objects.update_or_create(
                phone=customer_phone,
                defaults={'name': customer_name},
            )

        short_code = f"MC-{uuid.uuid4().hex[:5].upper()}"
        order = Order.objects.create(
            business=business,
            order_code=short_code,
            delivery_type=delivery_type,
            table_number=table_number if delivery_type == 'dine_in' else '',
            delivery_address=delivery_address if delivery_type == 'delivery' else '',
            payment_method=payment_method,
            payment_amount=payment_amount,
            customer_name=customer_name,
            customer_phone=customer_phone,
            notes=notes,
            total_amount=calculated_total,
            status='pending',
        )

        OrderItem.objects.bulk_create(
            [
                OrderItem(
                    order=order,
                    product=line['product'],
                    product_name=line['product'].name,
                    quantity=line['quantity'],
                    unit_price=line['unit_price'],
                )
                for line in validated_lines
            ]
        )

    whatsapp_url = ''
    if getattr(business, 'show_whatsapp', False) and business.phone_whatsapp:
        clean_phone = ''.join(ch for ch in business.phone_whatsapp if ch.isdigit())
        modality_label = {
            'dine_in': f"Para servir en local (Mesa N° {table_number})",
            'pickup': "Retiro en local",
            'delivery': f"Delivery ({delivery_address})",
        }[delivery_type]

        if payment_method == 'cash':
            pay_label = (
                f"Efectivo (Paga con ${payment_amount:,} · Vuelto: ${change_due:,})".replace(',', '.')
                if payment_amount
                else "Efectivo"
            )
        elif payment_method == 'transfer':
            pay_label = "Transferencia (Esperando confirmación de stock para transferir)"
        else:
            pay_label = "Tarjeta / POS"

        items_text = '\n'.join(
            f"• {l['quantity']}x {l['product'].name} (${l['subtotal']:,})".replace(',', '.')
            for l in validated_lines
        )
        msg = (
            f"Hola *{business.name}*, hice una solicitud de reserva en *MarketCity*:\n"
            f"*Ref:* {order.order_code}\n"
            f"*Cliente:* {customer_name}\n"
            f"*Modalidad:* {modality_label}\n"
            f"*Detalle:*\n{items_text}\n"
            f"*Total:* ${calculated_total:,}\n"
            f"*Pago:* {pay_label}"
        ).replace(',', '.')
        if notes:
            msg += f"\n*Nota:* {notes}"

        whatsapp_url = f"https://wa.me/{clean_phone}?text={urllib.parse.quote(msg)}"

    return JsonResponse(
        {
            'ok': True,
            'order_id': str(order.id),
            'order_code': order.order_code,
            'total_amount': calculated_total,
            'change_due': change_due,
            'whatsapp_url': whatsapp_url,
        },
        status=201,
    )