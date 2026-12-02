import json
import math
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.http import JsonResponse, HttpResponseForbidden
from django.shortcuts import render, get_object_or_404, redirect
from django.utils import timezone
from django.utils.dateparse import parse_datetime, parse_date, parse_time
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import (
    Business, BusinessCategory, OperationType, MembershipPlan,
    BusinessSchedule, SpecialClosure, OperatingLog,
    ProductCategory, Product, Promotion, PromotionItem,
    CustomerProfile, Order, OrderItem, AdBanner, AnalyticsEvent
)


# ==============================================================================
# UTILIDADES DE GEOLOCALIZACIÓN, PUBLICIDAD Y PERMISOS
# ==============================================================================

def haversine_km(lat1, lon1, lat2, lon2):
    """Calcula distancia geodésica en kilómetros entre dos coordenadas."""
    r = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return r * c


def format_travel_times(km_value):
    """Devuelve distancia y tiempos legibles a pie y en auto sin duplicar 'min'."""
    real_km = km_value * 1.28  # Factor urbano real
    if real_km < 1.0:
        dist_label = f"{int(round(real_km * 1000))} m"
    else:
        dist_label = f"{real_km:.1f} km"

    walk_mins = max(1, int(round((real_km / 4.8) * 60)))
    drive_mins = max(1, int(round((real_km / 32.0) * 60)))

    def fmt_mins(m):
        if m < 60:
            return f"{m} min"
        hrs = m // 60
        rem = m % 60
        return f"{hrs} h {rem} min" if rem > 0 else f"{hrs} h"

    return {
        'km': round(real_km, 2),
        'distance_label': dist_label,
        'walk_label': fmt_mins(walk_mins),
        'drive_label': fmt_mins(drive_mins),
    }


def _extract_address_number(raw_query):
    """Separa el número de casa de una dirección chilena para respaldo por calle en OSM."""
    parts = [p.strip() for p in raw_query.split(',') if p.strip()]
    if not parts:
        return raw_query, ''
    first = parts[0]
    rest = ', '.join(parts[1:])

    m = re.match(r'^(.+?)\s+(?:(?:n°|nro\.?|#)\s*)?(\d+[a-zA-Z]?)$', first, re.IGNORECASE)
    if m:
        street_only = m.group(1).strip()
        number = m.group(2).strip()
        return (f"{street_only}, {rest}" if rest else street_only), number

    m2 = re.match(r'^(.+?)\s+(?:(?:n°|nro\.?|#)\s*)?(\d+[a-zA-Z]?)\s+([a-zA-ZáéíóúñÁÉÍÓÚÑ\s]+)$', first, re.IGNORECASE)
    if m2:
        after_num = m2.group(3).strip()
        first_word_after = after_num.split()[0].lower()
        if first_word_after not in ('de', 'del', 'norte', 'sur', 'oriente', 'poniente'):
            street_only = f"{m2.group(1).strip()}, {after_num}"
            number = m2.group(2).strip()
            return (f"{street_only}, {rest}" if rest else street_only), number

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
        headers={'User-Agent': 'MarketCityChile/2.0 (contacto@marketcity.cl)'}
    )
    with urllib.request.urlopen(req, timeout=5) as response:
        return json.loads(response.read().decode('utf-8'))


def geocode_physical_address(address, commune=''):
    """Geocodifica una dirección física en cualquier comuna de Chile usando Nominatim."""
    if not address or not address.strip():
        return None, None
    clean_addr = address.strip()
    clean_commune = (commune or '').strip()
    street_only = re.sub(
        r'\s+(?:(?:n°|nro\.?|#)\s*)?\d+[a-zA-Z]?$',
        '',
        clean_addr,
        flags=re.IGNORECASE,
    ).strip()

    queries = []
    if clean_commune:
        queries.append(f"{clean_addr}, {clean_commune}, Chile")
        if street_only and street_only != clean_addr:
            queries.append(f"{street_only}, {clean_commune}, Chile")
    queries.append(f"{clean_addr}, Chile")
    if street_only and street_only != clean_addr:
        queries.append(f"{street_only}, Chile")

    for q in queries:
        try:
            data = _query_nominatim(q, limit=1)
            if data:
                return round(float(data[0]['lat']), 7), round(float(data[0]['lon']), 7)
        except Exception:
            continue
    return None, None


def get_contextual_ad_banner(business):
    """Obtiene un banner publicitario segmentado por rubro/comuna si el plan permite ads."""
    if not business.should_show_ads:
        return None
    now = timezone.now()
    qs = AdBanner.objects.filter(is_active=True, valid_until__gte=now).order_by('-valid_until', '-id')
    if business.commune:
        qs = qs.filter(Q(target_commune='') | Q(target_commune__iexact=business.commune))

    for ad in qs:
        if business.category:
            if ad.excluded_categories.filter(pk=business.category.pk).exists():
                continue
            if ad.target_categories.exists() and not ad.target_categories.filter(pk=business.category.pk).exists():
                continue
        return ad
    return None


def _user_can_access_panel(user):
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    if hasattr(user, 'profile') and user.profile.role in ('comerciante', 'admin'):
        return True
    return Business.objects.filter(owner=user, is_active=True).exists()


def _get_user_businesses(user):
    if user.is_superuser:
        return Business.objects.filter(is_active=True).order_by('name')
    return Business.objects.filter(owner=user, is_active=True).order_by('name')


def _get_owner_business(request):
    businesses = _get_user_businesses(request.user)
    if not businesses.exists():
        return None, businesses
    selected_id = request.GET.get('business_id') or request.session.get('active_business_id')
    business = None
    if selected_id:
        business = businesses.filter(pk=selected_id).first()
    if not business:
        business = businesses.first()
    request.session['active_business_id'] = str(business.id)
    return business, businesses


# ==============================================================================
# 1. CAPA PÚBLICA: DIRECTORIO HIPERLOCAL, PERFIL Y CARTA DIGITAL QR
# ==============================================================================

def explore_directory(request):
    q = request.GET.get('q', '').strip()
    cat_slug = request.GET.get('cat', '').strip()
    only_open = request.GET.get('open', '') == '1'
    radius_param = request.GET.get('radius', 'all').strip()
    user_lat = request.GET.get('lat', '').strip()
    user_lng = request.GET.get('lng', '').strip()

    try:
        u_lat = float(user_lat) if user_lat else None
        u_lng = float(user_lng) if user_lng else None
    except ValueError:
        u_lat, u_lng = None, None

    try:
        max_radius_km = float(radius_param) if radius_param != 'all' else None
    except ValueError:
        max_radius_km = None

    businesses_qs = Business.objects.filter(
        is_active=True,
        is_approved=True
    ).select_related('category', 'operation_type', 'membership_plan')

    if cat_slug:
        businesses_qs = businesses_qs.filter(category__slug=cat_slug)

    if q:
        businesses_qs = businesses_qs.filter(
            Q(name__icontains=q)
            | Q(description__icontains=q)
            | Q(commune__icontains=q)
            | Q(category__name__icontains=q)
            | Q(search_tags__icontains=q)
            | Q(products__name__icontains=q, products__is_available=True)
        ).distinct()

    enriched_list = []
    for biz in businesses_qs:
        if (
            biz.latitude is None
            and biz.address
            and (not biz.operation_type or not biz.operation_type.is_dynamic_gps)
        ):
            lat_g, lng_g = geocode_physical_address(biz.address, biz.commune)
            if lat_g and lng_g:
                biz.latitude = lat_g
                biz.longitude = lng_g
                Business.objects.filter(pk=biz.pk).update(latitude=lat_g, longitude=lng_g)

        status_info = biz.live_status
        if only_open and not status_info['is_open']:
            continue

        travel_info = None
        dist_sort = 999999.0
        if u_lat is not None and u_lng is not None and biz.latitude is not None and biz.longitude is not None:
            raw_km = haversine_km(u_lat, u_lng, biz.latitude, biz.longitude)
            travel_info = format_travel_times(raw_km)
            dist_sort = travel_info['km']
            if max_radius_km is not None and dist_sort > max_radius_km:
                continue
        elif max_radius_km is not None and u_lat is not None:
            continue

        state_priority = {
            'open': 0,
            'closing_soon': 1,
            'opening_soon': 2,
            'closed': 3,
        }.get(status_info['state'], 4)

        enriched_list.append({
            'business': biz,
            'status': status_info,
            'travel': travel_info,
            'sort_key': (
                state_priority,
                0 if biz.is_featured else 1,
                dist_sort,
                biz.name.lower(),
            ),
        })

    enriched_list.sort(key=lambda x: x['sort_key'])

    now = timezone.now()
    flash_promos = Promotion.objects.filter(
        is_active=True,
        valid_from__lte=now,
        valid_until__gte=now,
        business__is_active=True,
        business__is_approved=True,
        business__show_promos=True,
    ).select_related('business', 'product').order_by('valid_until')[:12]

    categories = BusinessCategory.objects.filter(is_active=True)

    return render(request, 'explorar.html', {
        'items': enriched_list,
        'categories': categories,
        'flash_promos': flash_promos,
        'q': q,
        'selected_cat': cat_slug,
        'only_open': only_open,
        'radius': radius_param,
        'user_lat': user_lat,
        'user_lng': user_lng,
    })


def business_profile(request, slug):
    business = get_object_or_404(
        Business.objects.select_related('category', 'operation_type', 'membership_plan'),
        slug=slug,
        is_active=True
    )
    now = timezone.now()
    active_promotions = []
    if business.has_active_promos:
        active_promotions = list(
            business.promotions.filter(
                is_active=True,
                valid_from__lte=now,
                valid_until__gte=now
            ).select_related('product').prefetch_related('items__product')
        )

    star_products = []
    if business.has_active_catalog:
        star_products = list(
            business.products.filter(is_available=True).order_by('-is_star_item', 'name')[:6]
        )

    schedules = business.schedules.all().order_by('day', 'opening_time')
    links = business.links.all().order_by('order', 'id')
    ad_banner = get_contextual_ad_banner(business)
    source = request.GET.get('src', 'web')

    return render(request, 'perfil_publico.html', {
        'business': business,
        'live_status': business.live_status,
        'active_promotions': active_promotions,
        'star_products': star_products,
        'schedules': schedules,
        'links': links,
        'ad_banner': ad_banner,
        'traffic_source': source,
    })


def public_menu(request, slug):
    business = get_object_or_404(
        Business.objects.select_related('category', 'operation_type', 'membership_plan'),
        slug=slug,
        is_active=True
    )
    if not business.has_active_catalog:
        return redirect('business_profile', slug=business.slug)

    now = timezone.now()
    active_promotions = []
    if business.has_active_promos:
        active_promotions = list(
            business.promotions.filter(
                is_active=True,
                valid_from__lte=now,
                valid_until__gte=now
            ).select_related('product').prefetch_related('items__product')
        )

    categories = business.product_categories.prefetch_related('products').all()
    uncategorized_products = business.products.filter(category__isnull=True).order_by('-is_star_item', 'name')
    ad_banner = get_contextual_ad_banner(business)
    source = request.GET.get('src', 'qr')
    prefill_table = request.GET.get('mesa', '').strip()

    live = business.live_status
    can_order_now = bool(
        business.has_active_orders and live['state'] in ('open', 'closing_soon')
    )

    return render(request, 'menu_publico.html', {
        'business': business,
        'live_status': live,
        'can_order_now': can_order_now,
        'active_promotions': active_promotions,
        'categories': categories,
        'uncategorized_products': uncategorized_products,
        'ad_banner': ad_banner,
        'traffic_source': source,
        'prefill_table': prefill_table,
    })


# ==============================================================================
# 2. PANEL OPERATIVO DEL LOCATARIO (MULTI-LOCAL)
# ==============================================================================

@require_POST
def user_logout(request):
    logout(request)
    return redirect('explore_directory')


@login_required
def owner_dashboard(request):
    if not _user_can_access_panel(request.user):
        return HttpResponseForbidden("No tienes permisos de locatario asignados en MarketCity.")

    business, user_businesses = _get_owner_business(request)
    if not business:
        return render(request, 'panel_locatario.html', {
            'business': None,
            'user_businesses': user_businesses,
        })

    active_tab = request.GET.get('tab', 'operacion')
    now_local = timezone.localtime(timezone.now())

    prod_q = request.GET.get('prod_q', '').strip()
    prod_cat = request.GET.get('prod_cat', '').strip()
    products_qs = business.products.select_related('category').all().order_by('-is_star_item', 'name')
    if prod_q:
        products_qs = products_qs.filter(Q(name__icontains=prod_q) | Q(description__icontains=prod_q))
    if prod_cat:
        products_qs = products_qs.filter(category_id=prod_cat)

    paginator = Paginator(products_qs, 15)
    products_page = paginator.get_page(request.GET.get('page', 1))

    promotions = business.promotions.select_related('product').prefetch_related('items__product').order_by('-id')

    order_status = request.GET.get('order_status', 'all')
    order_day = request.GET.get('order_day', 'today')
    order_shift = request.GET.get('order_shift', 'all')

    orders_qs = business.orders.prefetch_related('items').all()
    if order_status != 'all':
        orders_qs = orders_qs.filter(status=order_status)

    if order_day == 'today':
        orders_qs = orders_qs.filter(created_at__date=now_local.date())
    elif order_day == 'yesterday':
        orders_qs = orders_qs.filter(created_at__date=now_local.date() - timedelta(days=1))
    elif order_day not in ('', 'all'):
        parsed_d = parse_date(order_day)
        if parsed_d:
            orders_qs = orders_qs.filter(created_at__date=parsed_d)

    if order_shift == 'day_shift':
        orders_qs = orders_qs.filter(created_at__hour__gte=7, created_at__hour__lt=18)
    elif order_shift == 'night_shift':
        orders_qs = orders_qs.filter(Q(created_at__hour__gte=18) | Q(created_at__hour__lt=7))

    stats_period = request.GET.get('period', 'day')
    if stats_period == 'week':
        since_dt = now_local - timedelta(days=7)
    elif stats_period == 'month':
        since_dt = now_local - timedelta(days=30)
    elif stats_period == 'year':
        since_dt = now_local - timedelta(days=365)
    else:
        since_dt = now_local.replace(hour=0, minute=0, second=0, microsecond=0)

    events_qs = business.analytics_events.filter(created_at__gte=since_dt)
    period_orders = business.orders.filter(created_at__gte=since_dt).exclude(status='cancelled')
    metrics = {
        'qr_scans': events_qs.filter(event_type='qr_scan').count(),
        'web_views': events_qs.filter(event_type='web_view').count(),
        'whatsapp_clicks': events_qs.filter(event_type='click_whatsapp').count(),
        'map_clicks': events_qs.filter(event_type='click_map').count(),
        'orders_count': period_orders.count(),
        'sales_total': period_orders.aggregate(total=Sum('total_amount'))['total'] or 0,
        'paid_total': period_orders.filter(is_paid=True).aggregate(total=Sum('total_amount'))['total'] or 0,
    }

    schedules_by_day = []
    for d_num, d_label in BusinessSchedule.DAY_CHOICES:
        sch = business.schedules.filter(day=d_num).first()
        schedules_by_day.append({
            'day': d_num,
            'label': d_label,
            'schedule': sch,
        })

    default_close_dt = now_local + timedelta(hours=4)

    return render(request, 'panel_locatario.html', {
        'business': business,
        'user_businesses': user_businesses,
        'active_tab': active_tab,
        'live_status': business.live_status,
        'default_close_time': default_close_dt.strftime('%H:%M'),
        'schedules_by_day': schedules_by_day,
        'special_closures': business.special_closures.filter(date__gte=now_local.date()),
        'product_categories': business.product_categories.all(),
        'products_page': products_page,
        'all_products': business.products.all().order_by('name'),
        'prod_q': prod_q,
        'prod_cat': prod_cat,
        'promotions': promotions,
        'orders': orders_qs[:60],
        'order_status': order_status,
        'order_day': order_day,
        'order_shift': order_shift,
        'stats_period': stats_period,
        'metrics': metrics,
        'all_categories': BusinessCategory.objects.filter(is_active=True),
        'all_operation_types': OperationType.objects.filter(is_active=True),
    })


@login_required
@require_POST
def switch_active_business(request):
    biz_id = request.POST.get('business_id')
    businesses = _get_user_businesses(request.user)
    if biz_id and businesses.filter(pk=biz_id).exists():
        request.session['active_business_id'] = str(biz_id)
    next_tab = request.POST.get('tab', 'operacion')
    return redirect(f"/panel/?tab={next_tab}")


@login_required
@require_POST
def update_status(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    action = request.POST.get('action')
    now_local = timezone.localtime(timezone.now())

    if action == 'open':
        close_time_str = request.POST.get('close_time', '').strip()
        shift_end = None
        if close_time_str:
            t_close = parse_time(close_time_str)
            if t_close:
                end_date = now_local.date()
                candidate_end = timezone.make_aware(
                    datetime.combine(end_date, t_close),
                    timezone.get_current_timezone()
                )
                if candidate_end <= now_local:
                    candidate_end += timedelta(days=1)
                shift_end = candidate_end

        business.current_status = 'open'
        business.current_shift_ends_at = shift_end
        business.save(update_fields=['current_status', 'current_shift_ends_at'])

        OperatingLog.objects.create(
            business=business,
            opened_at=timezone.now(),
            note=f"Apertura manual hasta {shift_end.strftime('%H:%M')}" if shift_end else "Apertura manual"
        )
        messages.success(request, f"🟢 {business.name} está ABIERTO.")

    elif action == 'close':
        business.current_status = 'closed'
        business.current_shift_ends_at = None
        business.save(update_fields=['current_status', 'current_shift_ends_at'])

        open_log = business.operating_logs.filter(closed_at__isnull=True).first()
        if open_log:
            open_log.closed_at = timezone.now()
            open_log.save(update_fields=['closed_at'])

        messages.info(request, f"🔴 {business.name} marcado como CERRADO.")

    return redirect('/panel/?tab=operacion')


@login_required
@require_POST
def update_location(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    mode = request.POST.get('mode', 'gps')
    if mode == 'gps':
        try:
            lat = float(request.POST.get('latitude'))
            lng = float(request.POST.get('longitude'))
            business.latitude = lat
            business.longitude = lng
            business.last_gps_update = timezone.now()
            ref = request.POST.get('location_reference', '').strip()
            if ref:
                business.location_reference = ref
            business.save(update_fields=['latitude', 'longitude', 'last_gps_update', 'location_reference'])
            messages.success(request, "📍 Ubicación GPS en vivo actualizada correctamente.")
        except (TypeError, ValueError):
            messages.error(request, "No se pudieron leer coordenadas válidas.")
    else:
        address = request.POST.get('address', '').strip()
        commune = request.POST.get('commune', '').strip()
        ref = request.POST.get('location_reference', '').strip()
        business.address = address
        business.commune = commune
        business.location_reference = ref

        lat_str = request.POST.get('latitude', '').strip()
        lng_str = request.POST.get('longitude', '').strip()
        if lat_str and lng_str:
            try:
                business.latitude = float(lat_str)
                business.longitude = float(lng_str)
            except ValueError:
                pass
        elif address:
            lat_g, lng_g = geocode_physical_address(address, commune)
            if lat_g and lng_g:
                business.latitude = lat_g
                business.longitude = lng_g

        business.save()
        messages.success(request, "🗺️ Dirección fija y coordenadas actualizadas.")

    return redirect('/panel/?tab=operacion')


@login_required
@require_POST
def save_schedule(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    business.auto_open = request.POST.get('auto_open') == 'on'
    business.auto_close = request.POST.get('auto_close') == 'on'
    business.save(update_fields=['auto_open', 'auto_close'])

    for d_num, _ in BusinessSchedule.DAY_CHOICES:
        is_closed = request.POST.get(f'closed_{d_num}') == 'on'
        open_str = request.POST.get(f'open_{d_num}', '09:00')
        close_str = request.POST.get(f'close_{d_num}', '20:00')
        t_open = parse_time(open_str) or parse_time('09:00')
        t_close = parse_time(close_str) or parse_time('20:00')

        sch = business.schedules.filter(day=d_num).first()
        if sch:
            sch.opening_time = t_open
            sch.closing_time = t_close
            sch.is_closed = is_closed
            sch.save()
        else:
            BusinessSchedule.objects.create(
                business=business,
                day=d_num,
                opening_time=t_open,
                closing_time=t_close,
                is_closed=is_closed
            )

    messages.success(request, "⏰ Horarios semanales guardados.")
    return redirect('/panel/?tab=operacion')


@login_required
@require_POST
def add_special_closure(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    date_str = request.POST.get('closure_date', '').strip()
    reason = request.POST.get('closure_reason', '').strip()
    parsed_d = parse_date(date_str)
    if parsed_d:
        SpecialClosure.objects.create(
            business=business,
            date=parsed_d,
            reason=reason,
            is_closed_all_day=True
        )
        messages.success(request, f"📅 Cierre especial agregado para el {parsed_d.strftime('%d/%m/%Y')}.")
    return redirect('/panel/?tab=operacion')


@login_required
@require_POST
def delete_special_closure(request, closure_id):
    business, _ = _get_owner_business(request)
    if business:
        SpecialClosure.objects.filter(pk=closure_id, business=business).delete()
        messages.info(request, "Cierre especial eliminado.")
    return redirect('/panel/?tab=operacion')


@login_required
@require_POST
def save_category(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    cat_id = request.POST.get('category_id')
    name = request.POST.get('name', '').strip()
    order = int(request.POST.get('order', 0) or 0)
    if name:
        if cat_id:
            ProductCategory.objects.filter(pk=cat_id, business=business).update(name=name, order=order)
        else:
            ProductCategory.objects.create(business=business, name=name, order=order)
        messages.success(request, f"Categoría '{name}' guardada.")
    return redirect('/panel/?tab=carta')


@login_required
@require_POST
def delete_category(request, cat_id):
    business, _ = _get_owner_business(request)
    if business:
        ProductCategory.objects.filter(pk=cat_id, business=business).delete()
        messages.info(request, "Categoría eliminada.")
    return redirect('/panel/?tab=carta')


@login_required
@require_POST
def save_product(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    product_id = request.POST.get('product_id')
    name = request.POST.get('name', '').strip()
    description = request.POST.get('description', '').strip()
    base_price = int(request.POST.get('base_price', 0) or 0)
    category_id = request.POST.get('category_id') or None
    is_available = request.POST.get('is_available') == 'on'
    is_star_item = request.POST.get('is_star_item') == 'on'
    image_file = request.FILES.get('image')

    if not name:
        messages.error(request, "El nombre del producto es obligatorio.")
        return redirect('/panel/?tab=carta')

    if product_id:
        product = get_object_or_404(Product, pk=product_id, business=business)
    else:
        product = Product(business=business)

    product.name = name
    product.description = description
    product.base_price = max(0, base_price)
    product.category_id = category_id
    product.is_available = is_available
    product.is_star_item = is_star_item
    if image_file:
        product.image = image_file
    product.save()

    messages.success(request, f"✅ Producto '{product.name}' guardado.")
    return redirect('/panel/?tab=carta')


@login_required
@require_POST
def toggle_product(request, product_id):
    business, _ = _get_owner_business(request)
    if not business:
        return JsonResponse({'ok': False}, status=403)
    product = get_object_or_404(Product, pk=product_id, business=business)
    field = request.POST.get('field', 'is_available')
    if field == 'is_star_item':
        product.is_star_item = not product.is_star_item
        product.save(update_fields=['is_star_item'])
    else:
        product.is_available = not product.is_available
        product.save(update_fields=['is_available'])

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({
            'ok': True,
            'is_available': product.is_available,
            'is_star_item': product.is_star_item,
        })
    return redirect('/panel/?tab=carta')


@login_required
@require_POST
def delete_product(request, product_id):
    business, _ = _get_owner_business(request)
    if business:
        Product.objects.filter(pk=product_id, business=business).delete()
        messages.info(request, "Producto eliminado de la carta.")
    return redirect('/panel/?tab=carta')


@login_required
@require_POST
def save_promotion(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    promo_id = request.POST.get('promo_id')
    title = request.POST.get('title', '').strip()
    description = request.POST.get('description', '').strip()
    promo_type = request.POST.get('promo_type', 'daily_deal')
    product_id = request.POST.get('product_id') or None
    original_price = int(request.POST.get('original_price', 0) or 0)
    discount_pct = int(request.POST.get('discount_pct', 0) or 0)
    promo_price = int(request.POST.get('promo_price', 0) or 0)
    stock_limit_raw = request.POST.get('stock_limit', '').strip()
    stock_limit = int(stock_limit_raw) if stock_limit_raw.isdigit() else None

    valid_from_str = request.POST.get('valid_from', '').strip()
    valid_until_str = request.POST.get('valid_until', '').strip()

    now_local = timezone.localtime(timezone.now())
    dt_from = parse_datetime(valid_from_str) if valid_from_str else now_local
    if dt_from and timezone.is_naive(dt_from):
        dt_from = timezone.make_aware(dt_from, timezone.get_current_timezone())

    dt_until = parse_datetime(valid_until_str) if valid_until_str else (now_local + timedelta(hours=3))
    if dt_until and timezone.is_naive(dt_until):
        dt_until = timezone.make_aware(dt_until, timezone.get_current_timezone())

    if not title:
        messages.error(request, "Ingresa un título para la promoción.")
        return redirect('/panel/?tab=promos')

    if promo_id:
        promo = get_object_or_404(Promotion, pk=promo_id, business=business)
    else:
        promo = Promotion(business=business)

    promo.title = title
    promo.description = description
    promo.promo_type = promo_type
    promo.product_id = product_id
    promo.original_price = original_price
    promo.discount_pct = discount_pct
    promo.promo_price = promo_price
    promo.stock_limit = stock_limit
    promo.valid_from = dt_from or now_local
    promo.valid_until = dt_until or (now_local + timedelta(hours=3))
    promo.is_active = True
    promo.save()

    extra_product_ids = request.POST.getlist('extra_products')
    if extra_product_ids:
        promo.items.all().delete()
        for pid in extra_product_ids:
            if str(pid).isdigit():
                prod_obj = business.products.filter(pk=int(pid)).first()
                if prod_obj:
                    PromotionItem.objects.create(promotion=promo, product=prod_obj, quantity=1)

    messages.success(request, f"⚡ Promoción '{promo.title}' activada.")
    return redirect('/panel/?tab=promos')


@login_required
@require_POST
def toggle_promotion(request, promo_id):
    business, _ = _get_owner_business(request)
    if business:
        promo = get_object_or_404(Promotion, pk=promo_id, business=business)
        promo.is_active = not promo.is_active
        promo.save(update_fields=['is_active'])
    return redirect('/panel/?tab=promos')


@login_required
@require_POST
def delete_promotion(request, promo_id):
    business, _ = _get_owner_business(request)
    if business:
        Promotion.objects.filter(pk=promo_id, business=business).delete()
        messages.info(request, "Promoción eliminada.")
    return redirect('/panel/?tab=promos')


@login_required
@require_POST
def update_profile_settings(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    business.name = request.POST.get('name', business.name).strip() or business.name
    business.description = request.POST.get('description', '').strip()
    business.search_tags = request.POST.get('search_tags', '').strip()
    business.phone_whatsapp = request.POST.get('phone_whatsapp', '').strip()
    business.website = request.POST.get('website', '').strip()
    business.address = request.POST.get('address', '').strip()
    business.commune = request.POST.get('commune', business.commune).strip()
    business.location_reference = request.POST.get('location_reference', '').strip()

    cat_id = request.POST.get('category_id')
    if cat_id and cat_id.isdigit():
        business.category_id = int(cat_id)

    op_id = request.POST.get('operation_type_id')
    if op_id and op_id.isdigit():
        business.operation_type_id = int(op_id)

    business.table_count = int(request.POST.get('table_count', 0) or 0)
    business.accepts_dine_in = request.POST.get('accepts_dine_in') == 'on'
    business.accepts_pickup = request.POST.get('accepts_pickup') == 'on'
    business.accepts_delivery = request.POST.get('accepts_delivery') == 'on'
    business.uber_eats_url = request.POST.get('uber_eats_url', '').strip()
    business.pedidosya_url = request.POST.get('pedidosya_url', '').strip()

    business.accepts_cash = request.POST.get('accepts_cash') == 'on'
    business.accepts_transfer = request.POST.get('accepts_transfer') == 'on'
    business.accepts_card = request.POST.get('accepts_card') == 'on'
    business.bank_details = request.POST.get('bank_details', '').strip()

    if business.can_use_catalog:
        business.show_catalog = request.POST.get('show_catalog') == 'on'
    if business.can_use_prices:
        business.show_prices = request.POST.get('show_prices') == 'on'
    if business.can_use_promos:
        business.show_promos = request.POST.get('show_promos') == 'on'
    if business.can_use_orders:
        business.show_orders = request.POST.get('show_orders') == 'on'

    if request.FILES.get('logo'):
        business.logo = request.FILES['logo']
    if request.FILES.get('cover_photo'):
        business.cover_photo = request.FILES['cover_photo']

    business.save()
    messages.success(request, "⚙️ Perfil y configuración del local actualizados.")
    return redirect('/panel/?tab=mas')


@login_required
@require_POST
def edit_order(request, order_id):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    order = get_object_or_404(Order, pk=order_id, business=business)
    order.notes = request.POST.get('notes', order.notes).strip()
    order.table_number = request.POST.get('table_number', order.table_number).strip()

    for item in order.items.all():
        qty_val = request.POST.get(f'qty_{item.id}')
        if qty_val is not None and qty_val.isdigit():
            q = int(qty_val)
            if q <= 0:
                item.delete()
            else:
                item.quantity = q
                item.save(update_fields=['quantity'])

    add_prod_id = request.POST.get('add_product_id')
    if add_prod_id and add_prod_id.isdigit():
        prod = business.products.filter(pk=int(add_prod_id)).first()
        if prod:
            price = prod.active_promo.promo_price if prod.active_promo else prod.base_price
            OrderItem.objects.create(
                order=order,
                product=prod,
                product_name=prod.name,
                unit_price=price,
                quantity=1
            )

    order.save()
    order.recalculate_totals()
    messages.success(request, f"🧾 Pedido {order.short_code} actualizado.")
    return redirect('/panel/?tab=pedidos')


@login_required
@require_POST
def update_order_status(request, order_id):
    business, _ = _get_owner_business(request)
    if business:
        order = get_object_or_404(Order, pk=order_id, business=business)
        new_status = request.POST.get('status')
        if new_status in dict(Order.STATUS_CHOICES):
            order.status = new_status
            order.save(update_fields=['status'])
    return redirect('/panel/?tab=pedidos')


@login_required
@require_POST
def toggle_order_paid(request, order_id):
    business, _ = _get_owner_business(request)
    if business:
        order = get_object_or_404(Order, pk=order_id, business=business)
        order.is_paid = not order.is_paid
        order.save(update_fields=['is_paid'])
    return redirect('/panel/?tab=pedidos')


@login_required
def printable_qr_view(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    piece_type = request.GET.get('tipo', 'mesa')
    table_num = request.GET.get('mesa', '').strip()

    base_url = request.build_absolute_uri(f"/t/{business.slug}/carta/?src=qr")
    if piece_type == 'mesa' and table_num:
        target_url = f"{base_url}&mesa={urllib.parse.quote(table_num)}"
    else:
        target_url = request.build_absolute_uri(f"/t/{business.slug}/?src=qr")

    qr_api_url = (
        "https://api.qrserver.com/v1/create-qr-code/?"
        + urllib.parse.urlencode({'size': '420x420', 'data': target_url, 'margin': 10})
    )

    return render(request, 'qr_imprimible.html', {
        'business': business,
        'piece_type': piece_type,
        'table_num': table_num,
        'target_url': target_url,
        'qr_api_url': qr_api_url,
    })


# ==============================================================================
# 3. CONSOLA VISUAL SUPERADMIN (/superadmin/)
# ==============================================================================

def _is_superadmin(user):
    return user.is_authenticated and (user.is_superuser or user.is_staff)


@user_passes_test(_is_superadmin, login_url='panel_login')
def superadmin_dashboard(request):
    period = request.GET.get('period', 'month')
    q = request.GET.get('q', '').strip()
    now_local = timezone.localtime(timezone.now())

    if period == 'day':
        since_dt = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == 'week':
        since_dt = now_local - timedelta(days=7)
    elif period == 'year':
        since_dt = now_local - timedelta(days=365)
    else:
        since_dt = now_local - timedelta(days=30)

    businesses_qs = Business.objects.select_related('owner', 'category', 'operation_type', 'membership_plan').all()
    if q:
        businesses_qs = businesses_qs.filter(
            Q(name__icontains=q) | Q(commune__icontains=q) | Q(owner__username__icontains=q)
        )

    events_qs = AnalyticsEvent.objects.filter(created_at__gte=since_dt)
    orders_qs = Order.objects.filter(created_at__gte=since_dt)

    kpis = {
        'total_businesses': Business.objects.count(),
        'approved_businesses': Business.objects.filter(is_approved=True, is_active=True).count(),
        'qr_scans': events_qs.filter(event_type='qr_scan').count(),
        'web_views': events_qs.filter(event_type='web_view').count(),
        'whatsapp_clicks': events_qs.filter(event_type='click_whatsapp').count(),
        'orders_count': orders_qs.exclude(status='cancelled').count(),
        'gmv_total': orders_qs.exclude(status='cancelled').aggregate(s=Sum('total_amount'))['s'] or 0,
    }

    return render(request, 'panel_superadmin.html', {
        'period': period,
        'q': q,
        'kpis': kpis,
        'businesses': businesses_qs.order_by('-created_at'),
        'plans': MembershipPlan.objects.all().order_by('tier_level'),
        'categories': BusinessCategory.objects.all().order_by('name'),
        'operation_types': OperationType.objects.all().order_by('name'),
        'orders': Order.objects.select_related('business').all()[:50],
        'promotions': Promotion.objects.select_related('business').all()[:50],
        'banners': AdBanner.objects.prefetch_related('target_categories', 'excluded_categories').all(),
    })


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_business_action(request, business_id):
    biz = get_object_or_404(Business, pk=business_id)
    action = request.POST.get('action')

    if action == 'toggle_approve':
        biz.is_approved = not biz.is_approved
        biz.save(update_fields=['is_approved'])
    elif action == 'toggle_featured':
        biz.is_featured = not biz.is_featured
        biz.save(update_fields=['is_featured'])
    elif action == 'toggle_active':
        biz.is_active = not biz.is_active
        biz.save(update_fields=['is_active'])
    elif action == 'update_plan_overrides':
        plan_id = request.POST.get('membership_plan_id')
        biz.membership_plan_id = int(plan_id) if (plan_id and plan_id.isdigit()) else None

        def parse_tri_state(val):
            if val == 'true':
                return True
            if val == 'false':
                return False
            return None

        biz.admin_show_catalog = parse_tri_state(request.POST.get('admin_show_catalog'))
        biz.admin_show_prices = parse_tri_state(request.POST.get('admin_show_prices'))
        biz.admin_show_promos = parse_tri_state(request.POST.get('admin_show_promos'))
        biz.admin_show_orders = parse_tri_state(request.POST.get('admin_show_orders'))
        biz.admin_show_ads = parse_tri_state(request.POST.get('admin_show_ads'))
        biz.save()
        messages.success(request, f"Plan y permisos actualizados para {biz.name}.")

    return redirect('/superadmin/')


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_promo_action(request, promo_id):
    promo = get_object_or_404(Promotion, pk=promo_id)
    action = request.POST.get('action', 'toggle')
    if action == 'delete':
        promo.delete()
    else:
        promo.is_active = not promo.is_active
        promo.save(update_fields=['is_active'])
    return redirect('/superadmin/')


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_banner_action(request, banner_id):
    if banner_id == 0:
        title = request.POST.get('title', '').strip()
        target_url = request.POST.get('target_url', '').strip()
        valid_until_str = request.POST.get('valid_until', '').strip()
        dt_until = parse_datetime(valid_until_str) if valid_until_str else (timezone.now() + timedelta(days=30))
        if dt_until and timezone.is_naive(dt_until):
            dt_until = timezone.make_aware(dt_until, timezone.get_current_timezone())
        if title and target_url:
            banner = AdBanner.objects.create(
                title=title,
                subtitle=request.POST.get('subtitle', '').strip(),
                target_url=target_url,
                cta_text=request.POST.get('cta_text', 'Conocer más').strip() or 'Conocer más',
                target_commune=request.POST.get('target_commune', '').strip(),
                valid_until=dt_until,
                image=request.FILES.get('image'),
                is_active=True
            )
            t_cats = request.POST.getlist('target_categories')
            e_cats = request.POST.getlist('excluded_categories')
            if t_cats:
                banner.target_categories.set(t_cats)
            if e_cats:
                banner.excluded_categories.set(e_cats)
            messages.success(request, "Banner publicitario creado.")
    else:
        banner = get_object_or_404(AdBanner, pk=banner_id)
        action = request.POST.get('action', 'toggle')
        if action == 'delete':
            banner.delete()
        else:
            banner.is_active = not banner.is_active
            banner.save(update_fields=['is_active'])
    return redirect('/superadmin/')


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_catalog_action(request):
    entity = request.POST.get('entity')
    name = request.POST.get('name', '').strip()
    if entity == 'category' and name:
        BusinessCategory.objects.get_or_create(
            name=name,
            defaults={'icon': request.POST.get('icon', '🏪').strip() or '🏪'}
        )
    elif entity == 'operation_type' and name:
        code = request.POST.get('code', '').strip() or name.lower().replace(' ', '_')
        OperationType.objects.get_or_create(
            code=code,
            defaults={
                'name': name,
                'is_dynamic_gps': request.POST.get('is_dynamic_gps') == 'on',
            }
        )
    elif entity == 'plan' and name:
        code = request.POST.get('code', '').strip() or name.lower().replace(' ', '_')
        MembershipPlan.objects.get_or_create(
            code=code,
            defaults={
                'name': name,
                'tier_level': int(request.POST.get('tier_level', 0) or 0),
                'can_use_catalog': request.POST.get('can_use_catalog') == 'on',
                'can_use_prices': request.POST.get('can_use_prices') == 'on',
                'can_use_promos': request.POST.get('can_use_promos') == 'on',
                'can_use_orders': request.POST.get('can_use_orders') == 'on',
                'hide_ads': request.POST.get('hide_ads') == 'on',
            }
        )
    messages.success(request, "Mantenedor actualizado.")
    return redirect('/superadmin/')


# ==============================================================================
# 4. APIS JSON: GEOCODIFICACIÓN, SEMÁFORO VIGÍA, TELEMETRÍA Y CHECKOUT
# ==============================================================================

def api_geocode_suggest(request):
    """Autocompletado de direcciones reales en todo Chile vía Nominatim."""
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
    except Exception:
        return JsonResponse({'results': []})


def api_check_status(request, business_id):
    business = get_object_or_404(Business, pk=business_id, is_active=True)
    status_data = business.live_status
    response = JsonResponse({
        'business_id': str(business.id),
        'is_dynamic': business.is_dynamic_status,
        'status': status_data,
        'server_time': timezone.localtime(timezone.now()).strftime('%H:%M:%S'),
    })
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    return response


@csrf_exempt
@require_POST
def api_telemetry(request, business_id):
    business = Business.objects.filter(pk=business_id, is_active=True).first()
    if not business:
        return JsonResponse({'ok': False}, status=404)

    try:
        payload = json.loads(request.body.decode('utf-8')) if request.body else {}
    except Exception:
        payload = {}

    event_type = payload.get('event_type', 'web_view')
    source = payload.get('source', 'web')[:30]
    if event_type in dict(AnalyticsEvent.EVENT_CHOICES):
        AnalyticsEvent.objects.create(
            business=business,
            event_type=event_type,
            source=source
        )
    return JsonResponse({'ok': True})


@csrf_exempt
@require_POST
def api_create_order(request, business_id):
    """
    Intercepta el pedido antes de abrir WhatsApp, recalcula precios y descuentos
    exclusivamente desde la base de datos y genera el Deep Link wa.me seguro.
    """
    business = get_object_or_404(Business, pk=business_id, is_active=True)
    if not business.has_active_orders:
        return JsonResponse({'ok': False, 'error': 'Pedidos no habilitados en este local.'}, status=400)

    try:
        data = json.loads(request.body.decode('utf-8'))
    except Exception:
        return JsonResponse({'ok': False, 'error': 'JSON inválido.'}, status=400)

    raw_items = data.get('items', [])
    if not raw_items:
        return JsonResponse({'ok': False, 'error': 'El carrito está vacío.'}, status=400)

    delivery_type = data.get('delivery_type', 'pickup')
    if delivery_type not in dict(Order.DELIVERY_CHOICES):
        delivery_type = 'pickup'

    payment_method = data.get('payment_method', 'cash')
    if payment_method not in dict(Order.PAYMENT_CHOICES):
        payment_method = 'cash'

    customer_name = str(data.get('customer_name', '')).strip()[:120]
    customer_phone = str(data.get('customer_phone', '')).strip()[:25]
    table_number = str(data.get('table_number', '')).strip()[:20]
    delivery_address = str(data.get('delivery_address', '')).strip()[:220]
    notes = str(data.get('notes', '')).strip()[:500]
    payment_amount = int(data.get('payment_amount', 0) or 0)

    customer_obj = None
    if customer_phone:
        customer_obj, _ = CustomerProfile.objects.get_or_create(
            phone=customer_phone,
            defaults={'name': customer_name}
        )
        if customer_name and not customer_obj.name:
            customer_obj.name = customer_name
            customer_obj.save(update_fields=['name'])

    order = Order.objects.create(
        business=business,
        customer=customer_obj,
        customer_name=customer_name,
        customer_phone=customer_phone,
        delivery_type=delivery_type,
        table_number=table_number,
        delivery_address=delivery_address,
        payment_method=payment_method,
        payment_amount=max(0, payment_amount),
        notes=notes,
    )

    total_calculated = 0
    lines_for_wa = []

    for entry in raw_items:
        prod_id = entry.get('product_id')
        qty = max(1, min(50, int(entry.get('quantity', 1) or 1)))
        product = business.products.filter(pk=prod_id, is_available=True).first()
        if not product:
            continue

        promo = product.active_promo
        unit_price = promo.promo_price if promo else product.base_price
        subtotal = unit_price * qty
        total_calculated += subtotal

        OrderItem.objects.create(
            order=order,
            product=product,
            product_name=product.name,
            unit_price=unit_price,
            quantity=qty
        )
        promo_tag = " (Oferta)" if promo else ""
        lines_for_wa.append(f"• {qty}x {product.name}{promo_tag}: ${subtotal:,}".replace(',', '.'))

    if total_calculated == 0 and not order.items.exists():
        order.delete()
        return JsonResponse({'ok': False, 'error': 'No hay productos válidos disponibles.'}, status=400)

    order.total_amount = total_calculated
    if payment_method == 'cash' and payment_amount >= total_calculated:
        order.change_due = payment_amount - total_calculated
    else:
        order.change_due = 0
    order.save(update_fields=['total_amount', 'change_due'])

    AnalyticsEvent.objects.create(
        business=business,
        event_type='order_created',
        source='menu_qr'
    )

    delivery_label = dict(Order.DELIVERY_CHOICES).get(delivery_type, 'Retiro')
    if delivery_type == 'dine_in' and table_number:
        delivery_label += f" (Mesa {table_number})"
    elif delivery_type == 'delivery' and delivery_address:
        delivery_label += f" ({delivery_address})"

    payment_label = dict(Order.PAYMENT_CHOICES).get(payment_method, 'Efectivo')
    if payment_method == 'cash' and order.payment_amount > 0:
        payment_label += f" (Paga con ${order.payment_amount:,} · Vuelto: ${order.change_due:,})".replace(',', '.')
    elif payment_method == 'transfer':
        payment_label += " (Quedo atento a confirmación de stock para transferir)"

    wa_lines = [
        f"Hola *{business.name}*, hice este pedido desde *MarketCity*:",
        f"🧾 *Ref:* {order.short_code}",
    ]
    if customer_name:
        wa_lines.append(f"👤 *Cliente:* {customer_name}")
    wa_lines.append(f"📍 *Modalidad:* {delivery_label}")
    wa_lines.append("")
    wa_lines.extend(lines_for_wa)
    wa_lines.append("")
    wa_lines.append(f"💰 *Total estimado:* ${total_calculated:,}".replace(',', '.'))
    wa_lines.append(f"💳 *Pago:* {payment_label}")
    if notes:
        wa_lines.append(f"📝 *Nota:* {notes}")

    wa_text = "\n".join(wa_lines)
    clean_phone = ''.join(ch for ch in (business.phone_whatsapp or '') if ch.isdigit())
    wa_url = f"https://wa.me/{clean_phone}?text={urllib.parse.quote(wa_text)}" if clean_phone else ""

    return JsonResponse({
        'ok': True,
        'order_code': order.short_code,
        'total_amount': total_calculated,
        'change_due': order.change_due,
        'whatsapp_url': wa_url,
    })