import json
import math
import re
import urllib.parse
import urllib.request
from datetime import datetime, time, timedelta

from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import JsonResponse
from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import (
    BusinessCategory,
    OperationType,
    MembershipPlan,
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
    PromotionItem,
    AdBanner,
    AnalyticsEvent,
    geocode_physical_address,
)


# ==============================================================================
# UTILIDADES INTERNAS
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


def _format_duration(total_mins):
    if total_mins is None:
        return None
    if total_mins < 60:
        return f"{total_mins} min"
    hours = total_mins // 60
    rem_mins = total_mins % 60
    return f"{hours} h" if rem_mins == 0 else f"{hours} h {rem_mins} min"


def _format_distance_metrics(dist_km):
    if dist_km is None:
        return None, None, None
    label = f"{int(round(dist_km * 1000))} m" if dist_km < 1.0 else f"{dist_km:.1f} km"
    urban_km = dist_km * 1.3
    walk_mins = max(1, int(round((urban_km / 4.8) * 60)))
    drive_mins = max(1, int(round((urban_km / 28.0) * 60)))
    return label, _format_duration(walk_mins), _format_duration(drive_mins)


def _ensure_business_coordinates(business):
    if business.address and (business.latitude is None or business.longitude is None):
        lat, lon = geocode_physical_address(business.address, business.commune or '')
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


def _parse_datetime_local(raw_val):
    if not raw_val:
        return None
    raw_val = raw_val.strip()
    for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M'):
        try:
            dt = datetime.strptime(raw_val, fmt)
            return timezone.make_aware(dt) if timezone.is_naive(dt) else dt
        except ValueError:
            continue
    return None


def _get_stats_window(period):
    now = timezone.now()
    local_now = timezone.localtime(now)
    if period == 'day':
        start = timezone.make_aware(datetime.combine(local_now.date(), time.min))
        return start, 'Hoy'
    if period == 'month':
        start = timezone.make_aware(datetime.combine(local_now.date().replace(day=1), time.min))
        return start, 'Este Mes'
    if period == 'year':
        start = timezone.make_aware(datetime.combine(local_now.date().replace(month=1, day=1), time.min))
        return start, 'Este Año'
    return now - timedelta(days=7), 'Últimos 7 días'


def _filter_orders_by_day_and_shift(orders_qs, business, day_filter, shift_filter):
    local_now = timezone.localtime(timezone.now())
    today = local_now.date()

    target_date = None
    if day_filter == 'today':
        target_date = today
    elif day_filter == 'yesterday':
        target_date = today - timedelta(days=1)
    elif day_filter and day_filter != 'all':
        try:
            target_date = datetime.strptime(day_filter, '%Y-%m-%d').date()
        except ValueError:
            target_date = today

    if target_date:
        day_start = timezone.make_aware(datetime.combine(target_date, time.min))
        day_end = timezone.make_aware(datetime.combine(target_date, time.max))
        orders_qs = orders_qs.filter(created_at__range=(day_start, day_end))

    if shift_filter == 'morning':
        orders_qs = orders_qs.filter(created_at__hour__gte=6, created_at__hour__lt=12)
    elif shift_filter == 'afternoon':
        orders_qs = orders_qs.filter(created_at__hour__gte=12, created_at__hour__lt=19)
    elif shift_filter == 'night':
        orders_qs = orders_qs.filter(Q(created_at__hour__gte=19) | Q(created_at__hour__lt=6))
    elif shift_filter == 'active_log':
        open_log = business.operating_logs.filter(closed_at__isnull=True).order_by('-opened_at').first()
        if open_log:
            orders_qs = orders_qs.filter(created_at__gte=open_log.opened_at)

    return orders_qs, target_date


def _is_superadmin(user):
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    profile = getattr(user, 'profile', None)
    return bool(user.is_staff and profile and profile.role == 'admin')


def _unique_slug(model_cls, base_text, fallback='item'):
    base = slugify(base_text or '') or fallback
    candidate = base
    idx = 1
    while model_cls.objects.filter(slug=candidate).exists():
        candidate = f"{base}-{idx}"
        idx += 1
    return candidate


# ==============================================================================
# AUTENTICACIÓN / CIERRE DE SESIÓN
# ==============================================================================
@require_POST
def user_logout(request):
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
    radius_raw = (request.GET.get('radius') or '').strip()
    user_lat, user_lng, user_lat_raw, user_lng_raw, has_gps = _extract_user_coords(request)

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
    business.promotions.filter(is_active=True, valid_until__lt=now).update(is_active=False)

    active_promotions = []
    if business.has_active_promos:
        active_promotions = [
            p for p in business.promotions.filter(
                is_active=True, valid_from__lte=now, valid_until__gte=now
            ).select_related('product').prefetch_related('items__product')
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
    business.promotions.filter(is_active=True, valid_until__lt=now).update(is_active=False)

    active_promotions = []
    if business.has_active_promos:
        active_promotions = [
            p for p in business.promotions.filter(
                is_active=True, valid_from__lte=now, valid_until__gte=now
            ).select_related('product', 'product__category').prefetch_related('items__product')
            if p.is_currently_valid
        ]

    promo_by_product = {}
    for promo in active_promotions:
        if promo.product_id and promo.items.count() <= 1:
            first_item = promo.items.first()
            if not first_item or first_item.quantity == 1:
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
# 3. CAPA DEL LOCATARIO: PANEL MULTI-LOCAL MODULAR (/panel/)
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

    now = timezone.now()
    business.promotions.filter(is_active=True, valid_until__lt=now).update(is_active=False)

    categories = business.product_categories.all().order_by('display_order', 'name')
    all_products = business.products.all().select_related('category').order_by('-is_star_item', 'name')

    prod_q = (request.GET.get('prod_q') or '').strip()
    prod_cat = (request.GET.get('prod_cat') or '').strip()
    prod_stock = (request.GET.get('prod_stock') or '').strip()

    filtered_products = all_products
    if prod_q:
        filtered_products = filtered_products.filter(
            Q(name__icontains=prod_q) | Q(description__icontains=prod_q)
        )
    if prod_cat == 'none':
        filtered_products = filtered_products.filter(category__isnull=True)
    elif prod_cat:
        filtered_products = filtered_products.filter(category_id=prod_cat)

    if prod_stock == 'available':
        filtered_products = filtered_products.filter(is_available=True)
    elif prod_stock == 'out':
        filtered_products = filtered_products.filter(is_available=False)
    elif prod_stock == 'star':
        filtered_products = filtered_products.filter(is_star_item=True)

    total_products_count = all_products.count()
    filtered_products_count = filtered_products.count()
    paginator = Paginator(filtered_products, 25)
    products_page = paginator.get_page(request.GET.get('page', 1))

    promotions = business.promotions.all().select_related('product').prefetch_related('items__product').order_by('-created_at')
    external_links = business.external_links.all()

    order_status_filter = (request.GET.get('order_status') or 'pending').strip()
    order_day_filter = (request.GET.get('order_day') or 'today').strip()
    order_shift_filter = (request.GET.get('order_shift') or 'all').strip()

    pending_orders_count = business.orders.filter(status='pending').count()
    orders_qs = business.orders.all().prefetch_related('items').order_by('-created_at')
    orders_qs, selected_order_date = _filter_orders_by_day_and_shift(
        orders_qs, business, order_day_filter, order_shift_filter
    )

    if order_status_filter == 'pending':
        orders_qs = orders_qs.filter(status='pending')
    elif order_status_filter == 'active':
        orders_qs = orders_qs.filter(status__in=['confirmed', 'preparing'])
    elif order_status_filter == 'completed':
        orders_qs = orders_qs.filter(status='completed')
    elif order_status_filter == 'cancelled':
        orders_qs = orders_qs.filter(status='cancelled')
    orders_list = orders_qs[:50]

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

    stats_period = (request.GET.get('stats_period') or 'week').strip()
    if stats_period not in ('day', 'week', 'month', 'year'):
        stats_period = 'week'
    stats_since, stats_period_label = _get_stats_window(stats_period)

    period_events = business.analytics_events.filter(created_at__gte=stats_since)
    stats = {
        'qr_scans': period_events.filter(event_type='qr_scan').count(),
        'web_views': period_events.filter(event_type='web_view').count(),
        'whatsapp_clicks': period_events.filter(event_type='click_whatsapp').count(),
        'orders_count': business.orders.filter(created_at__gte=stats_since).count(),
    }

    qr_target_route = 'public_menu' if business.has_active_catalog else 'business_profile'
    public_url_qr = request.build_absolute_uri(reverse(qr_target_route, args=[business.slug])) + '?src=qr'
    public_url_web = request.build_absolute_uri(reverse('business_profile', args=[business.slug])) + '?src=web'

    products_price_map = {str(p.id): p.price for p in all_products}
    local_now = timezone.localtime(now)
    default_from_str = local_now.strftime('%Y-%m-%dT%H:%M')
    default_until_str = (local_now + timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M')

    return render(request, 'panel_locatario.html', {
        'business': business,
        'user_businesses': user_businesses,
        'active_tab': active_tab,
        'categories': categories,
        'products': products_page,
        'all_products': all_products,
        'products_price_map_json': json.dumps(products_price_map),
        'total_products_count': total_products_count,
        'filtered_products_count': filtered_products_count,
        'prod_q': prod_q,
        'prod_cat': prod_cat,
        'prod_stock': prod_stock,
        'promotions': promotions,
        'promo_types': Promotion.PROMO_TYPE_CHOICES,
        'default_promo_from': default_from_str,
        'default_promo_until': default_until_str,
        'orders': orders_list,
        'order_status_filter': order_status_filter,
        'order_day_filter': order_day_filter,
        'order_shift_filter': order_shift_filter,
        'selected_order_date': selected_order_date.isoformat() if selected_order_date else '',
        'pending_orders_count': pending_orders_count,
        'external_links': external_links,
        'link_platforms': BusinessLink.PLATFORM_CHOICES,
        'weekly_schedule': weekly_schedule,
        'upcoming_closures': upcoming_closures,
        'today_iso': today.isoformat(),
        'stats': stats,
        'stats_period': stats_period,
        'stats_period_label': stats_period_label,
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
        commune = (payload.get('commune') or '').strip()
        ref = (payload.get('location_reference') or '').strip()
        lat_raw = payload.get('latitude')
        lon_raw = payload.get('longitude')

        if not address:
            return JsonResponse({'ok': False, 'error': 'Ingresa o selecciona una dirección real.'})

        lat = lon = None
        if lat_raw not in (None, '') and lon_raw not in (None, ''):
            lat = round(float(lat_raw), 7)
            lon = round(float(lon_raw), 7)
        else:
            lat, lon = geocode_physical_address(address, commune)

        if lat is None or lon is None:
            return JsonResponse({
                'ok': False,
                'error': 'No pudimos verificar esa dirección. Elige una sugerencia real de la lista o usa el GPS del celular.',
            })

        business.address = address
        if commune:
            business.commune = commune
        if ref:
            business.location_reference = ref
        business.latitude = lat
        business.longitude = lon
        business.last_gps_update = timezone.now()
        business.save()

        label = f"{business.address}, {business.commune}" if business.commune else business.address
        return JsonResponse({
            'ok': True,
            'address': label,
            'commune': business.commune or '',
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
# 3B. GESTIÓN DE RESERVAS / PEDIDOS
# ==============================================================================
def _orders_redirect_url(request):
    st = request.POST.get('order_status_filter', 'pending')
    day = request.POST.get('order_day_filter', 'today')
    shift = request.POST.get('order_shift_filter', 'all')
    return f"{reverse('owner_dashboard')}?tab=pedidos&order_status={st}&order_day={day}&order_shift={shift}"


@login_required
@require_POST
def update_order_status(request, order_id):
    business, _ = _get_owner_business(request)
    if not business or not business.has_active_orders_panel:
        return redirect(f"{reverse('owner_dashboard')}?tab=operacion")

    order = get_object_or_404(Order, id=order_id, business=business)
    new_status = (request.POST.get('status') or '').strip()
    valid_statuses = {choice[0] for choice in Order.STATUS_CHOICES}
    if new_status in valid_statuses:
        order.status = new_status
        order.save(update_fields=['status', 'updated_at'])

    return redirect(_orders_redirect_url(request))


@login_required
@require_POST
def toggle_order_paid(request, order_id):
    business, _ = _get_owner_business(request)
    if not business or not business.has_active_orders_panel:
        return redirect(f"{reverse('owner_dashboard')}?tab=operacion")

    order = get_object_or_404(Order, id=order_id, business=business)
    order.is_paid = not getattr(order, 'is_paid', False)
    order.save(update_fields=['is_paid', 'updated_at'])

    return redirect(_orders_redirect_url(request))


@login_required
@require_POST
def edit_order(request, order_id):
    business, _ = _get_owner_business(request)
    if not business or not business.has_active_orders_panel:
        return redirect(f"{reverse('owner_dashboard')}?tab=operacion")

    order = get_object_or_404(Order, id=order_id, business=business)

    for item in order.items.all():
        qty_raw = (request.POST.get(f'item_qty_{item.id}') or '').strip()
        try:
            new_qty = int(qty_raw)
        except ValueError:
            new_qty = item.quantity
        if new_qty <= 0:
            item.delete()
        elif new_qty != item.quantity:
            item.quantity = new_qty
            item.save(update_fields=['quantity'])

    add_prod_id = (request.POST.get('add_product_id') or '').strip()
    add_qty_raw = (request.POST.get('add_product_qty') or '1').strip()
    if add_prod_id:
        prod = Product.objects.filter(id=add_prod_id, business=business).first()
        if prod:
            add_qty = max(1, int(add_qty_raw or 1))
            existing_item = order.items.filter(product=prod).first()
            if existing_item:
                existing_item.quantity += add_qty
                existing_item.save(update_fields=['quantity'])
            else:
                OrderItem.objects.create(
                    order=order,
                    product=prod,
                    product_name=prod.name,
                    quantity=add_qty,
                    unit_price=prod.price,
                )

    notes_raw = request.POST.get('notes')
    if notes_raw is not None:
        order.notes = notes_raw.strip() or None

    if hasattr(order, 'recalculate_totals'):
        order.recalculate_totals()
    else:
        order.total_amount = sum(i.quantity * i.unit_price for i in order.items.all())
        order.save(update_fields=['total_amount', 'notes', 'updated_at'])

    return redirect(_orders_redirect_url(request))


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
# 5. PROMOCIONES PROGRAMADAS, PERFIL Y QR IMPRIMIBLE
# ==============================================================================
@login_required
@require_POST
def add_promotion(request):
    business, _ = _get_owner_business(request)
    if not business or not business.can_use_promos:
        return redirect(f"{reverse('owner_dashboard')}?tab=promos")

    title = (request.POST.get('title') or '').strip()
    promo_type = request.POST.get('promo_type', 'daily_deal')
    description = (request.POST.get('description') or '').strip() or None
    orig_price_raw = (request.POST.get('original_price') or '').strip()
    discount_pct = max(0, min(100, int(request.POST.get('discount_pct') or 20)))
    stock_limit = max(1, int(request.POST.get('stock_limit') or 5))
    duration_hours = max(1, int(request.POST.get('duration_hours') or 3))

    valid_from = _parse_datetime_local(request.POST.get('valid_from')) or timezone.now()
    valid_until = _parse_datetime_local(request.POST.get('valid_until')) or (valid_from + timedelta(hours=duration_hours))
    if valid_until <= valid_from:
        valid_until = valid_from + timedelta(hours=duration_hours)

    item_product_ids = request.POST.getlist('item_product_id')
    item_quantities = request.POST.getlist('item_quantity')

    parsed_items = []
    auto_orig_price = 0
    for pid, qty_raw in zip(item_product_ids, item_quantities):
        if not pid:
            continue
        prod = Product.objects.filter(id=pid, business=business).first()
        if prod:
            qty = max(1, int(qty_raw or 1))
            parsed_items.append((prod, qty))
            auto_orig_price += prod.price * qty

    orig_price = int(orig_price_raw) if orig_price_raw.isdigit() else auto_orig_price
    primary_product = parsed_items[0][0] if len(parsed_items) == 1 else None

    if title:
        promo = Promotion.objects.create(
            business=business,
            product=primary_product,
            promo_type=promo_type,
            title=title,
            description=description,
            original_price=orig_price,
            discount_pct=discount_pct,
            stock_limit=stock_limit,
            valid_from=valid_from,
            valid_until=valid_until,
            is_active=True,
        )
        for prod, qty in parsed_items:
            PromotionItem.objects.create(promotion=promo, product=prod, quantity=qty)

    return redirect(f"{reverse('owner_dashboard')}?tab=promos")


@login_required
@require_POST
def edit_promotion(request, promo_id):
    business, _ = _get_owner_business(request)
    if not business or not business.can_use_promos:
        return redirect(f"{reverse('owner_dashboard')}?tab=promos")

    promo = get_object_or_404(Promotion, id=promo_id, business=business)
    title = (request.POST.get('title') or '').strip()
    if title:
        promo.title = title

    promo.promo_type = request.POST.get('promo_type', promo.promo_type)
    promo.description = (request.POST.get('description') or '').strip() or None

    orig_raw = (request.POST.get('original_price') or '').strip()
    if orig_raw.isdigit():
        promo.original_price = int(orig_raw)

    disc_raw = (request.POST.get('discount_pct') or '').strip()
    if disc_raw.isdigit():
        promo.discount_pct = max(0, min(100, int(disc_raw)))

    stock_raw = (request.POST.get('stock_limit') or '').strip()
    if stock_raw.isdigit():
        promo.stock_limit = max(1, int(stock_raw))

    parsed_from = _parse_datetime_local(request.POST.get('valid_from'))
    parsed_until = _parse_datetime_local(request.POST.get('valid_until'))
    republish = request.POST.get('republish') == 'on'

    if parsed_from:
        promo.valid_from = parsed_from
    elif republish:
        promo.valid_from = timezone.now()

    if parsed_until:
        promo.valid_until = parsed_until
    elif republish:
        duration_raw = (request.POST.get('duration_hours') or '3').strip()
        hours = max(1, int(duration_raw)) if duration_raw.isdigit() else 3
        promo.valid_until = promo.valid_from + timedelta(hours=hours)

    if republish or (parsed_from and parsed_until and timezone.now() <= promo.valid_until):
        promo.is_active = True

    promo.save()
    return redirect(f"{reverse('owner_dashboard')}?tab=promos")


@login_required
@require_POST
def toggle_promotion(request, promo_id):
    business, _ = _get_owner_business(request)
    if business:
        promo = get_object_or_404(Promotion, id=promo_id, business=business)
        if not promo.is_expired:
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
    business.commune = (request.POST.get('commune') or '').strip() or None
    business.description = (request.POST.get('description') or '').strip()

    lat_raw = (request.POST.get('latitude') or '').strip()
    lon_raw = (request.POST.get('longitude') or '').strip()
    if lat_raw and lon_raw:
        try:
            business.latitude = round(float(lat_raw), 7)
            business.longitude = round(float(lon_raw), 7)
            business.last_gps_update = timezone.now()
        except ValueError:
            pass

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
    business.show_orders = request.POST.get('show_orders') == 'on'
    business.search_tags = (request.POST.get('search_tags') or '').strip()

    business.accepts_dine_in = request.POST.get('accepts_dine_in') == 'on'
    table_count_raw = (request.POST.get('table_count') or '0').strip()
    try:
        business.table_count = max(0, min(200, int(table_count_raw)))
    except ValueError:
        business.table_count = 0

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


@login_required
def printable_qr_view(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    placement = (request.GET.get('placement') or 'mesa').strip().lower()
    if placement not in ('mesa', 'puerta', 'meson'):
        placement = 'mesa'

    table_num = (request.GET.get('table') or '').strip()
    custom_label = (request.GET.get('label') or '').strip()

    if placement == 'mesa':
        badge_text = f"MESA N° {table_num}" if table_num else "MESA"
        instruction_text = "Escanea y pide directo desde tu mesa"
    elif placement == 'puerta':
        badge_text = custom_label or "ENTRADA · CARTA Y HORARIOS"
        instruction_text = "Revisa carta, ofertas y horarios antes de entrar"
    else:
        badge_text = custom_label or "MESÓN · PEDIDOS Y RETIRO"
        instruction_text = "Escanea para ver la carta o pedir por WhatsApp"

    qr_target_route = 'public_menu' if business.has_active_catalog else 'business_profile'
    target_url = request.build_absolute_uri(reverse(qr_target_route, args=[business.slug])) + '?src=qr'

    return render(request, 'qr_imprimible.html', {
        'business': business,
        'placement': placement,
        'badge_text': badge_text,
        'instruction_text': instruction_text,
        'target_url': target_url,
    })


# ==============================================================================
# 5B. PANEL VISUAL SUPERADMIN Y ACCIONES GLOBALES
# ==============================================================================
@login_required
@user_passes_test(_is_superadmin, login_url='panel_login')
def superadmin_dashboard(request):
    section = (request.GET.get('section') or 'resumen').strip()
    if section not in ('resumen', 'comercios', 'pedidos_promos', 'banners_catalogos'):
        section = 'resumen'

    period = (request.GET.get('period') or 'week').strip()
    if period not in ('day', 'week', 'month', 'year'):
        period = 'week'

    q = (request.GET.get('q') or '').strip()
    status_filter = (request.GET.get('status') or 'all').strip()
    commune_filter = (request.GET.get('commune') or '').strip()
    plan_filter = (request.GET.get('plan') or '').strip()

    now = timezone.now()
    Promotion.objects.filter(is_active=True, valid_until__lt=now).update(is_active=False)

    since_dt, period_label = _get_stats_window(period)

    all_businesses_qs = Business.objects.select_related(
        'business_category', 'operation_type', 'membership_plan', 'owner'
    )

    total_businesses = all_businesses_qs.count()
    approved_businesses = all_businesses_qs.filter(is_approved=True, is_active=True).count()
    pending_approval_count = all_businesses_qs.filter(is_approved=False, is_active=True).count()
    open_now_count = sum(
        1 for b in all_businesses_qs.filter(is_active=True, is_approved=True)
        if b.live_status['state'] in ('open', 'closing_soon')
    )

    events_qs = AnalyticsEvent.objects.filter(created_at__gte=since_dt)
    qr_scans_total = events_qs.filter(event_type='qr_scan').count()
    web_views_total = events_qs.filter(event_type='web_view').count()
    wa_clicks_total = events_qs.filter(event_type='click_whatsapp').count()
    map_clicks_total = events_qs.filter(event_type='click_map').count()

    orders_period_qs = Order.objects.filter(created_at__gte=since_dt).exclude(status='cancelled')
    orders_total_count = orders_period_qs.count()
    orders_gross_amount = orders_period_qs.aggregate(total=Sum('total_amount'))['total'] or 0
    orders_paid_amount = orders_period_qs.filter(is_paid=True).aggregate(total=Sum('total_amount'))['total'] or 0

    all_promos_qs = Promotion.objects.select_related('business', 'product').prefetch_related('items__product').order_by('-created_at')
    active_promos_count = sum(1 for p in all_promos_qs if p.is_currently_valid)

    all_banners_qs = AdBanner.objects.prefetch_related('target_categories', 'excluded_categories').order_by('-valid_until')
    active_ads_count = all_banners_qs.filter(is_active=True, valid_until__gte=now).count()

    by_category = list(
        all_businesses_qs.filter(is_active=True)
        .values('business_category__name', 'category')
        .annotate(total=Count('id'))
        .order_by('-total')[:8]
    )
    cat_labels = [row['business_category__name'] or row['category'] or 'Sin rubro' for row in by_category]
    cat_counts = [row['total'] for row in by_category]

    top_businesses = list(
        all_businesses_qs.filter(is_active=True)
        .annotate(
            period_events=Count('analytics_events', filter=Q(analytics_events__created_at__gte=since_dt)),
            period_orders=Count('orders', filter=Q(orders__created_at__gte=since_dt)),
        )
        .order_by('-period_events', '-period_orders', 'name')[:8]
    )

    biz_list_qs = all_businesses_qs.order_by('-is_featured', 'is_approved', 'name')
    if q:
        biz_list_qs = biz_list_qs.filter(
            Q(name__icontains=q)
            | Q(commune__icontains=q)
            | Q(address__icontains=q)
            | Q(owner__username__icontains=q)
        )
    if status_filter == 'pending':
        biz_list_qs = biz_list_qs.filter(is_approved=False, is_active=True)
    elif status_filter == 'approved':
        biz_list_qs = biz_list_qs.filter(is_approved=True, is_active=True)
    elif status_filter == 'featured':
        biz_list_qs = biz_list_qs.filter(is_featured=True)
    elif status_filter == 'inactive':
        biz_list_qs = biz_list_qs.filter(is_active=False)

    if commune_filter:
        biz_list_qs = biz_list_qs.filter(commune__iexact=commune_filter)
    if plan_filter:
        biz_list_qs = biz_list_qs.filter(membership_plan_id=plan_filter)

    communes = sorted({
        c.strip()
        for c in all_businesses_qs.exclude(commune__isnull=True).exclude(commune='').values_list('commune', flat=True)
    })

    orders_all_qs = Order.objects.select_related('business').prefetch_related('items').order_by('-created_at')
    if q and section == 'pedidos_promos':
        orders_all_qs = orders_all_qs.filter(
            Q(order_code__icontains=q) | Q(customer_name__icontains=q) | Q(business__name__icontains=q)
        )

    promos_filtered_qs = all_promos_qs
    if q and section == 'pedidos_promos':
        promos_filtered_qs = promos_filtered_qs.filter(
            Q(title__icontains=q) | Q(business__name__icontains=q)
        )

    default_banner_until = (timezone.localtime(now) + timedelta(days=30)).strftime('%Y-%m-%dT%H:%M')

    return render(request, 'panel_superadmin.html', {
        'section': section,
        'period': period,
        'period_label': period_label,
        'q': q,
        'status_filter': status_filter,
        'commune_filter': commune_filter,
        'plan_filter': plan_filter,
        'communes': communes,
        'membership_plans': MembershipPlan.objects.all().order_by('tier_level', 'name'),
        'business_categories': BusinessCategory.objects.all().order_by('display_order', 'name'),
        'operation_types': OperationType.objects.all().order_by('name'),
        'default_banner_until': default_banner_until,
        'total_businesses': total_businesses,
        'approved_businesses': approved_businesses,
        'pending_approval_count': pending_approval_count,
        'open_now_count': open_now_count,
        'qr_scans_total': qr_scans_total,
        'web_views_total': web_views_total,
        'wa_clicks_total': wa_clicks_total,
        'map_clicks_total': map_clicks_total,
        'orders_total_count': orders_total_count,
        'orders_gross_amount': orders_gross_amount,
        'orders_paid_amount': orders_paid_amount,
        'active_promos_count': active_promos_count,
        'active_ads_count': active_ads_count,
        'cat_labels_json': json.dumps(cat_labels),
        'cat_counts_json': json.dumps(cat_counts),
        'top_businesses': top_businesses,
        'businesses': biz_list_qs[:50],
        'recent_orders': orders_all_qs[:20],
        'promotions': promos_filtered_qs[:25],
        'banners': all_banners_qs[:20],
        'recent_events': events_qs.select_related('business').order_by('-created_at')[:15],
    })


@login_required
@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_business_action(request, business_id):
    business = get_object_or_404(Business, id=business_id)
    action = (request.POST.get('action') or '').strip()

    if action == 'toggle_approved':
        business.is_approved = not business.is_approved
        business.save(update_fields=['is_approved'])
    elif action == 'toggle_featured':
        business.is_featured = not business.is_featured
        business.save(update_fields=['is_featured'])
    elif action == 'toggle_active':
        business.is_active = not business.is_active
        business.save(update_fields=['is_active'])
    elif action == 'save_modules':
        plan_id = request.POST.get('membership_plan_id') or None
        business.membership_plan = MembershipPlan.objects.filter(id=plan_id).first() if plan_id else None
        business.admin_show_catalog = request.POST.get('admin_show_catalog') == 'on'
        business.admin_show_prices = request.POST.get('admin_show_prices') == 'on'
        business.admin_show_promos = request.POST.get('admin_show_promos') == 'on'
        business.admin_show_orders = request.POST.get('admin_show_orders') == 'on'
        business.admin_show_ads = request.POST.get('admin_show_ads') == 'on'
        business.save(update_fields=[
            'membership_plan', 'admin_show_catalog', 'admin_show_prices',
            'admin_show_promos', 'admin_show_orders', 'admin_show_ads',
        ])

    sec = request.POST.get('section', 'comercios')
    per = request.POST.get('period', 'week')
    return redirect(f"{reverse('superadmin_dashboard')}?section={sec}&period={per}")


@login_required
@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_order_action(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    action = (request.POST.get('action') or '').strip()
    if action == 'toggle_paid':
        order.is_paid = not order.is_paid
        order.save(update_fields=['is_paid', 'updated_at'])
    elif action in {c[0] for c in Order.STATUS_CHOICES}:
        order.status = action
        order.save(update_fields=['status', 'updated_at'])
    return redirect(f"{reverse('superadmin_dashboard')}?section=pedidos_promos&period={request.POST.get('period', 'week')}")


@login_required
@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_promo_action(request, promo_id):
    promo = get_object_or_404(Promotion, id=promo_id)
    action = (request.POST.get('action') or '').strip()
    if action == 'toggle_active' and not promo.is_expired:
        promo.is_active = not promo.is_active
        promo.save(update_fields=['is_active'])
    elif action == 'delete':
        promo.delete()
    return redirect(f"{reverse('superadmin_dashboard')}?section=pedidos_promos&period={request.POST.get('period', 'week')}")


@login_required
@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_banner_create(request):
    advertiser = (request.POST.get('advertiser_name') or '').strip()
    title = (request.POST.get('title') or '').strip()
    target_url = (request.POST.get('target_url') or '').strip()
    target_commune = (request.POST.get('target_commune') or '').strip() or None
    valid_until = _parse_datetime_local(request.POST.get('valid_until')) or (timezone.now() + timedelta(days=30))
    image = request.FILES.get('image')

    if advertiser and title and target_url:
        if not target_url.startswith(('http://', 'https://')):
            target_url = 'https://' + target_url
        AdBanner.objects.create(
            advertiser_name=advertiser,
            title=title,
            target_url=target_url,
            target_commune=target_commune,
            valid_until=valid_until,
            image=image,
            is_active=True,
        )
    return redirect(f"{reverse('superadmin_dashboard')}?section=banners_catalogos&period={request.POST.get('period', 'week')}")


@login_required
@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_banner_action(request, banner_id):
    banner = get_object_or_404(AdBanner, id=banner_id)
    action = (request.POST.get('action') or '').strip()
    if action == 'toggle_active':
        banner.is_active = not banner.is_active
        banner.save(update_fields=['is_active'])
    elif action == 'delete':
        banner.delete()
    return redirect(f"{reverse('superadmin_dashboard')}?section=banners_catalogos&period={request.POST.get('period', 'week')}")


@login_required
@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_plan_save(request):
    plan_id = (request.POST.get('plan_id') or '').strip()
    name = (request.POST.get('name') or '').strip()
    tier_raw = (request.POST.get('tier_level') or '0').strip()
    try:
        tier_level = max(0, int(tier_raw))
    except ValueError:
        tier_level = 0

    fields = {
        'name': name,
        'tier_level': tier_level,
        'show_ads': request.POST.get('show_ads') == 'on',
        'allow_catalog': request.POST.get('allow_catalog') == 'on',
        'allow_prices': request.POST.get('allow_prices') == 'on',
        'allow_promos': request.POST.get('allow_promos') == 'on',
        'allow_orders': request.POST.get('allow_orders') == 'on',
        'is_active': True,
    }

    if name:
        if plan_id.isdigit():
            MembershipPlan.objects.filter(id=int(plan_id)).update(**fields)
        else:
            MembershipPlan.objects.create(**fields)

    return redirect(f"{reverse('superadmin_dashboard')}?section=banners_catalogos&period={request.POST.get('period', 'week')}")


@login_required
@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_plan_delete(request, plan_id):
    MembershipPlan.objects.filter(id=plan_id).delete()
    return redirect(f"{reverse('superadmin_dashboard')}?section=banners_catalogos&period={request.POST.get('period', 'week')}")


@login_required
@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_category_save(request):
    cat_id = (request.POST.get('category_id') or '').strip()
    name = (request.POST.get('name') or '').strip()
    icon = (request.POST.get('icon') or '🏪').strip() or '🏪'
    order_raw = (request.POST.get('display_order') or '0').strip()
    try:
        display_order = max(0, int(order_raw))
    except ValueError:
        display_order = 0

    if name:
        if cat_id.isdigit():
            BusinessCategory.objects.filter(id=int(cat_id)).update(
                name=name, icon=icon, display_order=display_order, is_active=True
            )
        else:
            BusinessCategory.objects.create(
                name=name,
                slug=_unique_slug(BusinessCategory, name, 'rubro'),
                icon=icon,
                display_order=display_order,
                is_active=True,
            )

    return redirect(f"{reverse('superadmin_dashboard')}?section=banners_catalogos&period={request.POST.get('period', 'week')}")


@login_required
@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_category_delete(request, category_id):
    BusinessCategory.objects.filter(id=category_id).delete()
    return redirect(f"{reverse('superadmin_dashboard')}?section=banners_catalogos&period={request.POST.get('period', 'week')}")


@login_required
@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_operation_save(request):
    op_id = (request.POST.get('operation_id') or '').strip()
    name = (request.POST.get('name') or '').strip()
    is_mobile = request.POST.get('is_mobile') == 'on'

    if name:
        if op_id.isdigit():
            OperationType.objects.filter(id=int(op_id)).update(name=name, is_mobile=is_mobile, is_active=True)
        else:
            OperationType.objects.create(
                name=name,
                slug=_unique_slug(OperationType, name, 'modalidad'),
                is_mobile=is_mobile,
                is_active=True,
            )

    return redirect(f"{reverse('superadmin_dashboard')}?section=banners_catalogos&period={request.POST.get('period', 'week')}")


@login_required
@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_operation_delete(request, operation_id):
    OperationType.objects.filter(id=operation_id).delete()
    return redirect(f"{reverse('superadmin_dashboard')}?section=banners_catalogos&period={request.POST.get('period', 'week')}")


# ==============================================================================
# 6. APIs INTERNAS: AUTOCOMPLETADO REAL CHILE, VIGÍA 5s, TELEMETRÍA Y CHECKOUT
# ==============================================================================
def _extract_address_number(raw_query):
    parts = [p.strip() for p in raw_query.split(',') if p.strip()]
    if not parts:
        return raw_query, ''

    first = parts[0]
    rest = ', '.join(parts[1:])

    m = re.match(r'^(.+?)\s+(?:(?:n°|nro\.?|#)\s*)?(\d+[a-zA-Z]?)$', first, re.IGNORECASE)
    if m:
        street_only = m.group(1).strip()
        number = m.group(2).strip()
        clean_query = f"{street_only}, {rest}" if rest else street_only
        return clean_query, number

    m2 = re.match(r'^(.+?)\s+(?:(?:n°|nro\.?|#)\s*)?(\d+[a-zA-Z]?)\s+([a-zA-ZáéíóúñÁÉÍÓÚÑ\s]+)$', first, re.IGNORECASE)
    if m2:
        after_num = m2.group(3).strip()
        first_word_after = after_num.split()[0].lower()
        if first_word_after not in ('de', 'del', 'norte', 'sur', 'oriente', 'poniente'):
            street_only = f"{m2.group(1).strip()}, {after_num}"
            number = m2.group(2).strip()
            clean_query = f"{street_only}, {rest}" if rest else street_only
            return clean_query, number

    return raw_query, ''


def _query_nominatim(search_text, limit=5):
    params = urllib.parse.urlencode({
        'q': search_text,
        'format': 'json',
        'addressdetails': 1,
        'limit': limit,
        'countrycodes': 'cl',
    })
    url = f"https://nominatim.openstreetmap.org/search?{params}"
    req = urllib.request.Request(
        url,
        headers={'User-Agent': 'MarketCityPWA/2.0 (Chile-LocalCommerce)'}
    )
    with urllib.request.urlopen(req, timeout=5) as response:
        return json.loads(response.read().decode('utf-8'))


def api_geocode_suggest(request):
    q = (request.GET.get('q') or '').strip()
    if len(q) < 3:
        return JsonResponse({'results': []})

    try:
        fallback_q, typed_number = _extract_address_number(q)
        raw_data = _query_nominatim(f"{q}, Chile", limit=5)

        if not raw_data and typed_number:
            raw_data = _query_nominatim(f"{fallback_q}, Chile", limit=8)

        results = []
        seen = set()
        for item in raw_data:
            addr_dict = item.get('address') or {}
            road = addr_dict.get('road') or addr_dict.get('pedestrian') or ''
            house = addr_dict.get('house_number') or typed_number

            if road:
                street_line = f"{road} {house}".strip()
            else:
                base_name = item.get('display_name', '').split(',')[0].strip()
                street_line = (
                    f"{base_name} {typed_number}".strip()
                    if (typed_number and typed_number not in base_name)
                    else base_name
                )

            commune = (
                addr_dict.get('city')
                or addr_dict.get('town')
                or addr_dict.get('municipality')
                or addr_dict.get('village')
                or addr_dict.get('suburb')
                or addr_dict.get('county')
                or ''
            )

            dedup_key = (street_line.lower(), commune.lower())
            if dedup_key in seen:
                continue
            seen.add(dedup_key)

            results.append({
                'display_name': item.get('display_name', ''),
                'address': street_line,
                'commune': commune,
                'latitude': round(float(item['lat']), 7),
                'longitude': round(float(item['lon']), 7),
            })

            if len(results) >= 5:
                break

        return JsonResponse({'results': results})
    except Exception as e:
        print("ERROR GEOCODE SUGGEST:", repr(e))
        return JsonResponse({'results': []})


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
        return JsonResponse({'ok': False, 'error': 'Selecciona o ingresa tu número de mesa.'}, status=400)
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