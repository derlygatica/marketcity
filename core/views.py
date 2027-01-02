import csv
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from functools import wraps

import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import User
from django.contrib.auth.views import LoginView
from django.contrib.sessions.models import Session
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, Max, Q, Sum
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime, parse_time
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import slugify
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import (
    AdBanner,
    AdFormat,
    AdRechargeRequest,
    AdWallet,
    AdWalletTransaction,
    AnalyticsEvent,
    Business,
    BusinessApplication,
    BusinessCategory,
    BusinessFollower,
    BusinessMission,
    BusinessSchedule,
    BusinessStaff,
    CustomerCoupon,
    CustomerMissionProgress,
    CustomerProfile,
    DigitalScreen,
    KitchenTicket,
    MembershipPlan,
    OperatingLog,
    OperationType,
    Order,
    OrderItem,
    PlatformSettings,
    Product,
    ProductCategory,
    ScreenPlan,
    ScreenQuotaRequest,
    Promotion,
    PromotionItem,
    SpecialClosure,
    SystemModuleVersion,
    TerritoryCommune,
    TurnLoginToken,
    UserProfile,
    round_half_up_int,
)
from .chile_territories import CHILE_REGIONS_COMMUNES, match_chile_region_and_commune
from .validators import (
    format_rut,
    generate_turn_login_credentials,
    is_turn_token_valid,
    normalize_chile_phone,
    normalize_email,
    normalize_rut,
    validate_chile_phone,
    validate_chilean_rut,
    validate_phone_number,
    validate_unique_email,
    validate_unique_username,
    validate_valid_email,
)


# ==============================================================================
# UTILIDADES DE GEOLOCALIZACIÓN, PUBLICIDAD, GOBERNANZA Y PERMISOS
# ==============================================================================

PLATFORM_MODULE_CATALOG = {
    'client_auth': 'Autenticación de Clientes / Vecinos',
    'google_oauth': 'Acceso Rápido con Google OAuth',
    'isolated_staff_auth': 'Autenticación Aislada de Personal / Garzones',
    'email_verification': 'Verificación de Correo y Token de Turno',
    'staff_email_verification': 'Verificación por Correo para Personal',
    'mod_catalog': 'Catálogo / Carta Digital',
    'mod_prices': 'Precios Públicos',
    'mod_promos': 'Ofertas Flash y Promociones',
    'mod_orders': 'Pedidos Web / WhatsApp',
    'mod_web_orders': 'Pedidos Web (Clientes Registrados)',
    'mod_whatsapp_orders': 'Pedidos por WhatsApp',
    'mod_payment_links': 'Enlaces de Pago Externo (Web)',
    'mod_multi_entity_profiles': 'Perfiles Múltiples (Servicios y Anunciantes)',
    'mod_table_orders': 'Pedidos en Mesa (QR)',
    'mod_waiter_panel': 'Panel de Garzones',
    'mod_ads': 'Publicidad Segmentada',
    'mod_kitchen': 'Cocina (KDS)',
    'mod_bar': 'Barra / Pase / Pantalla',
    'mod_qr_table_orders': 'QR Autoservicio en Mesa',
    'mod_cashier': 'Caja / POS de Cobro',
    'mod_loyalty': 'Fidelización: Seguidores, Misiones y Cupones',
    'mod_stories': 'Historias / Estados de Comercios',
    'mod_ads_studio': 'Publicidad Autogestionada (Créditos, CPC y Alcance)',
    'mod_digital_screens': 'Pantallas Digitales / Cartelería TV (Web y Android TV)',
}

CONNECTED_MODULE_CODES = {
    'client_auth',
    'google_oauth',
    'isolated_staff_auth',
    'email_verification',
    'staff_email_verification',
    'mod_catalog',
    'mod_prices',
    'mod_promos',
    'mod_orders',
    'mod_web_orders',
    'mod_whatsapp_orders',
    'mod_payment_links',
    'mod_multi_entity_profiles',
    'mod_table_orders',
    'mod_waiter_panel',
    'mod_ads',
    'mod_kitchen',
    'mod_bar',
    'mod_qr_table_orders',
    'mod_cashier',
    'mod_loyalty',
    'mod_ads_studio',
    'mod_digital_screens',
}


def _is_module_globally_enabled(code: str, default: bool = True, business=None) -> bool:
    return SystemModuleVersion.is_enabled_for(code, business=business, default=default)


def _is_email_verification_enabled() -> bool:
    """REQ-24: Control excepcional administrable solo desde SuperAdmin."""
    return _is_module_globally_enabled('email_verification', default=True)


def _is_client_auth_enabled() -> bool:
    """Control global de autenticación para clientes/vecinos."""
    return _is_module_globally_enabled('client_auth', default=True)


def _is_google_oauth_enabled() -> bool:
    """Control global de acceso rápido con Google OAuth (pausado por defecto)."""
    return _is_module_globally_enabled('google_oauth', default=False)


def _is_isolated_staff_auth_enabled(business=None) -> bool:
    """Control global o piloto del módulo de autenticación aislada de personal/garzones."""
    return _is_module_globally_enabled('isolated_staff_auth', default=True, business=business)


def _is_staff_email_verification_enabled(business=None) -> bool:
    """Control global o piloto de verificación por correo al iniciar turno de personal."""
    return _is_module_globally_enabled('staff_email_verification', default=True, business=business)


def _is_multi_entity_profiles_enabled(business=None) -> bool:
    """Control global o piloto de perfiles múltiples (Servicios / Anunciantes)."""
    return _is_module_globally_enabled('mod_multi_entity_profiles', default=True, business=business)


def get_google_oauth_config() -> dict:
    """
    Obtiene credenciales de Google OAuth desde PlatformSettings.get_solo()
    (con respaldo a variables de entorno) e indica si Google Login está operativo.
    """
    try:
        cfg = PlatformSettings.get_solo()
    except Exception:
        cfg = None

    client_id = (
        (cfg.google_oauth_client_id if cfg else '')
        or os.environ.get('GOOGLE_OAUTH_CLIENT_ID', '')
        or getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '')
    ).strip()
    client_secret = (
        (cfg.google_oauth_client_secret if cfg else '')
        or os.environ.get('GOOGLE_OAUTH_CLIENT_SECRET', '')
        or getattr(settings, 'GOOGLE_OAUTH_CLIENT_SECRET', '')
    ).strip()
    redirect_uri = (
        os.environ.get('GOOGLE_OAUTH_REDIRECT_URI', '')
        or getattr(settings, 'GOOGLE_OAUTH_REDIRECT_URI', '')
    ).strip()

    module_enabled = _is_google_oauth_enabled()
    has_credentials = bool(client_id and client_secret)
    return {
        'client_id': client_id,
        'client_secret': client_secret,
        'redirect_uri': redirect_uri,
        'module_enabled': module_enabled,
        'has_credentials': has_credentials,
        'is_operational': bool(module_enabled and has_credentials),
    }


def _ensure_governance_modules():
    """Asegura que los módulos de gobernanza clave y los módulos de planes existan en SystemModuleVersion."""
    defaults_map = [
        # Módulos de Autenticación y Seguridad
        (
            'client_auth',
            'Autenticación de Clientes / Vecinos',
            'v3.6',
            'production',
            True,
            'Permite registro, inicio de sesión y postulación a comercio desde cuentas de cliente.',
        ),
        (
            'google_oauth',
            'Acceso Rápido con Google OAuth',
            'v3.6',
            'development',
            False,
            'Pausado por defecto. Requiere activar este módulo y configurar Client ID y Client Secret.',
        ),
        (
            'isolated_staff_auth',
            'Autenticación Aislada de Personal / Garzones',
            'v3.6',
            'production',
            True,
            'Sesión y acceso independiente por comercio en /t/<slug>/garzones/ sin afectar sesión de cliente.',
        ),
        (
            'email_verification',
            'Verificación de Correo y Token de Turno',
            'v3.5',
            'production',
            True,
            'Control excepcional de validación de correo en pre-registro y código/enlace de turno.',
        ),
        # Módulos Funcionales de Comercios (espejo global de Planes)
        (
            'mod_catalog',
            'Módulo de Catálogo / Carta Digital',
            'v3.5',
            'consolidated',
            True,
            'Interruptor global para cartas digitales y catálogo de productos de comercios.',
        ),
        (
            'mod_prices',
            'Módulo de Precios Públicos',
            'v3.5',
            'consolidated',
            True,
            'Interruptor global para mostrar precios en cartas y ofertas flash.',
        ),
        (
            'mod_promos',
            'Módulo de Ofertas Flash y Promociones',
            'v3.5',
            'consolidated',
            True,
            'Interruptor global para vitrina de ofertas flash, combos y horas valle.',
        ),
        (
            'mod_orders',
            'Módulo de Pedidos Web / WhatsApp',
            'v3.5',
            'consolidated',
            True,
            'Interruptor global para recepción de pedidos web y por WhatsApp.',
        ),
        (
            'mod_table_orders',
            'Módulo de Pedidos en Mesa (QR)',
            'v3.5',
            'production',
            True,
            'Interruptor global para pedidos por mesa con código QR en salón.',
        ),
        (
            'mod_waiter_panel',
            'Módulo de Panel de Garzones',
            'v3.6',
            'production',
            True,
            'Interruptor global para operación de salón, comandas y propinas por garzón.',
        ),
        (
            'mod_ads',
            'Módulo de Publicidad Segmentada',
            'v3.5',
            'production',
            True,
            'Interruptor global para banners rotativos y barras duales 50/50.',
        ),
    ]
    for code, name, version, stage, enabled, notes in defaults_map:
        SystemModuleVersion.objects.get_or_create(
            code=code,
            defaults={
                'name': name,
                'active_version': version,
                'stage': stage,
                'is_enabled_globally': enabled,
                'notes': notes,
            },
        )


def _mask_email(raw_email: str) -> str:
    clean = (raw_email or '').strip()
    if '@' not in clean:
        return clean or 'tu correo registrado'
    local, domain = clean.split('@', 1)
    if len(local) <= 2:
        masked_local = local[0] + '*'
    else:
        masked_local = local[:2] + ('*' * max(2, len(local) - 2))
    return f"{masked_local}@{domain}"


def _issue_turn_login_token(request, user: User = None, ttl_hours: int = 16, staff: BusinessStaff = None):
    """
    REQ-10: Genera un código de 6 dígitos y un enlace directo válido por el turno
    y envía el correo correspondiente. Soporta tanto usuarios globales (User)
    como personal aislado por comercio (BusinessStaff).
    """
    if staff is not None:
        TurnLoginToken.objects.filter(staff=staff, is_active=True, revoked_at__isnull=True).update(
            is_active=False,
            revoked_at=timezone.now()
        )
        creds = generate_turn_login_credentials(ttl_hours=ttl_hours)
        token_obj = TurnLoginToken.objects.create(
            user=None,
            staff=staff,
            code=creds['code'],
            link_token=creds['link_token'],
            expires_at=creds['expires_at'],
            is_active=True,
        )
        magic_url = request.build_absolute_uri(
            reverse('staff_verify_link', kwargs={'slug': staff.business.slug, 'link_token': token_obj.link_token})
        )
        if staff.email:
            subject = f"Código y enlace de acceso a tu turno · {staff.business.name}"
            body = (
                f"Hola {staff.first_name or staff.username},\n\n"
                f"Para iniciar tu turno en {staff.business.name} (MarketCity) puedes ingresar este código:\n"
                f"Código: {token_obj.code}\n\n"
                f"O abrir directamente tu sesión desde este enlace (útil si ingresas desde otro dispositivo):\n"
                f"{magic_url}\n\n"
                f"Este código y enlace se mantendrán vigentes durante tu turno y se invalidarán al cerrar turno."
            )
            try:
                send_mail(
                    subject=subject,
                    message=body,
                    from_email=None,
                    recipient_list=[staff.email],
                    fail_silently=True,
                )
            except Exception:
                pass
        return token_obj

    TurnLoginToken.objects.filter(user=user, is_active=True, revoked_at__isnull=True).update(
        is_active=False,
        revoked_at=timezone.now()
    )
    creds = generate_turn_login_credentials(ttl_hours=ttl_hours)
    token_obj = TurnLoginToken.objects.create(
        user=user,
        code=creds['code'],
        link_token=creds['link_token'],
        expires_at=creds['expires_at'],
        is_active=True,
    )
    magic_url = request.build_absolute_uri(
        reverse('verify_turn_login_link', args=[token_obj.link_token])
    )
    if user and user.email:
        subject = "Código y enlace de acceso a tu turno · MarketCity"
        body = (
            f"Hola {user.first_name or user.username},\n\n"
            f"Para iniciar tu turno en MarketCity puedes ingresar este código:\n"
            f"Código: {token_obj.code}\n\n"
            f"O abrir directamente tu sesión desde este enlace (útil si ingresas desde otro dispositivo):\n"
            f"{magic_url}\n\n"
            f"Este código y enlace se mantendrán vigentes durante tu turno y se invalidarán al cerrar sesión."
        )
        try:
            send_mail(
                subject=subject,
                message=body,
                from_email=None,
                recipient_list=[user.email],
                fail_silently=True,
            )
        except Exception:
            pass
    return token_obj


def _is_client_only_user(user):
    """Retorna True si el usuario autenticado es únicamente cliente sin comercio ni rol de staff."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or user.is_staff:
        return False
    if _user_can_access_panel(user) or _get_waiter_business(user):
        return False
    return hasattr(user, 'profile') and user.profile.role == 'cliente'


def _get_post_login_redirect_url(user):
    """Define la URL de entrada según el rol del usuario autenticado."""
    if user.is_superuser or user.is_staff:
        return reverse('superadmin_dashboard')
    waiter_biz = _get_waiter_business(user)
    if waiter_biz and not _user_can_access_panel(user):
        return reverse('waiter_dashboard', kwargs={'slug': waiter_biz.slug})
    if _is_client_only_user(user):
        return reverse('explore_directory')
    return reverse('owner_dashboard')


class RoleBasedLoginView(LoginView):
    """Login estándar con redirección inicial según rol (SuperAdmin, Garzón, Locatario o Cliente)."""
    template_name = 'login.html'
    redirect_authenticated_user = True

    def get_default_redirect_url(self):
        if _is_client_only_user(self.request.user):
            messages.info(
                self.request,
                "Tu cuenta es de cliente y aún no tiene un comercio ni rol de personal asociado. Te redirigimos al directorio."
            )
            return reverse('explore_directory')
        return _get_post_login_redirect_url(self.request.user)


def _complete_turn_login(request, user: User, token_obj: TurnLoginToken = None):
    login(request, user)
    if not request.session.session_key:
        request.session.save()
    if token_obj is not None:
        now = timezone.now()
        if not token_obj.verified_at:
            token_obj.verified_at = now
        token_obj.session_key = request.session.session_key or ''
        token_obj.is_active = True
        token_obj.save(update_fields=['verified_at', 'session_key', 'is_active'])
        request.session['active_turn_token_id'] = token_obj.id

    request.session.pop('pending_turn_user_id', None)
    request.session.pop('pending_turn_token_id', None)

    if _is_client_only_user(user):
        messages.info(
            request,
            "Tu cuenta es de cliente y aún no tiene un comercio ni rol de personal asociado. Te redirigimos al directorio."
        )
        return redirect('explore_directory')

    return redirect(_get_post_login_redirect_url(user))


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
    real_km = km_value * 1.28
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
        headers={'User-Agent': 'MarketCityApp/2.0 (contacto@marketcityapp.cl)'}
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


def _filter_ad_for_business(ad, business):
    if business and business.category:
        if ad.excluded_categories.filter(pk=business.category.pk).exists():
            return False
        if ad.target_categories.exists() and not ad.target_categories.filter(pk=business.category.pk).exists():
            return False
    return True


def _pick_ads_from_qs(pool_qs, business, target_commune, target_region, limit):
    local_pool = []
    seen_ids = set()

    if target_commune:
        for ad in pool_qs.filter(is_national=False, target_commune__iexact=target_commune).order_by('?'):
            if ad.id not in seen_ids and ad.has_available_budget and _filter_ad_for_business(ad, business):
                local_pool.append(ad)
                seen_ids.add(ad.id)
                if len(local_pool) >= 3:
                    break

    if len(local_pool) < 3 and target_region:
        for ad in pool_qs.filter(is_national=False, target_region__iexact=target_region).order_by('?'):
            if ad.id not in seen_ids and ad.has_available_budget and _filter_ad_for_business(ad, business):
                local_pool.append(ad)
                seen_ids.add(ad.id)
                if len(local_pool) >= 3:
                    break

    if len(local_pool) < 3:
        for ad in pool_qs.filter(is_national=False, target_commune='').order_by('?'):
            if ad.id not in seen_ids and ad.has_available_budget and _filter_ad_for_business(ad, business):
                local_pool.append(ad)
                seen_ids.add(ad.id)
                if len(local_pool) >= 3:
                    break

    national_pool = []
    for ad in pool_qs.filter(is_national=True).order_by('?'):
        if ad.id not in seen_ids and ad.has_available_budget and _filter_ad_for_business(ad, business):
            national_pool.append(ad)
            seen_ids.add(ad.id)
            if len(national_pool) >= 2:
                break

    return (local_pool[:3] + national_pool[:2])[:limit]


def get_contextual_ad_banners(business=None, slot=None, commune='', region='', limit=5):
    """
    REQ-19: Devuelve hasta 5 anuncios por carga de página:
    - Hasta 3 locales/cercanos (priorizando comuna/ciudad -> región -> generales locales)
    - Hasta 2 nacionales / venta online (is_national=True)
    Si no hay anuncios en el slot específico, hace fallback a anuncios activos generales.
    """
    if business and not business.should_show_ads:
        return []
    now = timezone.now()
    all_active_qs = AdBanner.objects.filter(
        is_active=True, approval_status='approved', valid_until__gte=now
    )
    target_commune = ((business.commune if business else commune) or '').strip()
    target_region = ((business.region if business else region) or '').strip()

    picked = []
    if slot:
        slot_qs = all_active_qs.filter(Q(slot='any') | Q(slot=slot))
        picked = _pick_ads_from_qs(slot_qs, business, target_commune, target_region, limit)
    if not picked:
        picked = _pick_ads_from_qs(all_active_qs, business, target_commune, target_region, limit)

    if picked:
        AdBanner.objects.filter(pk__in=[a.pk for a in picked]).update(views_count=F('views_count') + 1)
    return picked


def get_dual_fixed_banners(business=None, commune=''):
    """Obtiene hasta 2 anuncios para barra fija dual 50% / 50% horizontal."""
    if business and not business.should_show_ads:
        return []
    now = timezone.now()
    qs = AdBanner.objects.filter(
        is_active=True,
        approval_status='approved',
        valid_until__gte=now
    ).filter(Q(is_dual_split=True) | Q(slot='dual_fixed')).order_by('-valid_until', '-id')

    target_commune = (business.commune if business else commune) or ''
    if target_commune:
        qs = qs.filter(Q(target_commune='') | Q(target_commune__iexact=target_commune))

    matched = []
    for ad in qs:
        if ad.has_available_budget and _filter_ad_for_business(ad, business):
            matched.append(ad)
            if len(matched) >= 2:
                break
    if matched:
        AdBanner.objects.filter(pk__in=[a.pk for a in matched]).update(views_count=F('views_count') + 1)
    return matched


def ad_click_redirect_view(request, ad_id):
    """Registra clic seguro con descuento CPC anti-fraude y redirige al destino."""
    ad = get_object_or_404(AdBanner, pk=ad_id)
    if not request.session.session_key:
        request.session.create()
    session_key = request.session.session_key or ''
    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    raw_ip = (xff.split(',')[0].strip() if xff else request.META.get('REMOTE_ADDR', '')) or ''
    ip_hash = hashlib.sha256(f"{raw_ip}:{settings.SECRET_KEY}".encode('utf-8')).hexdigest() if raw_ip else ''

    ad.record_safe_click(user=request.user, session_key=session_key, ip_hash=ip_hash)
    dest = (ad.target_url or '').strip()
    if dest.startswith('http://') or dest.startswith('https://'):
        return redirect(dest)
    return redirect('home')


def get_active_regions_and_communes():
    """REQ-16: Obtiene Regiones y Comunas habilitadas en MarketCity."""
    active_qs = Business.objects.filter(is_active=True, is_approved=True)
    region_map = {}
    for row in active_qs.values('region', 'commune').distinct():
        reg = (row.get('region') or 'Biobío').strip()
        com = (row.get('commune') or '').strip()
        if not com:
            continue
        region_map.setdefault(reg, set()).add(com)

    regions_list = sorted(region_map.keys())
    communes_by_region = {r: sorted(list(c_set)) for r, c_set in region_map.items()}
    all_communes = sorted({c for c_set in region_map.values() for c in c_set})
    return regions_list, communes_by_region, all_communes


def sync_chile_territories():
    """Carga o actualiza las 16 regiones y comunas oficiales de Chile en TerritoryCommune."""
    to_create = []
    for order_idx, (reg, coms) in enumerate(CHILE_REGIONS_COMMUNES.items(), start=1):
        for com in coms:
            to_create.append(TerritoryCommune(region=reg, commune=com, is_active=True, order=order_idx))
    TerritoryCommune.objects.bulk_create(to_create, ignore_conflicts=True)
    return TerritoryCommune.objects.count()


def get_all_territories_map():
    """Devuelve (regions_list, communes_by_region) desde TerritoryCommune, con respaldo estático."""
    try:
        if not TerritoryCommune.objects.exists():
            sync_chile_territories()
        rows = TerritoryCommune.objects.filter(is_active=True).order_by('order', 'region', 'commune')
        reg_map = {}
        for t in rows:
            reg_map.setdefault(t.region, []).append(t.commune)
        if reg_map:
            return list(reg_map.keys()), reg_map
    except Exception:
        pass
    return list(CHILE_REGIONS_COMMUNES.keys()), CHILE_REGIONS_COMMUNES


def _user_can_access_panel(user):
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    if hasattr(user, 'profile') and user.profile.role in ('comerciante', 'admin'):
        return True
    return Business.objects.filter(owner=user).exists()


def _get_user_businesses(user):
    if user.is_superuser:
        return Business.objects.all().order_by('name')
    return Business.objects.filter(owner=user).order_by('name')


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


def _get_waiter_business(user):
    """Obtiene el comercio asignado a un garzón (o al dueño/admin si prueba el módulo)."""
    if not user.is_authenticated:
        return None
    staff_link = BusinessStaff.objects.filter(
        user=user,
        is_active=True,
        business__is_active=True
    ).select_related('business').first()
    if staff_link:
        return staff_link.business
    if user.is_superuser:
        return Business.objects.filter(is_active=True).first()
    return Business.objects.filter(owner=user, is_active=True).first()


# ==============================================================================
# 1. CAPA PÚBLICA: DIRECTORIO, OFERTAS FLASH, PERFIL, CARTA QR Y PRE-REGISTRO
# ==============================================================================

def interleave_sponsored_promotions(promos, paid_batch=1, free_batch=2):
    """Intercala ofertas patrocinadas activas con ofertas gratuitas (ej. 1 pagada, 2 gratuitas)."""
    paid = [p for p in promos if getattr(p, 'is_sponsored_active', False)]
    free = [p for p in promos if not getattr(p, 'is_sponsored_active', False)]
    if not paid:
        return free
    # Dentro de las pagadas, priorizar mayor priority_weight manteniendo orden relativo previo
    paid.sort(key=lambda p: -int(getattr(p, 'priority_weight', 0) or 0))
    if not free:
        return paid
    result = []
    i_paid, i_free = 0, 0
    while i_paid < len(paid) or i_free < len(free):
        for _ in range(paid_batch):
            if i_paid < len(paid):
                result.append(paid[i_paid])
                i_paid += 1
        for _ in range(free_batch):
            if i_free < len(free):
                result.append(free[i_free])
                i_free += 1
    return result


def explore_directory(request):
    q = request.GET.get('q', '').strip()
    cat_slug = (request.GET.get('category') or request.GET.get('cat') or '').strip()
    open_param = request.GET.get('open', '').strip()
    only_open = open_param != '0'
    radius_param = request.GET.get('radius', '10').strip()
    user_lat = request.GET.get('lat', '').strip()
    user_lng = request.GET.get('lng', '').strip()
    selected_region = request.GET.get('region', '').strip()
    selected_commune = request.GET.get('commune', '').strip()

    try:
        u_lat = float(user_lat) if user_lat else None
        u_lng = float(user_lng) if user_lng else None
    except ValueError:
        u_lat, u_lng = None, None

    has_gps = u_lat is not None and u_lng is not None
    has_manual_territory = bool(selected_region or selected_commune)

    try:
        max_radius_km = float(radius_param) if radius_param != 'all' else None
        radius_slider_val = 51 if radius_param == 'all' else max(1, min(50, int(round(float(radius_param)))))
    except ValueError:
        max_radius_km = 10.0
        radius_slider_val = 10

    businesses_qs = Business.objects.filter(
        is_active=True,
        is_approved=True,
        is_public_profile=True,
    ).select_related('category', 'operation_type', 'membership_plan')

    if selected_region:
        businesses_qs = businesses_qs.filter(region__iexact=selected_region)
    if selected_commune:
        businesses_qs = businesses_qs.filter(commune__iexact=selected_commune)
    if cat_slug:
        businesses_qs = businesses_qs.filter(category__slug=cat_slug)

    if q:
        businesses_qs = businesses_qs.filter(
            Q(name__icontains=q)
            | Q(description__icontains=q)
            | Q(commune__icontains=q)
            | Q(region__icontains=q)
            | Q(category__name__icontains=q)
            | Q(search_tags__icontains=q)
            | Q(products__name__icontains=q, products__is_available=True)
        ).distinct()

    enriched_list = []
    businesses_for_tpl = []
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
        if has_gps and not selected_commune and biz.latitude is not None and biz.longitude is not None:
            raw_km = haversine_km(u_lat, u_lng, biz.latitude, biz.longitude)
            travel_info = format_travel_times(raw_km)
            dist_sort = travel_info['km']
            if max_radius_km is not None and dist_sort > max_radius_km:
                continue
        elif has_gps and not selected_commune and max_radius_km is not None:
            continue

        state_priority = {
            'open': 0,
            'closing_soon': 1,
            'opening_soon': 2,
            'closed': 3,
        }.get(status_info['state'], 4)

        biz.computed_live = status_info
        biz.display_category_name = biz.category.name if biz.category else 'Comercio Local'
        biz.tags_list = [t.strip() for t in (biz.search_tags or '').split(',') if t.strip()][:5]
        biz.distance_label = travel_info['distance_label'] if travel_info else ''
        biz.walk_mins = travel_info['walk_label'] if travel_info else ''
        biz.drive_mins = travel_info['drive_label'] if travel_info else ''
        biz._sort_key = (
            state_priority,
            0 if biz.is_featured else 1,
            dist_sort,
            biz.name.lower(),
        )

        businesses_for_tpl.append(biz)
        enriched_list.append({
            'business': biz,
            'status': status_info,
            'travel': travel_info,
            'sort_key': biz._sort_key,
        })

    enriched_list.sort(key=lambda x: x['sort_key'])
    businesses_for_tpl.sort(key=lambda b: b._sort_key)

    now = timezone.now()
    flash_promos_qs = Promotion.objects.filter(
        is_active=True,
        valid_from__lte=now,
        valid_until__gte=now,
        business__is_active=True,
        business__is_approved=True,
        business__show_promos=True,
    ).exclude(channel='local_only').select_related('business', 'product').order_by('valid_until')

    if selected_region:
        flash_promos_qs = flash_promos_qs.filter(business__region__iexact=selected_region)
    if selected_commune:
        flash_promos_qs = flash_promos_qs.filter(business__commune__iexact=selected_commune)

    flash_promos = []
    for promo in flash_promos_qs:
        if not promo.is_currently_valid:
            continue
        if has_gps and not selected_commune:
            if promo.business.latitude is None or promo.business.longitude is None:
                if max_radius_km is not None:
                    continue
                promo.distance_label = ''
                promo.walk_mins = ''
                promo.drive_mins = ''
            else:
                t_info = format_travel_times(haversine_km(u_lat, u_lng, promo.business.latitude, promo.business.longitude))
                if max_radius_km is not None and t_info['km'] > max_radius_km:
                    continue
                promo.distance_label = t_info['distance_label']
                promo.walk_mins = t_info['walk_label']
                promo.drive_mins = t_info['drive_label']
        else:
            promo.distance_label = ''
            promo.walk_mins = ''
            promo.drive_mins = ''
        flash_promos.append(promo)
        if len(flash_promos) >= 36:
            break

    flash_promos = interleave_sponsored_promotions(flash_promos, paid_batch=1, free_batch=2)[:12]

    regions_list, communes_by_region, all_communes = get_active_regions_and_communes()
    available_communes = communes_by_region.get(selected_region, all_communes) if selected_region else all_communes

    categories = BusinessCategory.objects.filter(is_active=True)
    ad_banners = get_contextual_ad_banners(
        slot='directory_bottom',
        commune=selected_commune,
        region=selected_region,
        limit=5
    )
    dual_banners = get_dual_fixed_banners(commune=selected_commune)

    return render(request, 'explorar.html', {
        'items': enriched_list,
        'businesses': businesses_for_tpl,
        'categories': categories,
        'dynamic_categories': categories,
        'flash_promos': flash_promos,
        'active_promotions': flash_promos,
        'ad_banners': ad_banners,
        'ad_banner': ad_banners[0] if ad_banners else None,
        'dual_banners': dual_banners,
        'regions_list': regions_list,
        'communes_by_region_json': _safe_json(communes_by_region),
        'available_communes': available_communes,
        'selected_region': selected_region,
        'selected_commune': selected_commune,
        'has_manual_territory': has_manual_territory,
        'q': q,
        'selected_cat': cat_slug,
        'category_filter': cat_slug,
        'only_open': only_open,
        'radius': radius_param,
        'radius_km': radius_param,
        'radius_slider_val': radius_slider_val,
        'user_lat': user_lat,
        'user_lng': user_lng,
        'has_gps': has_gps,
    })


def flash_deals_list(request):
    now = timezone.now()
    channel_filter = request.GET.get('canal', 'all').strip()
    business_slug = request.GET.get('tienda', '').strip()
    filtered_business = None
    if business_slug:
        filtered_business = Business.objects.filter(
            slug=business_slug, is_active=True, is_approved=True
        ).first()
    q = request.GET.get('q', '').strip()
    selected_region = request.GET.get('region', '').strip()
    selected_commune = request.GET.get('commune', '').strip()
    radius_param = request.GET.get('radius', '10').strip()
    user_lat = request.GET.get('lat', '').strip()
    user_lng = request.GET.get('lng', '').strip()

    try:
        u_lat = float(user_lat) if user_lat else None
        u_lng = float(user_lng) if user_lng else None
    except ValueError:
        u_lat, u_lng = None, None
    has_gps = u_lat is not None and u_lng is not None
    has_manual_territory = bool(selected_region or selected_commune)
    try:
        max_radius_km = float(radius_param) if radius_param != 'all' else None
        radius_slider_val = 51 if radius_param == 'all' else max(1, min(50, int(round(float(radius_param)))))
    except ValueError:
        max_radius_km = 10.0
        radius_slider_val = 10

    promos_qs = Promotion.objects.filter(
        is_active=True,
        valid_from__lte=now,
        valid_until__gte=now,
        business__is_active=True,
        business__is_approved=True,
        business__show_promos=True,
    ).select_related('business', 'business__category', 'product').prefetch_related('items__product').order_by('valid_until')

    if filtered_business:
        promos_qs = promos_qs.filter(business=filtered_business)
    if channel_filter in ('local_only', 'web_only', 'marketcity_only'):
        promos_qs = promos_qs.filter(channel=channel_filter)
    if selected_region:
        promos_qs = promos_qs.filter(business__region__iexact=selected_region)
    if selected_commune:
        promos_qs = promos_qs.filter(business__commune__iexact=selected_commune)
    if q:
        promos_qs = promos_qs.filter(
            Q(title__icontains=q)
            | Q(description__icontains=q)
            | Q(product__name__icontains=q)
            | Q(items__product__name__icontains=q)
            | Q(business__name__icontains=q)
            | Q(business__commune__icontains=q)
        ).distinct()

    valid_promos = []
    for p in promos_qs:
        if not p.is_currently_valid:
            continue
        p.distance_label = ''
        p.walk_mins = ''
        dist_sort = 999999.0
        if has_gps and p.business.latitude is not None and p.business.longitude is not None:
            travel = format_travel_times(haversine_km(u_lat, u_lng, p.business.latitude, p.business.longitude))
            dist_sort = travel['km']
            if not selected_commune and max_radius_km is not None and dist_sort > max_radius_km:
                continue
            p.distance_label = travel['distance_label']
            p.walk_mins = travel['walk_label']
        elif has_gps and not selected_commune and max_radius_km is not None:
            continue
        p._sort_dist = dist_sort
        valid_promos.append(p)

    valid_promos.sort(key=lambda x: (x._sort_dist, x.valid_until))
    valid_promos = interleave_sponsored_promotions(valid_promos, paid_batch=1, free_batch=2)

    active_territory_rows = (
        Business.objects.filter(is_active=True, is_approved=True)
        .exclude(commune='')
        .values_list('region', 'commune')
        .distinct()
    )
    communes_by_region = {}
    for reg, com in active_territory_rows:
        reg_clean = (reg or 'Otras Regiones').strip()
        com_clean = (com or '').strip()
        if com_clean:
            communes_by_region.setdefault(reg_clean, set()).add(com_clean)
    regions_list = sorted(communes_by_region.keys())
    communes_by_region = {r: sorted(list(cs)) for r, cs in communes_by_region.items()}
    if selected_region and selected_region in communes_by_region:
        available_communes = communes_by_region[selected_region]
    else:
        available_communes = sorted({c for cs in communes_by_region.values() for c in cs})

    dual_banners = get_dual_fixed_banners(commune=selected_commune)
    ad_banners = get_contextual_ad_banners(slot='flash_deals', commune=selected_commune, region=selected_region, limit=5)
    return render(request, 'ofertas_flash.html', {
        'promotions': valid_promos,
        'filtered_business': filtered_business,
        'channel_filter': channel_filter,
        'q': q,
        'dual_banners': dual_banners,
        'ad_banners': ad_banners,
        'regions_list': regions_list,
        'communes_by_region_json': _safe_json(communes_by_region),
        'available_communes': available_communes,
        'selected_region': selected_region,
        'selected_commune': selected_commune,
        'user_lat': user_lat,
        'user_lng': user_lng,
        'has_gps': has_gps,
        'has_manual_territory': has_manual_territory,
        'radius_km': radius_param,
        'radius_slider_val': radius_slider_val,
    })


def business_profile(request, slug):
    business = get_object_or_404(
        Business.objects.select_related('category', 'operation_type', 'membership_plan'),
        slug=slug,
    )
    is_owner_or_admin = request.user.is_authenticated and (
        request.user.is_superuser or business.owner_id == request.user.id
    )
    if (not business.is_active or not business.is_approved or not business.is_public_profile) and not is_owner_or_admin:
        messages.info(request, "Este comercio no se encuentra disponible públicamente en este momento.")
        return redirect('explore_directory')
    now = timezone.now()
    active_promotions = []
    if business.has_active_promos:
        active_promotions = [
            p for p in business.promotions.filter(
                is_active=True,
                valid_from__lte=now,
                valid_until__gte=now
            ).select_related('product').prefetch_related('items__product')
            if p.is_currently_valid
        ]

    star_products = []
    if business.has_active_catalog:
        star_products = list(
            business.products.filter(is_available=True).order_by('-is_star_item', 'name')[:6]
        )

    schedules = business.schedules.all().order_by('day', 'opening_time')
    links = business.links.all().order_by('order', 'id')
    ad_banners = get_contextual_ad_banners(business, slot='profile_bar', limit=5)
    dual_banners = get_dual_fixed_banners(business=business)
    source = request.GET.get('src', 'web')
    followers_count = business.followers.count() if business.is_loyalty_enabled else 0
    is_following = bool(
        business.is_loyalty_enabled
        and request.user.is_authenticated
        and BusinessFollower.objects.filter(user=request.user, business=business).exists()
    )
    now_ts = timezone.now()
    active_missions = list(
        business.missions.filter(
            Q(is_active=True),
            Q(starts_at__isnull=True) | Q(starts_at__lte=now_ts),
            Q(expires_at__isnull=True) | Q(expires_at__gt=now_ts),
        ).order_by('min_amount_per_purchase')
    ) if business.is_loyalty_enabled else []

    return render(request, 'perfil_publico.html', {
        'business': business,
        'live_status': business.live_status,
        'active_promotions': active_promotions,
        'star_products': star_products,
        'schedules': schedules,
        'links': links,
        'ad_banners': ad_banners,
        'ad_banner': ad_banners[0] if ad_banners else None,
        'dual_banners': dual_banners,
        'show_ads': business.should_show_ads,
        'traffic_source': source,
        'loyalty_enabled': business.is_loyalty_enabled,
        'followers_count': followers_count,
        'is_following': is_following,
        'active_missions': active_missions,
    })


def public_menu(request, slug):
    business = get_object_or_404(
        Business.objects.select_related('category', 'operation_type', 'membership_plan'),
        slug=slug,
    )
    is_owner_or_admin = request.user.is_authenticated and (
        request.user.is_superuser or business.owner_id == request.user.id
    )
    if (not business.is_active or not business.is_approved or not business.is_public_profile) and not is_owner_or_admin:
        messages.info(request, "Este comercio no se encuentra disponible públicamente en este momento.")
        return redirect('explore_directory')
    if not business.has_active_catalog:
        return redirect('business_profile', slug=business.slug)

    now = timezone.now()
    active_promotions = []
    if business.has_active_promos:
        active_promotions = [
            p for p in business.promotions.filter(
                is_active=True,
                valid_from__lte=now,
                valid_until__gte=now
            ).select_related('product').prefetch_related('items__product')
            if p.is_currently_valid
        ]

    categories = business.product_categories.prefetch_related('products').all()
    uncategorized_products = business.products.filter(category__isnull=True).order_by('-is_star_item', 'name')
    ad_banners = get_contextual_ad_banners(business, slot='menu_banner', limit=5)
    source = request.GET.get('src', 'web')

    raw_table = request.GET.get('mesa', '').strip()
    raw_k = request.GET.get('k', '').strip()
    session_key = f"mc_qr_table_{business.id}"
    session_order_key = f"mc_qr_order_{business.id}"
    session_verified_key = f"mc_qr_verified_{business.id}"
    _expire_stale_qr_orders(business)

    valid_qr_token = ''
    if raw_table and (not raw_k or not _verify_table_qr_token(business, raw_table, raw_k)):
        request.session.pop(session_key, None)
        request.session.pop(session_verified_key, None)
        raw_table = ''
        messages.error(request, "El código QR de mesa es inválido o incompleto. Escanea el QR físico de tu mesa.")

    is_qr_flow = (source == 'qr') or bool(raw_table) or bool(request.session.get(session_key))
    if raw_table and business.table_qr_auto_register and business.table_count > 0:
        request.session[session_key] = raw_table
        request.session[session_verified_key] = raw_table
        valid_qr_token = raw_k
        prefill_table = raw_table
    elif business.table_qr_auto_register and business.table_count > 0 and request.session.get(session_key):
        prefill_table = request.session.get(session_key)
    else:
        prefill_table = raw_table

    open_table_orders_qs = business.orders.filter(
        delivery_type='dine_in', table_closed=False
    ).exclude(status='cancelled').exclude(table_number='')
    occupied_raw = list(open_table_orders_qs.values_list('table_number', flat=True))
    occupied_set = {str(t).strip().lower() for t in occupied_raw if str(t).strip()}

    qr_table_blocked = ''
    if prefill_table:
        pt_norm = prefill_table.strip().lower()
        if pt_norm in occupied_set or f"mesa {pt_norm}" in occupied_set:
            matching_qs = open_table_orders_qs.filter(
                Q(table_number__iexact=prefill_table) | Q(table_number__iexact=f"Mesa {prefill_table}")
            )
            sess_oid = str(request.session.get(session_order_key, '')).strip()
            owns_table = bool(
                (sess_oid and matching_qs.filter(pk=sess_oid).exists())
                or (request.user.is_authenticated and matching_qs.filter(customer_user=request.user).exists())
            )
            if not owns_table:
                qr_table_blocked = prefill_table
                prefill_table = ''
                request.session.pop(session_key, None)
    table_options = [
        {
            'number': str(i),
            'label': f"Mesa {i}",
            'is_occupied': (str(i) in occupied_set or f"mesa {i}" in occupied_set),
        }
        for i in range(1, max(0, business.table_count) + 1)
    ]

    add_promo_id = request.GET.get('add_promo', '').strip()
    preselected_promo = None
    if add_promo_id.isdigit():
        candidate = next((p for p in active_promotions if p.id == int(add_promo_id)), None)
        if candidate:
            preselected_promo = {
                'id': candidate.id,
                'title': candidate.title,
                'description': candidate.description or '',
                'promo_price': candidate.promo_price,
            }

    live = business.live_status
    can_order_now = bool(
        (business.has_active_orders or (is_qr_flow and business.has_active_table_orders))
        and live['state'] in ('open', 'closing_soon')
    )

    return render(request, 'menu_publico.html', {
        'business': business,
        'live_status': live,
        'can_order_now': can_order_now,
        'active_promotions': active_promotions,
        'preselected_promo': preselected_promo,
        'categories': categories,
        'uncategorized_products': uncategorized_products,
        'ad_banners': ad_banners,
        'ad_banner': ad_banners[0] if ad_banners else None,
        'show_ads': business.should_show_ads,
        'traffic_source': source,
        'is_qr_flow': is_qr_flow,
        'table_options': table_options,
        'prefill_table': prefill_table,
        'qr_token': valid_qr_token,
        'qr_table_blocked': qr_table_blocked,
        'auto_table_detected': bool(prefill_table and business.table_qr_auto_register and business.table_count > 0),
    })


def _process_application_submission(request, existing_owner=None):
    owner_profile = getattr(existing_owner, 'profile', None) if existing_owner else None
    owner_full_name = request.POST.get('owner_full_name', '').strip() or (
        existing_owner.get_full_name().strip() if existing_owner else ''
    )
    if owner_profile and owner_profile.rut:
        owner_rut_raw = owner_profile.rut
    else:
        owner_rut_raw = request.POST.get('owner_rut', '').strip()

    phone_raw = request.POST.get('phone', request.POST.get('phone_whatsapp', '')).strip()
    email_raw = request.POST.get('email', '').strip()
    entity_type = request.POST.get('entity_type', 'business').strip()
    if entity_type not in dict(BusinessApplication.ENTITY_TYPE_CHOICES):
        entity_type = 'business'
    business_name = request.POST.get('business_name', '').strip()
    business_rut_raw = request.POST.get('business_rut', '').strip()
    legal_name = request.POST.get('legal_name', '').strip()
    contact_phone_raw = request.POST.get('contact_phone', '').strip()
    contact_email_raw = request.POST.get('contact_email', '').strip()
    whatsapp_orders_raw = request.POST.get('whatsapp_orders_phone', '').strip()
    commune = request.POST.get('commune', '').strip()
    region = request.POST.get('region', '').strip()
    address = request.POST.get('address', '').strip()
    lat_str = request.POST.get('latitude', '').strip()
    lng_str = request.POST.get('longitude', '').strip()
    addr_validated = request.POST.get('address_validated', '0').strip() == '1'
    category_id = request.POST.get('category_id') or None
    operation_type_id = request.POST.get('operation_type_id') or None
    username_raw = request.POST.get('username', '').strip()
    password_raw = request.POST.get('password', '').strip()
    owner_identity_doc = request.FILES.get('owner_identity_document')
    supporting_doc = request.FILES.get('supporting_document')

    form_data = {
        'owner_full_name': owner_full_name,
        'owner_rut': owner_rut_raw,
        'phone': phone_raw,
        'email': email_raw,
        'entity_type': entity_type,
        'business_name': business_name,
        'business_rut': business_rut_raw,
        'legal_name': legal_name,
        'contact_phone': contact_phone_raw,
        'contact_email': contact_email_raw,
        'whatsapp_orders_phone': whatsapp_orders_raw,
        'commune': commune,
        'region': region,
        'address': address,
        'latitude': lat_str,
        'longitude': lng_str,
        'address_validated': '1' if addr_validated else '0',
        'category_id': str(category_id or ''),
        'operation_type_id': str(operation_type_id or ''),
        'username': username_raw,
    }

    errors = []
    normalized_rut = ''
    normalized_biz_rut = ''
    normalized_phone = ''
    normalized_contact_phone = ''
    normalized_wa_orders = ''
    normalized_contact_email = ''
    normalized_email = ''
    clean_username = ''

    if not owner_full_name:
        errors.append("Debes ingresar el nombre completo real del propietario.")

    for f_obj, f_label in (
        (owner_identity_doc, 'documento de identidad'),
        (supporting_doc, 'documento de respaldo'),
    ):
        f_err = _validate_uploaded_file(f_obj, _ALLOWED_DOC_EXTS, _ALLOWED_DOC_MIMES, max_mb=5, label=f_label)
        if f_err:
            errors.append(f_err)

    try:
        normalized_rut = validate_chilean_rut(owner_rut_raw)
    except ValidationError as exc:
        errors.append(exc.message)

    try:
        normalized_phone = validate_chile_phone(phone_raw)
    except ValidationError as exc:
        errors.append(exc.message)

    if business_rut_raw:
        try:
            normalized_biz_rut = validate_chilean_rut(business_rut_raw)
        except ValidationError as exc:
            errors.append(f"RUT Empresa: {exc.message}")
    elif entity_type == 'service_provider' and normalized_rut:
        normalized_biz_rut = normalized_rut

    if contact_phone_raw:
        try:
            normalized_contact_phone = validate_chile_phone(contact_phone_raw)
        except ValidationError as exc:
            errors.append(f"Teléfono de la empresa: {exc.message}")

    if whatsapp_orders_raw:
        try:
            normalized_wa_orders = validate_chile_phone(whatsapp_orders_raw)
        except ValidationError as exc:
            errors.append(f"WhatsApp pedidos: {exc.message}")

    if contact_email_raw:
        try:
            normalized_contact_email = validate_valid_email(contact_email_raw)
        except ValidationError as exc:
            errors.append(f"Correo de la empresa: {exc.message}")

    active_apps_qs = BusinessApplication.objects.exclude(status='rejected')
    if existing_owner is None:
        try:
            normalized_email = validate_unique_email(email_raw, extra_querysets=[active_apps_qs])
        except ValidationError as exc:
            errors.append(exc.message)

        try:
            clean_username = validate_unique_username(username_raw)
            if active_apps_qs.filter(username__iexact=clean_username).exists():
                errors.append("Ese nombre de usuario ya tiene una postulación en curso.")
        except ValidationError as exc:
            errors.append(exc.message)

        if len(password_raw) < 8:
            errors.append("La contraseña debe tener al menos 8 caracteres.")
    else:
        try:
            normalized_email = validate_valid_email(email_raw or existing_owner.email)
        except ValidationError as exc:
            errors.append(exc.message)

    if not business_name:
        errors.append("Debe ingresar el nombre del comercio.")
    if not region or not commune:
        errors.append("Debe seleccionar la región y la comuna/ciudad del local.")

    lat_val = None
    lng_val = None
    if lat_str and lng_str:
        try:
            lat_val = round(float(lat_str), 7)
            lng_val = round(float(lng_str), 7)
        except ValueError:
            lat_val = None
            lng_val = None

    if address and (lat_val is None or lng_val is None):
        geo_lat, geo_lng = geocode_physical_address(address, commune)
        if geo_lat is not None and geo_lng is not None:
            lat_val = geo_lat
            lng_val = geo_lng

    if not address or lat_val is None or lng_val is None:
        errors.append("Debe ingresar y validar en el mapa una dirección existente del local.")

    if errors:
        return None, errors, form_data

    creds = generate_turn_login_credentials(ttl_hours=48)
    email_req = _is_email_verification_enabled() if existing_owner is None else False

    is_public_profile = request.POST.get('hide_public_profile') != 'on'
    app_obj = BusinessApplication.objects.create(
        existing_owner=existing_owner,
        entity_type=entity_type,
        is_public_profile=is_public_profile,
        owner_full_name=owner_full_name,
        owner_rut=normalized_rut,
        phone=normalized_phone,
        email=normalized_email,
        username=clean_username if existing_owner is None else existing_owner.username,
        password_hash=make_password(password_raw) if existing_owner is None else '',
        business_name=business_name,
        business_rut=normalized_biz_rut,
        legal_name=legal_name,
        contact_phone=normalized_contact_phone,
        contact_email=normalized_contact_email,
        whatsapp_orders_phone=normalized_wa_orders,
        category_id=int(category_id) if str(category_id).isdigit() else None,
        operation_type_id=int(operation_type_id) if str(operation_type_id).isdigit() else None,
        region=region,
        commune=commune,
        address=address,
        latitude=lat_val,
        longitude=lng_val,
        owner_identity_document=owner_identity_doc,
        supporting_document=supporting_doc,
        email_verification_code=creds['code'],
        email_verification_token=creds['link_token'],
        email_verified=True if existing_owner is not None else (not email_req),
        status='pending_review' if (existing_owner is not None or not email_req) else 'pending_email',
    )

    if existing_owner is not None:
        prof, _ = UserProfile.objects.get_or_create(user=existing_owner, defaults={'role': 'cliente'})
        p_updates = []
        if not prof.rut and normalized_rut:
            prof.rut = format_rut(normalized_rut)
            p_updates.append('rut')
        if not prof.phone and normalized_phone:
            prof.phone = normalized_phone
            p_updates.append('phone')
        if owner_identity_doc:
            prof.identity_document = owner_identity_doc
            if prof.identity_status != 'approved':
                prof.identity_status = 'pending'
                p_updates.append('identity_status')
            p_updates.append('identity_document')
        if p_updates:
            prof.save(update_fields=list(set(p_updates)))
        if owner_full_name and not existing_owner.first_name:
            existing_owner.first_name = owner_full_name[:150]
            existing_owner.save(update_fields=['first_name'])

    if email_req and normalized_email:
        verify_url = request.build_absolute_uri(
            reverse('verify_application_email', args=[app_obj.email_verification_token])
        )
        try:
            send_mail(
                subject="Confirma tu correo en MarketCity",
                message=(
                    f"Hola {owner_full_name or business_name},\n\n"
                    f"Recibimos tu pre-registro para '{business_name}'.\n"
                    f"Confirma tu correo haciendo clic aquí:\n{verify_url}\n\n"
                    f"Código de confirmación: {app_obj.email_verification_code}\n\n"
                    f"Luego nuestro equipo revisará tu solicitud antes del alta definitiva en MarketCity."
                ),
                from_email=None,
                recipient_list=[normalized_email],
                fail_silently=True,
            )
        except Exception:
            pass

    return app_obj, [], form_data


def auth_hub_view(request):
    territories_regions, territories_map = get_all_territories_map()
    return render(request, 'accesos.html', {
        'territories_regions_json': _safe_json(territories_regions),
        'territories_map_json': _safe_json(territories_map),
    })


def api_search_staff_businesses(request):
    q = (request.GET.get('q') or '').strip()
    region = (request.GET.get('region') or '').strip()
    commune = (request.GET.get('commune') or '').strip()
    lat_raw = (request.GET.get('lat') or '').strip()
    lng_raw = (request.GET.get('lng') or '').strip()

    try:
        u_lat = float(lat_raw) if lat_raw else None
        u_lng = float(lng_raw) if lng_raw else None
    except ValueError:
        u_lat, u_lng = None, None

    qs = Business.objects.filter(is_active=True, is_approved=True, show_waiter_panel=True)
    if region:
        qs = qs.filter(region__iexact=region)
    if commune:
        qs = qs.filter(commune__iexact=commune)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(commune__icontains=q) | Q(region__iexact=q))

    items = []
    for b in qs[:50]:
        dist_km = None
        dist_label = ''
        if u_lat is not None and u_lng is not None and b.latitude is not None and b.longitude is not None:
            dist_km = haversine_km(u_lat, u_lng, b.latitude, b.longitude)
            dist_label = format_travel_times(dist_km)['distance_label']
        items.append({
            'slug': b.slug,
            'name': b.name,
            'region': b.region,
            'commune': b.commune,
            'distance_km': dist_km if dist_km is not None else 999999.0,
            'distance_label': dist_label,
            'staff_login_url': reverse('staff_login', args=[b.slug]),
        })

    if u_lat is not None and u_lng is not None:
        items.sort(key=lambda x: (x['distance_km'], x['name'].lower()))
    else:
        items.sort(key=lambda x: x['name'].lower())

    return JsonResponse({'ok': True, 'results': items[:20]})


def client_login_view(request):
    if not _is_client_auth_enabled():
        messages.info(request, "El acceso de clientes se encuentra temporalmente deshabilitado.")
        return redirect('explore_directory')
    next_url = _safe_redirect_url(request, request.GET.get('next') or request.POST.get('next'), '')
    if request.user.is_authenticated:
        return redirect(next_url or 'explore_directory')

    promo_id_param = (request.GET.get('promo_id') or request.POST.get('promo_id') or '').strip()
    prefill_promo = None
    if promo_id_param.isdigit():
        prefill_promo = (
            Promotion.objects.filter(pk=int(promo_id_param), business__owner=request.user)
            .select_related('business', 'business__category', 'product')
            .first()
        )
    prefill_promo_url = (
        request.build_absolute_uri(f"{reverse('public_menu', args=[prefill_promo.business.slug])}?src=web&add_promo={prefill_promo.id}")
        if prefill_promo else ''
    )

    if request.method == 'POST':
        if _rate_limit_exceeded(request, 'client_login', limit=12, window=60):
            messages.error(request, "Demasiados intentos de inicio de sesión. Espera un minuto antes de reintentar.")
            return render(request, 'cliente_auth.html', {'initial_mode': 'login', 'next_url': next_url})
        identifier = request.POST.get('identifier', '').strip()
        password = request.POST.get('password', '')
        candidate = User.objects.filter(username__iexact=identifier).first()
        if candidate is None and '@' in identifier:
            candidate = User.objects.filter(email__iexact=normalize_email(identifier)).first()
        if candidate is not None and not candidate.is_active:
            prof = getattr(candidate, 'profile', None)
            if prof and not prof.email_verified:
                messages.error(
                    request,
                    "Tu cuenta aún no está activada. Revisa tu correo electrónico y abre el enlace de verificación."
                )
                return render(request, 'cliente_auth.html', {'initial_mode': 'login', 'next_url': next_url})

        user = authenticate(request, username=candidate.username if candidate else identifier, password=password)
        if user is not None and user.is_active:
            login(request, user)
            messages.success(request, f"¡Bienvenido/a, {user.first_name or user.username}!")
            return redirect(next_url or 'explore_directory')
        messages.error(request, "Correo/usuario o contraseña incorrectos.")

    return render(request, 'cliente_auth.html', {
        'initial_mode': 'login',
        'next_url': next_url,
    })


def client_register_view(request):
    if not _is_client_auth_enabled():
        messages.info(request, "El registro de clientes se encuentra temporalmente deshabilitado.")
        return redirect('explore_directory')
    next_url = _safe_redirect_url(request, request.GET.get('next') or request.POST.get('next'), '')
    if request.user.is_authenticated:
        return redirect(next_url or 'explore_directory')

    reg_data = {}
    promo_id_param = (request.GET.get('promo_id') or request.POST.get('promo_id') or '').strip()
    prefill_promo = None
    if promo_id_param.isdigit():
        prefill_promo = (
            Promotion.objects.filter(pk=int(promo_id_param), business__owner=request.user)
            .select_related('business', 'business__category', 'product')
            .first()
        )
    prefill_promo_url = (
        request.build_absolute_uri(f"{reverse('public_menu', args=[prefill_promo.business.slug])}?src=web&add_promo={prefill_promo.id}")
        if prefill_promo else ''
    )

    if request.method == 'POST':
        full_name = request.POST.get('full_name', '').strip()
        email_raw = request.POST.get('email', '').strip()
        phone_raw = request.POST.get('phone', '').strip()
        password = request.POST.get('password', '')
        reg_data = {'full_name': full_name, 'email': email_raw, 'phone': phone_raw}

        errors = []
        if not full_name:
            errors.append("Ingresa tu nombre completo.")
        clean_email = ''
        try:
            clean_email = validate_unique_email(email_raw)
        except ValidationError as exc:
            errors.append(exc.message)
        clean_phone = ''
        try:
            clean_phone = validate_chile_phone(phone_raw)
        except ValidationError as exc:
            errors.append(exc.message)
        if len(password) < 8:
            errors.append("La contraseña debe tener al menos 8 caracteres.")

        if errors:
            for err in errors:
                messages.error(request, err)
        else:
            base_username = re.sub(r'[^a-zA-Z0-9_]', '', clean_email.split('@')[0])[:24] or 'cliente'
            final_username = base_username
            idx = 1
            while User.objects.filter(username__iexact=final_username).exists():
                final_username = f"{base_username}_{idx}"
                idx += 1
            email_req = _is_email_verification_enabled()
            user = User.objects.create_user(
                username=final_username,
                email=clean_email,
                password=password,
                first_name=full_name[:150],
                is_active=(not email_req),
            )
            UserProfile.objects.create(
                user=user,
                phone=clean_phone,
                role='cliente',
                email_verified=(not email_req),
            )
            if email_req:
                token = signing.dumps({'uid': user.pk, 'email': clean_email}, salt='client-email-verify')
                activate_url = request.build_absolute_uri(reverse('client_activate_email', args=[token]))
                try:
                    send_mail(
                        subject="Activa tu cuenta de cliente · MarketCity",
                        message=(
                            f"Hola {full_name},\n\n"
                            f"Gracias por registrarte en MarketCity.\n"
                            f"Para activar tu cuenta y validar tu correo electrónico, abre el siguiente enlace:\n\n"
                            f"{activate_url}\n\n"
                            f"Este enlace es válido por 48 horas."
                        ),
                        from_email=None,
                        recipient_list=[clean_email],
                        fail_silently=True,
                    )
                except Exception:
                    pass
                messages.success(
                    request,
                    f"¡Cuenta creada! Te enviamos un enlace de verificación a {_mask_email(clean_email)}. Ábrelo para activar tu cuenta."
                )
                return redirect('client_login')

            login(request, user, backend='django.contrib.auth.backends.ModelBackend')
            messages.success(request, f"¡Cuenta creada! Bienvenido/a {full_name}.")
            return redirect(next_url or 'explore_directory')

    return render(request, 'cliente_auth.html', {
        'initial_mode': 'register',
        'next_url': next_url,
        'reg_data': reg_data,
    })


def client_activate_email_view(request, token):
    try:
        payload = signing.loads(token, salt='client-email-verify', max_age=60 * 60 * 48)
    except signing.SignatureExpired:
        messages.error(request, "El enlace de activación expiró. Solicita un nuevo registro o contáctanos.")
        return redirect('client_register')
    except signing.BadSignature:
        messages.error(request, "El enlace de activación no es válido.")
        return redirect('client_login')

    user = User.objects.filter(pk=payload.get('uid'), email__iexact=payload.get('email', '')).first()
    if not user:
        messages.error(request, "No se encontró la cuenta asociada a este enlace.")
        return redirect('client_register')

    user.is_active = True
    user.save(update_fields=['is_active'])
    prof, _ = UserProfile.objects.get_or_create(user=user, defaults={'role': 'cliente'})
    if not prof.email_verified:
        prof.email_verified = True
        prof.save(update_fields=['email_verified'])

    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    messages.success(request, f"¡Correo verificado y cuenta activada! Bienvenido/a, {user.first_name or user.username}.")
    return redirect('explore_directory')


def client_password_reset_view(request):
    if not _is_client_auth_enabled():
        return redirect('explore_directory')
    promo_id_param = (request.GET.get('promo_id') or request.POST.get('promo_id') or '').strip()
    prefill_promo = None
    if promo_id_param.isdigit():
        prefill_promo = (
            Promotion.objects.filter(pk=int(promo_id_param), business__owner=request.user)
            .select_related('business', 'business__category', 'product')
            .first()
        )
    prefill_promo_url = (
        request.build_absolute_uri(f"{reverse('public_menu', args=[prefill_promo.business.slug])}?src=web&add_promo={prefill_promo.id}")
        if prefill_promo else ''
    )

    if request.method == 'POST':
        email = normalize_email(request.POST.get('email', ''))
        user = User.objects.filter(email__iexact=email).first() if email else None
        if user:
            token = signing.dumps({'uid': user.pk, 'pw': user.password[:12]}, salt='client-pw-reset')
            reset_url = request.build_absolute_uri(reverse('client_password_reset_confirm', args=[token]))
            try:
                send_mail(
                    subject="Recuperar contraseña · MarketCity",
                    message=(
                        f"Hola {user.first_name or user.username},\n\n"
                        f"Recibimos una solicitud para restablecer tu contraseña en MarketCity.\n"
                        f"Abre este enlace (válido por 1 hora) para crear una nueva clave:\n\n"
                        f"{reset_url}\n\n"
                        f"Si no solicitaste este cambio, ignora este mensaje."
                    ),
                    from_email=None,
                    recipient_list=[user.email],
                    fail_silently=True,
                )
            except Exception:
                pass
        messages.success(
            request,
            "Si el correo existe en nuestra plataforma, te enviamos un enlace para restablecer tu contraseña."
        )
        return redirect('client_login')
    return render(request, 'cliente_reset_password.html', {'reset_mode': 'request'})


def client_password_reset_confirm_view(request, token):
    try:
        payload = signing.loads(token, salt='client-pw-reset', max_age=3600)
    except Exception:
        messages.error(request, "El enlace para restablecer contraseña no es válido o expiró.")
        return redirect('client_password_reset')

    user = User.objects.filter(pk=payload.get('uid')).first()
    if not user or user.password[:12] != payload.get('pw'):
        messages.error(request, "Este enlace ya fue utilizado o expiró.")
        return redirect('client_password_reset')

    promo_id_param = (request.GET.get('promo_id') or request.POST.get('promo_id') or '').strip()
    prefill_promo = None
    if promo_id_param.isdigit():
        prefill_promo = (
            Promotion.objects.filter(pk=int(promo_id_param), business__owner=request.user)
            .select_related('business', 'business__category', 'product')
            .first()
        )
    prefill_promo_url = (
        request.build_absolute_uri(f"{reverse('public_menu', args=[prefill_promo.business.slug])}?src=web&add_promo={prefill_promo.id}")
        if prefill_promo else ''
    )

    if request.method == 'POST':
        p1 = request.POST.get('new_password', '')
        p2 = request.POST.get('confirm_password', '')
        if len(p1) < 8:
            messages.error(request, "La contraseña debe tener al menos 8 caracteres.")
        elif p1 != p2:
            messages.error(request, "Las contraseñas no coinciden.")
        else:
            user.set_password(p1)
            user.save(update_fields=['password'])
            messages.success(request, "✓ Contraseña actualizada. Ya puedes iniciar sesión.")
            return redirect('client_login')

    return render(request, 'cliente_reset_password.html', {'reset_mode': 'confirm'})


def _get_missing_ad_verification_requirements(user, profile):
    """Retorna la lista de requisitos faltantes para poder publicar anuncios."""
    if getattr(user, 'is_superuser', False):
        return []
    missing = []
    if not (getattr(user, 'first_name', '') or '').strip():
        missing.append('Nombre completo')
    if not profile or not (profile.phone or '').strip():
        missing.append('Teléfono / WhatsApp')
    if not profile or not (profile.rut or '').strip():
        missing.append('RUT personal')
    if not profile or not profile.email_verified:
        missing.append('Verificación de correo electrónico')
    if not profile or profile.identity_status != 'approved':
        missing.append('Aprobación de identidad (Cédula)')
    return missing


@login_required
def my_account_view(request):
    default_role = 'admin' if (request.user.is_superuser or request.user.is_staff) else 'cliente'
    profile, _ = UserProfile.objects.get_or_create(user=request.user, defaults={'role': default_role})
    if (request.user.is_superuser or request.user.is_staff) and profile.role != 'admin':
        profile.role = 'admin'
        profile.save(update_fields=['role'])

    promo_id_param = (request.GET.get('promo_id') or request.POST.get('promo_id') or '').strip()
    prefill_promo = None
    if promo_id_param.isdigit():
        prefill_promo = (
            Promotion.objects.filter(pk=int(promo_id_param), business__owner=request.user)
            .select_related('business', 'business__category', 'product')
            .first()
        )
    prefill_promo_url = (
        request.build_absolute_uri(f"{reverse('public_menu', args=[prefill_promo.business.slug])}?src=web&add_promo={prefill_promo.id}")
        if prefill_promo else ''
    )

    if request.method == 'POST':
        action = request.POST.get('action', '').strip()

        if action == 'boost_promo':
            if not prefill_promo:
                messages.error(request, "No se encontró la promoción seleccionada.")
                return redirect('ad_studio')
            slot = request.POST.get('slot', 'flash_deals').strip()
            if slot not in ('flash_deals', 'feed_card'):
                slot = 'flash_deals'
            fmt_flash = AdFormat.objects.filter(code=slot).first()
            ad_cpc_val = fmt_flash.cpc_clp if (fmt_flash and fmt_flash.cpc_clp is not None) else default_cpc
            ad_cpv_val = fmt_flash.cpv_clp if (fmt_flash and fmt_flash.cpv_clp is not None) else default_cpv
            reach_scope = request.POST.get('reach_scope', 'commune').strip()
            if reach_scope not in dict(AdBanner.REACH_SCOPE_CHOICES):
                reach_scope = 'commune'
            try:
                reach_radius_km = max(1, min(200, int(request.POST.get('reach_radius_km', 10) or 10)))
            except ValueError:
                reach_radius_km = 10
            target_region = request.POST.get('target_region', '').strip()[:80] or (prefill_promo.business.region or '')[:80]
            target_commune = request.POST.get('target_commune', '').strip()[:80] or (prefill_promo.business.commune or '')[:80]
            try:
                budget_clp = max(0, int(request.POST.get('budget_clp', 0) or 0))
            except ValueError:
                budget_clp = 0
            if budget_clp < ad_cpc_val:
                messages.error(request, f"El presupuesto mínimo debe cubrir al menos 1 clic (${ad_cpc_val} CLP).")
                return redirect(f"{reverse('ad_studio')}?promo_id={prefill_promo.id}")

            with transaction.atomic():
                locked_wallet = AdWallet.objects.select_for_update().get(pk=wallet.pk)
                if locked_wallet.balance_clp < budget_clp:
                    messages.error(request, f"Saldo insuficiente en tu billetera (${locked_wallet.balance_clp} CLP disponibles).")
                    return redirect(f"{reverse('ad_studio')}?promo_id={prefill_promo.id}")
                locked_wallet.balance_clp = F('balance_clp') - budget_clp
                locked_wallet.total_spent_clp = F('total_spent_clp') + budget_clp
                locked_wallet.save(update_fields=['balance_clp', 'total_spent_clp', 'updated_at'])
                locked_wallet.refresh_from_db()

                subtitle_auto = (prefill_promo.description or f"Oferta ${prefill_promo.promo_price} (-{prefill_promo.discount_pct}%)")[:200]
                ad = AdBanner(
                    owner=request.user,
                    business=prefill_promo.business,
                    product=prefill_promo.product,
                    promotion=prefill_promo,
                    title=prefill_promo.title[:120],
                    subtitle=subtitle_auto,
                    slot=slot,
                    ad_format=fmt_flash,
                    cta_type='product',
                    cta_text='Ver Oferta',
                    target_url=prefill_promo_url,
                    reach_scope=reach_scope,
                    reach_radius_km=reach_radius_km,
                    center_lat=prefill_promo.business.latitude,
                    center_lng=prefill_promo.business.longitude,
                    is_national=(reach_scope == 'country'),
                    target_region=target_region if reach_scope in ('region', 'commune') else '',
                    target_commune=target_commune if reach_scope == 'commune' else '',
                    image=prefill_promo.image if prefill_promo.image else None,
                    approval_status='pending_review',
                    is_cpc_enabled=True,
                    budget_clp=budget_clp,
                    spent_clp=0,
                    cpc_clp=ad_cpc_val,
                    cpv_clp=ad_cpv_val,
                    valid_until=prefill_promo.valid_until,
                    is_active=True,
                )
                ad.save()
                if prefill_promo.business and prefill_promo.business.category_id:
                    ad.excluded_categories.set([prefill_promo.business.category])
                AdWalletTransaction.objects.create(
                    wallet=locked_wallet,
                    tx_type='reserve',
                    amount_clp=-budget_clp,
                    balance_after_clp=locked_wallet.balance_clp,
                    ad_banner=ad,
                    note=f'Destaque Oferta Flash #{prefill_promo.pk} ({prefill_promo.title[:40]})',
                    created_by=request.user,
                )
            messages.success(request, f"✓ Presupuesto asignado para destacar «{prefill_promo.title}». Quedó en revisión para activarse con prioridad.")
            return redirect('ad_studio')

        if action == 'update_profile':
            first_name = request.POST.get('first_name', '').strip()
            phone_raw = request.POST.get('phone', '').strip()
            rut_raw = request.POST.get('rut', '').strip()
            id_doc = request.FILES.get('identity_document')

            if not first_name:
                messages.error(request, "El nombre completo es obligatorio.")
                return redirect('my_account')

            if phone_raw:
                try:
                    profile.phone = validate_chile_phone(phone_raw)
                except ValidationError as exc:
                    messages.error(request, exc.message)
                    return redirect('my_account')
            else:
                profile.phone = ''

            if not profile.rut and rut_raw:
                try:
                    profile.rut = format_rut(validate_chilean_rut(rut_raw))
                except ValidationError as exc:
                    messages.error(request, exc.message)
                    return redirect('my_account')

            if id_doc:
                f_err = _validate_uploaded_file(id_doc, _ALLOWED_DOC_EXTS, _ALLOWED_DOC_MIMES, max_mb=5, label='documento de identidad')
                if f_err:
                    messages.error(request, f_err)
                    return redirect('my_account')
                profile.identity_document = id_doc
                if profile.identity_status != 'approved':
                    profile.identity_status = 'pending'

            request.user.first_name = first_name[:150]
            request.user.save(update_fields=['first_name'])
            profile.save()
            messages.success(request, "✓ Tus datos personales fueron actualizados.")
            return redirect('my_account')

        if action == 'request_email_change':
            new_email_raw = request.POST.get('new_email', '').strip()
            try:
                clean_new_email = validate_unique_email(new_email_raw)
            except ValidationError as exc:
                messages.error(request, exc.message)
                return redirect('my_account')

            token = signing.dumps({'uid': request.user.pk, 'new_email': clean_new_email}, salt='user-email-change')
            confirm_url = request.build_absolute_uri(reverse('confirm_email_change', args=[token]))
            try:
                send_mail(
                    subject="Confirma tu nuevo correo · MarketCity",
                    message=(
                        f"Hola {request.user.first_name or request.user.username},\n\n"
                        f"Solicitaste cambiar tu correo en MarketCity a: {clean_new_email}\n"
                        f"Abre este enlace (válido por 24 horas) para confirmar y aplicar el cambio:\n\n"
                        f"{confirm_url}\n\n"
                        f"Si no solicitaste este cambio, ignora este mensaje."
                    ),
                    from_email=None,
                    recipient_list=[clean_new_email],
                    fail_silently=True,
                )
            except Exception:
                pass
            messages.info(
                request,
                f"Te enviamos un enlace de verificación a {clean_new_email}. Tu correo actual no cambiará hasta que lo confirmes."
            )
            return redirect('my_account')

        if action == 'request_rut_change':
            reason = request.POST.get('rut_change_reason', '').strip()
            if not reason:
                messages.error(request, "Describe el motivo y el RUT correcto para enviar la solicitud.")
                return redirect('my_account')
            profile.identity_notes = f"[Solicitud cambio RUT] {reason}"
            profile.identity_status = 'pending'
            profile.save(update_fields=['identity_notes', 'identity_status'])
            messages.success(request, "✓ Solicitud de revisión de RUT enviada a administración.")
            return redirect('my_account')

    followed_businesses = list(
        BusinessFollower.objects.filter(user=request.user).select_related('business').order_by('-created_at')
    )
    now_ts = timezone.now()
    mission_progress_list = list(
        CustomerMissionProgress.objects.filter(
            Q(user=request.user),
            Q(mission__is_active=True),
            Q(mission__starts_at__isnull=True) | Q(mission__starts_at__lte=now_ts),
            Q(mission__expires_at__isnull=True) | Q(mission__expires_at__gt=now_ts),
        ).select_related('mission', 'mission__business').order_by('-updated_at')
    )
    my_coupons = list(
        CustomerCoupon.objects.filter(user=request.user).select_related('business', 'mission').order_by('is_used', '-created_at')[:20]
    )
    purchase_history = list(
        Order.objects.filter(customer_user=request.user).select_related('business').prefetch_related('items').order_by('-created_at')[:25]
    )
    followed_ids = {fb.business_id for fb in followed_businesses}
    followed_communes = {(fb.business.commune or '').strip().lower() for fb in followed_businesses if fb.business.commune}
    user_lat = request.GET.get('lat', '').strip()
    user_lng = request.GET.get('lng', '').strip()
    radius_param = request.GET.get('radius', '10').strip()
    try:
        u_lat = float(user_lat) if user_lat else None
        u_lng = float(user_lng) if user_lng else None
    except ValueError:
        u_lat, u_lng = None, None
    has_gps = u_lat is not None and u_lng is not None
    try:
        max_radius_km = max(1.0, min(50.0, float(radius_param)))
    except ValueError:
        max_radius_km = 10.0

    raw_account_promos = list(
        Promotion.objects.filter(
            is_active=True,
            valid_from__lte=now_ts,
            valid_until__gte=now_ts,
            business__is_active=True,
            business__is_approved=True,
            business__show_promos=True,
        )
        .exclude(channel='local_only')
        .select_related('business', 'product')
        .order_by('valid_until')
    )
    followed_promos = []
    other_promos = []
    for promo in raw_account_promos:
        if not promo.is_currently_valid:
            continue
        promo.is_from_followed = promo.business_id in followed_ids
        promo.distance_label = ''
        promo._sort_dist = 999999.0
        if has_gps:
            if promo.business.latitude is None or promo.business.longitude is None:
                continue
            travel = format_travel_times(haversine_km(u_lat, u_lng, promo.business.latitude, promo.business.longitude))
            if travel['km'] > max_radius_km:
                continue
            promo.distance_label = travel['distance_label']
            promo._sort_dist = travel['km']
        else:
            biz_commune = (promo.business.commune or '').strip().lower()
            if not promo.is_from_followed and (not followed_communes or biz_commune not in followed_communes):
                continue

        if promo.is_from_followed:
            followed_promos.append(promo)
        else:
            other_promos.append(promo)

    followed_promos.sort(key=lambda p: (p._sort_dist, p.valid_until))
    other_promos.sort(key=lambda p: (p._sort_dist, p.valid_until))
    account_flash_offers = (
        interleave_sponsored_promotions(followed_promos, paid_batch=1, free_batch=2)
        + interleave_sponsored_promotions(other_promos, paid_batch=1, free_batch=2)
    )[:8]
    ad_banners = get_contextual_ad_banners(slot='explore', limit=5)
    missing_ad_requirements = _get_missing_ad_verification_requirements(request.user, profile)

    return render(request, 'mi_cuenta.html', {
        'profile': profile,
        'followed_businesses': followed_businesses,
        'mission_progress_list': mission_progress_list,
        'my_coupons': my_coupons,
        'purchase_history': purchase_history,
        'account_flash_offers': account_flash_offers,
        'ad_banners': ad_banners,
        'has_gps': has_gps,
        'account_radius_km': int(round(max_radius_km)),
        'user_lat': user_lat,
        'user_lng': user_lng,
        'missing_ad_requirements': missing_ad_requirements,
        'can_publish_ads': len(missing_ad_requirements) == 0,
    })


@login_required
def ad_studio_view(request):
    """Centro transversal de publicidad (Ad Studio): Billetera, Recargas y Creador con CPC."""
    if not _is_module_globally_enabled('mod_ads_studio', default=True):
        messages.error(request, "El módulo de Publicidad Autogestionada está deshabilitado temporalmente.")
        return redirect('my_account')

    cfg = PlatformSettings.get_solo()
    default_cpc = max(1, int(getattr(cfg, 'default_ad_cpc_clp', 50) or 50))
    default_cpv = max(0, int(getattr(cfg, 'default_ad_cpv_clp', 0) or 0))
    AdFormat.ensure_defaults()
    active_ad_formats = list(AdFormat.objects.filter(is_active=True))
    profile = getattr(request.user, 'profile', None)
    missing_reqs = _get_missing_ad_verification_requirements(request.user, profile)
    if missing_reqs:
        messages.error(
            request,
            f"Para ingresar a Publicar Anuncios debes completar y verificar: {', '.join(missing_reqs)}."
        )
        return redirect('my_account')
    can_publish_ads = True
    wallet = AdWallet.get_or_create_for(request.user)
    if request.user.is_superuser:
        user_businesses = list(
            Business.objects.filter(is_active=True)
            .prefetch_related('products')
            .order_by('name')[:30]
        )
    else:
        user_businesses = list(
            Business.objects.filter(owner=request.user, is_active=True)
            .prefetch_related('products')
            .order_by('name')
        )
    if not user_businesses:
        active_ad_formats = [f for f in active_ad_formats if f.code != 'flash_deals']

    promo_id_param = (request.GET.get('promo_id') or request.POST.get('promo_id') or '').strip()
    prefill_promo = None
    if promo_id_param.isdigit():
        promo_qs = Promotion.objects.filter(pk=int(promo_id_param))
        if not request.user.is_superuser:
            promo_qs = promo_qs.filter(business__owner=request.user)
        prefill_promo = promo_qs.select_related('business', 'business__category', 'product').first()
    prefill_promo_url = (
        request.build_absolute_uri(f"{reverse('public_menu', args=[prefill_promo.business.slug])}?src=web&add_promo={prefill_promo.id}")
        if prefill_promo else ''
    )

    if request.method == 'POST':
        action = request.POST.get('action', '').strip()

        if action == 'boost_promo':
            if not prefill_promo:
                messages.error(request, "No se encontró la promoción seleccionada.")
                return redirect('ad_studio')
            slot = request.POST.get('slot', 'flash_deals').strip()
            if slot not in ('flash_deals', 'feed_card'):
                slot = 'flash_deals'
            fmt_flash = AdFormat.objects.filter(code=slot).first()
            ad_cpc_val = fmt_flash.cpc_clp if (fmt_flash and fmt_flash.cpc_clp is not None) else default_cpc
            ad_cpv_val = fmt_flash.cpv_clp if (fmt_flash and fmt_flash.cpv_clp is not None) else default_cpv
            reach_scope = request.POST.get('reach_scope', 'commune').strip()
            if reach_scope not in dict(AdBanner.REACH_SCOPE_CHOICES):
                reach_scope = 'commune'
            try:
                reach_radius_km = max(1, min(200, int(request.POST.get('reach_radius_km', 10) or 10)))
            except ValueError:
                reach_radius_km = 10
            target_region = request.POST.get('target_region', '').strip()[:80] or (prefill_promo.business.region or '')[:80]
            target_commune = request.POST.get('target_commune', '').strip()[:80] or (prefill_promo.business.commune or '')[:80]
            try:
                budget_clp = max(0, int(request.POST.get('budget_clp', 0) or 0))
            except ValueError:
                budget_clp = 0
            if budget_clp < ad_cpc_val:
                messages.error(request, f"El presupuesto mínimo debe cubrir al menos 1 clic (${ad_cpc_val} CLP).")
                return redirect(f"{reverse('ad_studio')}?promo_id={prefill_promo.id}")

            with transaction.atomic():
                locked_wallet = AdWallet.objects.select_for_update().get(pk=wallet.pk)
                if locked_wallet.balance_clp < budget_clp:
                    messages.error(request, f"Saldo insuficiente en tu billetera (${locked_wallet.balance_clp} CLP disponibles).")
                    return redirect(f"{reverse('ad_studio')}?promo_id={prefill_promo.id}")
                locked_wallet.balance_clp = F('balance_clp') - budget_clp
                locked_wallet.total_spent_clp = F('total_spent_clp') + budget_clp
                locked_wallet.save(update_fields=['balance_clp', 'total_spent_clp', 'updated_at'])
                locked_wallet.refresh_from_db()

                subtitle_auto = (prefill_promo.description or f"Oferta ${prefill_promo.promo_price} (-{prefill_promo.discount_pct}%)")[:200]
                ad = AdBanner(
                    owner=request.user,
                    business=prefill_promo.business,
                    product=prefill_promo.product,
                    promotion=prefill_promo,
                    title=prefill_promo.title[:120],
                    subtitle=subtitle_auto,
                    slot=slot,
                    ad_format=fmt_flash,
                    cta_type='product',
                    cta_text='Ver Oferta',
                    target_url=prefill_promo_url,
                    reach_scope=reach_scope,
                    reach_radius_km=reach_radius_km,
                    center_lat=prefill_promo.business.latitude,
                    center_lng=prefill_promo.business.longitude,
                    is_national=(reach_scope == 'country'),
                    target_region=target_region if reach_scope in ('region', 'commune') else '',
                    target_commune=target_commune if reach_scope == 'commune' else '',
                    image=prefill_promo.image if prefill_promo.image else None,
                    approval_status='pending_review',
                    is_cpc_enabled=True,
                    budget_clp=budget_clp,
                    spent_clp=0,
                    cpc_clp=ad_cpc_val,
                    cpv_clp=ad_cpv_val,
                    valid_until=prefill_promo.valid_until,
                    is_active=True,
                )
                ad.save()
                if prefill_promo.business and prefill_promo.business.category_id:
                    ad.excluded_categories.set([prefill_promo.business.category])
                AdWalletTransaction.objects.create(
                    wallet=locked_wallet,
                    tx_type='reserve',
                    amount_clp=-budget_clp,
                    balance_after_clp=locked_wallet.balance_clp,
                    ad_banner=ad,
                    note=f'Destaque Oferta Flash #{prefill_promo.pk} ({prefill_promo.title[:40]})',
                    created_by=request.user,
                )
            messages.success(request, f"✓ Presupuesto asignado para destacar «{prefill_promo.title}». Quedó en revisión para activarse con prioridad.")
            return redirect('ad_studio')

        if action == 'request_recharge':
            try:
                amount_clp = int(request.POST.get('amount_clp', '0') or 0)
            except ValueError:
                amount_clp = 0
            transfer_code = request.POST.get('transfer_code', '').strip()[:120]
            receipt_file = request.FILES.get('receipt_image')
            if amount_clp < 1000:
                messages.error(request, "El monto mínimo de recarga es $1.000 CLP.")
                return redirect('ad_studio')
            if not transfer_code:
                messages.error(request, "Ingresa el código o número de transferencia.")
                return redirect('ad_studio')
            AdRechargeRequest.objects.create(
                user=request.user,
                amount_clp=amount_clp,
                transfer_code=transfer_code,
                receipt_image=receipt_file,
                status='pending',
            )
            messages.success(request, f"✓ Solicitud de recarga por ${amount_clp} CLP enviada. Administración la validará pronto.")
            return redirect('ad_studio')

        if action == 'create_ad':
            if not can_publish_ads:
                messages.error(
                    request,
                    "Tu cuenta aún no está verificada. Debes validar tu correo y tener tu identidad aprobada en Mi Cuenta para publicar anuncios."
                )
                return redirect('ad_studio')
            title = request.POST.get('title', '').strip()[:120]
            subtitle = request.POST.get('subtitle', '').strip()[:200]
            keywords = request.POST.get('keywords', '').strip()[:255]
            slot = request.POST.get('slot', 'directory_bottom').strip()
            if slot == 'flash_deals' and not user_businesses:
                messages.error(request, "El formato Ofertas Flash es exclusivo para comercios registrados.")
                return redirect('ad_studio')
            fmt_obj = AdFormat.objects.filter(code=slot, is_active=True).first()
            if not fmt_obj:
                fmt_obj = active_ad_formats[0] if active_ad_formats else None
                if fmt_obj:
                    slot = fmt_obj.code
            ad_cpc_val = fmt_obj.cpc_clp if (fmt_obj and fmt_obj.cpc_clp is not None) else default_cpc
            ad_cpv_val = fmt_obj.cpv_clp if (fmt_obj and fmt_obj.cpv_clp is not None) else default_cpv
            if slot not in dict(AdBanner.SLOT_CHOICES) and not fmt_obj:
                slot = 'directory_bottom'
            cta_type = request.POST.get('cta_type', 'url').strip()
            if cta_type not in dict(AdBanner.CTA_TYPE_CHOICES):
                cta_type = 'url'
            cta_text = (request.POST.get('cta_text', '').strip() or 'Conocer más')[:40]
            reach_scope = request.POST.get('reach_scope', 'commune').strip()
            if reach_scope not in dict(AdBanner.REACH_SCOPE_CHOICES):
                reach_scope = 'commune'
            try:
                reach_radius_km = max(1, min(200, int(request.POST.get('reach_radius_km', 10) or 10)))
            except ValueError:
                reach_radius_km = 10
            target_region = request.POST.get('target_region', '').strip()[:80]
            target_commune = request.POST.get('target_commune', '').strip()[:80]

            try:
                budget_clp = max(0, int(request.POST.get('budget_clp', 0) or 0))
            except ValueError:
                budget_clp = 0
            try:
                days_valid = max(1, min(90, int(request.POST.get('days_valid', 15) or 15)))
            except ValueError:
                days_valid = 15
            max_clicks_raw = request.POST.get('max_clicks', '').strip()
            max_views_raw = request.POST.get('max_views', '').strip()
            max_clicks = int(max_clicks_raw) if max_clicks_raw.isdigit() and int(max_clicks_raw) > 0 else None
            max_views = int(max_views_raw) if max_views_raw.isdigit() and int(max_views_raw) > 0 else None

            if not title:
                messages.error(request, "Ingresa un título para tu anuncio.")
                return redirect('ad_studio')
            if budget_clp < default_cpc:
                messages.error(request, f"El presupuesto mínimo debe cubrir al menos 1 clic (${default_cpc} CLP).")
                return redirect('ad_studio')

            biz_obj = None
            prod_obj = None
            biz_id = request.POST.get('business_id', '').strip()
            prod_id = request.POST.get('product_id', '').strip()
            if biz_id.isdigit():
                biz_obj = Business.objects.filter(pk=int(biz_id), owner=request.user).first()
            if prod_id.isdigit():
                prod_obj = Product.objects.filter(pk=int(prod_id), business__owner=request.user).select_related('business').first()
                if prod_obj and not biz_obj:
                    biz_obj = prod_obj.business

            raw_target_url = request.POST.get('target_url', '').strip()
            if cta_type == 'business' and biz_obj:
                raw_target_url = request.build_absolute_uri(reverse('business_profile', args=[biz_obj.slug]))
            elif cta_type == 'product' and biz_obj:
                raw_target_url = request.build_absolute_uri(reverse('public_menu', args=[biz_obj.slug]))
            elif cta_type == 'whatsapp':
                wa_digits = re.sub(r'\D+', '', request.POST.get('whatsapp_phone', '').strip())
                if not wa_digits and biz_obj and biz_obj.whatsapp_number:
                    wa_digits = re.sub(r'\D+', '', biz_obj.whatsapp_number)
                if wa_digits:
                    raw_target_url = f"https://wa.me/{wa_digits}"

            if not (raw_target_url.startswith('http://') or raw_target_url.startswith('https://')):
                messages.error(request, "El enlace de destino debe comenzar con https:// o http:// (o selecciona un local/WhatsApp válido).")
                return redirect('ad_studio')

            image_file = request.FILES.get('image')
            if not image_file:
                cropped_b64 = request.POST.get('cropped_image_b64', '').strip()
                if cropped_b64.startswith('data:image/') and ';base64,' in cropped_b64:
                    import base64
                    from django.core.files.base import ContentFile
                    try:
                        _hdr, b64_data = cropped_b64.split(';base64,', 1)
                        decoded = base64.b64decode(b64_data)
                        if len(decoded) <= 6 * 1024 * 1024:
                            image_file = ContentFile(decoded, name=f"ad_{request.user.pk}_{secrets.token_hex(4)}.webp")
                    except Exception:
                        image_file = None

            if not image_file and prefill_promo and prefill_promo.image:
                image_file = prefill_promo.image

            with transaction.atomic():
                locked_wallet = AdWallet.objects.select_for_update().get(pk=wallet.pk)
                if locked_wallet.balance_clp < budget_clp:
                    messages.error(request, f"Saldo insuficiente en tu billetera (${locked_wallet.balance_clp} CLP disponibles).")
                    return redirect('ad_studio')
                locked_wallet.balance_clp = F('balance_clp') - budget_clp
                locked_wallet.total_spent_clp = F('total_spent_clp') + budget_clp
                locked_wallet.save(update_fields=['balance_clp', 'total_spent_clp', 'updated_at'])
                locked_wallet.refresh_from_db()

                ad = AdBanner(
                    owner=request.user,
                    business=biz_obj,
                    product=prod_obj,
                    promotion=prefill_promo,
                    title=title,
                    subtitle=subtitle,
                    keywords=keywords,
                    slot=slot,
                    is_dual_split=(slot == 'dual_fixed'),
                    cta_type=cta_type,
                    cta_text=cta_text,
                    target_url=raw_target_url,
                    reach_scope=reach_scope,
                    reach_radius_km=reach_radius_km,
                    center_lat=biz_obj.latitude if biz_obj else None,
                    center_lng=biz_obj.longitude if biz_obj else None,
                    is_national=(reach_scope == 'country'),
                    target_region=target_region if reach_scope in ('region', 'commune') else '',
                    target_commune=target_commune if reach_scope == 'commune' else '',
                    image=image_file,
                    approval_status='pending_review',
                    is_cpc_enabled=True,
                    budget_clp=budget_clp,
                    spent_clp=0,
                    cpc_clp=ad_cpc_val,
                    cpv_clp=ad_cpv_val,
                    ad_format=fmt_obj,
                    max_clicks=max_clicks,
                    max_views=max_views,
                    valid_until=timezone.now() + timedelta(days=days_valid),
                    is_active=True,
                )
                ad.save()
                excl_ids = {int(cid) for cid in request.POST.getlist('excluded_categories') if str(cid).isdigit()}
                if biz_obj and biz_obj.category_id:
                    excl_ids.add(biz_obj.category_id)
                if prefill_promo and prefill_promo.business and prefill_promo.business.category_id:
                    excl_ids.add(prefill_promo.business.category_id)
                if excl_ids:
                    ad.excluded_categories.set(BusinessCategory.objects.filter(pk__in=excl_ids))

                AdWalletTransaction.objects.create(
                    wallet=locked_wallet,
                    tx_type='reserve',
                    amount_clp=-budget_clp,
                    balance_after_clp=locked_wallet.balance_clp,
                    ad_banner=ad,
                    note=f'Presupuesto reservado para anuncio #{ad.pk} ({ad.title[:40]})',
                    created_by=request.user,
                )

            messages.success(request, "✓ Tu anuncio fue enviado a revisión del administrador. Se activará al ser aprobado.")
            return redirect('ad_studio')

        if action == 'toggle_ad':
            ad_id = request.POST.get('ad_id', '').strip()
            if ad_id.isdigit():
                ad = get_object_or_404(AdBanner, pk=int(ad_id), owner=request.user)
                if not ad.is_active and not ad.has_available_budget:
                    messages.error(request, "Este anuncio ya agotó su presupuesto o límite.")
                else:
                    ad.is_active = not ad.is_active
                    ad.save(update_fields=['is_active'])
                    messages.success(request, f"✓ Anuncio {'reactivado' if ad.is_active else 'pausado'}.")
            return redirect('ad_studio')

        if action == 'refund_ad':
            ad_id = request.POST.get('ad_id', '').strip()
            if ad_id.isdigit():
                with transaction.atomic():
                    ad = get_object_or_404(AdBanner.objects.select_for_update(), pk=int(ad_id), owner=request.user)
                    rem = ad.remaining_budget_clp
                    if rem > 0 and ad.is_cpc_enabled:
                        locked_wallet = AdWallet.objects.select_for_update().get(pk=wallet.pk)
                        locked_wallet.balance_clp = F('balance_clp') + rem
                        locked_wallet.save(update_fields=['balance_clp', 'updated_at'])
                        locked_wallet.refresh_from_db()
                        ad.budget_clp = ad.spent_clp
                        ad.is_active = False
                        ad.save(update_fields=['budget_clp', 'is_active'])
                        if ad.promotion_id:
                            Promotion.objects.filter(pk=ad.promotion_id).update(is_sponsored=False)
                        AdWalletTransaction.objects.create(
                            wallet=locked_wallet,
                            tx_type='refund',
                            amount_clp=rem,
                            balance_after_clp=locked_wallet.balance_clp,
                            ad_banner=ad,
                            note=f'Reembolso saldo no utilizado anuncio #{ad.pk}',
                            created_by=request.user,
                        )
                        messages.success(request, f"✓ Se devolvieron ${rem} CLP a tu billetera.")
            return redirect('ad_studio')

    regions_list, _communes_by_region, all_communes = get_active_regions_and_communes()
    return render(request, 'ad_studio.html', {
        'can_publish_ads': can_publish_ads,
        'user_profile': profile,
        'wallet': wallet,
        'transactions': wallet.transactions.all()[:20],
        'recharges': AdRechargeRequest.objects.filter(user=request.user)[:15],
        'my_ads': AdBanner.objects.filter(owner=request.user).select_related('ad_format', 'business', 'promotion').order_by('-id')[:30],
        'user_businesses': user_businesses,
        'categories': BusinessCategory.objects.all().order_by('name'),
        'regions_list': regions_list,
        'all_communes': all_communes,
        'default_cpc': default_cpc,
        'default_cpv': default_cpv,
        'active_ad_formats': active_ad_formats,
        'slot_choices': AdBanner.SLOT_CHOICES,
        'cta_choices': AdBanner.CTA_TYPE_CHOICES,
        'reach_choices': AdBanner.REACH_SCOPE_CHOICES,
        'prefill_promo': prefill_promo,
        'prefill_promo_url': prefill_promo_url,
    })


@login_required
def confirm_email_change_view(request, token):
    try:
        payload = signing.loads(token, salt='user-email-change', max_age=60 * 60 * 24)
    except Exception:
        messages.error(request, "El enlace de confirmación de correo no es válido o expiró.")
        return redirect('my_account')

    if payload.get('uid') != request.user.pk:
        messages.error(request, "Este enlace pertenece a otra cuenta.")
        return redirect('my_account')

    new_email = normalize_email(payload.get('new_email', ''))
    if not new_email or User.objects.filter(email__iexact=new_email).exclude(pk=request.user.pk).exists():
        messages.error(request, "Ese correo ya está registrado en otra cuenta.")
        return redirect('my_account')

    request.user.email = new_email
    request.user.save(update_fields=['email'])
    default_role = 'admin' if (request.user.is_superuser or request.user.is_staff) else 'cliente'
    profile, _ = UserProfile.objects.get_or_create(user=request.user, defaults={'role': default_role})
    profile.email_verified = True
    profile.save(update_fields=['email_verified'])
    messages.success(request, f"✓ Correo actualizado y verificado correctamente: {new_email}")
    return redirect('my_account')


def google_oauth_login(request):
    """Inicia flujo OAuth 2.0 con Google para acceso rápido de clientes/vecinos."""
    if not _is_client_auth_enabled():
        messages.info(request, "El acceso para clientes está pausado temporalmente por administración.")
        return redirect('explore_directory')
    oauth_cfg = get_google_oauth_config()
    if not oauth_cfg['module_enabled']:
        messages.info(request, "El acceso rápido con Google está pausado temporalmente por administración.")
        return redirect('explore_directory')
    if not oauth_cfg['has_credentials']:
        messages.error(
            request,
            "El acceso con Google aún no está configurado en el servidor (faltan credenciales OAuth)."
        )
        return redirect('explore_directory')

    state = secrets.token_urlsafe(24)
    request.session['google_oauth_state'] = state
    redirect_uri = oauth_cfg['redirect_uri'] or request.build_absolute_uri(
        reverse('google_oauth_callback')
    )

    params = urllib.parse.urlencode({
        'client_id': oauth_cfg['client_id'],
        'redirect_uri': redirect_uri,
        'response_type': 'code',
        'scope': 'openid email profile',
        'state': state,
        'prompt': 'select_account',
    })
    return redirect(f"https://accounts.google.com/o/oauth2/v2/auth?{params}")


def google_oauth_callback(request):
    """Recibe el callback OAuth de Google, crea/actualiza cliente y redirige a /explorar/."""
    expected_state = request.session.pop('google_oauth_state', None)
    returned_state = request.GET.get('state', '')
    code = request.GET.get('code', '')

    oauth_cfg = get_google_oauth_config()
    if not _is_client_auth_enabled() or not oauth_cfg['is_operational'] or request.GET.get('error') or not code or not expected_state or returned_state != expected_state:
        messages.error(request, "No se pudo completar el inicio de sesión con Google. Intenta nuevamente.")
        return redirect('explore_directory')

    client_id = oauth_cfg['client_id']
    client_secret = oauth_cfg['client_secret']
    redirect_uri = oauth_cfg['redirect_uri'] or request.build_absolute_uri(
        reverse('google_oauth_callback')
    )

    try:
        token_resp = requests.post(
            'https://oauth2.googleapis.com/token',
            data={
                'code': code,
                'client_id': client_id,
                'client_secret': client_secret,
                'redirect_uri': redirect_uri,
                'grant_type': 'authorization_code',
            },
            timeout=10,
        )
        token_resp.raise_for_status()
        access_token = token_resp.json().get('access_token')
        if not access_token:
            raise ValueError('missing_access_token')

        userinfo_resp = requests.get(
            'https://openidconnect.googleapis.com/v1/userinfo',
            headers={'Authorization': f'Bearer {access_token}'},
            timeout=10,
        )
        userinfo_resp.raise_for_status()
        info = userinfo_resp.json()
    except Exception:
        messages.error(request, "Hubo un problema al validar tu cuenta con Google. Intenta nuevamente.")
        return redirect('explore_directory')

    email = normalize_email(info.get('email') or '')
    if not email:
        messages.error(request, "Google no entregó un correo válido para iniciar sesión.")
        return redirect('explore_directory')
    if info.get('email_verified') is not True:
        messages.error(request, "Tu cuenta de Google debe tener el correo verificado para iniciar sesión.")
        return redirect('explore_directory')

    first_name = (info.get('given_name') or info.get('name') or '').strip()[:150]
    last_name = (info.get('family_name') or '').strip()[:150]

    with transaction.atomic():
        user = User.objects.filter(email__iexact=email).first()
        if user is not None:
            existing_prof = getattr(user, 'profile', None)
            is_privileged = (
                user.is_superuser
                or user.is_staff
                or (existing_prof and existing_prof.role in ('admin', 'comerciante'))
                or user.owned_businesses.exists()
            )
            if is_privileged:
                messages.warning(
                    request,
                    "Esta cuenta tiene privilegios administrativos o de locatario. Inicia sesión desde el portal de paneles."
                )
                return redirect('panel_login')
        else:
            base_username = re.sub(r'[^a-zA-Z0-9._-]', '', email.split('@')[0])[:30] or 'vecino'
            final_username = base_username
            idx = 1
            while User.objects.filter(username__iexact=final_username).exists():
                final_username = f"{base_username[:24]}_{idx}"
                idx += 1
            user = User.objects.create(
                username=final_username,
                email=email,
                first_name=first_name,
                last_name=last_name,
                is_active=True,
            )
            user.set_unusable_password()
            user.save(update_fields=['password'])

        profile, created = UserProfile.objects.get_or_create(
            user=user,
            defaults={
                'role': 'cliente',
                'email_verified': True,
            }
        )
        if not created and not profile.email_verified:
            profile.email_verified = True
            profile.save(update_fields=['email_verified'])

    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    messages.success(request, f"¡Bienvenido, {user.get_full_name() or user.username}!")
    return redirect('explore_directory')


def register_business(request):
    if request.user.is_authenticated and _user_can_access_panel(request.user):
        return redirect('owner_dashboard')

    existing_owner = request.user if request.user.is_authenticated else None
    owner_profile = getattr(existing_owner, 'profile', None) if existing_owner else None
    owner_rut_locked = bool(owner_profile and owner_profile.rut)
    owner_has_identity_doc = bool(owner_profile and owner_profile.identity_document)
    form_data = {
        'commune': '',
        'region': '',
        'address_validated': '0',
        'owner_full_name': existing_owner.get_full_name() if existing_owner else '',
        'owner_rut': owner_profile.rut if owner_profile else '',
        'phone': owner_profile.phone if owner_profile else '',
        'email': existing_owner.email if existing_owner else '',
    }
    promo_id_param = (request.GET.get('promo_id') or request.POST.get('promo_id') or '').strip()
    prefill_promo = None
    if promo_id_param.isdigit():
        prefill_promo = (
            Promotion.objects.filter(pk=int(promo_id_param), business__owner=request.user)
            .select_related('business', 'business__category', 'product')
            .first()
        )
    prefill_promo_url = (
        request.build_absolute_uri(f"{reverse('public_menu', args=[prefill_promo.business.slug])}?src=web&add_promo={prefill_promo.id}")
        if prefill_promo else ''
    )

    if request.method == 'POST':
        app_obj, errors, form_data = _process_application_submission(request, existing_owner=existing_owner)
        if errors:
            for err in errors:
                messages.error(request, err)
        else:
            if app_obj.email_verified:
                messages.success(
                    request,
                    f"Pre-registro enviado para '{app_obj.business_name}'. Quedó en revisión por administración antes de su alta definitiva."
                )
            else:
                messages.success(
                    request,
                    f"Pre-registro creado para '{app_obj.business_name}'. Te enviamos un enlace a {_mask_email(app_obj.email)} para confirmar tu correo antes de la revisión."
                )
            return redirect('register_business')

    my_applications = []
    if request.user.is_authenticated:
        app_filter = Q(existing_owner=request.user)
        if request.user.email:
            app_filter |= Q(email__iexact=request.user.email)
        my_applications = BusinessApplication.objects.filter(app_filter).order_by('-created_at')[:15]

    territories_regions, territories_map = get_all_territories_map()
    return render(request, 'registro.html', {
        'categories': BusinessCategory.objects.filter(is_active=True),
        'operation_types': OperationType.objects.filter(is_active=True),
        'form_data': form_data,
        'my_applications': my_applications,
        'owner_rut_locked': owner_rut_locked,
        'owner_has_identity_doc': owner_has_identity_doc,
        'territories_regions_json': _safe_json(territories_regions),
        'territories_map_json': _safe_json(territories_map),
    })


@login_required
@require_POST
def appeal_application(request, app_id):
    app_obj = get_object_or_404(BusinessApplication, pk=app_id)
    owns_by_user = app_obj.existing_owner_id == request.user.id
    owns_by_email = bool(request.user.email and app_obj.email.lower() == request.user.email.lower())
    if not owns_by_user and not owns_by_email and not request.user.is_superuser:
        return HttpResponseForbidden("No tienes permiso para apelar esta solicitud.")

    next_url = _safe_redirect_url(request, request.POST.get('next'), reverse('register_business'))
    appeal_msg = request.POST.get('appeal_message', '').strip()
    supporting_doc = request.FILES.get('supporting_document')
    if not appeal_msg and not supporting_doc:
        messages.error(request, "Escribe tus descargos o adjunta un nuevo documento para apelar.")
        return redirect(next_url)

    if appeal_msg:
        app_obj.appeal_message = appeal_msg
    if supporting_doc:
        f_err = _validate_uploaded_file(supporting_doc, _ALLOWED_DOC_EXTS, _ALLOWED_DOC_MIMES, max_mb=5, label='documento de respaldo')
        if f_err:
            messages.error(request, f_err)
            return redirect(next_url)
        app_obj.supporting_document = supporting_doc
    app_obj.appealed_at = timezone.now()
    app_obj.status = 'appealed'
    app_obj.save()
    messages.success(request, f"📩 Apelación y antecedentes enviados para '{app_obj.business_name}'. Administración lo revisará a la brevedad.")
    return redirect(next_url)


@login_required
@require_POST
def appeal_business_status(request):
    user_businesses = _get_user_businesses(request.user)
    biz_id = request.POST.get('business_id', '').strip()
    business = user_businesses.filter(pk=biz_id).first() if biz_id else None
    if not business:
        business, _ = _get_owner_business(request)
    next_url = _safe_redirect_url(request, request.POST.get('next'), reverse('owner_dashboard'))
    if not business:
        return redirect(next_url)

    appeal_msg = request.POST.get('appeal_message', '').strip()
    if not appeal_msg:
        messages.error(request, "Escribe el detalle de tu apelación o corrección realizada.")
        return redirect(next_url)

    business.appeal_pending = True
    business.appeal_message = appeal_msg
    business.appealed_at = timezone.now()
    update_fields = ['appeal_pending', 'appeal_message', 'appealed_at']
    if business.allow_appeal_upload and request.FILES.get('supporting_document'):
        f_err = _validate_uploaded_file(
            request.FILES['supporting_document'], _ALLOWED_DOC_EXTS, _ALLOWED_DOC_MIMES, max_mb=5, label='documento de respaldo'
        )
        if f_err:
            messages.error(request, f_err)
            return redirect(next_url)
        business.supporting_document = request.FILES['supporting_document']
        business.supporting_document_uploaded_at = timezone.now()
        update_fields.extend(['supporting_document', 'supporting_document_uploaded_at'])
    business.save(update_fields=update_fields)
    messages.success(request, f"📩 Apelación enviada para '{business.name}'. Quedó notificada a administración.")
    return redirect(next_url)


def verify_application_email(request, token):
    app_obj = BusinessApplication.objects.filter(email_verification_token=token).first()
    if not app_obj:
        messages.error(request, "El enlace de verificación no es válido o ya fue utilizado.")
        return redirect('register_business')

    app_obj.email_verified = True
    if app_obj.status == 'pending_email':
        app_obj.status = 'pending_review'
    app_obj.save(update_fields=['email_verified', 'status', 'updated_at'])
    messages.success(
        request,
        f"Correo verificado para '{app_obj.business_name}'. Tu pre-registro ahora está en revisión por administración."
    )
    return redirect('panel_login')


# ==============================================================================
# AUTENTICACIÓN CON TOKEN DE TURNO (CÓDIGO + ENLACE DIRECTO) Y LOGOUT
# ==============================================================================

def panel_login_view(request):
    if request.GET.get('reset') == '1':
        request.session.pop('pending_turn_user_id', None)
        request.session.pop('pending_turn_token_id', None)
        return redirect('panel_login')

    if request.user.is_authenticated:
        if _is_client_only_user(request.user):
            messages.info(
                request,
                "Tu cuenta es de cliente y aún no tiene un comercio ni rol de personal asociado. Te redirigimos al directorio."
            )
            return redirect('explore_directory')
        return redirect(_get_post_login_redirect_url(request.user))

    pending_user_id = request.session.get('pending_turn_user_id')
    if pending_user_id:
        pending_user = User.objects.filter(pk=pending_user_id).first()
        if pending_user:
            return render(request, 'login.html', {
                'pending_verification': True,
                'masked_email': _mask_email(pending_user.email),
            })

    promo_id_param = (request.GET.get('promo_id') or request.POST.get('promo_id') or '').strip()
    prefill_promo = None
    if promo_id_param.isdigit():
        prefill_promo = (
            Promotion.objects.filter(pk=int(promo_id_param), business__owner=request.user)
            .select_related('business', 'business__category', 'product')
            .first()
        )
    prefill_promo_url = (
        request.build_absolute_uri(f"{reverse('public_menu', args=[prefill_promo.business.slug])}?src=web&add_promo={prefill_promo.id}")
        if prefill_promo else ''
    )

    if request.method == 'POST':
        identifier = request.POST.get('username', '').strip()
        password = request.POST.get('password', '').strip()

        username_to_auth = identifier
        if '@' in identifier:
            matched = User.objects.filter(email__iexact=normalize_email(identifier)).first()
            if matched:
                username_to_auth = matched.username

        user = authenticate(request, username=username_to_auth, password=password)
        if user is None:
            messages.error(request, "Usuario/correo o contraseña incorrectos. Intenta nuevamente.")
            return render(request, 'login.html')

        if not user.is_active:
            messages.error(request, "Tu cuenta aún está pendiente de aprobación o inactiva en MarketCity.")
            return render(request, 'login.html')

        if _is_client_only_user(user):
            login(request, user)
            messages.info(
                request,
                "Tu cuenta es de cliente y aún no tiene un comercio ni rol de personal asociado. Te redirigimos al directorio."
            )
            return redirect('explore_directory')

        user_requires_token = not (hasattr(user, 'profile') and not user.profile.require_turn_token)
        if not _is_email_verification_enabled() or not user_requires_token:
            return _complete_turn_login(request, user, token_obj=None)

        token_obj = _issue_turn_login_token(request, user)
        request.session['pending_turn_user_id'] = user.id
        request.session['pending_turn_token_id'] = token_obj.id
        messages.info(
            request,
            f"Enviamos un código de 6 dígitos y un enlace directo a {_mask_email(user.email)} para validar tu turno."
        )
        return render(request, 'login.html', {
            'pending_verification': True,
            'masked_email': _mask_email(user.email),
        })

    return render(request, 'login.html')


@require_POST
def verify_turn_login_code(request):
    code = request.POST.get('code', '').strip()
    user_id = request.session.get('pending_turn_user_id')
    token_id = request.session.get('pending_turn_token_id')

    user = User.objects.filter(pk=user_id).first() if user_id else None
    token_obj = TurnLoginToken.objects.filter(pk=token_id, user=user).first() if (user and token_id) else None

    if not user or not token_obj:
        messages.error(request, "Tu sesión de verificación expiró. Inicia sesión nuevamente.")
        return redirect('panel_login')

    req_verif = _is_email_verification_enabled()
    if is_turn_token_valid(token_obj, submitted_code=code, require_verification=req_verif):
        return _complete_turn_login(request, user, token_obj=token_obj)

    token_obj.failed_attempts = (token_obj.failed_attempts or 0) + 1
    if token_obj.failed_attempts >= 5:
        token_obj.revoke()
        request.session.pop('pending_turn_user_id', None)
        request.session.pop('pending_turn_token_id', None)
        messages.error(request, "Superaste el límite de intentos. Vuelve a iniciar sesión para generar un nuevo código.")
        return redirect('panel_login')

    token_obj.save(update_fields=['failed_attempts'])
    messages.error(request, "El código ingresado no es válido o venció. Intenta nuevamente.")
    return render(request, 'login.html', {
        'pending_verification': True,
        'masked_email': _mask_email(user.email),
    })


def verify_turn_login_link(request, link_token):
    token_obj = TurnLoginToken.objects.select_related('user').filter(link_token=link_token).first()
    req_verif = _is_email_verification_enabled()

    if not token_obj or not is_turn_token_valid(token_obj, submitted_link_token=link_token, require_verification=req_verif):
        messages.error(request, "Este enlace de acceso ya no es válido porque se cerró sesión o expiró el turno.")
        return redirect('panel_login')

    if not token_obj.user.is_active:
        messages.error(request, "La cuenta asociada no se encuentra activa.")
        return redirect('panel_login')

    return _complete_turn_login(request, token_obj.user, token_obj=token_obj)


@require_POST
def user_logout(request):
    """REQ-10: Invalida el código y el enlace directo del turno al cerrar sesión."""
    active_token_id = request.session.get('active_turn_token_id')
    if active_token_id:
        tok = TurnLoginToken.objects.filter(pk=active_token_id).first()
        if tok:
            tok.revoke()
    if request.user.is_authenticated:
        TurnLoginToken.objects.filter(user=request.user, is_active=True, revoked_at__isnull=True).update(
            is_active=False,
            revoked_at=timezone.now()
        )
    logout(request)
    return redirect('explore_directory')


# ==============================================================================
# 2. PANEL OPERATIVO DEL LOCATARIO (MULTI-LOCAL + REQ-07B TRAZABILIDAD)
# ==============================================================================

@login_required
def owner_dashboard(request):
    if not _user_can_access_panel(request.user):
        waiter_biz = _get_waiter_business(request.user)
        if waiter_biz:
            return redirect('waiter_dashboard', slug=waiter_biz.slug)
        return HttpResponseForbidden("No tienes permisos de locatario asignados en MarketCity.")

    business, user_businesses = _get_owner_business(request)
    now_local = timezone.localtime(timezone.now())
    has_explicit_workspace_params = any(
        request.GET.get(k) for k in ('tab', 'business_id', 'order_status', 'order_day', 'prod_q', 'prod_cat', 'period')
    )
    show_hub = request.GET.get('vista') == 'locales' or not has_explicit_workspace_params

    business_cards = []
    global_views = 0
    global_orders = 0
    global_sales = 0
    for b in user_businesses:
        ev_today = b.analytics_events.filter(created_at__date=now_local.date())
        ord_today = b.orders.filter(created_at__date=now_local.date()).exclude(status='cancelled')
        v_cnt = ev_today.filter(event_type__in=['web_view', 'qr_scan']).count()
        o_cnt = ord_today.count()
        s_sum = ord_today.aggregate(total=Sum('total_amount'))['total'] or 0
        global_views += v_cnt
        global_orders += o_cnt
        global_sales += s_sum
        business_cards.append({
            'business': b,
            'live': b.live_status,
            'views_today': v_cnt,
            'orders_today': o_cnt,
            'sales_today': s_sum,
        })

    owner_profile = getattr(request.user, 'profile', None)
    owner_rut_locked = bool(owner_profile and owner_profile.rut)
    owner_has_identity_doc = bool(owner_profile and owner_profile.identity_document)
    territories_regions, territories_map = get_all_territories_map()

    if not business:
        my_app_filter = Q(existing_owner=request.user)
        if request.user.email:
            my_app_filter |= Q(email__iexact=request.user.email)
        my_applications = BusinessApplication.objects.filter(my_app_filter).order_by('-created_at')[:10]

        return render(request, 'panel_locatario.html', {
            'business': None,
            'user_businesses': user_businesses,
            'business_cards': business_cards,
            'show_hub': True,
            'global_owner_metrics': {
                'total_views': global_views,
                'total_orders': global_orders,
                'total_sales': global_sales,
            },
            'my_applications': my_applications,
            'all_categories': BusinessCategory.objects.filter(is_active=True),
        'active_kitchen_tickets_count': KitchenTicket.objects.filter(
            business=business, status__in=['pending', 'preparing', 'ready']
        ).count(),
        'stale_kitchen_tickets_count': KitchenTicket.objects.filter(
            business=business,
            status__in=['pending', 'preparing', 'ready'],
            created_at__lt=timezone.now() - timedelta(hours=24),
        ).count(),
        'open_cashier_orders_count': business.orders.filter(
            is_paid=False, table_closed=False
        ).exclude(status__in=['cancelled', 'awaiting_waiter']).count(),
            'all_operation_types': OperationType.objects.filter(is_active=True),
            'owner_rut_locked': owner_rut_locked,
            'owner_has_identity_doc': owner_has_identity_doc,
            'territories_regions_json': json.dumps(territories_regions),
            'territories_map_json': json.dumps(territories_map),
        })

    active_tab = request.GET.get('tab', 'operacion')
    prod_q = request.GET.get('prod_q', '').strip()
    prod_cat = request.GET.get('prod_cat', '').strip()
    products_qs = business.products.select_related('category').all().order_by('-is_star_item', 'name')
    if prod_q:
        products_qs = products_qs.filter(Q(name__icontains=prod_q) | Q(description__icontains=prod_q))
    if prod_cat.isdigit():
        products_qs = products_qs.filter(category_id=int(prod_cat))

    paginator = Paginator(products_qs, 15)
    products_page = paginator.get_page(request.GET.get('page', 1))

    promotions = business.promotions.select_related('product').prefetch_related('items__product').order_by('-id')

    reactivate_promo = None
    reactivate_id = request.GET.get('reactivate_promo', '').strip()
    if reactivate_id.isdigit():
        reactivate_promo = promotions.filter(pk=int(reactivate_id)).first()

    # REQ-07B: Filtros de Pedidos con Trazabilidad por Garzón y Autoservicio
    order_status = request.GET.get('order_status', 'all')
    order_day = request.GET.get('order_day', 'today')
    order_shift = request.GET.get('order_shift', 'all')
    order_channel = request.GET.get('order_channel', 'all')
    order_waiter = request.GET.get('order_waiter', 'all').strip()

    orders_qs = business.orders.select_related('waiter', 'waiter_staff').prefetch_related('items').all()
    if order_status != 'all':
        orders_qs = orders_qs.filter(status=order_status)

    if order_channel == 'local_table':
        orders_qs = orders_qs.filter(delivery_type='dine_in')
    elif order_channel == 'web_wa':
        orders_qs = orders_qs.exclude(delivery_type='dine_in')

    if order_waiter == 'none':
        orders_qs = orders_qs.filter(waiter__isnull=True, waiter_staff__isnull=True)
    elif order_waiter.isdigit():
        selected_staff = business.staff_members.filter(pk=int(order_waiter)).first()
        if selected_staff and selected_staff.user_id:
            orders_qs = orders_qs.filter(Q(waiter_staff_id=selected_staff.id) | Q(waiter_id=selected_staff.user_id))
        else:
            orders_qs = orders_qs.filter(waiter_staff_id=int(order_waiter))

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
    _expire_stale_qr_orders(business)
    qr_pending_orders = list(
        business.orders.filter(
            created_at__date=now_local.date(),
            status='awaiting_waiter',
            table_closed=False,
        ).order_by('created_at')
    )
    qr_exp_mins = max(1, int(getattr(business, 'qr_expiration_minutes', 20) or 20))
    for qpo in qr_pending_orders:
        qpo.qr_expires_at = qpo.created_at + timedelta(minutes=qr_exp_mins)
    qr_expired_orders = list(
        business.orders.filter(
            created_at__date=now_local.date(),
            status='qr_expired',
        ).order_by('-created_at')[:10]
    )
    staff_members = business.staff_members.select_related('user').order_by('username')
    can_use_live_gps = bool(business.operation_type and business.operation_type.is_dynamic_gps)
    isolated_staff_auth_active = _is_isolated_staff_auth_enabled(business=business)

    my_app_filter = Q(existing_owner=request.user)
    if request.user.email:
        my_app_filter |= Q(email__iexact=request.user.email)
    my_applications = BusinessApplication.objects.filter(my_app_filter).order_by('-created_at')[:10]

    active_kitchen_tickets_count = KitchenTicket.objects.filter(
        business=business, status__in=['pending', 'preparing', 'ready']
    ).count()
    stale_kitchen_tickets_count = KitchenTicket.objects.filter(
        business=business,
        status__in=['pending', 'preparing', 'ready'],
        created_at__lt=timezone.now() - timedelta(hours=24),
    ).count()
    open_cashier_orders_count = business.orders.filter(
        is_paid=False, table_closed=False
    ).exclude(status__in=['cancelled', 'awaiting_waiter']).count()

    return render(request, 'panel_locatario.html', {
        'active_kitchen_tickets_count': active_kitchen_tickets_count,
        'stale_kitchen_tickets_count': stale_kitchen_tickets_count,
        'open_cashier_orders_count': open_cashier_orders_count,
        'pos_terminal_token': business.ensure_pos_terminal_token(),
        'digital_screens': list(business.digital_screens.prefetch_related('playlist_items__linked_product', 'playlist_items__linked_promo').order_by('created_at')),
        'screen_quota_requests': list(business.screen_quota_requests.order_by('-created_at')[:5]),
        'business': business,
        'user_businesses': user_businesses,
        'business_cards': business_cards,
        'show_hub': show_hub,
        'global_owner_metrics': {
            'total_views': global_views,
            'total_orders': global_orders,
            'total_sales': global_sales,
        },
        'can_use_live_gps': can_use_live_gps,
        'active_tab': active_tab,
        'live_status': business.live_status,
        'default_close_time': default_close_dt.strftime('%H:%M'),
        'now_local_input': now_local.strftime('%Y-%m-%dT%H:%M'),
        'suggested_end_input': (now_local + timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M'),
        'schedules_by_day': schedules_by_day,
        'special_closures': business.special_closures.filter(date__gte=now_local.date()),
        'qr_pending_orders': qr_pending_orders,
        'qr_expired_orders': qr_expired_orders,
        'business_missions': list(business.missions.all().order_by('-created_at')),
        'business_coupons': list(business.issued_coupons.select_related('user', 'used_order').order_by('-created_at')[:30]),
        'product_categories': business.product_categories.all(),
        'products_page': products_page,
        'all_products': business.products.all().order_by('name'),
        'prod_q': prod_q,
        'prod_cat': prod_cat,
        'promotions': promotions,
        'reactivate_promo': reactivate_promo,
        'orders': orders_qs[:60],
        'order_status': order_status,
        'order_day': order_day,
        'order_shift': order_shift,
        'order_channel': order_channel,
        'order_waiter': order_waiter,
        'stats_period': stats_period,
        'metrics': metrics,
        'staff_members': staff_members,
        'isolated_staff_auth_enabled': isolated_staff_auth_active,
        'my_applications': my_applications,
        'all_categories': BusinessCategory.objects.filter(is_active=True),
        'active_kitchen_tickets_count': KitchenTicket.objects.filter(
            business=business, status__in=['pending', 'preparing', 'ready']
        ).count(),
        'stale_kitchen_tickets_count': KitchenTicket.objects.filter(
            business=business,
            status__in=['pending', 'preparing', 'ready'],
            created_at__lt=timezone.now() - timedelta(hours=24),
        ).count(),
        'open_cashier_orders_count': business.orders.filter(
            is_paid=False, table_closed=False
        ).exclude(status__in=['cancelled', 'awaiting_waiter']).count(),
        'all_operation_types': OperationType.objects.filter(is_active=True),
        'owner_rut_locked': owner_rut_locked,
        'owner_has_identity_doc': owner_has_identity_doc,
        'territories_regions_json': _safe_json(territories_regions),
        'territories_map_json': _safe_json(territories_map),
    })


@login_required
@require_POST
def register_additional_business(request):
    if not _user_can_access_panel(request.user):
        return HttpResponseForbidden("Acceso no autorizado.")
    app_obj, errors, _ = _process_application_submission(request, existing_owner=request.user)
    if errors:
        for err in errors:
            messages.error(request, err)
    else:
        messages.success(
            request,
            f"Solicitud para el nuevo local '{app_obj.business_name}' registrada para validación previa antes del alta."
        )
    return redirect('/panel/?vista=locales')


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
        if not business.is_approved or not business.is_active:
            messages.error(
                request,
                f"No puedes abrir '{business.name}' mientras esté pendiente de aprobación o pausado por administración."
            )
            return redirect('/panel/?tab=operacion')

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
    created_cat = None
    if name:
        if cat_id:
            ProductCategory.objects.filter(pk=cat_id, business=business).update(name=name, order=order)
            created_cat = ProductCategory.objects.filter(pk=cat_id, business=business).first()
        else:
            created_cat = ProductCategory.objects.create(business=business, name=name, order=order)

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        if not created_cat:
            return JsonResponse({'ok': False, 'error': 'Nombre de categoría inválido.'}, status=400)
        return JsonResponse({
            'ok': True,
            'category': {'id': created_cat.id, 'name': created_cat.name},
        })

    if created_cat:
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
    base_price = _safe_int(request.POST.get('base_price', 0) or 0, default=0)
    category_id = request.POST.get('category_id') or None
    new_category_name = request.POST.get('new_category_name', '').strip()
    is_available = request.POST.get('is_available') == 'on'
    is_star_item = request.POST.get('is_star_item') == 'on'
    prep_station = request.POST.get('prep_station', 'kitchen').strip()
    if prep_station not in ('kitchen', 'bar'):
        prep_station = 'kitchen'
    image_file = request.FILES.get('image')

    if not name:
        messages.error(request, "El nombre del producto es obligatorio.")
        return redirect('/panel/?tab=carta')

    category_obj = None
    if new_category_name:
        category_obj, _ = ProductCategory.objects.get_or_create(
            business=business,
            name=new_category_name
        )
    elif category_id:
        category_obj = get_object_or_404(ProductCategory, pk=category_id, business=business)

    if product_id:
        product = get_object_or_404(Product, pk=product_id, business=business)
    else:
        product = Product(business=business)

    product.name = name
    product.description = description
    product.base_price = max(0, base_price)
    product.category = category_obj
    product.is_available = is_available
    product.is_star_item = is_star_item
    product.prep_station = prep_station
    if image_file:
        f_err = _validate_uploaded_file(image_file, _ALLOWED_IMAGE_EXTS, _ALLOWED_IMAGE_MIMES, max_mb=5, label='imagen del producto')
        if f_err:
            messages.error(request, f_err)
            return redirect('/panel/?tab=carta')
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
def owner_pos_kitchen_maintenance(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')
    action = request.POST.get('action', '').strip()
    if action == 'clear_stale_tickets':
        cutoff = timezone.now() - timedelta(hours=24)
        updated = KitchenTicket.objects.filter(
            business=business,
            status__in=['pending', 'preparing', 'ready'],
            created_at__lt=cutoff,
        ).update(status='delivered', ready_at=timezone.now())
        messages.success(request, f"✓ Mantenimiento de cocina: {updated} ticket(s) antiguos (+24h) cerrados.")
    return redirect('/panel/?tab=pedidos')


@login_required
@require_POST
def owner_save_pos_settings(request):
    """Guarda parámetros operativos y vistas de Garzones, Caja POS, Cocina, Barra, Pantalla e Impresión."""
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')
    next_url = _safe_redirect_url(request, request.POST.get('next'), '/panel/?tab=pedidos')

    business.allow_waiter_checkout = request.POST.get('allow_waiter_checkout') == 'on'

    def _clamp_int(key, default, lo, hi):
        raw = request.POST.get(key, '').strip()
        if raw.isdigit():
            return max(lo, min(hi, int(raw)))
        return default

    business.pos_default_tip_pct = _clamp_int('pos_default_tip_pct', business.pos_default_tip_pct or 10, 0, 30)
    business.pos_allow_quick_sale = request.POST.get('pos_allow_quick_sale') == 'on'
    business.pos_allow_void_order = request.POST.get('pos_allow_void_order') == 'on'

    business.kds_warning_minutes = _clamp_int('kds_warning_minutes', business.kds_warning_minutes or 10, 1, 120)
    business.kds_danger_minutes = _clamp_int('kds_danger_minutes', business.kds_danger_minutes or 20, 2, 180)
    if business.kds_danger_minutes <= business.kds_warning_minutes:
        business.kds_danger_minutes = business.kds_warning_minutes + 5
    business.kds_ready_limit = _clamp_int('kds_ready_limit', business.kds_ready_limit or 12, 4, 50)

    business.display_refresh_seconds = _clamp_int('display_refresh_seconds', business.display_refresh_seconds or 8, 3, 60)
    business.display_show_customer_name = request.POST.get('display_show_customer_name') == 'on'
    business.display_sound_enabled = request.POST.get('display_sound_enabled') == 'on'

    paper = request.POST.get('printer_paper_width', '80mm').strip()
    if paper in ('80mm', '58mm'):
        business.printer_paper_width = paper
    business.printer_auto_print_kitchen = request.POST.get('printer_auto_print_kitchen') == 'on'
    business.printer_auto_print_bar = request.POST.get('printer_auto_print_bar') == 'on'
    business.printer_header_note = request.POST.get('printer_header_note', '').strip()[:120]

    business.qr_expiration_minutes = _clamp_int('qr_expiration_minutes', business.qr_expiration_minutes or 20, 1, 120)

    bar_mode = request.POST.get('bar_mode', '').strip()
    if bar_mode in ('station', 'expediter', 'both'):
        business.bar_mode = bar_mode

    business.save(update_fields=[
        'allow_waiter_checkout',
        'pos_default_tip_pct',
        'pos_allow_quick_sale',
        'pos_allow_void_order',
        'kds_warning_minutes',
        'kds_danger_minutes',
        'kds_ready_limit',
        'display_refresh_seconds',
        'display_show_customer_name',
        'display_sound_enabled',
        'printer_paper_width',
        'printer_auto_print_kitchen',
        'printer_auto_print_bar',
        'printer_header_note',
        'qr_expiration_minutes',
        'bar_mode',
    ])
    messages.success(request, "✓ Parámetros operativos de POS, Cocina, Barra, Pantalla e Impresión guardados.")
    return redirect(next_url)


@login_required
@require_POST
def owner_regenerate_terminal_token(request):
    """Regenera el enlace de Terminal Compartido (revoca pantallas abiertas con el enlace anterior)."""
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')
    next_url = _safe_redirect_url(request, request.POST.get('next'), '/panel/?tab=pedidos')
    business.ensure_pos_terminal_token(force=True)
    messages.success(request, "✓ Enlace de Terminal Compartido regenerado. Los accesos anteriores fueron revocados.")
    return redirect(next_url)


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
    channel = request.POST.get('channel', 'all').strip()
    if channel not in dict(Promotion.CHANNEL_CHOICES):
        channel = 'all'

    product_id = request.POST.get('product_id') or None
    extra_product_ids = [int(pid) for pid in request.POST.getlist('extra_products') if str(pid).isdigit()]

    if not product_id and extra_product_ids:
        product_id = extra_product_ids[0]

    original_price = int(round(float(request.POST.get('original_price', 0) or 0)))
    discount_pct = int(round(float(request.POST.get('discount_pct', 0) or 0)))
    promo_price = int(round(float(request.POST.get('promo_price', 0) or 0)))
    calc_mode = request.POST.get('calc_mode', '').strip()

    if original_price > 0:
        if calc_mode == 'by_pct' and discount_pct > 0:
            pct = min(max(discount_pct, 0), 100)
            discount_pct = pct
            promo_price = max(0, round_half_up_int(original_price * (100 - pct), 100))
        elif calc_mode == 'by_price' and 0 < promo_price < original_price:
            saved = original_price - promo_price
            discount_pct = min(100, max(0, round_half_up_int(saved * 100, original_price)))
        elif discount_pct > 0 and promo_price == 0:
            pct = min(max(discount_pct, 0), 100)
            discount_pct = pct
            promo_price = max(0, round_half_up_int(original_price * (100 - pct), 100))
        elif 0 < promo_price < original_price and discount_pct == 0:
            saved = original_price - promo_price
            discount_pct = min(100, max(0, round_half_up_int(saved * 100, original_price)))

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

    promo_product = get_object_or_404(Product, pk=product_id, business=business) if product_id else None

    promo.title = title
    promo.description = description
    promo.promo_type = promo_type
    promo.channel = channel
    promo.product = promo_product
    promo.original_price = max(0, original_price)
    promo.discount_pct = min(100, max(0, discount_pct))
    promo.promo_price = max(0, promo_price)
    promo.stock_limit = stock_limit
    promo.valid_from = dt_from or now_local
    promo.valid_until = dt_until or (now_local + timedelta(hours=3))
    promo.is_active = True
    promo_img = request.FILES.get('image')
    if promo_img:
        f_err = _validate_uploaded_file(promo_img, _ALLOWED_IMAGE_EXTS, _ALLOWED_IMAGE_MIMES, max_mb=5, label='imagen de la promoción')
        if f_err:
            messages.error(request, f_err)
            return redirect('/panel/?tab=promos')
        promo.image = promo_img
    promo.save()

    promo.items.all().delete()
    for pid in extra_product_ids:
        prod_obj = business.products.filter(pk=pid).first()
        if prod_obj:
            PromotionItem.objects.create(promotion=promo, product=prod_obj, quantity=1)

    messages.success(request, f"⚡ Promoción '{promo.title}' activada.")
    if request.POST.get('promote_to_ads') == 'on':
        return redirect(f"{reverse('ad_studio')}?promo_id={promo.id}")
    return redirect('/panel/?tab=promos')


@login_required
@require_POST
def toggle_promotion(request, promo_id):
    business, _ = _get_owner_business(request)
    if business:
        promo = get_object_or_404(Promotion, pk=promo_id, business=business)
        if not promo.is_active and promo.is_expired:
            messages.info(
                request,
                f"La promoción '{promo.title}' venció. Define la nueva fecha y hora de término para reactivarla."
            )
            return redirect(f"/panel/?tab=promos&reactivate_promo={promo.id}")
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

    raw_wa = request.POST.get('phone_whatsapp', '').strip()
    if raw_wa:
        try:
            business.phone_whatsapp = validate_chile_phone(raw_wa)
        except ValidationError as exc:
            messages.error(request, f"WhatsApp pedidos: {exc.message}")
            return redirect('/panel/?tab=mas')
    else:
        business.phone_whatsapp = ''

    raw_cphone = request.POST.get('contact_phone', '').strip()
    if raw_cphone:
        try:
            business.contact_phone = validate_chile_phone(raw_cphone)
        except ValidationError as exc:
            messages.error(request, f"Teléfono de contacto del local: {exc.message}")
            return redirect('/panel/?tab=mas')
    else:
        business.contact_phone = ''

    business.show_contact_phone = request.POST.get('show_contact_phone') == 'on'
    raw_cemail = request.POST.get('contact_email', '').strip()
    if raw_cemail:
        try:
            business.contact_email = validate_valid_email(raw_cemail)
        except ValidationError as exc:
            messages.error(request, f"Correo del local: {exc.message}")
            return redirect('/panel/?tab=mas')
    else:
        business.contact_email = ''
    business.show_contact_email = request.POST.get('show_contact_email') == 'on'

    business.website = request.POST.get('website', '').strip()
    business.google_reviews_url = request.POST.get('google_reviews_url', '').strip()
    business.google_place_id = request.POST.get('google_place_id', '').strip()[:120]
    raw_g_rating = (request.POST.get('google_rating') or '').strip().replace(',', '.')
    if raw_g_rating:
        try:
            g_val = round(float(raw_g_rating), 1)
            if 1.0 <= g_val <= 5.0:
                business.google_rating = g_val
        except ValueError:
            pass
    else:
        business.google_rating = None
    business.google_reviews_count = max(0, _safe_int(request.POST.get('google_reviews_count', 0) or 0, default=0))

    if business.google_place_id:
        api_key = (PlatformSettings.get_solo().google_places_api_key or '').strip()
        if api_key:
            try:
                resp = requests.get(
                    'https://maps.googleapis.com/maps/api/place/details/json',
                    params={
                        'place_id': business.google_place_id,
                        'fields': 'rating,user_ratings_total,url',
                        'key': api_key,
                    },
                    timeout=5,
                )
                p_data = resp.json().get('result') or {}
                if p_data.get('rating') is not None:
                    business.google_rating = round(float(p_data['rating']), 1)
                if p_data.get('user_ratings_total') is not None:
                    business.google_reviews_count = int(p_data['user_ratings_total'])
                if not business.google_reviews_url and p_data.get('url'):
                    business.google_reviews_url = p_data['url']
                business.google_reviews_synced_at = timezone.now()
            except Exception:
                pass

    business.address = request.POST.get('address', '').strip()
    business.commune = request.POST.get('commune', business.commune).strip()
    business.location_reference = request.POST.get('location_reference', '').strip()

    cat_id = request.POST.get('category_id')
    if cat_id and cat_id.isdigit():
        business.category_id = int(cat_id)

    op_id = request.POST.get('operation_type_id')
    if op_id and op_id.isdigit():
        business.operation_type_id = int(op_id)

    business.table_count = max(0, int(request.POST.get('table_count', 0) or 0))
    req_auto_qr = request.POST.get('table_qr_auto_register') == 'on'
    req_table_orders = request.POST.get('show_table_orders') == 'on'
    if business.table_count <= 0:
        business.table_qr_auto_register = False
        business.show_table_orders = False
        if req_auto_qr or req_table_orders:
            messages.warning(
                request,
                "Debes registrar al menos 1 mesa en 'Cantidad de Mesas' para habilitar pedidos en mesa o auto-identificación QR."
            )
    else:
        business.table_qr_auto_register = req_auto_qr
        if business.can_use_table_orders:
            business.show_table_orders = req_table_orders
    business.enable_kitchen_module = request.POST.get('enable_kitchen_module') == 'on'
    business.enable_bar_module = request.POST.get('enable_bar_module') == 'on'
    bar_mode = request.POST.get('bar_mode', 'both').strip()
    if bar_mode in ('station', 'expediter', 'both'):
        business.bar_mode = bar_mode
    business.enable_qr_table_orders = request.POST.get('enable_qr_table_orders') == 'on'
    business.qr_expiration_minutes = max(1, min(120, _safe_int(request.POST.get('qr_expiration_minutes', 20) or 20, default=20)))
    business.enable_cashier_module = request.POST.get('enable_cashier_module') == 'on'
    business.enable_loyalty_module = request.POST.get('enable_loyalty_module') == 'on'
    business.enable_stories_module = request.POST.get('enable_stories_module') == 'on'
    business.enable_digital_screens_module = request.POST.get('enable_digital_screens_module') == 'on'
    business.accepts_dine_in = request.POST.get('accepts_dine_in') == 'on'
    business.accepts_pickup = request.POST.get('accepts_pickup') == 'on'
    business.accepts_delivery = request.POST.get('accepts_delivery') == 'on'
    business.uber_eats_url = request.POST.get('uber_eats_url', '').strip()
    business.pedidosya_url = request.POST.get('pedidosya_url', '').strip()

    business.accepts_cash = request.POST.get('accepts_cash') == 'on'
    business.accepts_transfer = request.POST.get('accepts_transfer') == 'on'
    business.accepts_card = request.POST.get('accepts_card') == 'on'
    business.web_accepts_cash = request.POST.get('web_accepts_cash') == 'on'
    business.web_accepts_transfer = request.POST.get('web_accepts_transfer') == 'on'
    business.web_accepts_card = request.POST.get('web_accepts_card') == 'on'
    business.web_payment_link_url = request.POST.get('web_payment_link_url', '').strip()
    business.web_payment_link_label = request.POST.get('web_payment_link_label', '').strip() or 'Pagar en línea'
    business.wa_accepts_cash = request.POST.get('wa_accepts_cash') == 'on'
    business.wa_accepts_transfer = request.POST.get('wa_accepts_transfer') == 'on'
    business.wa_accepts_card = request.POST.get('wa_accepts_card') == 'on'
    business.bank_details = request.POST.get('bank_details', '').strip()

    if business.can_use_catalog:
        business.show_catalog = request.POST.get('show_catalog') == 'on'
    if business.can_use_prices:
        business.show_prices = request.POST.get('show_prices') == 'on'
    if business.can_use_promos:
        business.show_promos = request.POST.get('show_promos') == 'on'
    if business.can_use_orders:
        business.show_orders = request.POST.get('show_orders') == 'on'
        business.show_web_orders = request.POST.get('show_web_orders') == 'on'
        business.show_whatsapp_orders = request.POST.get('show_whatsapp_orders') == 'on'
    if business.can_use_waiter_panel:
        business.show_waiter_panel = request.POST.get('show_waiter_panel') == 'on'

    for file_key, exts, mimes, label in (
        ('logo', _ALLOWED_IMAGE_EXTS, _ALLOWED_IMAGE_MIMES, 'logo'),
        ('cover_photo', _ALLOWED_IMAGE_EXTS, _ALLOWED_IMAGE_MIMES, 'foto de portada'),
        ('supporting_document', _ALLOWED_DOC_EXTS, _ALLOWED_DOC_MIMES, 'documento de respaldo'),
    ):
        f_err = _validate_uploaded_file(request.FILES.get(file_key), exts, mimes, max_mb=5, label=label)
        if f_err:
            messages.error(request, f_err)
            return redirect('/panel/?tab=mas')

    if request.FILES.get('logo'):
        business.logo = request.FILES['logo']
    if request.FILES.get('cover_photo'):
        business.cover_photo = request.FILES['cover_photo']
    if request.FILES.get('supporting_document'):
        business.supporting_document = request.FILES['supporting_document']
        business.supporting_document_uploaded_at = timezone.now()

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
            if order.order_channel == 'whatsapp' and new_status == 'preparing' and not order.whatsapp_confirmed:
                messages.error(
                    request,
                    f"El pedido {order.short_code} es de WhatsApp: confirma primero por WhatsApp y valida el pago antes de pasarlo a cocina/preparación."
                )
                return redirect('/panel/?tab=pedidos')
            now = timezone.now()
            update_fields = ['status']
            if new_status == 'preparing' and not order.preparing_started_at:
                order.preparing_started_at = now
                update_fields.append('preparing_started_at')
            if new_status == 'ready':
                order.delivered_at = now
                update_fields.append('delivered_at')
            order.status = new_status
            order.save(update_fields=update_fields)
    return redirect('/panel/?tab=pedidos')


@login_required
@require_POST
def confirm_order_whatsapp(request, order_id):
    business, _ = _get_owner_business(request)
    if business:
        order = get_object_or_404(Order, pk=order_id, business=business)
        order.whatsapp_confirmed = True
        update_fields = ['whatsapp_confirmed']
        if request.POST.get('mark_paid') == '1':
            order.is_paid = True
            update_fields.append('is_paid')
        order.save(update_fields=update_fields)
        messages.success(request, f"✓ Pedido {order.short_code} confirmado por WhatsApp. Ya puedes pasarlo a preparación.")
    return redirect('/panel/?tab=pedidos')


@login_required
@require_POST
def toggle_order_paid(request, order_id):
    business, _ = _get_owner_business(request)
    if business:
        order = get_object_or_404(Order, pk=order_id, business=business)
        was_paid = order.is_paid
        order.is_paid = not order.is_paid
        order.save(update_fields=['is_paid'])
        if not was_paid and order.is_paid:
            _process_loyalty_on_paid_order(order)
    return redirect('/panel/?tab=pedidos')


def _process_loyalty_on_paid_order(order):
    """Evalúa misiones activas (compras, categoría o producto) cuando una orden pagada tiene usuario."""
    if not order.is_paid or not order.customer_user_id:
        return []
    business = order.business
    if not business.is_loyalty_enabled:
        return []
    issued = []
    now = timezone.now()
    items = list(order.items.select_related('product', 'product__category').all())
    active_missions_qs = business.missions.filter(
        Q(is_active=True),
        Q(starts_at__isnull=True) | Q(starts_at__lte=now),
        Q(expires_at__isnull=True) | Q(expires_at__gt=now),
    )
    for mission in active_missions_qs:
        eligible_items = [it for it in items if not (mission.non_stackable and it.promotion_id)]
        increment = 0
        if mission.condition_type == 'category' and mission.target_category_id:
            for it in eligible_items:
                if it.product and (
                    it.product.category_id == mission.target_category_id
                    or (it.product.category and it.product.category.parent_id == mission.target_category_id)
                ):
                    increment += it.quantity
        elif mission.condition_type == 'product' and mission.target_product_id:
            for it in eligible_items:
                if it.product_id == mission.target_product_id:
                    increment += it.quantity
        else:
            eligible_total = sum(it.subtotal for it in eligible_items) if mission.non_stackable else order.total_amount
            if eligible_total >= mission.min_amount_per_purchase and (not mission.non_stackable or eligible_items):
                increment = 1

        if increment <= 0:
            continue

        prog, _ = CustomerMissionProgress.objects.get_or_create(
            user=order.customer_user,
            mission=mission,
        )
        if mission.max_completions_per_user and prog.completed_count >= mission.max_completions_per_user:
            continue
        prog.current_count += increment
        target = max(1, mission.target_purchases)
        while prog.current_count >= target:
            if mission.max_completions_per_user and prog.completed_count >= mission.max_completions_per_user:
                prog.current_count = 0
                break
            prog.current_count -= target
            prog.completed_count += 1
            coupon = CustomerCoupon.objects.create(
                user=order.customer_user,
                business=business,
                mission=mission,
                title=mission.title,
                discount_type=mission.reward_type,
                discount_value=mission.reward_value,
                reward_product=mission.reward_product,
                required_product=mission.required_product,
                required_category=mission.required_category,
                min_redeem_amount=mission.min_redeem_amount,
                redeem_channel=mission.redeem_channel,
                non_stackable=mission.non_stackable,
                expires_at=now + timedelta(days=max(1, mission.valid_days or 30)),
            )
            issued.append(coupon)
        prog.save(update_fields=['current_count', 'completed_count', 'updated_at'])
    return issued


def _redeem_coupon_for_order(business, coupon_code, base_amount, channel='local', user=None, order_items=None):
    """Valida y calcula descuento/regalo de un CustomerCoupon con bloqueo atómico."""
    code = (coupon_code or '').strip().upper()
    if not code:
        return None, 0, ''
    if not business.is_loyalty_enabled:
        return None, 0, "El módulo de cupones está desactivado en este local."
    coupon = CustomerCoupon.objects.select_for_update().select_related(
        'reward_product', 'required_product', 'required_category'
    ).filter(code__iexact=code, business=business).first()
    if not coupon:
        return None, 0, f"El cupón '{code}' no existe para este comercio."
    if coupon.is_used:
        return None, 0, f"El cupón '{code}' ya fue utilizado y está bloqueado."
    if coupon.expires_at and coupon.expires_at <= timezone.now():
        return None, 0, f"El cupón '{code}' se encuentra vencido."
    if coupon.redeem_channel not in ('both', channel):
        return None, 0, f"El cupón '{code}' es válido solo para: {coupon.get_redeem_channel_display()}."
    if user is not None and coupon.user_id != user.id:
        return None, 0, "Este cupón pertenece a otro usuario."
    if coupon.min_redeem_amount and base_amount < coupon.min_redeem_amount:
        return None, 0, f"El cupón '{code}' requiere una compra mínima de ${coupon.min_redeem_amount:,}.".replace(',', '.')

    items_list = list(order_items or [])
    if coupon.non_stackable and any(it.promotion_id for it in items_list):
        return None, 0, f"El cupón '{code}' no es acumulable con productos en oferta o promoción."
    if coupon.required_product_id:
        has_req_prod = any(it.product_id == coupon.required_product_id for it in items_list)
        if not has_req_prod:
            return None, 0, f"Para usar '{code}' debes llevar: {coupon.required_product.name}."
    if coupon.required_category_id:
        has_req_cat = any(
            it.product and (
                it.product.category_id == coupon.required_category_id
                or (it.product.category and it.product.category.parent_id == coupon.required_category_id)
            )
            for it in items_list
        )
        if not has_req_cat:
            return None, 0, f"Para usar '{code}' debes llevar un producto de: {coupon.required_category.name}."

    if coupon.discount_type == 'free_product' and coupon.reward_product:
        in_cart = next((it for it in items_list if it.product_id == coupon.reward_product_id), None)
        if in_cart:
            disc = min(base_amount, in_cart.unit_price)
        else:
            disc = 0
        return coupon, max(0, disc), ''
    elif coupon.discount_type == 'percent':
        disc = round_half_up_int(base_amount * min(100, coupon.discount_value), 100)
    else:
        disc = min(base_amount, coupon.discount_value)
    return coupon, max(0, disc), ''


@login_required
@require_POST
def toggle_business_coupon_block(request, coupon_id):
    business, _ = _get_owner_business(request)
    if business:
        cp = get_object_or_404(CustomerCoupon, pk=coupon_id, business=business)
        if not cp.is_used:
            cp.is_used = True
            cp.used_at = timezone.now()
            cp.save(update_fields=['is_used', 'used_at'])
            messages.info(request, f"Cupón {cp.code} bloqueado manualmente.")
    return redirect('/panel/?tab=operacion')


@login_required
@require_POST
def toggle_follow_business(request, slug):
    business = get_object_or_404(Business, slug=slug, is_active=True)
    if not business.is_loyalty_enabled:
        messages.info(request, "Este comercio no tiene habilitado el módulo de seguidores.")
        return redirect('business_profile', slug=business.slug)
    existing = BusinessFollower.objects.filter(user=request.user, business=business).first()
    if existing:
        existing.delete()
        messages.info(request, f"Dejaste de seguir a {business.name}.")
    else:
        BusinessFollower.objects.create(user=request.user, business=business)
        messages.success(request, f"Ahora sigues a {business.name}.")
    next_url = _safe_redirect_url(request, request.POST.get('next'), '')
    return redirect(next_url or reverse('business_profile', kwargs={'slug': business.slug}))


@login_required
@require_POST
def save_business_mission(request):
    business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')
    title = request.POST.get('title', '').strip()[:120]
    if not title:
        messages.error(request, "El título de la misión es obligatorio.")
        return redirect('/panel/?tab=operacion')
    condition_type = request.POST.get('condition_type', 'any_order').strip()
    if condition_type not in ('any_order', 'category', 'product'):
        condition_type = 'any_order'
    t_cat_id = request.POST.get('target_category_id') or None
    t_prod_id = request.POST.get('target_product_id') or None
    target_category = ProductCategory.objects.filter(pk=t_cat_id, business=business).first() if t_cat_id else None
    target_product = Product.objects.filter(pk=t_prod_id, business=business).first() if t_prod_id else None

    target_purchases = max(1, min(50, _safe_int(request.POST.get('target_purchases', 3) or 3, default=3)))
    min_amount = max(0, _safe_int(request.POST.get('min_amount_per_purchase', 0) or 0, default=0))
    reward_type = request.POST.get('reward_type', 'fixed').strip()
    if reward_type not in ('fixed', 'percent', 'free_product'):
        reward_type = 'fixed'
    reward_value = max(0, _safe_int(request.POST.get('reward_value', 1000) or 1000, default=1000))
    if reward_type == 'percent':
        reward_value = min(100, max(1, reward_value))
    r_prod_id = request.POST.get('reward_product_id') or None
    reward_product = Product.objects.filter(pk=r_prod_id, business=business).first() if r_prod_id else None

    req_prod_id = request.POST.get('required_product_id') or None
    req_cat_id = request.POST.get('required_category_id') or None
    required_product = Product.objects.filter(pk=req_prod_id, business=business).first() if req_prod_id else None
    required_category = ProductCategory.objects.filter(pk=req_cat_id, business=business).first() if req_cat_id else None
    min_redeem_amount = max(0, _safe_int(request.POST.get('min_redeem_amount', 0) or 0, default=0))

    redeem_channel = request.POST.get('redeem_channel', 'both').strip()
    if redeem_channel not in ('both', 'web', 'local'):
        redeem_channel = 'both'
    valid_days = max(1, min(365, _safe_int(request.POST.get('valid_days', 30) or 30, default=30)))

    now = timezone.now()
    validity_preset = request.POST.get('validity_preset', '').strip()
    starts_at = None
    expires_at = None
    if validity_preset == 'week':
        starts_at = now
        expires_at = now + timedelta(days=7)
    elif validity_preset == 'month':
        starts_at = now
        expires_at = now + timedelta(days=30)
    elif validity_preset == 'custom':
        raw_start = request.POST.get('starts_at', '').strip()
        raw_end = request.POST.get('expires_at', '').strip()
        if raw_start:
            dt_s = parse_datetime(raw_start)
            if dt_s is not None:
                starts_at = timezone.make_aware(dt_s, timezone.get_current_timezone()) if timezone.is_naive(dt_s) else dt_s
        if raw_end:
            dt_e = parse_datetime(raw_end)
            if dt_e is not None:
                expires_at = timezone.make_aware(dt_e, timezone.get_current_timezone()) if timezone.is_naive(dt_e) else dt_e
        if starts_at and expires_at and expires_at <= starts_at:
            messages.error(request, "La fecha de expiración de la misión debe ser posterior al inicio.")
            return redirect('/panel/?tab=operacion')

    max_completions_per_user = max(0, min(100, _safe_int(request.POST.get('max_completions_per_user', 0) or 0, default=0)))
    non_stackable = request.POST.get('non_stackable') == 'on'

    BusinessMission.objects.create(
        business=business,
        title=title,
        description=request.POST.get('description', '').strip()[:220],
        condition_type=condition_type,
        target_category=target_category,
        target_product=target_product,
        target_purchases=target_purchases,
        min_amount_per_purchase=min_amount,
        reward_type=reward_type,
        reward_value=reward_value,
        reward_product=reward_product,
        required_product=required_product,
        required_category=required_category,
        min_redeem_amount=min_redeem_amount,
        redeem_channel=redeem_channel,
        valid_days=valid_days,
        starts_at=starts_at,
        expires_at=expires_at,
        max_completions_per_user=max_completions_per_user,
        non_stackable=non_stackable,
        is_active=True,
    )
    messages.success(request, f"Misión '{title}' creada correctamente.")
    return redirect('/panel/?tab=operacion')


@login_required
@require_POST
def toggle_business_mission(request, mission_id):
    business, _ = _get_owner_business(request)
    if business:
        m = get_object_or_404(BusinessMission, pk=mission_id, business=business)
        m.is_active = not m.is_active
        m.save(update_fields=['is_active'])
    return redirect('/panel/?tab=operacion')


@login_required
@require_POST
def delete_business_mission(request, mission_id):
    business, _ = _get_owner_business(request)
    if business:
        m = get_object_or_404(BusinessMission, pk=mission_id, business=business)
        m.delete()
    return redirect('/panel/?tab=operacion')


@login_required
def printable_qr_view(request):
    user_businesses = _get_user_businesses(request.user)
    biz_id = request.GET.get('business_id', '').strip()
    business = user_businesses.filter(pk=biz_id).first() if biz_id else None
    if not business:
        business, _ = _get_owner_business(request)
    if not business:
        return redirect('owner_dashboard')

    piece_type = request.GET.get('tipo', 'mesa')
    table_num = request.GET.get('mesa', '').strip()
    batch_count_raw = request.GET.get('cantidad_mesas', '').strip()

    base_menu_url = request.build_absolute_uri(f"/t/{business.slug}/carta/?src=qr")
    base_profile_url = request.build_absolute_uri(f"/t/{business.slug}/?src=qr")

    qr_cards = []
    batch_count = int(batch_count_raw) if batch_count_raw.isdigit() else 0

    if piece_type == 'mesa' and batch_count > 0:
        batch_count = min(batch_count, 100)
        for idx in range(1, batch_count + 1):
            label = f"Mesa {idx}"
            t_tok = _generate_table_qr_token(business, str(idx))
            t_url = f"{base_menu_url}&mesa={urllib.parse.quote(str(idx))}&k={t_tok}"
            q_api = (
                "https://api.qrserver.com/v1/create-qr-code/?"
                + urllib.parse.urlencode({'size': '420x420', 'data': t_url, 'margin': 10})
            )
            qr_cards.append({
                'table_label': label,
                'target_url': t_url,
                'qr_api_url': q_api,
            })
        target_url = qr_cards[0]['target_url']
        qr_api_url = qr_cards[0]['qr_api_url']
    else:
        if piece_type == 'personal':
            target_url = request.build_absolute_uri(reverse('staff_login', args=[business.slug]))
            table_num = 'Acceso Personal / Garzones'
        elif piece_type == 'mesa' and table_num:
            t_tok = _generate_table_qr_token(business, table_num)
            target_url = f"{base_menu_url}&mesa={urllib.parse.quote(table_num)}&k={t_tok}"
        elif piece_type == 'mesa':
            target_url = base_menu_url
        else:
            target_url = base_profile_url

        qr_api_url = (
            "https://api.qrserver.com/v1/create-qr-code/?"
            + urllib.parse.urlencode({'size': '420x420', 'data': target_url, 'margin': 10})
        )
        qr_cards.append({
            'table_label': table_num,
            'target_url': target_url,
            'qr_api_url': qr_api_url,
        })

    return render(request, 'qr_imprimible.html', {
        'business': business,
        'piece_type': piece_type,
        'table_num': table_num,
        'target_url': target_url,
        'qr_api_url': qr_api_url,
        'qr_cards': qr_cards,
        'is_batch': len(qr_cards) > 1,
    })


# ==============================================================================
# 2B. GESTIÓN DE PERSONAL Y PANEL AISLADO DE GARZONES (/garzones/)
# ==============================================================================

@login_required
@require_POST
def save_business_staff(request):
    user_businesses = _get_user_businesses(request.user)
    biz_id = request.POST.get('business_id', '').strip()
    business = user_businesses.filter(pk=biz_id).first() if biz_id else None
    if not business:
        business, _ = _get_owner_business(request)
    next_url = _safe_redirect_url(request, request.POST.get('next'), '/panel/?tab=mas')
    if not business:
        return redirect('owner_dashboard')

    if not _is_isolated_staff_auth_enabled(business=business):
        messages.error(request, "El módulo de personal y garzones aislados está pausado para este comercio.")
        return redirect(next_url)

    if not business.can_manage_pos_staff:
        messages.error(request, "Ningún módulo operativo POS (Garzones, Cocina, Barra o Caja) está habilitado para este comercio.")
        return redirect(next_url)

    username_raw = request.POST.get('username', '').strip()
    password = request.POST.get('password', '').strip()
    first_name = request.POST.get('first_name', '').strip()
    email_raw = request.POST.get('email', '').strip()
    selected_roles = [
        r.strip() for r in request.POST.getlist('staff_roles')
        if r.strip() in dict(BusinessStaff.STAFF_ROLE_CHOICES)
    ]
    if not selected_roles:
        fallback_role = request.POST.get('staff_role', 'waiter').strip()
        selected_roles = [fallback_role if fallback_role in dict(BusinessStaff.STAFF_ROLE_CHOICES) else 'waiter']
    staff_role = selected_roles[0]
    extra_roles = ','.join(selected_roles[1:])

    if not first_name:
        messages.error(request, "Debes ingresar el nombre completo del integrante.")
        return redirect(next_url)

    try:
        username = validate_chilean_rut(username_raw)
    except ValidationError as exc:
        messages.error(request, f"RUT de usuario inválido: {exc.message}")
        return redirect(next_url)

    is_platform_admin_rut = UserProfile.objects.filter(
        Q(rut__iexact=username) | Q(rut__iexact=format_rut(username))
    ).filter(Q(user__is_superuser=True) | Q(user__is_staff=True) | Q(role='admin')).exists()
    if is_platform_admin_rut:
        messages.error(
            request,
            "Por seguridad, no puedes registrar el RUT de un administrador de plataforma como personal operativo del local."
        )
        return redirect(next_url)

    try:
        normalized_email = validate_valid_email(email_raw)
    except ValidationError as exc:
        messages.error(request, exc.message)
        return redirect(next_url)

    def _is_strong_staff_pw(pw: str) -> bool:
        return len(pw) >= 8 and any(c.isalpha() for c in pw) and any(c.isdigit() for c in pw)

    existing_staff = BusinessStaff.objects.filter(business=business, username__iexact=username).first()
    if existing_staff is None:
        generated_pw = False
        if not password:
            password = f"{secrets.token_urlsafe(6)[:7]}{secrets.randbelow(90) + 10}"
            generated_pw = True
        elif not _is_strong_staff_pw(password):
            messages.error(
                request,
                "La contraseña debe tener al menos 8 caracteres, incluyendo letras y números (o déjala vacía para generarla automáticamente)."
            )
            return redirect(next_url)

        staff_obj = BusinessStaff.objects.create(
            business=business,
            username=username,
            password_hash=make_password(password),
            first_name=first_name,
            email=normalized_email,
            staff_role=staff_role,
            extra_roles=extra_roles,
            is_active=True,
        )
        login_url = request.build_absolute_uri(reverse('staff_login', args=[business.slug]))
        try:
            send_mail(
                subject=f"Acceso de personal en '{business.name}' · MarketCity",
                message=(
                    f"Hola {first_name},\n\n"
                    f"Fuiste registrado/a en el equipo de '{business.name}' con el rol: {staff_obj.roles_labels_display}.\n\n"
                    f"Tus credenciales de acceso son:\n"
                    f"- Usuario (RUT): {username}\n"
                    f"- Contraseña temporal: {password}\n"
                    f"- Enlace de ingreso: {login_url}\n\n"
                    f"Guarda este correo para iniciar tu turno."
                ),
                from_email=None,
                recipient_list=[normalized_email],
                fail_silently=True,
            )
        except Exception:
            pass
        pw_note = " (clave generada y enviada a su correo)" if generated_pw else " (credenciales enviadas a su correo)"
        messages.success(request, f"👤 Personal '{first_name}' ({username}) creado{pw_note}.")
    else:
        existing_staff.first_name = first_name or existing_staff.first_name
        existing_staff.email = normalized_email
        existing_staff.staff_role = staff_role
        existing_staff.extra_roles = extra_roles
        existing_staff.is_active = True
        if password:
            if not _is_strong_staff_pw(password):
                messages.error(request, "Si cambias la contraseña, debe tener al menos 8 caracteres con letras y números.")
                return redirect(next_url)
            existing_staff.password_hash = make_password(password)
        existing_staff.save()
        messages.success(request, f"👤 Datos de personal '{existing_staff.first_name}' ({existing_staff.username}) actualizados.")

    return redirect(next_url)


@login_required
@require_POST
def update_business_staff(request, staff_id):
    """Actualiza nombre, correo, clave opcional y múltiples roles de un integrante existente."""
    user_businesses = _get_user_businesses(request.user)
    biz_id = request.POST.get('business_id', '').strip()
    business = user_businesses.filter(pk=biz_id).first() if biz_id else None
    if not business:
        business, _ = _get_owner_business(request)
    next_url = _safe_redirect_url(request, request.POST.get('next'), '/panel/?tab=mas')
    if not business:
        return redirect('owner_dashboard')

    staff_obj = get_object_or_404(BusinessStaff, pk=staff_id, business=business)
    first_name = request.POST.get('first_name', '').strip()
    email_raw = request.POST.get('email', '').strip()
    password = request.POST.get('password', '').strip()
    selected_roles = [
        r.strip() for r in request.POST.getlist('staff_roles')
        if r.strip() in dict(BusinessStaff.STAFF_ROLE_CHOICES)
    ]
    if not selected_roles:
        messages.error(request, "Debes seleccionar al menos un rol para el integrante.")
        return redirect(next_url)

    if not first_name:
        messages.error(request, "Debes ingresar el nombre completo del integrante.")
        return redirect(next_url)

    try:
        normalized_email = validate_valid_email(email_raw)
    except ValidationError as exc:
        messages.error(request, exc.message)
        return redirect(next_url)

    staff_obj.first_name = first_name
    staff_obj.email = normalized_email
    staff_obj.staff_role = selected_roles[0]
    staff_obj.extra_roles = ','.join(selected_roles[1:])
    if password:
        if not (len(password) >= 8 and any(c.isalpha() for c in password) and any(c.isdigit() for c in password)):
            messages.error(request, "Si cambias la contraseña, debe tener al menos 8 caracteres con letras y números.")
            return redirect(next_url)
        staff_obj.password_hash = make_password(password)
    staff_obj.save()
    messages.success(request, f"✓ Personal '{staff_obj.first_name}' actualizado ({staff_obj.roles_labels_display}).")
    return redirect(next_url)


@login_required
@require_POST
def toggle_business_staff_email_token(request):
    user_businesses = _get_user_businesses(request.user)
    biz_id = request.POST.get('business_id', '').strip()
    business = user_businesses.filter(pk=biz_id).first() if biz_id else None
    if not business:
        business, _ = _get_owner_business(request)
    next_url = _safe_redirect_url(request, request.POST.get('next'), '/panel/?tab=mas')
    if business:
        business.require_staff_email_token = not business.require_staff_email_token
        business.save(update_fields=['require_staff_email_token'])
        business.staff_members.update(require_email_token=business.require_staff_email_token)
        estado = 'activada para todo el personal' if business.require_staff_email_token else 'desactivada para todo el personal (ingreso solo con RUT y clave)'
        messages.success(request, f"📧 Verificación por correo en '{business.name}' {estado}.")
    return redirect(next_url)


@login_required
@require_POST
def toggle_business_staff_user_email_token(request, staff_id):
    user_businesses = _get_user_businesses(request.user)
    biz_id = request.POST.get('business_id', '').strip()
    business = user_businesses.filter(pk=biz_id).first() if biz_id else None
    if not business:
        business, _ = _get_owner_business(request)
    next_url = _safe_redirect_url(request, request.POST.get('next'), '/panel/?tab=mas')
    if business:
        staff = get_object_or_404(BusinessStaff, pk=staff_id, business=business)
        staff.require_email_token = not staff.require_email_token
        staff.save(update_fields=['require_email_token'])
        estado = 'con token por correo' if staff.require_email_token else 'solo con RUT y clave (sin correo)'
        messages.success(request, f"👤 {staff.first_name or staff.username}: ingreso {estado}.")
    return redirect(next_url)


@login_required
@require_POST
def toggle_business_staff(request, staff_id):
    user_businesses = _get_user_businesses(request.user)
    biz_id = request.POST.get('business_id', '').strip()
    business = user_businesses.filter(pk=biz_id).first() if biz_id else None
    if not business:
        business, _ = _get_owner_business(request)
    next_url = _safe_redirect_url(request, request.POST.get('next'), '/panel/?tab=mas')
    if business:
        staff = get_object_or_404(BusinessStaff, pk=staff_id, business=business)
        staff.is_active = not staff.is_active
        staff.save(update_fields=['is_active'])
    return redirect(next_url)


@login_required
@require_POST
def delete_business_staff(request, staff_id):
    user_businesses = _get_user_businesses(request.user)
    biz_id = request.POST.get('business_id', '').strip()
    business = user_businesses.filter(pk=biz_id).first() if biz_id else None
    if not business:
        business, _ = _get_owner_business(request)
    next_url = _safe_redirect_url(request, request.POST.get('next'), '/panel/?tab=mas')
    if business:
        BusinessStaff.objects.filter(pk=staff_id, business=business).delete()
        messages.info(request, "Acceso de personal eliminado del local.")
    return redirect(next_url)


# ==============================================================================
# SESIÓN AISLADA DE PERSONAL / GARZONES POR COMERCIO (SIN TOCAR request.user)
# ==============================================================================

def _get_active_staff_for_business(request, business):
    staff_sessions = request.session.get('staff_sessions') or {}
    staff_id = staff_sessions.get(str(business.id))
    if not staff_id:
        return None
    return BusinessStaff.objects.filter(
        pk=staff_id,
        business=business,
        is_active=True,
    ).first()


def _complete_staff_login(request, business, staff, token_obj=None):
    if not request.session.session_key:
        request.session.save()

    staff_sessions = dict(request.session.get('staff_sessions') or {})
    staff_sessions[str(business.id)] = staff.id
    request.session['staff_sessions'] = staff_sessions

    if token_obj is not None:
        now = timezone.now()
        if not token_obj.verified_at:
            token_obj.verified_at = now
        token_obj.session_key = request.session.session_key or ''
        token_obj.is_active = True
        token_obj.save(update_fields=['verified_at', 'session_key', 'is_active'])

        staff_tokens = dict(request.session.get('staff_turn_tokens') or {})
        staff_tokens[str(business.id)] = token_obj.id
        request.session['staff_turn_tokens'] = staff_tokens

    pending_map = dict(request.session.get('pending_staff_login') or {})
    pending_map.pop(str(business.id), None)
    request.session['pending_staff_login'] = pending_map
    request.session.modified = True

    return redirect(_staff_home_url(business, staff))


def _staff_home_url(business, staff):
    """Redirige al panel correspondiente según el rol del funcionario."""
    if staff is not None:
        roles = staff.roles_list
        if 'cashier' in roles and 'waiter' not in roles and 'supervisor' not in roles:
            return reverse('cashier_dashboard', kwargs={'slug': business.slug})
        if 'kitchen' in roles and 'waiter' not in roles and 'supervisor' not in roles:
            return reverse('kitchen_dashboard', kwargs={'slug': business.slug})
        if 'bar' in roles and 'waiter' not in roles and 'supervisor' not in roles:
            return reverse('bar_dashboard', kwargs={'slug': business.slug})
    return reverse('waiter_dashboard', kwargs={'slug': business.slug})


def _clear_staff_session(request, business, staff=None):
    biz_key = str(business.id)
    staff_tokens = dict(request.session.get('staff_turn_tokens') or {})
    active_token_id = staff_tokens.pop(biz_key, None)
    if active_token_id:
        tok = TurnLoginToken.objects.filter(pk=active_token_id).first()
        if tok:
            tok.revoke()
    if staff is not None:
        TurnLoginToken.objects.filter(staff=staff, is_active=True, revoked_at__isnull=True).update(
            is_active=False,
            revoked_at=timezone.now(),
        )

    staff_sessions = dict(request.session.get('staff_sessions') or {})
    staff_sessions.pop(biz_key, None)
    request.session['staff_sessions'] = staff_sessions
    request.session['staff_turn_tokens'] = staff_tokens
    request.session.modified = True


TERMINAL_CAPABLE_VIEWS = {
    'kitchen_dashboard', 'kitchen_live_poll', 'kitchen_ticket_advance',
    'bar_dashboard', 'bar_live_poll', 'bar_ticket_advance',
    'order_display_screen', 'pos_print_ticket',
}


def staff_or_owner_required(view_func):
    """
    Decorador propio para vistas operativas POS (/t/<slug>/garzones|cocina|barra|caja|pantalla/...).
    Valida sesión independiente de BusinessStaff para ese comercio, permite al dueño/superuser
    entrar con su cuenta (o ?modo=admin), y habilita enlace de Terminal Compartido para KDS/Barra/Pantalla.
    """
    @wraps(view_func)
    def _wrapped(request, slug, *args, **kwargs):
        business = get_object_or_404(Business, slug=slug, is_active=True)
        terminal_param = (request.GET.get('terminal') or request.POST.get('terminal') or '').strip()
        is_shared_terminal = bool(
            terminal_param
            and business.pos_terminal_token
            and view_func.__name__ in TERMINAL_CAPABLE_VIEWS
            and terminal_param == business.pos_terminal_token
        )
        if not is_shared_terminal and not _is_isolated_staff_auth_enabled(business=business):
            messages.info(request, "El acceso operativo está pausado para este comercio.")
            return redirect('business_profile', slug=business.slug)
        staff = None if is_shared_terminal else _get_active_staff_for_business(request, business)
        is_owner_or_admin = (
            request.user.is_authenticated
            and (request.user.is_superuser or business.owner_id == request.user.id)
        )
        if request.GET.get('modo') == 'admin' and is_owner_or_admin:
            if staff is not None:
                _clear_staff_session(request, business, staff=None)
                staff = None

        if not is_shared_terminal and not staff and not is_owner_or_admin:
            return redirect('staff_login', slug=business.slug)

        request.staff_business = business
        request.active_staff = staff
        request.is_shared_terminal = is_shared_terminal
        request.terminal_token = terminal_param if is_shared_terminal else ''
        return view_func(request, slug, *args, **kwargs)
    return _wrapped


def _require_staff_roles(request, *allowed_roles):
    """Restringe acceso por rol específico dentro del personal del local (dueño/admin o terminal compartida permitido)."""
    if getattr(request, 'is_shared_terminal', False):
        return None
    staff = getattr(request, 'active_staff', None)
    if staff is None:
        return None
    if any(r in staff.roles_list for r in allowed_roles):
        return None
    return HttpResponseForbidden("No tienes permisos de rol para acceder a este módulo.")


def staff_login_view(request, slug):
    business = get_object_or_404(Business, slug=slug, is_active=True)
    if not _is_isolated_staff_auth_enabled(business=business):
        messages.info(request, "El acceso de personal/garzones está pausado para este comercio.")
        return redirect('business_profile', slug=business.slug)
    biz_key = str(business.id)

    if request.GET.get('reset') == '1':
        pending_map = dict(request.session.get('pending_staff_login') or {})
        pending_map.pop(biz_key, None)
        request.session['pending_staff_login'] = pending_map
        request.session.modified = True
        return redirect('staff_login', slug=business.slug)

    active_staff = _get_active_staff_for_business(request, business)
    if active_staff:
        return redirect(_staff_home_url(business, active_staff))

    pending_info = (request.session.get('pending_staff_login') or {}).get(biz_key)
    if pending_info and pending_info.get('staff_id'):
        pending_staff = BusinessStaff.objects.filter(
            pk=pending_info['staff_id'], business=business, is_active=True
        ).first()
        if pending_staff:
            return render(request, 'login_garzones.html', {
                'business': business,
                'pending_verification': True,
                'masked_email': _mask_email(pending_staff.email),
            })

    promo_id_param = (request.GET.get('promo_id') or request.POST.get('promo_id') or '').strip()
    prefill_promo = None
    if promo_id_param.isdigit():
        prefill_promo = (
            Promotion.objects.filter(pk=int(promo_id_param), business__owner=request.user)
            .select_related('business', 'business__category', 'product')
            .first()
        )
    prefill_promo_url = (
        request.build_absolute_uri(f"{reverse('public_menu', args=[prefill_promo.business.slug])}?src=web&add_promo={prefill_promo.id}")
        if prefill_promo else ''
    )

    if request.method == 'POST':
        if _rate_limit_exceeded(request, f'staff_login:{slug}', limit=12, window=60):
            messages.error(request, "Demasiados intentos de inicio de sesión. Espera un minuto antes de reintentar.")
            return render(request, 'login_garzones.html', {'business': business})
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '').strip()
        norm_rut_user = normalize_rut(username)

        staff = BusinessStaff.objects.filter(
            business=business,
            is_active=True,
        ).filter(Q(username__iexact=username) | Q(username__iexact=norm_rut_user)).first()

        if not staff or not staff.password_hash or not check_password(password, staff.password_hash):
            messages.error(request, "Usuario o contraseña incorrectos para este comercio.")
            return render(request, 'login_garzones.html', {'business': business})

        if not _is_email_verification_enabled() or not _is_staff_email_verification_enabled(business=business) or not staff.require_email_token:
            return _complete_staff_login(request, business, staff, token_obj=None)

        token_obj = _issue_turn_login_token(request, staff=staff)
        pending_map = dict(request.session.get('pending_staff_login') or {})
        pending_map[biz_key] = {'staff_id': staff.id, 'token_id': token_obj.id}
        request.session['pending_staff_login'] = pending_map
        request.session.modified = True

        messages.info(
            request,
            f"Enviamos un código de 6 dígitos y un enlace directo a {_mask_email(staff.email)} para validar tu turno."
        )
        return render(request, 'login_garzones.html', {
            'business': business,
            'pending_verification': True,
            'masked_email': _mask_email(staff.email),
        })

    return render(request, 'login_garzones.html', {'business': business})


@require_POST
def staff_password_reset_view(request, slug):
    business = get_object_or_404(Business, slug=slug, is_active=True)
    if _rate_limit_exceeded(request, f'staff_pw_reset:{slug}', limit=5, window=300):
        messages.error(request, "Demasiados intentos de recuperación. Espera unos minutos antes de reintentar.")
        return redirect('staff_login', slug=business.slug)

    identifier = request.POST.get('identifier', '').strip()
    norm_rut = normalize_rut(identifier)
    staff = BusinessStaff.objects.filter(
        business=business,
        is_active=True,
    ).filter(
        Q(username__iexact=identifier) | Q(username__iexact=norm_rut) | Q(email__iexact=normalize_email(identifier))
    ).first()

    if staff and staff.email:
        token = signing.dumps(
            {
                'staff_id': staff.id,
                'business_id': business.id,
                'pw_prefix': (staff.password_hash or '')[:12],
            },
            salt='staff-pw-reset',
        )
        confirm_url = request.build_absolute_uri(
            reverse('staff_password_reset_confirm', args=[business.slug, token])
        )
        try:
            send_mail(
                subject=f"Confirmar recuperación de contraseña · {business.name}",
                message=(
                    f"Hola {staff.first_name or staff.username},\n\n"
                    f"Solicitaste recuperar tu contraseña de acceso personal para '{business.name}'.\n\n"
                    f"Para confirmar y generar una nueva contraseña temporal, abre este enlace (válido por 30 minutos):\n"
                    f"{confirm_url}\n\n"
                    f"Si no solicitaste este cambio, ignora este correo: tu clave actual no ha sido modificada."
                ),
                from_email=None,
                recipient_list=[staff.email],
                fail_silently=True,
            )
        except Exception:
            pass
    messages.success(
        request,
        "Si tu RUT o correo está registrado en este local, te enviamos un enlace de confirmación por correo."
    )
    return redirect('staff_login', slug=business.slug)


def staff_password_reset_confirm(request, slug, token):
    business = get_object_or_404(Business, slug=slug, is_active=True)
    try:
        payload = signing.loads(token, salt='staff-pw-reset', max_age=1800)
    except signing.BadSignature:
        messages.error(request, "El enlace de recuperación es inválido o expiró. Solicita uno nuevo.")
        return redirect('staff_login', slug=business.slug)

    if payload.get('business_id') != business.id:
        messages.error(request, "El enlace no corresponde a este comercio.")
        return redirect('staff_login', slug=business.slug)

    staff = BusinessStaff.objects.filter(
        pk=payload.get('staff_id'),
        business=business,
        is_active=True,
    ).first()
    if not staff or (staff.password_hash or '')[:12] != payload.get('pw_prefix'):
        messages.error(request, "Este enlace de recuperación ya fue utilizado o no es válido.")
        return redirect('staff_login', slug=business.slug)

    new_pw = f"{secrets.token_urlsafe(6)[:7]}{secrets.randbelow(90) + 10}"
    staff.password_hash = make_password(new_pw)
    staff.save(update_fields=['password_hash'])
    messages.success(
        request,
        f"Contraseña restablecida para {staff.first_name or staff.username}. Tu nueva clave temporal es: {new_pw}"
    )
    return redirect('staff_login', slug=business.slug)


@require_POST
def staff_verify_code(request, slug):
    business = get_object_or_404(Business, slug=slug, is_active=True)
    if not _is_isolated_staff_auth_enabled(business=business):
        messages.info(request, "El acceso de personal/garzones está pausado para este comercio.")
        return redirect('business_profile', slug=business.slug)
    biz_key = str(business.id)
    code = request.POST.get('code', '').strip()

    pending_info = (request.session.get('pending_staff_login') or {}).get(biz_key) or {}
    staff_id = pending_info.get('staff_id')
    token_id = pending_info.get('token_id')

    staff = BusinessStaff.objects.filter(pk=staff_id, business=business, is_active=True).first() if staff_id else None
    token_obj = TurnLoginToken.objects.filter(pk=token_id, staff=staff).first() if (staff and token_id) else None

    if not staff or not token_obj:
        messages.error(request, "Tu sesión de verificación expiró. Inicia sesión nuevamente.")
        return redirect('staff_login', slug=business.slug)

    req_verif = _is_email_verification_enabled()
    if is_turn_token_valid(token_obj, submitted_code=code, require_verification=req_verif):
        return _complete_staff_login(request, business, staff, token_obj=token_obj)

    token_obj.failed_attempts = (token_obj.failed_attempts or 0) + 1
    if token_obj.failed_attempts >= 5:
        token_obj.revoke()
        pending_map = dict(request.session.get('pending_staff_login') or {})
        pending_map.pop(biz_key, None)
        request.session['pending_staff_login'] = pending_map
        request.session.modified = True
        messages.error(request, "Superaste el límite de intentos. Vuelve a iniciar sesión para generar un nuevo código.")
        return redirect('staff_login', slug=business.slug)

    token_obj.save(update_fields=['failed_attempts'])
    messages.error(request, "El código ingresado no es válido o venció. Intenta nuevamente.")
    return render(request, 'login_garzones.html', {
        'business': business,
        'pending_verification': True,
        'masked_email': _mask_email(staff.email),
    })


def staff_verify_link(request, slug, link_token):
    business = get_object_or_404(Business, slug=slug, is_active=True)
    if not _is_isolated_staff_auth_enabled(business=business):
        messages.info(request, "El acceso de personal/garzones está pausado para este comercio.")
        return redirect('business_profile', slug=business.slug)
    token_obj = TurnLoginToken.objects.select_related('staff').filter(
        link_token=link_token,
        staff__business=business,
    ).first()
    req_verif = _is_email_verification_enabled()

    if not token_obj or not token_obj.staff or not is_turn_token_valid(
        token_obj, submitted_link_token=link_token, require_verification=req_verif
    ):
        messages.error(request, "Este enlace de acceso ya no es válido porque se cerró el turno o expiró.")
        return redirect('staff_login', slug=business.slug)

    if not token_obj.staff.is_active:
        messages.error(request, "Tu cuenta de personal no se encuentra activa en este comercio.")
        return redirect('staff_login', slug=business.slug)

    return _complete_staff_login(request, business, token_obj.staff, token_obj=token_obj)


@require_POST
def staff_logout(request, slug):
    business = get_object_or_404(Business, slug=slug, is_active=True)
    staff = _get_active_staff_for_business(request, business)
    _clear_staff_session(request, business, staff=staff)
    messages.info(request, f"Turno cerrado en {business.name}.")
    return redirect('staff_login', slug=business.slug)


def _get_waiter_display_name(request, staff):
    if staff is not None:
        return staff.first_name or staff.username
    if request.user.is_authenticated:
        nombre = request.user.get_full_name().strip() or request.user.username
        return f"Administrador ({nombre})"
    return 'Personal'


def _filter_orders_for_actor(qs, request, staff):
    if staff is not None:
        if staff.user_id:
            return qs.filter(Q(waiter_staff=staff) | Q(waiter_id=staff.user_id))
        return qs.filter(waiter_staff=staff)
    if request.user.is_authenticated:
        return qs.filter(waiter=request.user, waiter_staff__isnull=True)
    return qs.none()


@staff_or_owner_required
def waiter_dashboard(request, slug):
    denied = _require_staff_roles(request, 'waiter', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    staff = request.active_staff
    is_owner_admin = bool(
        staff is None and request.user.is_authenticated and (request.user.is_superuser or business.owner_id == request.user.id)
    )
    if not business.has_active_waiter_panel and not is_owner_admin:
        return HttpResponseForbidden("El módulo de garzones no está activo para este local.")

    now_local = timezone.localtime(timezone.now())
    categories = business.product_categories.prefetch_related('products', 'subcategories__products').all()
    products = business.products.filter(is_available=True).select_related('category', 'category__parent').order_by('category__order', 'name')

    active_orders_qs = business.orders.filter(
        created_at__date=now_local.date(),
        table_closed=False,
        is_paid=False,
    ).exclude(status='cancelled').select_related('waiter', 'waiter_staff', 'initial_waiter_staff').prefetch_related('items')

    occupied_tables = {}
    for ord_obj in active_orders_qs:
        t_key = (ord_obj.table_number or '').strip()
        if t_key and t_key not in occupied_tables:
            is_unassigned = (ord_obj.waiter_staff_id is None and ord_obj.waiter_id is None)
            if ord_obj.waiter_staff:
                w_name = ord_obj.waiter_staff.first_name or ord_obj.waiter_staff.username
            elif ord_obj.waiter:
                w_name = ord_obj.waiter.first_name or ord_obj.waiter.username
            else:
                w_name = 'Pedido QR (Sin garzón)'
            occupied_tables[t_key] = {
                'order_id': str(ord_obj.id),
                'short_code': ord_obj.short_code,
                'waiter_id': ord_obj.waiter_staff_id or ord_obj.waiter_id,
                'waiter_name': w_name,
                'unassigned': is_unassigned,
                'is_mine': bool(
                    (staff is not None and ord_obj.waiter_staff_id == staff.id)
                    or (staff is None and request.user.is_authenticated and (request.user.is_superuser or business.owner_id == request.user.id))
                ),
                'total': ord_obj.total_amount,
            }

    _expire_stale_qr_orders(business)
    unassigned_qr_orders = list(
        active_orders_qs.filter(waiter_staff__isnull=True, waiter__isnull=True).order_by('created_at')
    )
    qr_exp_mins = max(1, int(getattr(business, 'qr_expiration_minutes', 20) or 20))
    for uo in unassigned_qr_orders:
        uo.items_subtotal = sum(i.subtotal for i in uo.items.all())
        uo.qr_expires_at = uo.created_at + timedelta(minutes=qr_exp_mins)

    expired_qr_orders = list(
        business.orders.filter(created_at__date=now_local.date(), status='qr_expired').order_by('-created_at')[:10]
    )
    for eqo in expired_qr_orders:
        eqo.items_subtotal = sum(i.subtotal for i in eqo.items.all())

    if is_owner_admin:
        my_orders = list(active_orders_qs.order_by('-created_at'))
    else:
        my_orders = list(
            _filter_orders_for_actor(active_orders_qs, request, staff).order_by('-created_at')
        )
    for ord_obj in my_orders:
        subtotal = sum(i.subtotal for i in ord_obj.items.all())
        net_amount = round_half_up_int(subtotal * 100, 119)
        iva_amount = max(0, subtotal - net_amount)
        tip_10 = round_half_up_int(subtotal * 10, 100)
        ord_obj.items_subtotal = subtotal
        ord_obj.net_amount = net_amount
        ord_obj.iva_amount = iva_amount
        ord_obj.tip_10_suggested = tip_10
        if ord_obj.status == 'awaiting_waiter':
            ord_obj.qr_expires_at = ord_obj.created_at + timedelta(minutes=qr_exp_mins)

    paid_today_qs = _filter_orders_for_actor(
        business.orders.filter(
            created_at__date=now_local.date(),
            is_paid=True,
        ).exclude(status='cancelled'),
        request,
        staff,
    )
    waiter_day_summary = {
        'orders_count': paid_today_qs.count(),
        'sales_total': paid_today_qs.aggregate(s=Sum('total_amount'))['s'] or 0,
        'tips_total': paid_today_qs.aggregate(s=Sum('tip_amount'))['s'] or 0,
    }

    registered_tables = [str(n) for n in range(1, (business.table_count or 12) + 1)]
    all_tables = list(dict.fromkeys(registered_tables + list(occupied_tables.keys())))

    shift_started_at = None
    staff_tokens = request.session.get('staff_turn_tokens') or {}
    active_token_id = staff_tokens.get(str(business.id)) or request.session.get('active_turn_token_id')
    if active_token_id:
        tok = TurnLoginToken.objects.filter(pk=active_token_id).first()
        if tok and tok.verified_at:
            shift_started_at = timezone.localtime(tok.verified_at)

    staff_members = business.staff_members.order_by('-is_active', 'username') if is_owner_admin else []

    admin_live_stats = None
    if is_owner_admin:
        active_staff_tokens = list(
            TurnLoginToken.objects.filter(
                staff__business=business,
                is_active=True,
                revoked_at__isnull=True,
                verified_at__isnull=False,
                expires_at__gt=timezone.now(),
            ).select_related('staff').order_by('-verified_at')
        )
        seen_staff_ids = set()
        active_working_staff = []
        for tok in active_staff_tokens:
            if tok.staff_id and tok.staff_id not in seen_staff_ids:
                seen_staff_ids.add(tok.staff_id)
                active_working_staff.append({
                    'name': tok.staff.first_name or tok.staff.username,
                    'username': tok.staff.username,
                    'role': tok.staff.get_staff_role_display(),
                    'since': timezone.localtime(tok.verified_at),
                })

        today_paid = business.orders.filter(
            created_at__date=now_local.date(),
            is_paid=True,
        ).exclude(status='cancelled')
        channel_stats = {
            'web': {'count': 0, 'sales': 0},
            'whatsapp': {'count': 0, 'sales': 0},
            'table': {'count': 0, 'sales': 0},
        }
        for row in today_paid.values('order_channel').annotate(c=Count('id'), s=Sum('total_amount')):
            ch = row['order_channel'] or 'web'
            if ch in channel_stats:
                channel_stats[ch] = {'count': row['c'] or 0, 'sales': row['s'] or 0}

        closed_dine_in = business.orders.filter(
            created_at__date=now_local.date(),
            delivery_type='dine_in',
            delivered_at__isnull=False,
        ).exclude(status='cancelled')
        durations_mins = [
            max(1, int((o.delivered_at - o.created_at).total_seconds() // 60))
            for o in closed_dine_in
            if o.delivered_at and o.created_at and o.delivered_at >= o.created_at
        ]
        avg_dining_mins = round(sum(durations_mins) / len(durations_mins)) if durations_mins else None

        out_of_stock_products = list(
            business.products.filter(is_available=False).order_by('name').values_list('name', flat=True)[:25]
        )
        recent_closed_orders = list(
            business.orders.filter(
                created_at__date=now_local.date(),
            ).filter(
                Q(is_paid=True) | Q(status='cancelled')
            ).select_related('waiter', 'waiter_staff', 'initial_waiter_staff').order_by('-delivered_at', '-created_at')[:12]
        )

        admin_live_stats = {
            'active_working_staff': active_working_staff,
            'channel_stats': channel_stats,
            'out_of_stock_products': out_of_stock_products,
            'out_of_stock_count': business.products.filter(is_available=False).count(),
            'available_tables_count': max(0, len(all_tables) - len(occupied_tables)),
            'occupied_tables_count': len(occupied_tables),
            'avg_dining_mins': avg_dining_mins,
            'recent_closed_orders': recent_closed_orders,
        }

    return render(request, 'panel_garzones.html', {
        'business': business,
        'categories': categories,
        'products': products,
        'my_orders': my_orders,
        'unassigned_qr_orders': unassigned_qr_orders,
        'expired_qr_orders': expired_qr_orders,
        'occupied_tables': occupied_tables,
        'occupied_tables_json': _safe_json(occupied_tables),
        'waiter_day_summary': waiter_day_summary,
        'all_tables': all_tables,
        'staff_link': staff,
        'is_owner_admin': is_owner_admin,
        'admin_live_stats': admin_live_stats,
        'staff_members': staff_members,
        'staff_roles': BusinessStaff.STAFF_ROLE_CHOICES,
        'initial_vista': request.GET.get('vista', 'mesas'),
        'waiter_display_name': _get_waiter_display_name(request, staff),
        'shift_started_at': shift_started_at,
        'now_local': now_local,
    })


@staff_or_owner_required
@require_POST
def waiter_takeover_table(request, slug):
    denied = _require_staff_roles(request, 'waiter', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    staff = request.active_staff
    order_id = request.POST.get('order_id', '').strip()
    order = get_object_or_404(Order, pk=order_id, business=business, table_closed=False, is_paid=False)

    if order.waiter_staff:
        prev_name = order.waiter_staff.first_name or order.waiter_staff.username
        if order.initial_waiter_staff is None:
            order.initial_waiter_staff = order.waiter_staff
    elif order.waiter:
        prev_name = order.waiter.first_name or order.waiter.username
    else:
        prev_name = 'Autoservicio'

    new_name = _get_waiter_display_name(request, staff)
    now_str = timezone.localtime(timezone.now()).strftime('%H:%M')
    entry = f"[{now_str}] Relevo: {new_name} tomó la mesa desde {prev_name}."
    order.handover_notes = f"{order.handover_notes}\n{entry}".strip() if order.handover_notes else entry

    if staff is not None:
        order.waiter_staff = staff
    elif request.user.is_authenticated:
        order.waiter = request.user
        order.waiter_staff = None

    order.save(update_fields=['waiter', 'waiter_staff', 'initial_waiter_staff', 'handover_notes'])
    messages.success(
        request,
        f"🔄 {new_name} asumió la responsabilidad de la Mesa {order.table_number} ({order.short_code}), iniciada por {prev_name}."
    )
    redirect_url = f"{reverse('waiter_dashboard', kwargs={'slug': business.slug})}?focus_order={order.id}"
    if staff is None:
        redirect_url += "&modo=admin"
    return redirect(redirect_url)


def _dispatch_items_to_kitchen_tickets(order, items, staff=None, is_addon=False, notes=''):
    """Crea KitchenTicket(s) independientes por envío o anexo respetando Cocina y Barra del local."""
    business = order.business
    if not items or (not business.is_kitchen_enabled and not business.is_bar_enabled):
        return []

    max_num = order.kitchen_tickets.aggregate(m=Max('ticket_number'))['m'] or 0
    bar_as_station = business.is_bar_enabled and business.bar_mode in ('station', 'both')

    kitchen_items = []
    bar_items = []
    for item in items:
        prod_station = getattr(item.product, 'prep_station', 'kitchen') if item.product else 'kitchen'
        if bar_as_station and prod_station == 'bar':
            bar_items.append(item)
        elif not business.is_kitchen_enabled and business.is_bar_enabled:
            bar_items.append(item)
        else:
            kitchen_items.append(item)

    created_tickets = []
    for station_code, station_items in (('kitchen', kitchen_items), ('bar', bar_items)):
        if not station_items:
            continue
        max_num += 1
        ticket = KitchenTicket.objects.create(
            business=business,
            order=order,
            ticket_number=max_num,
            station=station_code,
            is_addon=is_addon,
            status='pending',
            notes=(notes or '').strip(),
            created_by_staff=staff,
        )
        for item in station_items:
            item.kitchen_ticket = ticket
            item.save(update_fields=['kitchen_ticket'])
        created_tickets.append(ticket)
    return created_tickets


@staff_or_owner_required
@require_POST
def waiter_validate_qr_order(request, slug, order_id):
    """El garzón valida un pedido QR pendiente y recién ahí lo despacha a Cocina/Barra."""
    denied = _require_staff_roles(request, 'waiter', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    staff = getattr(request, 'active_staff', None)
    order = get_object_or_404(Order, pk=order_id, business=business, table_closed=False, is_paid=False)

    if staff is not None and order.waiter_staff_id is None:
        order.waiter_staff = staff
        if order.initial_waiter_staff is None:
            order.initial_waiter_staff = staff
    elif staff is None and request.user.is_authenticated and order.waiter_id is None:
        order.waiter = request.user

    if order.status == 'awaiting_waiter':
        order.status = 'pending'
    order.save(update_fields=['waiter', 'waiter_staff', 'initial_waiter_staff', 'status'])

    pending_items = list(order.items.filter(kitchen_ticket__isnull=True))
    tickets = _dispatch_items_to_kitchen_tickets(
        order,
        pending_items,
        staff=staff,
        is_addon=order.kitchen_tickets.exists(),
        notes=order.notes,
    )
    if tickets:
        messages.success(request, f"Pedido QR {order.short_code} (Mesa {order.table_number}) validado y enviado a preparación.")
    else:
        messages.success(request, f"Pedido QR {order.short_code} (Mesa {order.table_number}) validado.")
    return redirect(f"{reverse('waiter_dashboard', kwargs={'slug': business.slug})}?focus_order={order.id}")


@staff_or_owner_required
@require_POST
def waiter_deliver_ticket(request, slug, ticket_id):
    """El garzón confirma el retiro desde Cocina/Barra y entrega el ticket en la mesa."""
    denied = _require_staff_roles(request, 'waiter', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    ticket = get_object_or_404(KitchenTicket, pk=ticket_id, business=business)
    now = timezone.now()
    ticket.status = 'delivered'
    ticket.delivered_at = now
    ticket.save(update_fields=['status', 'delivered_at'])
    ticket.items.filter(is_delivered=False).update(is_delivered=True, delivered_at=now)
    messages.success(
        request,
        f"Ticket #{ticket.ticket_number} de Mesa {ticket.order.table_number or ticket.order.short_code} marcado como entregado."
    )
    return redirect(f"{reverse('waiter_dashboard', kwargs={'slug': business.slug})}?focus_order={ticket.order_id}")


def _generate_table_qr_token(business, table_num):
    msg = f"mc-table-qr:{business.id}:{str(table_num).strip().lower()}".encode('utf-8')
    return hmac.new(settings.SECRET_KEY.encode('utf-8'), msg, hashlib.sha256).hexdigest()[:12]


def _verify_table_qr_token(business, table_num, token):
    if not token or not table_num:
        return False
    expected = _generate_table_qr_token(business, table_num)
    return hmac.compare_digest(str(token).strip(), expected)


def _expire_stale_qr_orders(business, max_minutes=None):
    if max_minutes is None:
        max_minutes = max(1, int(getattr(business, 'qr_expiration_minutes', 20) or 20))
    cutoff = timezone.now() - timedelta(minutes=max_minutes)
    stale_qs = business.orders.filter(
        status='awaiting_waiter',
        table_closed=False,
        created_at__lt=cutoff,
    )
    for so in stale_qs:
        so.status = 'qr_expired'
        so.table_closed = True
        so.notes = f"{so.notes} | [QR vencido tras {max_minutes} min sin validación]".strip(' |')
        so.save(update_fields=['status', 'table_closed', 'notes'])


@staff_or_owner_required
@require_POST
def waiter_reactivate_qr_order(request, slug, order_id):
    """Reactiva un pedido QR vencido, asigna la mesa al garzón y lo abre en Mis Mesas."""
    denied = _require_staff_roles(request, 'waiter', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    staff = getattr(request, 'active_staff', None)
    order = get_object_or_404(Order, pk=order_id, business=business, status='qr_expired')

    if order.table_number:
        conflict = business.orders.filter(
            table_closed=False, is_paid=False
        ).exclude(status__in=['cancelled', 'qr_expired']).filter(
            Q(table_number__iexact=order.table_number) | Q(table_number__iexact=f"Mesa {order.table_number}")
        ).first()
        if conflict:
            messages.warning(
                request,
                f"No se pudo reactivar {order.short_code}: la Mesa {order.table_number} ya está ocupada por {conflict.short_code}."
            )
            return redirect('waiter_dashboard', slug=business.slug)

    now = timezone.now()
    actor_name = _get_waiter_display_name(request, staff)
    now_str = timezone.localtime(now).strftime('%H:%M')
    note = f"[{now_str}] QR vencido reactivado por {actor_name}."
    order.status = 'awaiting_waiter'
    order.table_closed = False
    order.created_at = now
    if staff is not None:
        order.waiter_staff = staff
        if order.initial_waiter_staff is None:
            order.initial_waiter_staff = staff
    elif request.user.is_authenticated:
        order.waiter = request.user
    order.handover_notes = f"{order.handover_notes}\n{note}".strip() if order.handover_notes else note
    order.save(update_fields=['status', 'table_closed', 'created_at', 'waiter', 'waiter_staff', 'initial_waiter_staff', 'handover_notes'])
    messages.success(request, f"Pedido QR {order.short_code} (Mesa {order.table_number or '-'}) reactivado. Valídalo para enviarlo a Cocina.")
    return redirect(f"{reverse('waiter_dashboard', kwargs={'slug': business.slug})}?focus_order={order.id}")


@staff_or_owner_required
@require_POST
def waiter_discard_qr_order(request, slug, order_id):
    """Permite a cualquier garzón descartar de inmediato un pedido QR falso, abandonado o vencido."""
    denied = _require_staff_roles(request, 'waiter', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    staff = getattr(request, 'active_staff', None)
    order = get_object_or_404(
        Order, pk=order_id, business=business, status__in=['awaiting_waiter', 'qr_expired']
    )
    actor_name = _get_waiter_display_name(request, staff)
    now_str = timezone.localtime(timezone.now()).strftime('%H:%M')
    note = f"[{now_str}] Descartado QR falso/inválido por {actor_name}."
    order.status = 'cancelled'
    order.table_closed = True
    order.handover_notes = f"{order.handover_notes}\n{note}".strip() if order.handover_notes else note
    order.save(update_fields=['status', 'table_closed', 'handover_notes'])
    messages.info(request, f"Pedido QR {order.short_code} (Mesa {order.table_number or '-'}) descartado y mesa liberada.")
    return redirect('waiter_dashboard', slug=business.slug)


def _is_waiter_owner_admin(request, business):
    staff = getattr(request, 'active_staff', None)
    return bool(
        staff is None
        and request.user.is_authenticated
        and (request.user.is_superuser or business.owner_id == request.user.id)
    )


@staff_or_owner_required
def staff_validate_coupon_api(request, slug):
    """Validación rápida en vivo de un cupón desde Caja o Garzón antes de cobrar."""
    business = request.staff_business
    code = request.GET.get('code', '').strip().upper()
    if not code:
        return JsonResponse({'ok': False, 'error': 'Ingresa un código de cupón.'}, status=400)
    coupon = CustomerCoupon.objects.filter(code__iexact=code, business=business).select_related('user').first()
    if not coupon:
        return JsonResponse({'ok': False, 'error': f"Cupón '{code}' no encontrado para este local."})
    if coupon.is_used:
        return JsonResponse({'ok': False, 'error': f"Cupón '{code}' ya fue usado y está bloqueado."})
    if coupon.expires_at and coupon.expires_at <= timezone.now():
        return JsonResponse({'ok': False, 'error': f"Cupón '{code}' vencido."})
    if coupon.redeem_channel not in ('both', 'local'):
        return JsonResponse({'ok': False, 'error': f"Cupón '{code}' es solo para Pedido Web."})
    if coupon.discount_type == 'free_product' and coupon.reward_product:
        val_txt = f"Regalo: 1x {coupon.reward_product.name}"
    elif coupon.discount_type == 'percent':
        val_txt = f"{coupon.discount_value}% dcto."
    else:
        val_txt = f"${coupon.discount_value:,} dcto.".replace(',', '.')
    req_parts = []
    if coupon.required_product:
        req_parts.append(f"Requiere: {coupon.required_product.name}")
    if coupon.required_category:
        req_parts.append(f"Requiere cat.: {coupon.required_category.name}")
    req_txt = f" ({', '.join(req_parts)})" if req_parts else ""
    owner_name = coupon.user.first_name or coupon.user.username
    return JsonResponse({
        'ok': True,
        'code': coupon.code,
        'message': f"✓ Válido ({val_txt}){req_txt} · Cliente: {owner_name}",
    })


@staff_or_owner_required
def waiter_live_poll(request, slug):
    """Endpoint ligero para alertas sonoras, vibración y estado en vivo de QR/Cocina/Barra."""
    denied = _require_staff_roles(request, 'waiter', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    staff = getattr(request, 'active_staff', None)
    now = timezone.now()
    now_local = timezone.localtime(now)
    _expire_stale_qr_orders(business)
    is_owner_admin = _is_waiter_owner_admin(request, business)

    active_orders_qs = business.orders.filter(
        created_at__date=now_local.date(),
        table_closed=False,
        is_paid=False,
    ).exclude(status='cancelled')

    unassigned_qr_qs = active_orders_qs.filter(
        Q(waiter_staff__isnull=True, waiter__isnull=True) | Q(status='awaiting_waiter')
    ).order_by('created_at')

    unassigned_qr = []
    qr_exp_mins = max(1, int(getattr(business, 'qr_expiration_minutes', 20) or 20))
    qr_exp_secs = qr_exp_mins * 60
    for uo in unassigned_qr_qs:
        wait_sec = max(0, int((now - uo.created_at).total_seconds()))
        rem_sec = max(0, qr_exp_secs - wait_sec)
        unassigned_qr.append({
            'id': str(uo.id),
            'short_code': uo.short_code,
            'table_number': uo.table_number or '-',
            'total': uo.total_amount,
            'items_count': uo.items.count(),
            'status': uo.status,
            'wait_seconds': wait_sec,
            'wait_minutes': wait_sec // 60,
            'remaining_seconds': rem_sec,
            'expires_at': (uo.created_at + timedelta(minutes=qr_exp_mins)).isoformat(),
        })

    if is_owner_admin:
        my_open_order_ids = list(active_orders_qs.values_list('id', flat=True))
    else:
        my_open_order_ids = list(_filter_orders_for_actor(active_orders_qs, request, staff).values_list('id', flat=True))

    bar_expedites = business.is_bar_enabled and business.bar_mode in ('expediter', 'both')
    if bar_expedites:
        ready_statuses = ['bar_ready', 'ready']
        ready_q = Q(status='bar_ready') | Q(status='ready', station='bar')
    else:
        ready_q = Q(status='ready')

    ready_tickets_qs = KitchenTicket.objects.filter(
        business=business,
        order_id__in=my_open_order_ids,
    ).filter(ready_q).select_related('order').prefetch_related('items').order_by('ready_at', 'created_at')

    ready_tickets = []
    for t in ready_tickets_qs:
        items_txt = ', '.join(f"{it.quantity}x {it.product_name}" for it in t.items.all()[:4])
        ready_tickets.append({
            'id': str(t.id),
            'order_id': str(t.order_id),
            'short_code': t.order.short_code,
            'table_number': t.order.table_number or '-',
            'ticket_number': t.ticket_number,
            'station': t.station,
            'station_label': t.get_station_display(),
            'is_addon': t.is_addon,
            'items_summary': items_txt,
        })

    preparing_count = KitchenTicket.objects.filter(
        business=business,
        order_id__in=my_open_order_ids,
        status__in=['pending', 'preparing', 'bar_pending'],
    ).count()

    return JsonResponse({
        'ok': True,
        'unassigned_qr': unassigned_qr,
        'ready_tickets': ready_tickets,
        'preparing_count': preparing_count,
        'kitchen_enabled': business.is_kitchen_enabled,
        'bar_enabled': business.is_bar_enabled,
        'qr_enabled': business.is_qr_table_orders_enabled,
    })


@staff_or_owner_required
def kitchen_dashboard(request, slug):
    """Tablero KDS de Cocina: tickets nuevos, en preparación y listos."""
    denied = _require_staff_roles(request, 'kitchen', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    staff = getattr(request, 'active_staff', None)
    now_local = timezone.localtime(timezone.now())
    base_qs = KitchenTicket.objects.filter(
        business=business,
        station='kitchen',
        created_at__date=now_local.date(),
    ).select_related('order').prefetch_related('items').order_by('created_at')

    ready_limit = max(4, min(50, int(getattr(business, 'kds_ready_limit', 12) or 12)))
    pending_tickets = list(base_qs.filter(status='pending'))
    preparing_tickets = list(base_qs.filter(status='preparing'))
    ready_tickets = list(base_qs.filter(status__in=['ready', 'bar_pending', 'bar_ready']).order_by('-ready_at', '-created_at')[:ready_limit])
    term_tok = getattr(request, 'terminal_token', '')
    term_qs = f"?terminal={term_tok}" if term_tok else ""

    return render(request, 'panel_cocina.html', {
        'business': business,
        'panel_mode': 'kitchen',
        'module_enabled': business.is_kitchen_enabled,
        'staff_display_name': 'Terminal Cocina (Compartida)' if getattr(request, 'is_shared_terminal', False) else _get_waiter_display_name(request, staff),
        'is_owner_admin': False if getattr(request, 'is_shared_terminal', False) else _is_waiter_owner_admin(request, business),
        'is_shared_terminal': getattr(request, 'is_shared_terminal', False),
        'terminal_token': term_tok,
        'pending_tickets': pending_tickets,
        'preparing_tickets': preparing_tickets,
        'ready_tickets': ready_tickets,
        'known_pending_ids_json': json.dumps([str(t.id) for t in pending_tickets]),
        'total_active_count': len(pending_tickets) + len(preparing_tickets) + len(ready_tickets),
        'advance_url_prefix': f"/t/{business.slug}/cocina/ticket/",
        'poll_url': f"{reverse('kitchen_live_poll', kwargs={'slug': business.slug})}{term_qs}",
    })


@staff_or_owner_required
@require_POST
def kitchen_ticket_advance(request, slug, ticket_id):
    """Cocina avanza ticket: pending -> preparing -> ready (o bar_pending si Barra hace pase)."""
    denied = _require_staff_roles(request, 'kitchen', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    if not business.is_kitchen_enabled:
        return HttpResponseForbidden("El módulo de Cocina está desactivado en este local.")
    staff = getattr(request, 'active_staff', None)
    ticket = get_object_or_404(KitchenTicket, pk=ticket_id, business=business, station='kitchen')
    now = timezone.now()

    if ticket.status == 'pending':
        ticket.status = 'preparing'
        ticket.preparing_started_at = now
        if staff is not None:
            ticket.handled_by_staff = staff
        ticket.save(update_fields=['status', 'preparing_started_at', 'handled_by_staff'])
        if ticket.order.status == 'pending':
            ticket.order.status = 'preparing'
            if not ticket.order.preparing_started_at:
                ticket.order.preparing_started_at = now
                ticket.order.save(update_fields=['status', 'preparing_started_at'])
            else:
                ticket.order.save(update_fields=['status'])
    elif ticket.status == 'preparing':
        bar_expedites = business.is_bar_enabled and business.bar_mode in ('expediter', 'both')
        ticket.status = 'bar_pending' if bar_expedites else 'ready'
        ticket.ready_at = now
        if staff is not None:
            ticket.handled_by_staff = staff
        ticket.save(update_fields=['status', 'ready_at', 'handled_by_staff'])
        if not bar_expedites and not ticket.order.kitchen_tickets.filter(status__in=['pending', 'preparing']).exists():
            ticket.order.status = 'ready'
            ticket.order.save(update_fields=['status'])

    return redirect(f"{reverse('kitchen_dashboard', kwargs={'slug': business.slug})}?terminal={request.terminal_token}" if getattr(request, 'terminal_token', '') else reverse('kitchen_dashboard', kwargs={'slug': business.slug}))


@staff_or_owner_required
def kitchen_live_poll(request, slug):
    denied = _require_staff_roles(request, 'kitchen', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    now_local = timezone.localtime(timezone.now())
    base_qs = KitchenTicket.objects.filter(
        business=business,
        station='kitchen',
        created_at__date=now_local.date(),
    )
    pending_ids = [str(pk) for pk in base_qs.filter(status='pending').values_list('id', flat=True)]
    prep_count = base_qs.filter(status='preparing').count()
    ready_count = base_qs.filter(status__in=['ready', 'bar_pending', 'bar_ready']).count()
    return JsonResponse({
        'ok': True,
        'pending_ids': pending_ids,
        'total_active': len(pending_ids) + prep_count + min(12, ready_count),
    })


@staff_or_owner_required
def bar_dashboard(request, slug):
    """Tablero de Barra: estación de bebidas y/o pase intermedio desde Cocina."""
    denied = _require_staff_roles(request, 'bar', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    staff = getattr(request, 'active_staff', None)
    now_local = timezone.localtime(timezone.now())
    base_qs = KitchenTicket.objects.filter(
        business=business,
        created_at__date=now_local.date(),
    ).select_related('order').prefetch_related('items').order_by('created_at')

    ready_limit = max(4, min(50, int(getattr(business, 'kds_ready_limit', 12) or 12)))
    pending_tickets = list(base_qs.filter(Q(station='bar', status='pending') | Q(status='bar_pending')))
    preparing_tickets = list(base_qs.filter(station='bar', status='preparing'))
    ready_tickets = list(base_qs.filter(Q(station='bar', status='ready') | Q(status='bar_ready')).order_by('-ready_at', '-created_at')[:ready_limit])
    term_tok = getattr(request, 'terminal_token', '')
    term_qs = f"?terminal={term_tok}" if term_tok else ""

    return render(request, 'panel_cocina.html', {
        'business': business,
        'panel_mode': 'bar',
        'module_enabled': business.is_bar_enabled,
        'staff_display_name': 'Terminal Barra (Compartida)' if getattr(request, 'is_shared_terminal', False) else _get_waiter_display_name(request, staff),
        'is_owner_admin': False if getattr(request, 'is_shared_terminal', False) else _is_waiter_owner_admin(request, business),
        'is_shared_terminal': getattr(request, 'is_shared_terminal', False),
        'terminal_token': term_tok,
        'pending_tickets': pending_tickets,
        'preparing_tickets': preparing_tickets,
        'ready_tickets': ready_tickets,
        'known_pending_ids_json': json.dumps([str(t.id) for t in pending_tickets]),
        'total_active_count': len(pending_tickets) + len(preparing_tickets) + len(ready_tickets),
        'advance_url_prefix': f"/t/{business.slug}/barra/ticket/",
        'poll_url': f"{reverse('bar_live_poll', kwargs={'slug': business.slug})}{term_qs}",
    })


@staff_or_owner_required
@require_POST
def bar_ticket_advance(request, slug, ticket_id):
    """Barra avanza ticket propio (pending->preparing->ready) o pase desde Cocina (bar_pending->bar_ready)."""
    denied = _require_staff_roles(request, 'bar', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    if not business.is_bar_enabled:
        return HttpResponseForbidden("El módulo de Barra está desactivado en este local.")
    staff = getattr(request, 'active_staff', None)
    ticket = get_object_or_404(KitchenTicket, pk=ticket_id, business=business)
    now = timezone.now()

    if ticket.status == 'bar_pending':
        ticket.status = 'bar_ready'
        ticket.ready_at = now
        if staff is not None:
            ticket.handled_by_staff = staff
        ticket.save(update_fields=['status', 'ready_at', 'handled_by_staff'])
        ticket.order.status = 'ready'
        ticket.order.save(update_fields=['status'])
    elif ticket.station == 'bar' and ticket.status == 'pending':
        ticket.status = 'preparing'
        ticket.preparing_started_at = now
        if staff is not None:
            ticket.handled_by_staff = staff
        ticket.save(update_fields=['status', 'preparing_started_at', 'handled_by_staff'])
    elif ticket.station == 'bar' and ticket.status == 'preparing':
        ticket.status = 'ready'
        ticket.ready_at = now
        if staff is not None:
            ticket.handled_by_staff = staff
        ticket.save(update_fields=['status', 'ready_at', 'handled_by_staff'])

    return redirect(f"{reverse('bar_dashboard', kwargs={'slug': business.slug})}?terminal={request.terminal_token}" if getattr(request, 'terminal_token', '') else reverse('bar_dashboard', kwargs={'slug': business.slug}))


@staff_or_owner_required
def bar_live_poll(request, slug):
    denied = _require_staff_roles(request, 'bar', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    now_local = timezone.localtime(timezone.now())
    base_qs = KitchenTicket.objects.filter(business=business, created_at__date=now_local.date())
    pending_ids = [str(pk) for pk in base_qs.filter(Q(station='bar', status='pending') | Q(status='bar_pending')).values_list('id', flat=True)]
    prep_count = base_qs.filter(station='bar', status='preparing').count()
    ready_count = base_qs.filter(Q(station='bar', status='ready') | Q(status='bar_ready')).count()
    return JsonResponse({
        'ok': True,
        'pending_ids': pending_ids,
        'total_active': len(pending_ids) + prep_count + min(12, ready_count),
    })


@staff_or_owner_required
def order_display_screen(request, slug):
    """Pantalla de pedidos (TV/tablet en salón o barra) mostrando En Preparación y Listos."""
    business = request.staff_business
    if not business.is_bar_enabled and not business.is_kitchen_enabled:
        return HttpResponseForbidden("La pantalla de pedidos requiere tener Cocina o Barra habilitada.")
    now_local = timezone.localtime(timezone.now())
    base_qs = KitchenTicket.objects.filter(
        business=business,
        created_at__date=now_local.date(),
    ).select_related('order').order_by('created_at')

    ready_limit = max(4, min(50, int(getattr(business, 'kds_ready_limit', 15) or 15)))
    preparing_tickets = list(base_qs.filter(status__in=['pending', 'preparing', 'bar_pending']))
    ready_tickets = list(base_qs.filter(status__in=['ready', 'bar_ready']).order_by('-ready_at', '-created_at')[:ready_limit])

    return render(request, 'pantalla_pedidos.html', {
        'business': business,
        'preparing_tickets': preparing_tickets,
        'ready_tickets': ready_tickets,
        'is_owner_admin': False if getattr(request, 'is_shared_terminal', False) else _is_waiter_owner_admin(request, business),
        'is_shared_terminal': getattr(request, 'is_shared_terminal', False),
    })


@staff_or_owner_required
@require_POST
def waiter_create_order(request, slug):
    denied = _require_staff_roles(request, 'waiter', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    staff = request.active_staff

    table_number = request.POST.get('table_number', '').strip()
    notes = request.POST.get('notes', '').strip()
    payment_method = request.POST.get('payment_method', '').strip()
    if payment_method not in ('cash', 'transfer', 'card'):
        payment_method = ''

    if not table_number:
        messages.error(request, "Selecciona o indica el número de mesa.")
        return redirect('waiter_dashboard', slug=business.slug)

    now_local = timezone.localtime(timezone.now())
    existing_open = business.orders.filter(
        created_at__date=now_local.date(),
        table_number__iexact=table_number,
        table_closed=False,
        is_paid=False,
    ).exclude(status='cancelled').first()
    if existing_open:
        messages.error(
            request,
            f"La Mesa {table_number} ya está ocupada (pedido {existing_open.short_code}). Abre 'Mis Mesas' para agregar ítems de forma incremental."
        )
        return redirect('waiter_dashboard', slug=business.slug)

    waiter_label = _get_waiter_display_name(request, staff)
    order = Order.objects.create(
        business=business,
        waiter=request.user if (staff is None and request.user.is_authenticated) else None,
        waiter_staff=staff,
        initial_waiter_staff=staff,
        customer_name=f"Mesa {table_number} (Garzón: {waiter_label})",
        delivery_type='dine_in',
        table_number=table_number,
        payment_method=payment_method,
        notes=notes,
        status='pending',
    )

    total = 0
    created_items = []
    for prod in business.products.filter(is_available=True):
        qty_raw = request.POST.get(f"qty_{prod.id}", '0')
        if qty_raw.isdigit() and int(qty_raw) > 0:
            qty = min(50, int(qty_raw))
            price = prod.active_promo.promo_price if prod.active_promo else prod.base_price
            oi = OrderItem.objects.create(
                order=order,
                product=prod,
                product_name=prod.name,
                unit_price=price,
                quantity=qty,
            )
            created_items.append(oi)
            total += price * qty

    if total == 0 and not order.items.exists():
        order.delete()
        messages.error(request, "Agrega al menos un producto a la comanda.")
        return redirect('waiter_dashboard', slug=business.slug)

    order.total_amount = total
    order.save(update_fields=['total_amount'])
    tickets = _dispatch_items_to_kitchen_tickets(order, created_items, staff=staff, is_addon=False, notes=notes)
    if tickets:
        messages.success(request, f"🧾 Comanda {order.short_code} enviada para Mesa {table_number} ({len(tickets)} ticket(s) a preparación).")
    else:
        messages.success(request, f"🧾 Comanda {order.short_code} enviada para Mesa {table_number}.")
    return redirect('waiter_dashboard', slug=business.slug)


@staff_or_owner_required
@require_POST
def waiter_edit_order(request, slug, order_id):
    denied = _require_staff_roles(request, 'waiter', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    order = get_object_or_404(Order, pk=order_id, business=business)
    staff = getattr(request, 'active_staff', None)
    if (
        staff is not None
        and 'supervisor' not in staff.roles_list
        and order.waiter_staff_id is not None
        and order.waiter_staff_id != staff.id
    ):
        messages.warning(
            request,
            f"La mesa {order.table_number or order.short_code} está asignada a otro garzón. Tómala a tu cargo antes de editarla."
        )
        return redirect('waiter_dashboard', slug=business.slug)

    for item in order.items.all():
        if request.POST.get(f"deliver_{item.id}") == 'on' and not item.is_delivered:
            item.is_delivered = True
            item.delivered_at = timezone.now()
            item.save(update_fields=['is_delivered', 'delivered_at'])

    added_count = 0
    added_items = []
    for prod in business.products.filter(is_available=True):
        qty_raw = (request.POST.get(f"add_qty_{prod.id}") or request.POST.get(f"qty_{prod.id}") or '0').strip()
        if qty_raw.isdigit() and int(qty_raw) > 0:
            qty = min(50, int(qty_raw))
            price = prod.active_promo.promo_price if prod.active_promo else prod.base_price
            oi = OrderItem.objects.create(
                order=order,
                product=prod,
                product_name=prod.name,
                unit_price=price,
                quantity=qty,
                is_delivered=False,
            )
            added_items.append(oi)
            added_count += qty

    extra_notes = request.POST.get('notes', '').strip()
    if extra_notes:
        order.notes = f"{order.notes} | {extra_notes}".strip(' |')
        order.save(update_fields=['notes'])

    order.recalculate_totals()
    if added_count > 0:
        if order.status != 'awaiting_waiter':
            _dispatch_items_to_kitchen_tickets(order, added_items, staff=staff, is_addon=True, notes=extra_notes)
        messages.success(request, f"Se agregaron {added_count} ítem(s) nuevos a {order.short_code} (Mesa {order.table_number}).")
    else:
        messages.success(request, f"Pedido {order.short_code} actualizado.")
    return redirect(f"{reverse('waiter_dashboard', kwargs={'slug': business.slug})}?focus_order={order.id}")


@staff_or_owner_required
@require_POST
def waiter_update_order_status(request, slug, order_id):
    business = request.staff_business
    order = get_object_or_404(Order, pk=order_id, business=business)
    new_status = request.POST.get('status')
    if new_status in ('preparing', 'ready'):
        now = timezone.now()
        update_fields = ['status']
        if new_status == 'preparing' and not order.preparing_started_at:
            order.preparing_started_at = now
            update_fields.append('preparing_started_at')
        if new_status == 'ready':
            order.delivered_at = now
            update_fields.append('delivered_at')
        order.status = new_status
        order.save(update_fields=update_fields)
    return redirect('waiter_dashboard', slug=business.slug)


def _apply_order_payment(order, request, staff=None, is_cashier=False):
    """Valida y aplica cobro, propina, vuelto y referencia de voucher/transferencia a una orden."""
    subtotal_items = sum(item.subtotal for item in order.items.all())

    use_suggested_tip = request.POST.get('use_suggested_tip') == 'on'
    custom_tip_raw = request.POST.get('custom_tip_amount', '').strip()
    if custom_tip_raw.isdigit() and int(custom_tip_raw) > 0:
        order.tip_amount = int(custom_tip_raw)
    elif use_suggested_tip:
        order.tip_amount = round_half_up_int(subtotal_items * 10, 100)
    else:
        order.tip_amount = 0

    payment_method = request.POST.get('payment_method', '').strip()
    if payment_method not in ('cash', 'transfer', 'card', 'payment_link'):
        return False, "Selecciona el medio de pago para cerrar la cuenta.", 0

    order.payment_method = payment_method
    order.payment_reference = request.POST.get('payment_reference', '').strip()[:80]
    coupon_code = request.POST.get('coupon_code', '').strip()
    with transaction.atomic():
        coupon_obj = None
        discount_val = 0
        if coupon_code:
            items_snap = list(order.items.select_related('product', 'product__category').all())
            coupon_obj, discount_val, c_err = _redeem_coupon_for_order(
                order.business, coupon_code, subtotal_items, channel='local', user=None, order_items=items_snap
            )
            if c_err:
                return False, c_err, 0
            if coupon_obj and coupon_obj.discount_type == 'free_product' and coupon_obj.reward_product and discount_val == 0:
                OrderItem.objects.create(
                    order=order,
                    product=coupon_obj.reward_product,
                    product_name=f"{coupon_obj.reward_product.name} (Regalo Cupón)",
                    unit_price=0,
                    quantity=1,
                )

        order.discount_amount = discount_val
        order.applied_coupon_code = coupon_obj.code if coupon_obj else ''
        net_items = max(0, subtotal_items - discount_val)
        total_general = net_items + order.tip_amount
        paid_raw = request.POST.get('payment_amount', '').strip()
        paid_amount = int(paid_raw) if paid_raw.isdigit() else 0

        if payment_method == 'cash':
            if paid_amount < total_general:
                return False, f"El monto recibido en efectivo (${paid_amount}) debe ser mayor o igual al total (${total_general}). Usa 'Exacto' o ingresa el monto.", 0
            order.payment_amount = paid_amount
            order.change_due = paid_amount - total_general
        else:
            order.payment_amount = total_general
            order.change_due = 0

        if order.initial_waiter_staff is None and order.waiter_staff is not None:
            order.initial_waiter_staff = order.waiter_staff
        if is_cashier:
            if staff is not None:
                order.cashier_staff = staff
        else:
            if staff is not None:
                order.waiter_staff = staff
            elif request.user.is_authenticated:
                order.waiter = request.user
                order.waiter_staff = None

        closer_name = _get_waiter_display_name(request, staff)
        now_str = timezone.localtime(timezone.now()).strftime('%H:%M')
        ref_txt = f" · Ref: {order.payment_reference}" if order.payment_reference else ""
        role_prefix = "Cobrado en Caja" if is_cashier else "Cerrado y cobrado"
        close_note = f"[{now_str}] {role_prefix} por: {closer_name}{ref_txt}."
        order.handover_notes = f"{order.handover_notes}\n{close_note}".strip() if order.handover_notes else close_note

        order.total_amount = total_general
        order.is_paid = True
        if order.status in ('awaiting_waiter', 'pending'):
            order.status = 'ready'
        order.table_closed = True if is_cashier else (request.POST.get('release_table') == 'on')
        if not order.delivered_at:
            order.delivered_at = timezone.now()
        was_paid = Order.objects.filter(pk=order.pk).values_list('is_paid', flat=True).first()
        order.save(update_fields=[
            'waiter', 'waiter_staff', 'initial_waiter_staff', 'cashier_staff', 'handover_notes',
            'tip_amount', 'discount_amount', 'applied_coupon_code', 'payment_method', 'payment_reference', 'payment_amount', 'change_due',
            'total_amount', 'is_paid', 'status', 'table_closed', 'delivered_at'
        ])
        if coupon_obj is not None:
            coupon_obj.is_used = True
            coupon_obj.used_at = timezone.now()
            coupon_obj.used_order = order
            coupon_obj.save(update_fields=['is_used', 'used_at', 'used_order'])
        if not was_paid and order.is_paid:
            _process_loyalty_on_paid_order(order)
    return True, "", total_general


@staff_or_owner_required
@require_POST
def waiter_checkout_order(request, slug, order_id):
    denied = _require_staff_roles(request, 'waiter', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    staff = getattr(request, 'active_staff', None)
    if not business.can_waiter_checkout and staff is not None:
        messages.error(request, "Este local restringió el cobro en Garzones. El cobro se realiza exclusivamente en Caja POS.")
        return redirect('waiter_dashboard', slug=business.slug)

    order = get_object_or_404(Order, pk=order_id, business=business)
    if (
        staff is not None
        and 'supervisor' not in staff.roles_list
        and order.waiter_staff_id is not None
        and order.waiter_staff_id != staff.id
    ):
        messages.warning(
            request,
            f"La mesa {order.table_number or order.short_code} está asignada a otro garzón. Tómala a tu cargo antes de cobrarla."
        )
        return redirect('waiter_dashboard', slug=business.slug)

    fail_url = f"{reverse('waiter_dashboard', kwargs={'slug': business.slug})}?focus_order={order.id}"
    if staff is None:
        fail_url += "&modo=admin"

    ok, err_msg, total_general = _apply_order_payment(order, request, staff=staff, is_cashier=False)
    if not ok:
        messages.error(request, err_msg)
        return redirect(fail_url)

    messages.success(
        request,
        f"Cobro registrado para {order.short_code} · Total: ${total_general:,} (Propina: ${order.tip_amount:,})".replace(',', '.')
    )
    ok_url = reverse('waiter_dashboard', kwargs={'slug': business.slug})
    if staff is None:
        ok_url += "?modo=admin"
    return redirect(ok_url)


def _build_cashier_day_summary(business, day_date):
    paid_qs = business.orders.filter(created_at__date=day_date, is_paid=True).exclude(status='cancelled')
    void_qs = business.orders.filter(created_at__date=day_date, status='cancelled')
    return {
        'paid_orders': list(paid_qs.select_related('waiter_staff', 'cashier_staff').prefetch_related('items').order_by('-delivered_at', '-created_at')),
        'voided_orders': list(void_qs.select_related('waiter_staff', 'cashier_staff').order_by('-created_at')),
        'paid_count': paid_qs.count(),
        'void_count': void_qs.count(),
        'total_sales': paid_qs.aggregate(s=Sum('total_amount'))['s'] or 0,
        'total_tips': paid_qs.aggregate(s=Sum('tip_amount'))['s'] or 0,
        'cash_total': paid_qs.filter(payment_method='cash').aggregate(s=Sum('total_amount'))['s'] or 0,
        'card_total': paid_qs.filter(payment_method='card').aggregate(s=Sum('total_amount'))['s'] or 0,
        'transfer_total': paid_qs.filter(payment_method='transfer').aggregate(s=Sum('total_amount'))['s'] or 0,
        'link_total': paid_qs.filter(payment_method='payment_link').aggregate(s=Sum('total_amount'))['s'] or 0,
    }


@staff_or_owner_required
def cashier_dashboard(request, slug):
    """POS táctil de Caja: mesas, retiro/web/WA, agregar productos, venta rápida, anulación y cierre."""
    denied = _require_staff_roles(request, 'cashier', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    staff = getattr(request, 'active_staff', None)
    now_local = timezone.localtime(timezone.now())
    _expire_stale_qr_orders(business)

    unpaid_qs = business.orders.filter(
        created_at__date=now_local.date(),
        is_paid=False,
    ).exclude(status__in=['cancelled', 'qr_expired']).select_related('waiter_staff').prefetch_related('items').order_by('created_at')

    table_orders = []
    other_orders = []
    tip_pct = max(0, min(30, int(getattr(business, 'pos_default_tip_pct', 10) or 10)))
    for ord_obj in unpaid_qs:
        sub = sum(i.subtotal for i in ord_obj.items.all())
        ord_obj.items_subtotal = sub
        ord_obj.tip_10_suggested = round_half_up_int(sub * tip_pct, 100)
        if ord_obj.delivery_type == 'dine_in':
            table_orders.append(ord_obj)
        else:
            other_orders.append(ord_obj)

    summary = _build_cashier_day_summary(business, now_local.date())
    categories = business.product_categories.prefetch_related('subcategories').order_by('name')
    products = business.products.filter(is_available=True).select_related('category').order_by('-is_star_item', 'name')

    return render(request, 'panel_caja.html', {
        'business': business,
        'module_enabled': business.is_cashier_enabled,
        'staff_display_name': _get_waiter_display_name(request, staff),
        'is_owner_admin': _is_waiter_owner_admin(request, business),
        'table_orders': table_orders,
        'other_orders': other_orders,
        'paid_orders': summary['paid_orders'],
        'voided_orders': summary['voided_orders'],
        'cashier_summary': summary,
        'categories': categories,
        'products': products,
        'now_local': now_local,
    })


@staff_or_owner_required
@require_POST
def cashier_checkout_order(request, slug, order_id):
    denied = _require_staff_roles(request, 'cashier', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    if not business.is_cashier_enabled:
        return HttpResponseForbidden("El módulo de Caja está desactivado en este local.")
    staff = getattr(request, 'active_staff', None)
    order = get_object_or_404(Order, pk=order_id, business=business, is_paid=False)

    ok, err_msg, total_general = _apply_order_payment(order, request, staff=staff, is_cashier=True)
    if not ok:
        messages.error(request, err_msg)
        return redirect(f"{reverse('cashier_dashboard', kwargs={'slug': business.slug})}?focus_order={order.id}")

    messages.success(
        request,
        f"Cobro en Caja registrado para {order.short_code} · Total: ${total_general:,}.".replace(',', '.')
    )
    return redirect('cashier_dashboard', slug=business.slug)


@staff_or_owner_required
@require_POST
def cashier_add_items(request, slug, order_id):
    """Permite al cajero agregar productos adicionales a una orden antes de cobrarla."""
    denied = _require_staff_roles(request, 'cashier', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    if not business.is_cashier_enabled:
        return HttpResponseForbidden("El módulo de Caja está desactivado en este local.")
    staff = getattr(request, 'active_staff', None)
    order = get_object_or_404(Order, pk=order_id, business=business, is_paid=False)

    added_count = 0
    added_items = []
    for prod in business.products.filter(is_available=True):
        qty_raw = (request.POST.get(f"add_qty_{prod.id}") or request.POST.get(f"qty_{prod.id}") or '0').strip()
        if qty_raw.isdigit() and int(qty_raw) > 0:
            qty = min(50, int(qty_raw))
            price = prod.active_promo.promo_price if prod.active_promo else prod.base_price
            oi = OrderItem.objects.create(
                order=order,
                product=prod,
                product_name=prod.name,
                unit_price=price,
                quantity=qty,
                is_delivered=False,
            )
            added_items.append(oi)
            added_count += qty

    if added_count > 0:
        order.recalculate_totals()
        if order.status != 'awaiting_waiter':
            _dispatch_items_to_kitchen_tickets(order, added_items, staff=staff, is_addon=True, notes='Agregado en Caja')
        messages.success(request, f"Se agregaron {added_count} ítem(s) a {order.short_code}.")
    else:
        messages.warning(request, "Selecciona al menos 1 producto para agregar.")
    return redirect(f"{reverse('cashier_dashboard', kwargs={'slug': business.slug})}?focus_order={order.id}")


@staff_or_owner_required
@require_POST
def cashier_quick_sale(request, slug):
    """Venta rápida directa en Caja (mostrador / retiro inmediato)."""
    denied = _require_staff_roles(request, 'cashier', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    if not business.is_cashier_enabled:
        return HttpResponseForbidden("El módulo de Caja está desactivado en este local.")
    staff = getattr(request, 'active_staff', None)
    if staff is not None and not business.pos_allow_quick_sale and 'supervisor' not in staff.roles_list:
        messages.error(request, "La Venta Rápida está restringida para cajeros en este local.")
        return redirect('cashier_dashboard', slug=business.slug)
    customer_name = request.POST.get('customer_name', '').strip()[:120] or 'Venta Rápida en Caja'
    notes = request.POST.get('notes', '').strip()
    order = Order.objects.create(
        business=business,
        order_channel='table',
        delivery_type='pickup',
        customer_name=customer_name,
        cashier_staff=staff,
        status='pending',
        notes=notes,
    )

    created_items = []
    total = 0
    for prod in business.products.filter(is_available=True):
        qty_raw = (request.POST.get(f"qty_{prod.id}") or '0').strip()
        if qty_raw.isdigit() and int(qty_raw) > 0:
            qty = min(50, int(qty_raw))
            price = prod.active_promo.promo_price if prod.active_promo else prod.base_price
            oi = OrderItem.objects.create(
                order=order,
                product=prod,
                product_name=prod.name,
                unit_price=price,
                quantity=qty,
            )
            created_items.append(oi)
            total += price * qty

    if not created_items:
        order.delete()
        messages.error(request, "Agrega al menos 1 producto para registrar la venta en Caja.")
        return redirect(f"{reverse('cashier_dashboard', kwargs={'slug': business.slug})}?vista=venta_rapida")

    order.total_amount = total
    order.save(update_fields=['total_amount'])
    _dispatch_items_to_kitchen_tickets(order, created_items, staff=staff, is_addon=False, notes=notes)

    if request.POST.get('charge_now') == '1':
        ok, err_msg, total_general = _apply_order_payment(order, request, staff=staff, is_cashier=True)
        if not ok:
            messages.warning(request, f"Venta {order.short_code} creada sin cobro: {err_msg}")
            return redirect(f"{reverse('cashier_dashboard', kwargs={'slug': business.slug})}?vista=otros&focus_order={order.id}")
        messages.success(request, f"Venta rápida {order.short_code} cobrada por ${total_general:,}.".replace(',', '.'))
        return redirect('cashier_dashboard', slug=business.slug)

    messages.success(request, f"Pedido {order.short_code} registrado en Caja (pendiente de cobro).")
    return redirect(f"{reverse('cashier_dashboard', kwargs={'slug': business.slug})}?vista=otros&focus_order={order.id}")


@staff_or_owner_required
@require_POST
def cashier_void_order(request, slug, order_id):
    """Anula una venta o pedido desde Caja dejando registro de auditoría."""
    denied = _require_staff_roles(request, 'cashier', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    if not business.is_cashier_enabled:
        return HttpResponseForbidden("El módulo de Caja está desactivado en este local.")
    staff = getattr(request, 'active_staff', None)
    if staff is not None and not business.pos_allow_void_order and 'supervisor' not in staff.roles_list:
        messages.error(request, "La anulación de ventas está restringida al Administrador o Encargado.")
        return redirect('cashier_dashboard', slug=business.slug)
    order = get_object_or_404(Order, pk=order_id, business=business)

    reason = request.POST.get('void_reason', '').strip()[:180] or 'Anulado en Caja'
    actor_name = _get_waiter_display_name(request, staff)
    now_str = timezone.localtime(timezone.now()).strftime('%H:%M')
    note = f"[{now_str}] ANULADO en Caja por {actor_name}: {reason}"

    order.status = 'cancelled'
    order.is_paid = False
    order.table_closed = True
    order.void_reason = reason
    if staff is not None:
        order.cashier_staff = staff
    order.handover_notes = f"{order.handover_notes}\n{note}".strip() if order.handover_notes else note
    order.save(update_fields=['status', 'is_paid', 'table_closed', 'void_reason', 'cashier_staff', 'handover_notes'])
    order.kitchen_tickets.exclude(status__in=['delivered', 'cancelled']).update(status='cancelled')
    messages.info(request, f"Venta/Pedido {order.short_code} anulado correctamente.")
    return redirect('cashier_dashboard', slug=business.slug)


@staff_or_owner_required
def pos_print_ticket(request, slug, ticket_id):
    """Vista térmica (80mm / 58mm) imprimible para comanda física de Cocina o Barra."""
    denied = _require_staff_roles(request, 'kitchen', 'bar', 'waiter', 'cashier', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    ticket = get_object_or_404(KitchenTicket, pk=ticket_id, business=business)
    return render(request, 'pos_print_ticket.html', {
        'business': business,
        'ticket': ticket,
        'order': ticket.order,
        'items': list(ticket.items.all()),
        'print_mode': 'ticket',
        'auto_print': request.GET.get('auto') == '1',
    })


@staff_or_owner_required
def pos_print_order_receipt(request, slug, order_id):
    """Vista térmica (80mm / 58mm) imprimible para comprobante / comanda completa de un pedido."""
    denied = _require_staff_roles(request, 'waiter', 'cashier', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    order = get_object_or_404(Order, pk=order_id, business=business)
    items = list(order.items.all())
    subtotal = sum(i.subtotal for i in items)
    return render(request, 'pos_print_ticket.html', {
        'business': business,
        'ticket': None,
        'order': order,
        'items': items,
        'subtotal': subtotal,
        'print_mode': 'order',
        'auto_print': request.GET.get('auto') == '1',
    })


@staff_or_owner_required
def cashier_closing_report(request, slug):
    """Reporte imprimible de Cierre de Caja del día."""
    denied = _require_staff_roles(request, 'cashier', 'supervisor')
    if denied:
        return denied
    business = request.staff_business
    staff = getattr(request, 'active_staff', None)
    now_local = timezone.localtime(timezone.now())
    summary = _build_cashier_day_summary(business, now_local.date())
    return render(request, 'reporte_cierre_caja.html', {
        'business': business,
        'staff_display_name': _get_waiter_display_name(request, staff),
        'now_local': now_local,
        'summary': summary,
    })


@staff_or_owner_required
@require_POST
def waiter_admin_table_action(request, slug, order_id):
    """Permite al administrador del local liberar una mesa o cancelar un pedido ocupado."""
    business = get_object_or_404(Business, slug=slug)
    staff = getattr(request, 'active_staff', None)
    is_owner_admin = (
        staff is None
        and request.user.is_authenticated
        and (request.user.is_superuser or business.owner_id == request.user.id)
    )
    if not is_owner_admin:
        messages.error(request, 'Solo el administrador del local puede ejecutar esta acción.')
        return redirect('waiter_dashboard', slug=slug)

    order = get_object_or_404(Order, id=order_id, business=business)
    action = request.POST.get('action', '').strip()

    if action == 'cancel':
        closer_name = _get_waiter_display_name(request, staff)
        now_str = timezone.localtime(timezone.now()).strftime('%H:%M')
        cancel_note = f"[{now_str}] Pedido cancelado y mesa liberada por: {closer_name}."
        order.handover_notes = f"{order.handover_notes}\n{cancel_note}".strip() if order.handover_notes else cancel_note
        order.status = 'cancelled'
        order.table_closed = True
        order.save(update_fields=['status', 'table_closed', 'handover_notes'])
        messages.warning(request, f'Pedido {order.order_code} cancelado y mesa liberada.')
    else:
        messages.error(request, 'Acción administrativa no reconocida.')

    return redirect(f"{reverse('waiter_dashboard', args=[slug])}?modo=admin")


# ==============================================================================
# 3. CONSOLA VISUAL SUPERADMIN (/superadmin/)
# ==============================================================================

def _is_superadmin(user):
    return user.is_authenticated and (user.is_superuser or user.is_staff)


def _wants_json(request):
    return (
        request.headers.get('X-Requested-With') == 'fetch'
        or 'application/json' in request.headers.get('Accept', '')
    )


def _json_or_redirect(request, payload, redirect_url='/superadmin/', status=200):
    if _wants_json(request):
        return JsonResponse(payload, status=status)
    return redirect(redirect_url)


@user_passes_test(_is_superadmin, login_url='panel_login')
def superadmin_dashboard(request):
    _ensure_governance_modules()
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

    if q:
        businesses_qs = Business.objects.select_related(
            'owner', 'category', 'operation_type', 'membership_plan'
        ).filter(
            Q(name__icontains=q)
            | Q(commune__icontains=q)
            | Q(rut__icontains=q)
            | Q(owner__username__icontains=q)
            | Q(owner__first_name__icontains=q)
            | Q(owner__profile__rut__icontains=q)
        ).order_by('-created_at')[:40]
    else:
        businesses_qs = []

    business_stats = {
        'total': Business.objects.count(),
        'active_approved': Business.objects.filter(is_active=True, is_approved=True).count(),
        'pending_approval': Business.objects.filter(is_approved=False).count(),
        'featured': Business.objects.filter(is_featured=True, is_active=True).count(),
        'paused': Business.objects.filter(is_active=False).count(),
        'by_category': list(
            Business.objects.values('category__name', 'category__icon')
            .annotate(total=Count('id'))
            .order_by('-total', 'category__name')
        ),
        'by_plan': list(
            Business.objects.values('membership_plan__name')
            .annotate(total=Count('id'))
            .order_by('-total', 'membership_plan__name')
        ),
        'top_communes': list(
            Business.objects.values('commune')
            .annotate(total=Count('id'))
            .order_by('-total', 'commune')[:8]
        ),
        'regions': list(
            Business.objects.exclude(region='').values_list('region', flat=True).distinct().order_by('region')
        ),
    }

    events_qs = AnalyticsEvent.objects.filter(created_at__gte=since_dt)
    orders_qs = Order.objects.filter(created_at__gte=since_dt)

    applications_qs = BusinessApplication.objects.select_related(
        'existing_owner', 'category', 'operation_type', 'created_business'
    ).order_by('created_at')
    if q:
        applications_qs = applications_qs.filter(
            Q(business_name__icontains=q)
            | Q(owner_full_name__icontains=q)
            | Q(owner_rut__icontains=q)
            | Q(commune__icontains=q)
            | Q(email__icontains=q)
        )
    unlinked_attention_businesses = list(
        Business.objects.filter(source_application__isnull=True)
        .filter(Q(is_approved=False) | Q(is_active=False) | Q(appeal_pending=True))
        .select_related('owner', 'category', 'operation_type', 'membership_plan')
        .order_by('created_at')
    )
    unlinked_pending_count = sum(1 for b in unlinked_attention_businesses if not b.is_approved or b.appeal_pending)
    unlinked_attention_serialized = [_serialize_business_for_superadmin(b) for b in unlinked_attention_businesses]

    appeals_count = (
        BusinessApplication.objects.filter(status='appealed').count()
        + sum(1 for b in unlinked_attention_businesses if b.appeal_pending)
    )
    pending_applications_count = BusinessApplication.objects.filter(
        Q(status__in=['pending_email', 'pending_review', 'needs_info', 'appealed'])
        | Q(created_business__is_approved=False)
    ).count() + unlinked_pending_count

    regions_communes_map = {}
    for reg, com in Business.objects.exclude(region='').values_list('region', 'commune').distinct():
        r_clean = (reg or '').strip()
        c_clean = (com or '').strip()
        if r_clean:
            regions_communes_map.setdefault(r_clean, set())
            if c_clean:
                regions_communes_map[r_clean].add(c_clean)
    for reg, com in BusinessApplication.objects.exclude(region='').values_list('region', 'commune').distinct():
        r_clean = (reg or '').strip()
        c_clean = (com or '').strip()
        if r_clean:
            regions_communes_map.setdefault(r_clean, set())
            if c_clean:
                regions_communes_map[r_clean].add(c_clean)
    regions_communes_sorted = {r: sorted(list(cs)) for r, cs in sorted(regions_communes_map.items())}

    now_utc = timezone.now()
    active_tokens_base = TurnLoginToken.objects.filter(
        is_active=True, revoked_at__isnull=True, expires_at__gt=now_utc
    )
    security_token_alerts = list(
        active_tokens_base.select_related('user', 'staff', 'staff__business')
        .filter(failed_attempts__gte=3)
        .order_by('-failed_attempts', '-created_at')[:10]
    )
    user_stats = {
        'total': User.objects.count(),
        'active': User.objects.filter(is_active=True).count(),
        'active_sessions_count': Session.objects.filter(expire_date__gt=now_utc).count(),
        'by_role': list(
            UserProfile.objects.values('role')
            .annotate(total=Count('id'))
            .order_by('-total')
        ),
        'no_token_count': UserProfile.objects.filter(require_turn_token=False).count(),
        'active_tokens_count': active_tokens_base.count(),
        'active_staff_tokens_count': active_tokens_base.filter(staff__isnull=False).count(),
        'active_user_tokens_count': active_tokens_base.filter(user__isnull=False).count(),
    }

    kpis = {
        'total_businesses': Business.objects.count(),
        'approved_businesses': Business.objects.filter(is_approved=True, is_active=True).count(),
        'qr_scans': events_qs.filter(event_type='qr_scan').count(),
        'web_views': events_qs.filter(event_type='web_view').count(),
        'whatsapp_clicks': events_qs.filter(event_type='click_whatsapp').count(),
        'orders_count': orders_qs.exclude(status='cancelled').count(),
        'gmv_total': orders_qs.exclude(status='cancelled').aggregate(s=Sum('total_amount'))['s'] or 0,
    }

    for default_code, default_name, default_notes in (
        ('mod_web_orders', 'Pedidos Web (Clientes Registrados)', 'Habilita pedidos web directos con cuenta de cliente.'),
        ('mod_whatsapp_orders', 'Pedidos por WhatsApp', 'Habilita pedidos vía WhatsApp y confirmación previa antes de cocina.'),
        ('mod_payment_links', 'Enlaces de Pago Externo (Web)', 'Permite a los comercios configurar su enlace de pago externo en pedidos Web.'),
        ('mod_multi_entity_profiles', 'Perfiles Múltiples (Servicios y Anunciantes)', 'Habilita registro de Prestadores de Servicios y Anunciantes.'),
        ('staff_email_verification', 'Verificación por Correo para Personal', 'Exige código/enlace al correo al iniciar turno de personal (si se desactiva, ingresan solo con RUT y clave).'),
    ):
        SystemModuleVersion.objects.get_or_create(
            code=default_code,
            defaults={
                'name': default_name,
                'active_version': 'v4.0',
                'stage': 'stable',
                'is_enabled_globally': True,
                'notes': default_notes,
            },
        )

    system_modules_list = list(SystemModuleVersion.objects.prefetch_related('pilot_businesses').all())
    registered_module_codes = set()
    for mod in system_modules_list:
        mod.is_connected = mod.code in CONNECTED_MODULE_CODES
        mod.pilot_ids = set(mod.pilot_businesses.values_list('id', flat=True))
        registered_module_codes.add(mod.code)

    available_module_choices = [
        (code, label) for code, label in PLATFORM_MODULE_CATALOG.items()
        if code not in registered_module_codes
    ]

    territory_items = []
    territory_regions = list(CHILE_REGIONS_COMMUNES.keys())
    try:
        if not TerritoryCommune.objects.exists():
            sync_chile_territories()
        t_qs = TerritoryCommune.objects.all().order_by('order', 'region', 'commune')
        territory_items = [
            {'id': t.id, 'region': t.region, 'commune': t.commune, 'is_active': bool(t.is_active)}
            for t in t_qs
        ]
        if territory_items:
            seen_regs = []
            for item in territory_items:
                if item['region'] not in seen_regs:
                    seen_regs.append(item['region'])
            territory_regions = seen_regs
    except Exception:
        territory_items = []

    AdFormat.ensure_defaults()
    scr_q = (request.GET.get('scr_q') or '').strip()
    scr_cat = (request.GET.get('scr_cat') or '').strip()
    scr_status = (request.GET.get('scr_status') or 'all').strip()

    all_screens_base = list(
        DigitalScreen.objects.select_related('business', 'business__category', 'business__screen_plan').order_by('-created_at')
    )
    scr_online_count = sum(1 for s in all_screens_base if s.is_active and s.is_online_recent)
    scr_updated_count = sum(1 for s in all_screens_base if s.is_active and s.is_up_to_date)
    scr_outdated_count = sum(1 for s in all_screens_base if s.is_active and s.is_bound and not s.is_up_to_date)
    scr_offline_count = sum(1 for s in all_screens_base if s.is_active and s.is_bound and not s.is_online_recent)
    scr_unbound_count = sum(1 for s in all_screens_base if not s.is_bound)

    filtered_screens = []
    for s in all_screens_base:
        if scr_q:
            haystack = f"{s.name} {s.business.name} {s.business.rut} {s.bound_device_id} {s.bound_device_name}".lower()
            if scr_q.lower() not in haystack:
                continue
        if scr_cat and str(s.business.category_id or '') != scr_cat:
            continue
        if scr_status == 'online' and not (s.is_active and s.is_online_recent):
            continue
        elif scr_status == 'updated' and not (s.is_active and s.is_up_to_date):
            continue
        elif scr_status == 'outdated' and not (s.is_active and s.is_bound and not s.is_up_to_date):
            continue
        elif scr_status == 'offline' and not (s.is_active and s.is_bound and not s.is_online_recent):
            continue
        elif scr_status == 'paused' and s.is_active:
            continue
        elif scr_status == 'unbound' and s.is_bound:
            continue
        filtered_screens.append(s)

    cat_counts = {}
    for s in all_screens_base:
        cname = s.business.category.name if s.business.category else 'Sin rubro'
        cat_counts[cname] = cat_counts.get(cname, 0) + 1
    total_scr_for_pct = max(1, len(all_screens_base))
    screen_cat_chart = [
        {'name': k, 'count': v, 'pct': round((v / total_scr_for_pct) * 100)}
        for k, v in sorted(cat_counts.items(), key=lambda x: -x[1])[:6]
    ]
    pending_screen_quotas = list(
        ScreenQuotaRequest.objects.filter(status='pending').select_related('business').order_by('-created_at')[:30]
    )

    return render(request, 'panel_superadmin.html', {
        'screen_plans': ScreenPlan.objects.all().order_by('order', 'free_screens_included'),
        'digital_screens_list': filtered_screens[:100],
        'pending_screen_quotas': pending_screen_quotas,
        'scr_q': scr_q,
        'scr_cat': scr_cat,
        'scr_status': scr_status,
        'screen_kpis': {
            'total': len(all_screens_base),
            'online': scr_online_count,
            'updated': scr_updated_count,
            'outdated': scr_outdated_count,
            'offline': scr_offline_count,
            'unbound': scr_unbound_count,
            'pending_quotas': len(pending_screen_quotas),
        },
        'screen_cat_chart': screen_cat_chart,
        'period': period,
        'q': q,
        'kpis': kpis,
        'applications': applications_qs[:100],
        'unlinked_attention_businesses_json': _safe_json(unlinked_attention_serialized),
        'pending_applications_count': pending_applications_count,
        'appeals_count': appeals_count,
        'regions_list': sorted(list(regions_communes_sorted.keys())),
        'regions_communes_json': _safe_json(regions_communes_sorted),
        'territory_items_json': _safe_json(territory_items),
        'territory_regions': territory_regions,
        'businesses': businesses_qs,
        'business_stats': business_stats,
        'all_businesses_for_pilot': Business.objects.filter(is_active=True).select_related('owner', 'owner__profile').order_by('name').only(
            'id', 'name', 'commune', 'rut', 'owner__username', 'owner__first_name', 'owner__email', 'owner__profile__rut'
        ),
        'plans': MembershipPlan.objects.all().order_by('tier_level'),
        'categories': BusinessCategory.objects.all().order_by('name'),
        'operation_types': OperationType.objects.all().order_by('name'),
        'orders': Order.objects.select_related('business').all()[:50],
        'order_statuses': Order.STATUS_CHOICES,
        'promotions': Promotion.objects.select_related('business').all()[:50],
        'banners': AdBanner.objects.select_related('owner', 'ad_format').prefetch_related('target_categories', 'excluded_categories').all(),
        'ad_formats': AdFormat.objects.all(),
        'ad_wallets': AdWallet.objects.select_related('user').order_by('-balance_clp')[:30],
        'pending_ad_recharges': AdRechargeRequest.objects.filter(status='pending').select_related('user')[:30],
        'pending_ad_banners': AdBanner.objects.filter(approval_status='pending_review').select_related('owner', 'business', 'ad_format').prefetch_related('excluded_categories')[:30],
        'banner_slots': AdBanner.SLOT_CHOICES,
        'system_modules': system_modules_list,
        'available_module_choices': available_module_choices,
        'module_stages': SystemModuleVersion.STAGE_CHOICES,
        'user_stats': user_stats,
        'user_roles': UserProfile.ROLE_CHOICES,
        'security_token_alerts': security_token_alerts,
        'platform_settings': PlatformSettings.get_solo(),
        'google_oauth_config': get_google_oauth_config(),
    })


def _ensure_application_owner_profile(app_obj, approve_identity=False, verify_email=False):
    """Obtiene o crea el usuario propietario y su perfil para una postulación."""
    owner_user = app_obj.existing_owner
    if owner_user is None:
        base_username = app_obj.username or f"locatario_{str(app_obj.id)[:8]}"
        final_username = base_username
        idx = 1
        while User.objects.filter(username__iexact=final_username).exists():
            final_username = f"{base_username}_{idx}"
            idx += 1
        owner_user = User.objects.create(
            username=final_username,
            email=normalize_email(app_obj.email),
            first_name=app_obj.owner_full_name[:150],
            password=app_obj.password_hash or User.objects.make_random_password(),
            is_active=bool(verify_email or app_obj.email_verified),
        )
        app_obj.existing_owner = owner_user

    if (verify_email or app_obj.email_verified) and not owner_user.is_active:
        owner_user.is_active = True
        owner_user.save(update_fields=['is_active'])

    profile, created = UserProfile.objects.get_or_create(
        user=owner_user,
        defaults={
            'rut': format_rut(app_obj.owner_rut),
            'phone': app_obj.phone,
            'role': 'comerciante',
            'email_verified': bool(verify_email or app_obj.email_verified),
            'identity_status': 'approved' if approve_identity else 'unverified',
            'identity_reviewed_at': timezone.now() if approve_identity else None,
            'identity_document': app_obj.owner_identity_document,
        }
    )
    prof_updates = []
    if not created and profile.role == 'cliente':
        profile.role = 'comerciante'
        prof_updates.append('role')
    if (verify_email or app_obj.email_verified) and not profile.email_verified:
        profile.email_verified = True
        prof_updates.append('email_verified')
    if not profile.rut and app_obj.owner_rut:
        profile.rut = format_rut(app_obj.owner_rut)
        prof_updates.append('rut')
    if not profile.phone and app_obj.phone:
        profile.phone = app_obj.phone
        prof_updates.append('phone')
    if approve_identity and profile.identity_status != 'approved':
        profile.identity_status = 'approved'
        profile.identity_reviewed_at = timezone.now()
        prof_updates.extend(['identity_status', 'identity_reviewed_at'])
    if app_obj.owner_identity_document and not profile.identity_document:
        profile.identity_document = app_obj.owner_identity_document
        prof_updates.append('identity_document')
    if prof_updates:
        profile.save(update_fields=list(set(prof_updates)))

    return owner_user, profile


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_application_action(request, app_id):
    app_obj = get_object_or_404(BusinessApplication, pk=app_id)
    action = request.POST.get('action', '').strip()
    admin_notes = request.POST.get('admin_notes', '').strip()
    if action not in ('verify_email_manual', 'approve_owner_identity'):
        app_obj.admin_notes = admin_notes
    app_obj.reviewed_by = request.user
    app_obj.reviewed_at = timezone.now()

    msg = ''
    if action == 'verify_email_manual':
        with transaction.atomic():
            app_obj.email_verified = True
            if app_obj.status == 'pending_email':
                app_obj.status = 'pending_review'
            if app_obj.existing_owner:
                _ensure_application_owner_profile(app_obj, verify_email=True)
            app_obj.save(update_fields=['email_verified', 'status', 'reviewed_by', 'reviewed_at', 'updated_at'])
        msg = f"Correo de '{app_obj.owner_full_name or app_obj.email}' validado manualmente por administración."
        if not _wants_json(request):
            messages.success(request, msg)
    elif action == 'approve_owner_identity':
        with transaction.atomic():
            _, profile = _ensure_application_owner_profile(app_obj, approve_identity=True)
            app_obj.save(update_fields=['existing_owner', 'reviewed_by', 'reviewed_at', 'updated_at'])
        msg = f"Identidad de '{app_obj.owner_full_name}' ({profile.rut or app_obj.owner_rut}) aprobada (Paso 1 listo)."
        if not _wants_json(request):
            messages.success(request, msg)
    elif action == 'request_info':
        if not admin_notes:
            return _json_or_redirect(
                request,
                {'ok': False, 'message': 'Ingresa un motivo o qué documentación se solicita antes de enviar el correo.'},
                status=400,
            )
        app_obj.status = 'needs_info'
        app_obj.save(update_fields=['status', 'admin_notes', 'reviewed_by', 'reviewed_at', 'updated_at'])
        if app_obj.created_business:
            app_obj.created_business.is_approved = False
            app_obj.created_business.appeal_pending = False
            app_obj.created_business.admin_notes = admin_notes
            app_obj.created_business.reviewed_at = app_obj.reviewed_at
            app_obj.created_business.save(update_fields=['is_approved', 'appeal_pending', 'admin_notes', 'reviewed_at'])
        if app_obj.email:
            try:
                send_mail(
                    subject=f"Información solicitada sobre tu postulación '{app_obj.business_name}' · MarketCity",
                    message=(
                        f"Hola {app_obj.owner_full_name or app_obj.business_name},\n\n"
                        f"Revisamos tu solicitud de registro para '{app_obj.business_name}' en MarketCity.\n"
                        f"Para continuar con el alta, necesitamos que revises lo siguiente:\n\n"
                        f"Motivo / Detalle:\n{admin_notes}\n\n"
                        f"Acciones a seguir:\n"
                        f"- Responde a este correo o contáctanos por soporte adjuntando los antecedentes solicitados.\n"
                        f"- Una vez recibidos, nuestro equipo retomará tu aprobación de inmediato."
                    ),
                    from_email=None,
                    recipient_list=[app_obj.email],
                    fail_silently=True,
                )
            except Exception:
                pass
        msg = f"Solicitud de información enviada a {app_obj.email} para '{app_obj.business_name}'."
        if not _wants_json(request):
            messages.info(request, msg)
    elif action == 'reject':
        if not admin_notes:
            return _json_or_redirect(
                request,
                {'ok': False, 'message': 'Ingresa el motivo del rechazo para notificar al postulante por correo.'},
                status=400,
            )
        app_obj.status = 'rejected'
        app_obj.save(update_fields=['status', 'admin_notes', 'reviewed_by', 'reviewed_at', 'updated_at'])
        if app_obj.created_business:
            app_obj.created_business.is_approved = False
            app_obj.created_business.is_active = False
            app_obj.created_business.appeal_pending = False
            app_obj.created_business.admin_notes = admin_notes
            app_obj.created_business.reviewed_at = app_obj.reviewed_at
            app_obj.created_business.save(update_fields=['is_approved', 'is_active', 'appeal_pending', 'admin_notes', 'reviewed_at'])
        if app_obj.email:
            register_url = request.build_absolute_uri(reverse('register_business'))
            try:
                send_mail(
                    subject=f"Resultado de tu postulación '{app_obj.business_name}' · MarketCity",
                    message=(
                        f"Hola {app_obj.owner_full_name or app_obj.business_name},\n\n"
                        f"Lamentablemente tu postulación para '{app_obj.business_name}' no fue aprobada en esta revisión.\n\n"
                        f"Motivo informado por administración:\n{admin_notes}\n\n"
                        f"Acciones a seguir:\n"
                        f"- Corrige los datos o documentos indicados y vuelve a enviar tu postulación en:\n{register_url}\n"
                        f"- Si tienes dudas, responde a este correo."
                    ),
                    from_email=None,
                    recipient_list=[app_obj.email],
                    fail_silently=True,
                )
            except Exception:
                pass
        msg = f"Postulación '{app_obj.business_name}' rechazada y notificada a {app_obj.email}."
        if not _wants_json(request):
            messages.warning(request, msg)
    elif action == 'approve':
        approve_identity_flag = request.POST.get('approve_owner_identity') == 'true'
        if not app_obj.email_verified:
            return _json_or_redirect(
                request,
                {
                    'ok': False,
                    'message': 'Primero debes validar el correo electrónico del propietario (automático o manual en el Paso 1).',
                },
                status=400,
            )

        existing_prof = getattr(app_obj.existing_owner, 'profile', None) if app_obj.existing_owner else None
        if (not existing_prof or existing_prof.identity_status != 'approved') and not approve_identity_flag:
            return _json_or_redirect(
                request,
                {
                    'ok': False,
                    'message': 'Debes aprobar primero la identidad (Carnet y RUT) del propietario en el Paso 1.',
                },
                status=400,
            )

        with transaction.atomic():
            owner_user, _ = _ensure_application_owner_profile(
                app_obj,
                approve_identity=True,
                verify_email=True,
            )
            default_plan = MembershipPlan.objects.filter(is_active=True).order_by('tier_level').first()
            if app_obj.created_business:
                biz = app_obj.created_business
                biz.is_approved = True
                biz.is_active = True
                biz.appeal_pending = False
                if app_obj.supporting_document and not biz.supporting_document:
                    biz.supporting_document = app_obj.supporting_document
                    biz.supporting_document_uploaded_at = app_obj.updated_at or app_obj.created_at
                biz.save(update_fields=[
                    'is_approved', 'is_active', 'appeal_pending',
                    'supporting_document', 'supporting_document_uploaded_at',
                ])
            else:
                biz = Business.objects.create(
                    owner=owner_user,
                    entity_type=app_obj.entity_type,
                    is_public_profile=app_obj.is_public_profile,
                    enable_digital_screens_module=(not app_obj.is_public_profile),
                    show_catalog=app_obj.is_public_profile,
                    show_prices=app_obj.is_public_profile,
                    show_promos=app_obj.is_public_profile,
                    show_orders=app_obj.is_public_profile,
                    name=app_obj.business_name,
                    rut=normalize_rut(app_obj.business_rut),
                    legal_name=app_obj.legal_name,
                    category=app_obj.category,
                    operation_type=app_obj.operation_type,
                    membership_plan=default_plan,
                    region=app_obj.region,
                    commune=app_obj.commune,
                    address=app_obj.address,
                    latitude=app_obj.latitude,
                    longitude=app_obj.longitude,
                    phone_whatsapp=app_obj.whatsapp_orders_phone or app_obj.phone,
                    contact_phone=app_obj.contact_phone or '',
                    contact_email=app_obj.contact_email or '',
                    supporting_document=app_obj.supporting_document,
                    supporting_document_uploaded_at=(app_obj.updated_at or app_obj.created_at) if app_obj.supporting_document else None,
                    is_approved=True,
                    is_active=True,
                )
            app_obj.created_business = biz
            app_obj.email_verified = True
            app_obj.status = 'approved'
            app_obj.save()

        if app_obj.email:
            login_url = request.build_absolute_uri(reverse('panel_login'))
            notes_line = f"\nNotas de administración:\n{admin_notes}\n" if admin_notes else ""
            try:
                send_mail(
                    subject=f"¡Tu local '{app_obj.business_name}' fue aprobado! · MarketCity",
                    message=(
                        f"Hola {app_obj.owner_full_name or app_obj.business_name},\n\n"
                        f"¡Buenas noticias! Tu comercio '{app_obj.business_name}' ya fue dado de alta en MarketCity.\n"
                        f"{notes_line}\n"
                        f"Acciones a seguir:\n"
                        f"1. Ingresa a tu Panel de Locatario en: {login_url}\n"
                        f"2. Configura tus horarios, catálogo de productos y ofertas flash.\n"
                        f"3. Descarga tu código QR imprimible para recibir pedidos."
                    ),
                    from_email=None,
                    recipient_list=[app_obj.email],
                    fail_silently=True,
                )
            except Exception:
                pass
        msg = f"Local '{app_obj.business_name}' dado de alta y notificado a {app_obj.email}."
        if not _wants_json(request):
            messages.success(request, msg)
    else:
        return _json_or_redirect(request, {'ok': False, 'message': 'Acción no reconocida.'}, status=400)

    pending_count = BusinessApplication.objects.filter(
        status__in=('pending_email', 'pending_review', 'needs_info', 'appealed')
    ).count()
    owner_prof = getattr(app_obj.existing_owner, 'profile', None) if app_obj.existing_owner else None
    return _json_or_redirect(request, {
        'ok': True,
        'app_id': str(app_obj.id),
        'status': app_obj.status,
        'status_label': app_obj.get_status_display(),
        'email_verified': app_obj.email_verified,
        'owner_identity_status': owner_prof.identity_status if owner_prof else 'unverified',
        'owner_identity_label': owner_prof.get_identity_status_display() if owner_prof else 'Sin verificar',
        'admin_notes': app_obj.admin_notes,
        'pending_count': pending_count,
        'message': msg,
    })


def _serialize_business_for_superadmin(biz):
    def tri_str(v):
        if v is True:
            return 'true'
        if v is False:
            return 'false'
        return 'inherit'

    doc_url = ''
    if biz.supporting_document:
        try:
            doc_url = biz.supporting_document.url
        except Exception:
            doc_url = ''
    elif hasattr(biz, 'source_application') and biz.source_application and biz.source_application.supporting_document:
        try:
            doc_url = biz.source_application.supporting_document.url
        except Exception:
            doc_url = ''

    return {
        'id': str(biz.id),
        'action_url': reverse('superadmin_business_action', args=[biz.id]),
        'profile_url': reverse('business_profile', args=[biz.slug]),
        'entity_type': biz.entity_type,
        'entity_type_label': biz.get_entity_type_display(),
        'name': biz.name,
        'slug': biz.slug,
        'rut': biz.rut or '',
        'legal_name': biz.legal_name or '',
        'owner_username': biz.owner.username if biz.owner else '',
        'owner_name': biz.owner.first_name if biz.owner else '',
        'owner_email': biz.owner.email if biz.owner else '',
        'category_id': str(biz.category_id) if biz.category_id else '',
        'category_name': biz.category.name if biz.category else 'Sin rubro',
        'operation_type_id': str(biz.operation_type_id) if biz.operation_type_id else '',
        'operation_type_name': biz.operation_type.name if biz.operation_type else 'Sin modalidad',
        'membership_plan_id': str(biz.membership_plan_id) if biz.membership_plan_id else '',
        'membership_plan_name': biz.membership_plan.name if biz.membership_plan else 'Sin plan',
        'region': biz.region or '',
        'commune': biz.commune or '',
        'address': biz.address or '',
        'phone_whatsapp': biz.phone_whatsapp or '',
        'website': biz.website or '',
        'table_count': biz.table_count or 0,
        'is_approved': bool(biz.is_approved),
        'is_featured': bool(biz.is_featured),
        'is_active': bool(biz.is_active),
        'admin_notes': biz.admin_notes or '',
        'appeal_pending': bool(biz.appeal_pending),
        'appeal_message': biz.appeal_message or '',
        'appealed_at': timezone.localtime(biz.appealed_at).strftime('%d/%m/%Y %H:%M') if biz.appealed_at else '',
        'allow_appeal_upload': bool(biz.allow_appeal_upload),
        'doc_url': doc_url,
        'doc_uploaded_at': timezone.localtime(biz.supporting_document_uploaded_at).strftime('%d/%m/%Y %H:%M') if biz.supporting_document_uploaded_at else '',
        'admin_show_catalog': tri_str(biz.admin_show_catalog),
        'admin_show_prices': tri_str(biz.admin_show_prices),
        'admin_show_promos': tri_str(biz.admin_show_promos),
        'admin_show_orders': tri_str(biz.admin_show_orders),
        'admin_show_table_orders': tri_str(biz.admin_show_table_orders),
        'admin_show_waiter_panel': tri_str(biz.admin_show_waiter_panel),
        'admin_show_ads': tri_str(biz.admin_show_ads),
    }


@user_passes_test(_is_superadmin, login_url='panel_login')
def superadmin_search_businesses(request):
    q = request.GET.get('q', '').strip()
    region = request.GET.get('region', '').strip()
    commune = request.GET.get('commune', '').strip()
    status_filter = request.GET.get('status', '').strip()
    category_filter = request.GET.get('category', '').strip()
    sort_dir = request.GET.get('sort', '').strip()

    if not q and not region and not commune and not status_filter and not category_filter:
        return JsonResponse({'ok': True, 'results': []})

    qs = Business.objects.select_related(
        'owner', 'category', 'operation_type', 'membership_plan'
    ).all()
    if region:
        qs = qs.filter(region__iexact=region)
    if commune:
        qs = qs.filter(commune__iexact=commune)
    if category_filter == 'none':
        qs = qs.filter(category__isnull=True)
    elif category_filter.isdigit():
        qs = qs.filter(category_id=int(category_filter))
    if status_filter == 'pending':
        qs = qs.filter(is_approved=False)
    elif status_filter == 'paused':
        qs = qs.filter(is_active=False)
    elif status_filter == 'featured':
        qs = qs.filter(is_featured=True, is_active=True)
    if q:
        qs = qs.filter(
            Q(name__icontains=q)
            | Q(region__icontains=q)
            | Q(commune__icontains=q)
            | Q(rut__icontains=q)
            | Q(legal_name__icontains=q)
            | Q(owner__username__icontains=q)
            | Q(owner__first_name__icontains=q)
            | Q(owner__email__icontains=q)
            | Q(owner__profile__rut__icontains=q)
        )
    if sort_dir == 'asc':
        qs = qs.order_by('created_at', 'name')
    elif sort_dir == 'desc':
        qs = qs.order_by('-created_at', 'name')
    else:
        qs = qs.order_by('-is_featured', 'name')
    results = [_serialize_business_for_superadmin(b) for b in qs[:40]]
    return JsonResponse({'ok': True, 'results': results})


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_business_action(request, business_id):
    biz = get_object_or_404(Business, pk=business_id)
    action = request.POST.get('action')
    msg = f"Actualizado {biz.name}."

    def parse_tri_state(val):
        if val == 'true':
            return True
        if val == 'false':
            return False
        return None

    if action == 'toggle_approve':
        biz.is_approved = not biz.is_approved
        if biz.is_approved:
            biz.is_active = True
            biz.appeal_pending = False
        else:
            biz.is_active = False
        biz.save(update_fields=['is_approved', 'is_active', 'appeal_pending'])
        msg = f"{biz.name}: {'Aprobado y activado' if biz.is_approved else 'Pendiente de aprobación (pausado)'}."
    elif action == 'toggle_featured':
        biz.is_featured = not biz.is_featured
        biz.save(update_fields=['is_featured'])
        msg = f"{biz.name}: {'Destacado' if biz.is_featured else 'Estándar'}."
    elif action == 'toggle_active':
        if not biz.is_active and not biz.is_approved:
            return _json_or_redirect(
                request,
                {'ok': False, 'message': f"No se puede activar '{biz.name}' porque está pendiente de aprobación."},
                status=400,
            )
        biz.is_active = not biz.is_active
        biz.save(update_fields=['is_active'])
        msg = f"{biz.name}: {'Activo' if biz.is_active else 'Pausado'}."
    elif action == 'reject_with_email':
        admin_notes = request.POST.get('admin_notes', '').strip()
        if not admin_notes:
            return _json_or_redirect(
                request,
                {'ok': False, 'message': 'Ingresa el motivo del rechazo o baja para notificar al comercio.'},
                status=400,
            )
        biz.is_approved = False
        biz.is_active = False
        biz.appeal_pending = False
        biz.allow_appeal_upload = request.POST.get('allow_appeal_upload', 'true') == 'true'
        biz.admin_notes = admin_notes
        biz.reviewed_at = timezone.now()
        biz.save(update_fields=['is_approved', 'is_active', 'appeal_pending', 'allow_appeal_upload', 'admin_notes', 'reviewed_at'])
        owner_email = biz.owner.email if biz.owner else ''
        if owner_email:
            panel_url = request.build_absolute_uri(reverse('owner_dashboard'))
            try:
                send_mail(
                    subject=f"Notificación sobre tu comercio '{biz.name}' · MarketCity",
                    message=(
                        f"Hola {biz.owner.first_name or biz.owner.username},\n\n"
                        f"Te informamos que tu comercio '{biz.name}' fue dado de baja / pausado en revisión.\n\n"
                        f"Motivo informado por administración:\n{admin_notes}\n\n"
                        f"Acciones a seguir:\n"
                        f"- Revisa la información de tu local en tu panel ({panel_url}) o responde a este correo con las correcciones solicitadas."
                    ),
                    from_email=None,
                    recipient_list=[owner_email],
                    fail_silently=True,
                )
            except Exception:
                pass
        msg = f"'{biz.name}' dado de baja/rechazado y notificado a {owner_email or 'propietario'}."
    elif action == 'update_plan_overrides':
        plan_id = request.POST.get('membership_plan_id')
        biz.membership_plan_id = int(plan_id) if (plan_id and plan_id.isdigit()) else None
        biz.admin_show_catalog = parse_tri_state(request.POST.get('admin_show_catalog'))
        biz.admin_show_prices = parse_tri_state(request.POST.get('admin_show_prices'))
        biz.admin_show_promos = parse_tri_state(request.POST.get('admin_show_promos'))
        biz.admin_show_orders = parse_tri_state(request.POST.get('admin_show_orders'))
        biz.admin_show_table_orders = parse_tri_state(request.POST.get('admin_show_table_orders'))
        biz.admin_show_waiter_panel = parse_tri_state(request.POST.get('admin_show_waiter_panel'))
        biz.admin_show_ads = parse_tri_state(request.POST.get('admin_show_ads'))
        biz.save()
        msg = f"Plan y permisos guardados para {biz.name}."
        if not _wants_json(request):
            messages.success(request, msg)
    elif action == 'update_full':
        new_name = request.POST.get('name', '').strip()
        if not new_name:
            return _json_or_redirect(request, {'ok': False, 'message': 'El nombre del comercio es obligatorio.'}, status=400)
        biz.name = new_name
        et = request.POST.get('entity_type', '').strip()
        if et in dict(Business.ENTITY_TYPE_CHOICES):
            biz.entity_type = et
        biz.rut = normalize_rut(request.POST.get('rut', ''))
        biz.legal_name = request.POST.get('legal_name', '').strip()
        cat_id = request.POST.get('category_id', '')
        biz.category_id = int(cat_id) if cat_id.isdigit() else None
        op_id = request.POST.get('operation_type_id', '')
        biz.operation_type_id = int(op_id) if op_id.isdigit() else None
        plan_id = request.POST.get('membership_plan_id', '')
        biz.membership_plan_id = int(plan_id) if plan_id.isdigit() else None
        biz.region = request.POST.get('region', '').strip() or biz.region
        biz.commune = request.POST.get('commune', '').strip() or biz.commune
        biz.address = request.POST.get('address', '').strip()
        biz.phone_whatsapp = request.POST.get('phone_whatsapp', '').strip()
        biz.website = request.POST.get('website', '').strip()
        t_count = request.POST.get('table_count', '').strip()
        if t_count.isdigit():
            biz.table_count = int(t_count)

        was_approved = biz.is_approved
        biz.is_approved = request.POST.get('is_approved') == 'true'
        biz.is_featured = request.POST.get('is_featured') == 'true'
        if not biz.is_approved:
            biz.is_active = False
        elif not was_approved and biz.is_approved:
            biz.is_active = True
            biz.appeal_pending = False
        else:
            biz.is_active = request.POST.get('is_active') == 'true'
        if 'allow_appeal_upload' in request.POST:
            biz.allow_appeal_upload = request.POST.get('allow_appeal_upload') == 'true'

        biz.admin_show_catalog = parse_tri_state(request.POST.get('admin_show_catalog'))
        biz.admin_show_prices = parse_tri_state(request.POST.get('admin_show_prices'))
        biz.admin_show_promos = parse_tri_state(request.POST.get('admin_show_promos'))
        biz.admin_show_orders = parse_tri_state(request.POST.get('admin_show_orders'))
        biz.admin_show_table_orders = parse_tri_state(request.POST.get('admin_show_table_orders'))
        biz.admin_show_waiter_panel = parse_tri_state(request.POST.get('admin_show_waiter_panel'))
        biz.admin_show_ads = parse_tri_state(request.POST.get('admin_show_ads'))
        biz.save()
        msg = f"Ficha completa actualizada para {biz.name}."
        if not _wants_json(request):
            messages.success(request, msg)

    return _json_or_redirect(request, {
        'ok': True,
        'business_id': str(biz.id),
        'is_approved': biz.is_approved,
        'is_featured': biz.is_featured,
        'is_active': biz.is_active,
        'business': _serialize_business_for_superadmin(biz),
        'message': msg,
    })


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_promo_action(request, promo_id):
    promo = get_object_or_404(Promotion, pk=promo_id)
    action = request.POST.get('action', 'toggle')
    if action == 'delete':
        promo.delete()
        return _json_or_redirect(request, {'ok': True, 'deleted': True, 'message': 'Promoción eliminada.'})
    promo.is_active = not promo.is_active
    promo.save(update_fields=['is_active'])
    return _json_or_redirect(request, {
        'ok': True,
        'is_active': promo.is_active,
        'message': f"Promo '{promo.title}': {'Activa' if promo.is_active else 'Pausada'}.",
    })


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_ad_settings_action(request):
    cfg = PlatformSettings.get_solo()
    try:
        cfg.default_ad_cpc_clp = max(1, int(request.POST.get('default_ad_cpc_clp', cfg.default_ad_cpc_clp) or 50))
    except ValueError:
        pass
    try:
        cfg.default_ad_cpv_clp = max(0, int(request.POST.get('default_ad_cpv_clp', cfg.default_ad_cpv_clp) or 0))
    except ValueError:
        pass
    cfg.save(update_fields=['default_ad_cpc_clp', 'default_ad_cpv_clp', 'updated_at'])
    messages.success(request, f"✓ Costos globales actualizados: ${cfg.default_ad_cpc_clp} CPC / ${cfg.default_ad_cpv_clp} CPV.")
    return redirect('/superadmin/?tab=banners')


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_ad_format_action(request, fmt_id):
    if fmt_id == 0:
        name = request.POST.get('name', '').strip()[:100]
        code = slugify(request.POST.get('code', '').strip() or name).replace('-', '_')[:40]
        aspect = request.POST.get('aspect_ratio', '1:1').strip()
        if aspect not in dict(AdFormat.ASPECT_CHOICES):
            aspect = '1:1'
        try:
            w = max(0, int(request.POST.get('recommended_width', 400) or 400))
            h = max(0, int(request.POST.get('recommended_height', 400) or 400))
        except ValueError:
            w, h = 400, 400
        cpc_raw = request.POST.get('cpc_clp', '').strip()
        cpv_raw = request.POST.get('cpv_clp', '').strip()
        if not name or not code:
            messages.error(request, "Ingresa un nombre y código válido para el formato.")
            return redirect('/superadmin/?tab=banners')
        if AdFormat.objects.filter(code=code).exists():
            messages.error(request, f"Ya existe un formato con código '{code}'.")
            return redirect('/superadmin/?tab=banners')
        AdFormat.objects.create(
            code=code,
            name=name,
            description=request.POST.get('description', '').strip()[:200],
            aspect_ratio=aspect,
            recommended_width=w,
            recommended_height=h,
            cpc_clp=int(cpc_raw) if cpc_raw.isdigit() else None,
            cpv_clp=int(cpv_raw) if cpv_raw.isdigit() else None,
            is_active=True,
        )
        messages.success(request, f"✓ Nuevo formato de anuncio «{name}» creado.")
        return redirect('/superadmin/?tab=banners')

    fmt = get_object_or_404(AdFormat, pk=fmt_id)
    action = request.POST.get('action', 'toggle').strip()
    if action == 'toggle':
        fmt.is_active = not fmt.is_active
        fmt.save(update_fields=['is_active'])
        messages.success(request, f"✓ Formato «{fmt.name}» {'habilitado' if fmt.is_active else 'deshabilitado'}.")
    elif action == 'update':
        new_name = request.POST.get('name', '').strip()[:100]
        if new_name:
            fmt.name = new_name
        fmt.description = request.POST.get('description', '').strip()[:200]
        cpc_raw = request.POST.get('cpc_clp', '').strip()
        cpv_raw = request.POST.get('cpv_clp', '').strip()
        fmt.cpc_clp = int(cpc_raw) if cpc_raw.isdigit() else None
        fmt.cpv_clp = int(cpv_raw) if cpv_raw.isdigit() else None
        fmt.save(update_fields=['name', 'description', 'cpc_clp', 'cpv_clp'])
        messages.success(request, f"✓ Formato «{fmt.name}» y sus tarifas actualizadas.")
    return redirect('/superadmin/?tab=banners')


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_ad_recharge_action(request, req_id):
    req = get_object_or_404(AdRechargeRequest, pk=req_id)
    action = request.POST.get('action', '').strip()
    if action == 'approve':
        if AdWallet.credit_recharge(req, request.user):
            messages.success(request, f"✓ Recarga #{req.pk} (${req.amount_clp} CLP) acreditada a @{req.user.username}.")
        else:
            messages.info(request, "Esta recarga ya fue procesada.")
    elif action == 'reject':
        if req.status == 'pending':
            req.status = 'rejected'
            req.admin_notes = (request.POST.get('admin_notes', '').strip() or 'Comprobante no válido')[:240]
            req.reviewed_by = request.user
            req.reviewed_at = timezone.now()
            req.save(update_fields=['status', 'admin_notes', 'reviewed_by', 'reviewed_at'])
            messages.success(request, f"Recarga #{req.pk} rechazada.")
    return redirect('/superadmin/?tab=banners')


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_ad_review_action(request, ad_id):
    action = request.POST.get('action', '').strip()
    with transaction.atomic():
        ad = get_object_or_404(AdBanner.objects.select_for_update(), pk=ad_id)
        if action == 'approve':
            ad.approval_status = 'approved'
            ad.rejection_reason = ''
            ad.reviewed_by = request.user
            ad.reviewed_at = timezone.now()
            ad.is_active = True
            ad.save(update_fields=['approval_status', 'rejection_reason', 'reviewed_by', 'reviewed_at', 'is_active'])
            if ad.promotion_id:
                Promotion.objects.filter(pk=ad.promotion_id).update(is_sponsored=True, sponsored_until=ad.valid_until)
            messages.success(request, f"✓ Anuncio «{ad.title}» aprobado y publicado.")
        elif action == 'reject':
            reason = (request.POST.get('rejection_reason', '').strip() or 'No cumple con las políticas de contenido.')[:240]
            rem = ad.remaining_budget_clp
            ad.approval_status = 'rejected'
            ad.rejection_reason = reason
            ad.reviewed_by = request.user
            ad.reviewed_at = timezone.now()
            ad.is_active = False
            if rem > 0 and ad.is_cpc_enabled and ad.owner_id:
                wallet, _ = AdWallet.objects.select_for_update().get_or_create(user=ad.owner)
                wallet.balance_clp = F('balance_clp') + rem
                wallet.save(update_fields=['balance_clp', 'updated_at'])
                wallet.refresh_from_db()
                ad.budget_clp = ad.spent_clp
                AdWalletTransaction.objects.create(
                    wallet=wallet,
                    tx_type='refund',
                    amount_clp=rem,
                    balance_after_clp=wallet.balance_clp,
                    ad_banner=ad,
                    note=f'Reembolso por rechazo de anuncio #{ad.pk}',
                    created_by=request.user,
                )
            ad.save(update_fields=['approval_status', 'rejection_reason', 'reviewed_by', 'reviewed_at', 'is_active', 'budget_clp'])
            if ad.promotion_id:
                Promotion.objects.filter(pk=ad.promotion_id).update(is_sponsored=False)
            messages.success(request, f"Anuncio «{ad.title}» rechazado y saldo devuelto.")
    return redirect('/superadmin/?tab=banners')


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_banner_action(request, banner_id):
    if banner_id == 0:
        title = request.POST.get('title', '').strip()
        target_url = request.POST.get('target_url', '').strip()
        slot = request.POST.get('slot', 'any').strip()
        fmt_obj = AdFormat.objects.filter(code=slot).first()
        if not fmt_obj and slot not in dict(AdBanner.SLOT_CHOICES):
            slot = 'any'
        is_dual_split = (request.POST.get('is_dual_split') == 'on') or (slot == 'dual_fixed') or (fmt_obj and fmt_obj.aspect_ratio == 'text')
        is_national = request.POST.get('is_national') == 'on'
        target_region = request.POST.get('target_region', '').strip()
        valid_until_str = request.POST.get('valid_until', '').strip()
        dt_until = parse_datetime(valid_until_str) if valid_until_str else (timezone.now() + timedelta(days=30))
        if dt_until and timezone.is_naive(dt_until):
            dt_until = timezone.make_aware(dt_until, timezone.get_current_timezone())
        if title and target_url:
            if not (target_url.startswith('http://') or target_url.startswith('https://')):
                messages.error(request, "La URL de destino debe comenzar con https:// o http://")
                return redirect('/superadmin/?tab=banners')
            banner_img = request.FILES.get('image')
            f_err = _validate_uploaded_file(banner_img, _ALLOWED_IMAGE_EXTS, _ALLOWED_IMAGE_MIMES, max_mb=5, label='imagen del banner')
            if f_err:
                messages.error(request, f_err)
                return redirect('/superadmin/?tab=banners')
            banner = AdBanner.objects.create(
                title=title,
                subtitle=request.POST.get('subtitle', '').strip(),
                keywords=request.POST.get('keywords', '').strip()[:255],
                target_url=target_url,
                cta_text=request.POST.get('cta_text', 'Conocer más').strip() or 'Conocer más',
                slot=slot,
                ad_format=fmt_obj,
                is_dual_split=is_dual_split,
                is_national=is_national,
                reach_scope='country' if is_national else 'commune',
                target_region=target_region,
                target_commune=request.POST.get('target_commune', '').strip(),
                valid_until=dt_until,
                image=banner_img,
                approval_status='approved',
                reviewed_by=request.user,
                reviewed_at=timezone.now(),
                is_cpc_enabled=False,
                is_active=True
            )
            t_cats = request.POST.getlist('target_categories')
            e_cats = request.POST.getlist('excluded_categories')
            if t_cats:
                banner.target_categories.set(t_cats)
            if e_cats:
                banner.excluded_categories.set(e_cats)
            messages.success(request, "Banner publicitario creado.")
        return redirect('/superadmin/?tab=banners')

    banner = get_object_or_404(AdBanner, pk=banner_id)
    action = request.POST.get('action', 'toggle')
    if action == 'delete':
        banner.delete()
        return _json_or_redirect(request, {'ok': True, 'deleted': True, 'message': 'Anuncio eliminado.'}, '/superadmin/?tab=banners')
    if action == 'edit':
        title = request.POST.get('title', '').strip()[:120]
        target_url = request.POST.get('target_url', '').strip()
        if title:
            banner.title = title
        if target_url:
            if not (target_url.startswith('http://') or target_url.startswith('https://')):
                messages.error(request, "La URL de destino debe comenzar con https:// o http://")
                return redirect('/superadmin/?tab=banners')
            banner.target_url = target_url
        banner.subtitle = request.POST.get('subtitle', '').strip()[:200]
        banner.cta_text = (request.POST.get('cta_text', '').strip() or 'Conocer más')[:40]
        banner.keywords = request.POST.get('keywords', '').strip()[:255]
        banner.target_commune = request.POST.get('target_commune', '').strip()[:80]
        banner.target_region = request.POST.get('target_region', '').strip()[:80]
        banner.is_national = request.POST.get('is_national') == 'on'
        banner.is_dual_split = request.POST.get('is_dual_split') == 'on'
        try:
            banner.cpc_clp = max(1, int(request.POST.get('cpc_clp', banner.cpc_clp) or banner.cpc_clp))
        except ValueError:
            pass
        try:
            banner.cpv_clp = max(0, int(request.POST.get('cpv_clp', banner.cpv_clp) or 0))
        except ValueError:
            pass
        valid_until_str = request.POST.get('valid_until', '').strip()
        if valid_until_str:
            dt_until = parse_datetime(valid_until_str)
            if dt_until:
                if timezone.is_naive(dt_until):
                    dt_until = timezone.make_aware(dt_until, timezone.get_current_timezone())
                banner.valid_until = dt_until
        new_img = request.FILES.get('image')
        if new_img:
            f_err = _validate_uploaded_file(new_img, _ALLOWED_IMAGE_EXTS, _ALLOWED_IMAGE_MIMES, max_mb=5, label='imagen del banner')
            if f_err:
                messages.error(request, f_err)
                return redirect('/superadmin/?tab=banners')
            banner.image = new_img
        banner.save()
        messages.success(request, f"✓ Anuncio «{banner.title}» actualizado.")
        return redirect('/superadmin/?tab=banners')
    banner.is_active = not banner.is_active
    banner.save(update_fields=['is_active'])
    return _json_or_redirect(request, {
        'ok': True,
        'is_active': banner.is_active,
        'message': f"Banner '{banner.title}': {'Activo' if banner.is_active else 'Pausado'}.",
    }, '/superadmin/?tab=banners')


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
                'allow_table_orders': request.POST.get('allow_table_orders') == 'on',
                'allow_waiter_panel': request.POST.get('allow_waiter_panel') == 'on',
                'hide_ads': request.POST.get('hide_ads') == 'on',
            }
        )
    elif entity == 'plan_update':
        plan = get_object_or_404(MembershipPlan, pk=request.POST.get('plan_id'))
        plan.can_use_catalog = request.POST.get('can_use_catalog') == 'on'
        plan.can_use_prices = request.POST.get('can_use_prices') == 'on'
        plan.can_use_promos = request.POST.get('can_use_promos') == 'on'
        plan.can_use_orders = request.POST.get('can_use_orders') == 'on'
        plan.allow_table_orders = request.POST.get('allow_table_orders') == 'on'
        plan.allow_waiter_panel = request.POST.get('allow_waiter_panel') == 'on'
        plan.hide_ads = request.POST.get('hide_ads') == 'on'
        plan.is_active = request.POST.get('is_active') == 'on'
        plan.save()
        return _json_or_redirect(request, {'ok': True, 'message': f"Permisos de '{plan.name}' actualizados."}, '/superadmin/?tab=mantenedores')
    elif entity == 'category_toggle':
        cat = get_object_or_404(BusinessCategory, pk=request.POST.get('item_id'))
        cat.is_active = not cat.is_active
        cat.save(update_fields=['is_active'])
        return _json_or_redirect(request, {'ok': True, 'is_active': cat.is_active, 'message': f"Rubro '{cat.name}': {'Activo' if cat.is_active else 'Pausado'}."}, '/superadmin/?tab=mantenedores')
    elif entity == 'op_toggle':
        op = get_object_or_404(OperationType, pk=request.POST.get('item_id'))
        op.is_active = not op.is_active
        op.save(update_fields=['is_active'])
        return _json_or_redirect(request, {'ok': True, 'is_active': op.is_active, 'message': f"Modalidad '{op.name}': {'Activa' if op.is_active else 'Pausada'}."}, '/superadmin/?tab=mantenedores')

    messages.success(request, "Mantenedor actualizado.")
    return redirect('/superadmin/?tab=mantenedores')


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_territory_action(request):
    action = request.POST.get('action', '').strip()
    if action == 'sync_chile':
        total = sync_chile_territories()
        items = [
            {'id': t.id, 'region': t.region, 'commune': t.commune, 'is_active': bool(t.is_active)}
            for t in TerritoryCommune.objects.all().order_by('order', 'region', 'commune')
        ]
        return _json_or_redirect(request, {
            'ok': True,
            'items': items,
            'message': f'Territorios sincronizados: {total} comunas en la base de datos.',
        }, redirect_url='/superadmin/?tab=mantenedores')

    if action == 'add':
        region = request.POST.get('region', '').strip()
        commune = request.POST.get('commune', '').strip()
        if not region or not commune:
            return _json_or_redirect(request, {'ok': False, 'message': 'Ingresa región y comuna.'}, status=400)
        obj, created = TerritoryCommune.objects.get_or_create(
            region=region,
            commune=commune,
            defaults={'is_active': True, 'order': 99},
        )
        if not created and not obj.is_active:
            obj.is_active = True
            obj.save(update_fields=['is_active'])
        return _json_or_redirect(request, {
            'ok': True,
            'item': {'id': obj.id, 'region': obj.region, 'commune': obj.commune, 'is_active': bool(obj.is_active)},
            'message': f"{obj.commune} ({obj.region}) {'agregada' if created else 'activada'}.",
        }, redirect_url='/superadmin/?tab=mantenedores')

    if action == 'toggle':
        item_id = request.POST.get('item_id', '').strip()
        obj = get_object_or_404(TerritoryCommune, pk=item_id)
        obj.is_active = not obj.is_active
        obj.save(update_fields=['is_active'])
        return _json_or_redirect(request, {
            'ok': True,
            'id': obj.id,
            'is_active': bool(obj.is_active),
            'message': f"{obj.commune}: {'Habilitada' if obj.is_active else 'Oculta'}.",
        }, redirect_url='/superadmin/?tab=mantenedores')

    return _json_or_redirect(request, {'ok': False, 'message': 'Acción no reconocida.'}, status=400)


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_module_action(request, module_id):
    if module_id == 0:
        name = request.POST.get('name', '').strip()
        code = request.POST.get('code', '').strip() or slugify(name)
        active_version = request.POST.get('active_version', 'v3.5').strip() or 'v3.5'
        stage = request.POST.get('stage', 'development').strip()
        if stage not in dict(SystemModuleVersion.STAGE_CHOICES):
            stage = 'development'
        if name and code:
            SystemModuleVersion.objects.update_or_create(
                code=code,
                defaults={
                    'name': name,
                    'active_version': active_version,
                    'stage': stage,
                    'is_enabled_globally': request.POST.get('is_enabled_globally') == 'on',
                    'notes': request.POST.get('notes', '').strip(),
                }
            )
            messages.success(request, f"Módulo '{name}' ({active_version}) registrado.")
        return redirect('/superadmin/?tab=modulos')

    mod = get_object_or_404(SystemModuleVersion, pk=module_id)
    action = request.POST.get('action', 'update')
    if action == 'delete':
        mod_name = mod.name
        mod.delete()
        return _json_or_redirect(request, {'ok': True, 'deleted': True, 'message': f"Módulo '{mod_name}' eliminado."}, '/superadmin/?tab=modulos')

    mod.active_version = request.POST.get('active_version', mod.active_version).strip() or mod.active_version
    new_stage = request.POST.get('stage', mod.stage).strip()
    if new_stage in dict(SystemModuleVersion.STAGE_CHOICES):
        mod.stage = new_stage
    mod.is_enabled_globally = request.POST.get('is_enabled_globally') == 'on'
    mod.save()

    if 'pilot_businesses_submitted' in request.POST:
        pilot_ids = request.POST.getlist('pilot_businesses')
        mod.pilot_businesses.set(Business.objects.filter(pk__in=pilot_ids))

    pilot_count = mod.pilot_businesses.count()
    if mod.is_enabled_globally:
        status_txt = 'Global'
    elif pilot_count > 0:
        status_txt = f'Piloto ({pilot_count} locales)'
    else:
        status_txt = 'Pausado'

    return _json_or_redirect(request, {
        'ok': True,
        'module_id': mod.id,
        'is_enabled_globally': mod.is_enabled_globally,
        'pilot_count': pilot_count,
        'stage': mod.stage,
        'stage_label': mod.get_stage_display(),
        'message': f"{mod.name} ({mod.active_version}): {status_txt}.",
    }, '/superadmin/?tab=modulos')


def _serialize_user_for_superadmin(u):
    prof = getattr(u, 'profile', None)
    active_tokens = list(
        TurnLoginToken.objects.filter(
            user=u, is_active=True, revoked_at__isnull=True, expires_at__gt=timezone.now()
        ).order_by('-created_at')[:10]
    )
    effective_role = prof.role if prof else ('admin' if (u.is_superuser or u.is_staff) else 'cliente')
    if (u.is_superuser or u.is_staff) and effective_role == 'cliente':
        effective_role = 'admin'
    effective_role_label = (
        'Administrador MarketCity'
        if effective_role == 'admin'
        else (prof.get_role_display() if prof else 'Sin perfil')
    )
    return {
        'id': u.id,
        'action_url': reverse('superadmin_user_action', args=[u.id]),
        'username': u.username,
        'first_name': u.first_name or '',
        'email': u.email or '',
        'rut': prof.rut if prof else '',
        'phone': prof.phone if prof else '',
        'role': effective_role,
        'role_label': effective_role_label,
        'email_verified': bool(prof.email_verified) if prof else False,
        'require_turn_token': bool(prof.require_turn_token) if prof else True,
        'identity_status': prof.identity_status if prof else 'unverified',
        'identity_status_label': prof.get_identity_status_display() if prof else 'Sin verificar',
        'identity_notes': prof.identity_notes if prof else '',
        'identity_doc_url': prof.identity_document.url if (prof and prof.identity_document) else '',
        'is_active': bool(u.is_active),
        'is_staff': bool(u.is_staff),
        'is_superuser': bool(u.is_superuser),
        'businesses_count': Business.objects.filter(owner=u).count(),
        'tokens': [
            {
                'id': t.id,
                'code': t.code,
                'expires_at': timezone.localtime(t.expires_at).strftime('%d/%m %H:%M'),
                'verified': bool(t.verified_at),
            }
            for t in active_tokens
        ],
    }


@user_passes_test(_is_superadmin, login_url='panel_login')
def superadmin_search_users(request):
    q = request.GET.get('q', '').strip()
    role = request.GET.get('role', '').strip()
    if not q and not role:
        return JsonResponse({'ok': True, 'results': []})

    qs = User.objects.select_related('profile').order_by('-date_joined')
    if role:
        qs = qs.filter(profile__role=role)
    if q:
        qs = qs.filter(
            Q(username__icontains=q)
            | Q(first_name__icontains=q)
            | Q(email__icontains=q)
            | Q(profile__rut__icontains=q)
            | Q(profile__phone__icontains=q)
        )
    results = [_serialize_user_for_superadmin(u) for u in qs[:30]]
    return JsonResponse({'ok': True, 'results': results})


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_user_action(request, user_id):
    action = request.POST.get('action', '').strip()
    if action == 'revoke_token':
        tok = get_object_or_404(TurnLoginToken, pk=request.POST.get('token_id'))
        tok.revoke()
        return _json_or_redirect(request, {'ok': True, 'revoked': True, 'token_id': tok.id, 'message': f"Token {tok.code} revocado."}, '/superadmin/?tab=usuarios')

    target_user = get_object_or_404(User, pk=user_id)
    if action == 'toggle_active':
        if target_user.pk == request.user.pk:
            return _json_or_redirect(request, {'ok': False, 'message': 'No puedes desactivar tu propia cuenta.'}, '/superadmin/?tab=usuarios', status=400)
        target_user.is_active = not target_user.is_active
        target_user.save(update_fields=['is_active'])
        return _json_or_redirect(request, {
            'ok': True,
            'is_active': target_user.is_active,
            'user': _serialize_user_for_superadmin(target_user),
            'message': f"@{target_user.username}: {'Activo' if target_user.is_active else 'Bloqueado'}.",
        }, '/superadmin/?tab=usuarios')

    if action in ('approve_identity', 'reject_identity'):
        default_r = 'admin' if (target_user.is_superuser or target_user.is_staff) else 'cliente'
        profile, _ = UserProfile.objects.get_or_create(user=target_user, defaults={'role': default_r})
        notes = request.POST.get('identity_notes', '').strip()
        if action == 'approve_identity':
            if not profile.rut or not target_user.first_name.strip():
                return _json_or_redirect(
                    request,
                    {'ok': False, 'message': 'El usuario debe tener Nombre Completo y RUT antes de aprobar su identidad.'},
                    '/superadmin/?tab=usuarios',
                    status=400,
                )
            profile.identity_status = 'approved'
            profile.identity_notes = notes
            profile.identity_reviewed_at = timezone.now()
            profile.save(update_fields=['identity_status', 'identity_notes', 'identity_reviewed_at'])
            msg = f"Identidad (RUT y nombre) aprobada para @{target_user.username}."
        else:
            profile.identity_status = 'rejected'
            profile.identity_notes = notes or 'Documento o RUT no coincide con el nombre registrado.'
            profile.identity_reviewed_at = timezone.now()
            profile.save(update_fields=['identity_status', 'identity_notes', 'identity_reviewed_at'])
            msg = f"Identidad rechazada para @{target_user.username}."
        return _json_or_redirect(request, {
            'ok': True,
            'user': _serialize_user_for_superadmin(target_user),
            'message': msg,
        }, '/superadmin/?tab=usuarios')

    if action == 'toggle_turn_token':
        default_r = 'admin' if (target_user.is_superuser or target_user.is_staff) else 'cliente'
        profile, _ = UserProfile.objects.get_or_create(user=target_user, defaults={'role': default_r})
        profile.require_turn_token = not profile.require_turn_token
        profile.save(update_fields=['require_turn_token'])
        mode_txt = 'Token por correo obligatorio' if profile.require_turn_token else 'Ingreso directo solo con clave'
        return _json_or_redirect(request, {
            'ok': True,
            'require_turn_token': profile.require_turn_token,
            'user': _serialize_user_for_superadmin(target_user),
            'message': f"@{target_user.username}: {mode_txt}.",
        }, '/superadmin/?tab=usuarios')

    if action == 'update_role':
        new_role = request.POST.get('role', '').strip()
        if new_role not in dict(UserProfile.ROLE_CHOICES):
            return _json_or_redirect(request, {'ok': False, 'message': 'Rol no válido.'}, '/superadmin/?tab=usuarios', status=400)
        profile, _ = UserProfile.objects.get_or_create(user=target_user, defaults={'role': new_role})
        profile.role = new_role
        if request.POST.get('email_verified') == 'on':
            profile.email_verified = True
        profile.save()
        return _json_or_redirect(request, {
            'ok': True,
            'role': profile.role,
            'email_verified': profile.email_verified,
            'user': _serialize_user_for_superadmin(target_user),
            'message': f"Rol de @{target_user.username} actualizado a {profile.get_role_display()}.",
        }, '/superadmin/?tab=usuarios')

    if action == 'update_full':
        new_role = request.POST.get('role', '').strip()
        if new_role not in dict(UserProfile.ROLE_CHOICES):
            return _json_or_redirect(request, {'ok': False, 'message': 'Rol no válido.'}, status=400)

        target_user.first_name = request.POST.get('first_name', '').strip()[:150]
        raw_email = request.POST.get('email', '').strip()
        if raw_email:
            target_user.email = normalize_email(raw_email)
        if target_user.pk != request.user.pk:
            target_user.is_active = request.POST.get('is_active') == 'true'
            target_user.is_staff = request.POST.get('is_staff') == 'true'
        target_user.save()

        profile, _ = UserProfile.objects.get_or_create(user=target_user, defaults={'role': new_role})
        profile.role = new_role
        raw_rut = request.POST.get('rut', '').strip()
        profile.rut = format_rut(raw_rut) if raw_rut else ''
        profile.phone = request.POST.get('phone', '').strip()
        profile.email_verified = request.POST.get('email_verified') == 'true'
        profile.require_turn_token = request.POST.get('require_turn_token') == 'true'
        profile.save()

        return _json_or_redirect(request, {
            'ok': True,
            'user': _serialize_user_for_superadmin(target_user),
            'message': f"Usuario @{target_user.username} actualizado.",
        }, '/superadmin/?tab=usuarios')

    return _json_or_redirect(request, {'ok': False, 'message': 'Acción no reconocida.'}, '/superadmin/?tab=usuarios', status=400)


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_order_action(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    action = request.POST.get('action', '').strip()
    if action == 'toggle_paid':
        order.is_paid = not order.is_paid
        order.save(update_fields=['is_paid'])
        return _json_or_redirect(request, {
            'ok': True,
            'is_paid': order.is_paid,
            'message': f"Pedido {order.short_code}: {'Pagado' if order.is_paid else 'Pendiente de pago'}.",
        }, '/superadmin/?tab=supervision')
    if action == 'set_status':
        new_status = request.POST.get('status', '').strip()
        if new_status in dict(Order.STATUS_CHOICES):
            order.status = new_status
            order.save(update_fields=['status'])
            return _json_or_redirect(request, {
                'ok': True,
                'status': order.status,
                'message': f"Pedido {order.short_code}: {order.get_status_display()}.",
            }, '/superadmin/?tab=supervision')
    return _json_or_redirect(request, {'ok': False, 'message': 'Acción no válida.'}, '/superadmin/?tab=supervision', status=400)


# ==============================================================================
# 4. APIS JSON: GEOCODIFICACIÓN, SEMÁFORO VIGÍA, TELEMETRÍA Y CHECKOUT
# ==============================================================================

def api_geocode_suggest(request):
    """Autocompletado de direcciones reales en Chile vía Nominatim (acotado o auto-detectado)."""
    q = (request.GET.get('q') or '').strip()
    region_filter = (request.GET.get('region') or '').strip()
    commune_filter = (request.GET.get('commune') or '').strip()
    if len(q) < 3:
        return JsonResponse({'results': []})
    if _rate_limit_exceeded(request, 'geocode_suggest', limit=30, window=60):
        return JsonResponse({'results': [], 'error': 'Demasiadas consultas.'}, status=429)

    cache_key = f"geo_sug:{q.lower()}|{region_filter.lower()}|{commune_filter.lower()}"
    cached_results = cache.get(cache_key)
    if cached_results is not None:
        return JsonResponse({'results': cached_results})

    try:
        _, territories_map = get_all_territories_map()
        fallback_q, typed_number = _extract_address_number(q)

        scope_parts = [p for p in (commune_filter, region_filter, 'Chile') if p]
        scope_suffix = ', '.join(scope_parts)
        raw_data = _query_nominatim(f"{q}, {scope_suffix}", limit=5)

        if not raw_data and typed_number:
            raw_data = _query_nominatim(f"{fallback_q}, {scope_suffix}", limit=8)
        if not raw_data and (commune_filter or region_filter):
            raw_data = _query_nominatim(f"{q}, Chile", limit=5)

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

            commune_candidates = [
                addr_dict.get('city'),
                addr_dict.get('town'),
                addr_dict.get('municipality'),
                addr_dict.get('village'),
                addr_dict.get('suburb'),
                addr_dict.get('county'),
            ]
            raw_commune = next((c for c in commune_candidates if c), '')
            matched_region, matched_commune = match_chile_region_and_commune(
                raw_state=addr_dict.get('state', ''),
                commune_candidates=commune_candidates,
                territories_map=territories_map,
            )

            final_commune = matched_commune or raw_commune or commune_filter
            final_region = matched_region or region_filter

            dedup_key = (street_line.lower(), final_commune.lower())
            if dedup_key in seen:
                continue
            seen.add(dedup_key)

            results.append({
                'display_name': item.get('display_name', ''),
                'address': street_line,
                'region': final_region,
                'commune': final_commune,
                'latitude': round(float(item['lat']), 7),
                'longitude': round(float(item['lon']), 7),
            })

            if len(results) >= 5:
                break

        cache.set(cache_key, results, timeout=900)
        return JsonResponse({'results': results})
    except Exception:
        return JsonResponse({'results': []})


def api_geocode_reverse(request):
    """Traduce coordenadas GPS (lat, lng) a calle y ciudad/comuna vía Nominatim."""
    lat_raw = (request.GET.get('lat') or '').strip()
    lng_raw = (request.GET.get('lng') or '').strip()
    try:
        lat_val = float(lat_raw)
        lng_val = float(lng_raw)
    except ValueError:
        return JsonResponse({'label': '', 'short_label': ''}, status=400)

    if _rate_limit_exceeded(request, 'geocode_reverse', limit=30, window=60):
        return JsonResponse({'label': '', 'short_label': ''}, status=429)

    rev_cache_key = f"geo_rev:{lat_val:.4f}:{lng_val:.4f}"
    cached_rev = cache.get(rev_cache_key)
    if cached_rev is not None:
        return JsonResponse(cached_rev)

    try:
        params = urllib.parse.urlencode({
            'lat': f"{lat_val:.6f}",
            'lon': f"{lng_val:.6f}",
            'format': 'json',
            'addressdetails': 1,
            'zoom': 18,
            'accept-language': 'es',
        })
        url = f"https://nominatim.openstreetmap.org/reverse?{params}"
        req = urllib.request.Request(
            url,
            headers={'User-Agent': 'MarketCityApp/2.0 (contacto@marketcityapp.cl)'}
        )
        with urllib.request.urlopen(req, timeout=4) as response:
            data = json.loads(response.read().decode('utf-8'))

        addr = data.get('address') or {}
        road = (
            addr.get('road')
            or addr.get('pedestrian')
            or addr.get('neighbourhood')
            or addr.get('suburb')
            or ''
        )
        city = (
            addr.get('city')
            or addr.get('town')
            or addr.get('municipality')
            or addr.get('village')
            or addr.get('county')
            or addr.get('state')
            or ''
        )

        parts = [p for p in (road, city) if p]
        label = ', '.join(parts)
        short_label = city or road
        payload_rev = {
            'street': road,
            'city': city,
            'label': label,
            'short_label': short_label,
        }
        cache.set(rev_cache_key, payload_rev, timeout=900)
        return JsonResponse(payload_rev)
    except Exception:
        return JsonResponse({'label': '', 'short_label': ''})


_ALLOWED_IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.gif'}
_ALLOWED_IMAGE_MIMES = {'image/jpeg', 'image/png', 'image/webp', 'image/gif'}
_ALLOWED_DOC_EXTS = {'.pdf', '.jpg', '.jpeg', '.png', '.webp'}
_ALLOWED_DOC_MIMES = {'application/pdf', 'image/jpeg', 'image/png', 'image/webp'}


def _validate_uploaded_file(uploaded_file, allowed_exts, allowed_mimes, max_mb=5, label='archivo'):
    """Valida extensión, MIME reportado y tamaño máximo de un archivo subido."""
    if not uploaded_file:
        return None
    ext = os.path.splitext(uploaded_file.name or '')[1].lower()
    if ext not in allowed_exts:
        exts_str = ', '.join(sorted(allowed_exts))
        return f"El {label} tiene una extensión no permitida ({ext or 'sin extensión'}). Usa: {exts_str}."
    content_type = (getattr(uploaded_file, 'content_type', '') or '').lower().split(';')[0].strip()
    if content_type and content_type not in allowed_mimes:
        return f"El tipo de archivo del {label} ({content_type}) no está permitido."
    if uploaded_file.size > max_mb * 1024 * 1024:
        return f"El {label} supera el tamaño máximo permitido de {max_mb} MB."
    return None


_JSON_SCRIPT_ESCAPES = {
    ord('>'): '\\u003E',
    ord('<'): '\\u003C',
    ord('&'): '\\u0026',
}


def _safe_json(data):
    """Serializa JSON escapando <, > y & para evitar XSS dentro de bloques <script>."""
    return json.dumps(data).translate(_JSON_SCRIPT_ESCAPES)


def _safe_redirect_url(request, candidate, fallback):
    """Valida que la URL de redirección pertenezca al mismo host."""
    candidate = (candidate or '').strip()
    if candidate and url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return fallback


def _safe_int(value, default=0):
    """Convierte a entero de forma segura evitando HTTP 500 por payloads inválidos."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _rate_limit_exceeded(request, scope, limit=20, window=60):
    """Rate limit simple en caché por IP y ámbito."""
    ip = (request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
          or request.META.get('REMOTE_ADDR', 'unknown'))
    cache_key = f"rl:{scope}:{ip}"
    count = cache.get(cache_key, 0) + 1
    cache.set(cache_key, count, timeout=window)
    return count > limit


def api_check_status(request, business_id):
    business = get_object_or_404(Business, pk=business_id, is_active=True, is_approved=True)
    status_data = business.live_status
    response = JsonResponse({
        'business_id': str(business.id),
        'is_dynamic': business.is_dynamic_status,
        'status': status_data,
        'server_time': timezone.localtime(timezone.now()).strftime('%H:%M:%S'),
    })
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    return response


@require_POST
def api_telemetry(request, business_id):
    if _rate_limit_exceeded(request, f'telemetry:{business_id}', limit=30, window=60):
        return JsonResponse({'ok': False, 'error': 'Demasiadas solicitudes.'}, status=429)

    business = Business.objects.filter(pk=business_id, is_active=True, is_approved=True).first()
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


@require_POST
def api_create_order(request, business_id):
    if _rate_limit_exceeded(request, 'create_order', limit=15, window=60):
        return JsonResponse({'ok': False, 'error': 'Demasiados pedidos en poco tiempo. Espera un minuto.'}, status=429)

    business = get_object_or_404(Business, pk=business_id, is_active=True, is_approved=True)

    try:
        data = json.loads(request.body.decode('utf-8'))
    except Exception:
        return JsonResponse({'ok': False, 'error': 'JSON inválido.'}, status=400)

    raw_items = data.get('items', [])
    raw_promos = data.get('promotions', [])
    if not raw_items and not raw_promos:
        return JsonResponse({'ok': False, 'error': 'El carrito está vacío.'}, status=400)

    delivery_type = data.get('delivery_type', 'pickup')
    if delivery_type not in dict(Order.DELIVERY_CHOICES):
        delivery_type = 'pickup'

    session_table = request.session.get(f"mc_qr_table_{business.id}", '').strip()
    table_number = str(data.get('table_number') or session_table or '').strip()[:20]
    if table_number and business.table_qr_auto_register and delivery_type == 'pickup' and session_table:
        delivery_type = 'dine_in'

    if delivery_type == 'dine_in':
        _expire_stale_qr_orders(business)
        if not business.is_qr_table_orders_enabled or business.table_count <= 0:
            return JsonResponse({'ok': False, 'error': 'El módulo de pedidos QR en mesa no está habilitado en este local.'}, status=400)
        if not table_number:
            return JsonResponse({'ok': False, 'error': 'Indica el número de mesa donde te encuentras.'}, status=400)

        req_k = str(data.get('qr_token') or '').strip()
        sess_verified_table = str(request.session.get(f"mc_qr_verified_{business.id}", '')).strip()
        has_valid_token = bool(req_k and _verify_table_qr_token(business, table_number, req_k))
        has_verified_session = bool(sess_verified_table and sess_verified_table.lower() == table_number.lower())
        if not has_valid_token and not has_verified_session:
            return JsonResponse({
                'ok': False,
                'error': 'Token QR de mesa inválido o faltante. Escanea el código QR físico de tu mesa.',
            }, status=403)

        session_order_id = str(request.session.get(f"mc_qr_order_{business.id}", '')).strip()
        if session_order_id and business.orders.filter(
            pk=session_order_id, status='awaiting_waiter', table_closed=False
        ).exists():
            return JsonResponse({
                'ok': False,
                'error': 'Ya tienes un pedido QR esperando validación de un garzón en este local.',
            }, status=429)

        total_qr_qty = (
            sum(max(1, min(50, _safe_int(e.get('quantity', 1) or 1, default=1))) for e in raw_items)
            + sum(max(1, min(50, _safe_int(e.get('quantity', 1) or 1, default=1))) for e in raw_promos)
        )
        if total_qr_qty > 20:
            return JsonResponse({
                'ok': False,
                'error': 'Para pedidos grandes (más de 20 unidades), solicita asistencia directa a un garzón en tu mesa.',
            }, status=400)

        occupied_qs = business.orders.filter(
            delivery_type='dine_in',
            table_closed=False,
        ).exclude(status='cancelled').filter(
            Q(table_number__iexact=table_number) | Q(table_number__iexact=f"Mesa {table_number}")
        )
        if occupied_qs.exists():
            session_order_id = str(request.session.get(f"mc_qr_order_{business.id}", '')).strip()
            same_session_order = bool(session_order_id and occupied_qs.filter(pk=session_order_id).exists())
            same_user = request.user.is_authenticated and occupied_qs.filter(customer_user=request.user).exists()
            if not same_session_order and not same_user:
                return JsonResponse({
                    'ok': False,
                    'error': f"La mesa '{table_number}' ya está ocupada en este momento. Solicita asistencia a un garzón.",
                }, status=409)

        if business.latitude is not None and business.longitude is not None:
            c_lat = data.get('client_lat')
            c_lng = data.get('client_lng')
            if c_lat is None or c_lng is None:
                return JsonResponse({
                    'ok': False,
                    'error': 'Activa tu ubicación GPS para confirmar que estás en el local antes de pedir en mesa.',
                }, status=400)
            try:
                dist_km = haversine_km(float(c_lat), float(c_lng), business.latitude, business.longitude)
            except (TypeError, ValueError):
                return JsonResponse({'ok': False, 'error': 'Coordenadas GPS inválidas.'}, status=400)
            if dist_km > 0.25:
                return JsonResponse({
                    'ok': False,
                    'error': 'Debes encontrarte físicamente en el local (radio máximo 250 m) para pedir en mesa.',
                }, status=403)

    is_table_flow = bool(delivery_type == 'dine_in' and table_number and business.has_active_table_orders)
    if not business.has_active_orders and not is_table_flow:
        return JsonResponse({'ok': False, 'error': 'Pedidos no habilitados en este local.'}, status=400)

    requested_channel = str(data.get('order_channel', '')).strip()
    if is_table_flow:
        order_channel = 'table'
    elif request.user.is_authenticated:
        if requested_channel == 'whatsapp' and business.has_active_whatsapp_orders:
            order_channel = 'whatsapp'
        elif business.has_active_web_orders:
            order_channel = 'web'
        elif business.has_active_whatsapp_orders:
            order_channel = 'whatsapp'
        else:
            return JsonResponse({'ok': False, 'error': 'No hay canales de pedido habilitados en este local.'}, status=400)
    else:
        if requested_channel == 'web':
            return JsonResponse({
                'ok': False,
                'error': 'Para hacer un Pedido Web debes iniciar sesión. Como invitado solo puedes enviar pedidos por WhatsApp.',
            }, status=401)
        if not business.has_active_whatsapp_orders:
            return JsonResponse({
                'ok': False,
                'error': 'Este local solo acepta pedidos Web. Inicia sesión o regístrate para pedir.',
            }, status=401)
        order_channel = 'whatsapp'

    payment_method = data.get('payment_method', 'cash')
    if payment_method not in dict(Order.PAYMENT_CHOICES):
        payment_method = ''
    allowed_methods = business.get_allowed_payment_methods(order_channel)
    if allowed_methods and payment_method not in allowed_methods:
        return JsonResponse({
            'ok': False,
            'error': 'El medio de pago seleccionado no está habilitado para este canal de pedido.',
        }, status=400)

    customer_name = str(data.get('customer_name', '')).strip()[:120]
    customer_phone = str(data.get('customer_phone', '')).strip()[:25]
    if request.user.is_authenticated and not is_table_flow:
        if not customer_name:
            customer_name = (request.user.get_full_name() or request.user.username)[:120]
        prof, _ = UserProfile.objects.get_or_create(user=request.user, defaults={'role': 'cliente'})
        raw_phone = customer_phone or prof.phone
        try:
            customer_phone = validate_chile_phone(raw_phone)
        except ValidationError:
            return JsonResponse({'ok': False, 'error': 'Ingresa un teléfono chileno válido (+56 9 ...) para registrar tu pedido.'}, status=400)
        if not prof.phone:
            prof.phone = customer_phone
            prof.save(update_fields=['phone'])

    delivery_address = str(data.get('delivery_address', '')).strip()[:220]
    notes = str(data.get('notes', '')).strip()[:500]
    payment_amount = _safe_int(data.get('payment_amount', 0) or 0, default=0)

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
        order_channel=order_channel,
        customer_user=request.user if request.user.is_authenticated else None,
        whatsapp_confirmed=(order_channel == 'table'),
        customer=customer_obj,
        customer_name=customer_name,
        customer_phone=customer_phone,
        delivery_type=delivery_type,
        table_number=table_number,
        delivery_address=delivery_address,
        payment_method=payment_method,
        payment_amount=max(0, payment_amount),
        status='awaiting_waiter' if is_table_flow else 'pending',
        notes=notes,
    )
    if is_table_flow:
        request.session[f"mc_qr_order_{business.id}"] = str(order.id)
        request.session[f"mc_qr_table_{business.id}"] = table_number

    total_calculated = 0
    lines_for_wa = []

    for entry in raw_items:
        prod_id = entry.get('product_id')
        qty = max(1, min(50, _safe_int(entry.get('quantity', 1) or 1, default=1)))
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
            promotion=promo,
            product_name=product.name,
            description=product.description or '',
            unit_price=unit_price,
            quantity=qty
        )
        promo_tag = " (Oferta)" if promo else ""
        lines_for_wa.append(f"• {qty}x {product.name}{promo_tag}: ${subtotal:,}".replace(',', '.'))

    now = timezone.now()
    for p_entry in raw_promos:
        promo_id = p_entry.get('promotion_id')
        qty = max(1, min(20, _safe_int(p_entry.get('quantity', 1) or 1, default=1)))
        promo = business.promotions.filter(
            pk=promo_id, is_active=True, valid_from__lte=now, valid_until__gte=now
        ).first()
        if not promo or not promo.is_currently_valid:
            continue
        subtotal = promo.promo_price * qty
        total_calculated += subtotal
        OrderItem.objects.create(
            order=order,
            product=promo.product,
            promotion=promo,
            product_name=f"Oferta: {promo.title}",
            description=promo.description or '',
            unit_price=promo.promo_price,
            quantity=qty
        )
        desc_txt = f" — {promo.description}" if promo.description else ""
        lines_for_wa.append(f"- {qty}x Oferta *{promo.title}*{desc_txt}: ${subtotal:,}".replace(',', '.'))

    if total_calculated == 0 and not order.items.exists():
        order.delete()
        return JsonResponse({'ok': False, 'error': 'No hay productos u ofertas válidas disponibles.'}, status=400)

    req_coupon = str(data.get('coupon_code') or '').strip()
    if req_coupon:
        c_channel = 'web' if order_channel == 'web' else 'local'
        c_user = request.user if request.user.is_authenticated else None
        items_snap = list(order.items.select_related('product', 'product__category').all())
        coupon_obj, disc_val, c_err = _redeem_coupon_for_order(
            business, req_coupon, total_calculated, channel=c_channel, user=c_user, order_items=items_snap
        )
        if c_err:
            order.delete()
            return JsonResponse({'ok': False, 'error': c_err}, status=400)
        if coupon_obj.discount_type == 'free_product' and coupon_obj.reward_product and disc_val == 0:
            OrderItem.objects.create(
                order=order,
                product=coupon_obj.reward_product,
                product_name=f"{coupon_obj.reward_product.name} (Regalo Cupón)",
                unit_price=0,
                quantity=1,
            )
            lines_for_wa.append(f"• 1x {coupon_obj.reward_product.name} (Regalo Cupón): $0")
        order.discount_amount = disc_val
        order.applied_coupon_code = coupon_obj.code
        total_calculated = max(0, total_calculated - disc_val)
        coupon_obj.is_used = True
        coupon_obj.used_at = timezone.now()
        coupon_obj.used_order = order
        coupon_obj.save(update_fields=['is_used', 'used_at', 'used_order'])

    order.total_amount = total_calculated
    if payment_method == 'cash' and payment_amount >= total_calculated:
        order.change_due = payment_amount - total_calculated
    else:
        order.change_due = 0
    order.save(update_fields=['total_amount', 'change_due', 'discount_amount', 'applied_coupon_code'])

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
        f"*Ref:* {order.short_code}",
    ]
    if customer_name:
        wa_lines.append(f"*Cliente:* {customer_name}")
    wa_lines.append(f"*Modalidad:* {delivery_label}")
    wa_lines.append("")
    wa_lines.extend(lines_for_wa)
    wa_lines.append("")
    if order.applied_coupon_code and order.discount_amount > 0:
        wa_lines.append(
            f"*Cupón aplicado:* {order.applied_coupon_code} (-${order.discount_amount:,})".replace(',', '.')
        )
    wa_lines.append(f"*Total estimado:* ${total_calculated:,}".replace(',', '.'))
    wa_lines.append(f"*Pago:* {payment_label}")
    if notes:
        wa_lines.append(f"*Nota:* {notes}")

    wa_text = "\n".join(wa_lines)
    clean_phone = ''.join(ch for ch in (business.phone_whatsapp or '') if ch.isdigit())
    wa_url = f"https://wa.me/{clean_phone}?text={urllib.parse.quote(wa_text)}" if clean_phone else ""

    return JsonResponse({
        'ok': True,
        'order_code': order.short_code,
        'total_amount': total_calculated,
        'change_due': order.change_due,
        'order_channel': order_channel,
        'payment_link_url': business.web_payment_link_url if (order_channel == 'web' and payment_method == 'payment_link') else '',
        'whatsapp_url': wa_url if (order_channel == 'whatsapp' or (order_channel == 'web' and business.has_active_whatsapp_orders)) else '',
        'is_table_order': is_table_flow,
    })


def _build_waiter_shift_report(request, business, staff=None, report_type='mi_turno', filter_staff_id=None):
    now_local = timezone.localtime(timezone.now())
    shift_started_at = None
    shift_ended_at = None

    if staff is not None:
        report_type = 'mi_turno'
        staff_tokens = request.session.get('staff_turn_tokens') or {}
        active_token_id = staff_tokens.get(str(business.id)) or request.session.get('active_turn_token_id')
        if active_token_id:
            tok = TurnLoginToken.objects.filter(pk=active_token_id).first()
            if tok and tok.verified_at:
                shift_started_at = tok.verified_at
    elif report_type == 'turno_local':
        latest_log = business.operating_logs.filter(opened_at__date=now_local.date()).order_by('-opened_at').first()
        if latest_log:
            shift_started_at = latest_log.opened_at
            shift_ended_at = latest_log.closed_at

    base_qs = business.orders.filter(is_paid=True).exclude(status='cancelled').select_related(
        'waiter', 'waiter_staff', 'initial_waiter_staff'
    ).prefetch_related('items')

    if staff is not None:
        orders_qs = _filter_orders_for_actor(base_qs, request, staff)
    elif filter_staff_id and str(filter_staff_id).isdigit():
        orders_qs = base_qs.filter(waiter_staff_id=int(filter_staff_id))
    else:
        orders_qs = base_qs

    if shift_started_at:
        orders_qs = orders_qs.filter(created_at__gte=shift_started_at)
        if shift_ended_at:
            orders_qs = orders_qs.filter(created_at__lte=shift_ended_at)
    else:
        orders_qs = orders_qs.filter(created_at__date=now_local.date())

    payment_labels = dict(Order.PAYMENT_CHOICES)
    breakdown = {
        'cash': {'label': payment_labels.get('cash', 'Efectivo'), 'count': 0, 'sales': 0, 'tips': 0},
        'card': {'label': payment_labels.get('card', 'Tarjeta / Redcompra'), 'count': 0, 'sales': 0, 'tips': 0},
        'transfer': {'label': payment_labels.get('transfer', 'Transferencia Bancaria'), 'count': 0, 'sales': 0, 'tips': 0},
    }

    products_map = {}
    staff_map = {}
    total_orders = 0
    total_sales = 0
    total_tips = 0

    orders_list = list(orders_qs.order_by('-created_at'))
    for order in orders_list:
        method = order.payment_method or 'other'
        if method not in breakdown:
            breakdown[method] = {
                'label': payment_labels.get(method, method or 'Otro medio'),
                'count': 0,
                'sales': 0,
                'tips': 0,
            }
        amount = int(order.total_amount or 0)
        tip = int(order.tip_amount or 0)
        breakdown[method]['count'] += 1
        breakdown[method]['sales'] += amount
        breakdown[method]['tips'] += tip
        total_orders += 1
        total_sales += amount
        total_tips += tip

        if order.waiter_staff:
            s_key = f"staff_{order.waiter_staff_id}"
            s_label = f"{order.waiter_staff.first_name or order.waiter_staff.username} ({order.waiter_staff.get_staff_role_display()})"
        elif order.waiter:
            s_key = f"user_{order.waiter_id}"
            s_label = f"{order.waiter.get_full_name().strip() or order.waiter.username} (Administración)"
        else:
            s_key = "self"
            s_label = "Autoservicio / Web"

        if s_key not in staff_map:
            staff_map[s_key] = {'label': s_label, 'orders_count': 0, 'sales': 0, 'tips': 0}
        staff_map[s_key]['orders_count'] += 1
        staff_map[s_key]['sales'] += amount
        staff_map[s_key]['tips'] += tip

        for it in order.items.all():
            pname = it.product_name
            if pname not in products_map:
                products_map[pname] = {'name': pname, 'qty': 0, 'subtotal': 0}
            products_map[pname]['qty'] += int(it.quantity or 0)
            products_map[pname]['subtotal'] += int(it.subtotal or 0)

    products_breakdown = sorted(products_map.values(), key=lambda x: (-x['qty'], -x['subtotal']))
    staff_breakdown = sorted(staff_map.values(), key=lambda x: -x['sales'])

    return {
        'report_type': report_type,
        'generated_at': now_local,
        'shift_started_at': timezone.localtime(shift_started_at) if shift_started_at else None,
        'shift_ended_at': timezone.localtime(shift_ended_at) if shift_ended_at else None,
        'orders_count': total_orders,
        'sales_total': total_sales,
        'tips_total': total_tips,
        'net_sales_without_tips': max(0, total_sales - total_tips),
        'payment_breakdown': list(breakdown.values()),
        'products_breakdown': products_breakdown,
        'staff_breakdown': staff_breakdown,
        'orders': orders_list[:100],
    }


@staff_or_owner_required
def waiter_shift_report(request, slug):
    business = request.staff_business
    staff = request.active_staff
    is_owner_admin = bool(
        staff is None and request.user.is_authenticated and (request.user.is_superuser or business.owner_id == request.user.id)
    )
    if not business.has_active_waiter_panel and not is_owner_admin:
        return HttpResponseForbidden("El módulo de garzones no está activo para este local.")
    report_type = request.GET.get('tipo', 'turno_local' if is_owner_admin else 'mi_turno').strip()
    if report_type not in ('mi_turno', 'turno_local', 'productos', 'por_persona'):
        report_type = 'turno_local' if is_owner_admin else 'mi_turno'
    if not is_owner_admin:
        report_type = 'mi_turno'

    filter_staff_id = request.GET.get('staff_id', '').strip() if is_owner_admin else ''
    waiter_label = _get_waiter_display_name(request, staff)
    filename_slug = staff.username if staff else (request.user.username if request.user.is_authenticated else 'turno')

    report = _build_waiter_shift_report(
        request, business, staff=staff, report_type=report_type, filter_staff_id=filter_staff_id
    )
    if request.GET.get('format') == 'csv':
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="reporte_{report_type}_{filename_slug}.csv"'
        writer = csv.writer(response)
        writer.writerow(['Medio de Pago', 'Pedidos', 'Ventas', 'Propinas'])
        for row in report['payment_breakdown']:
            writer.writerow([row['label'], row['count'], row['sales'], row['tips']])
        writer.writerow(['TOTAL', report['orders_count'], report['sales_total'], report['tips_total']])
        writer.writerow([])
        writer.writerow(['Producto', 'Cantidad', 'Subtotal'])
        for prow in report['products_breakdown']:
            writer.writerow([prow['name'], prow['qty'], prow['subtotal']])
        return response

    staff_members = business.staff_members.order_by('username') if is_owner_admin else []
    return render(request, 'reporte_turno_garzon.html', {
        'business': business,
        'report': report,
        'is_owner_admin': is_owner_admin,
        'staff_members': staff_members,
        'filter_staff_id': filter_staff_id,
        'waiter_display_name': waiter_label,
    })


@staff_or_owner_required
@require_POST
def waiter_close_shift_with_report(request, slug):
    business = request.staff_business
    staff = request.active_staff
    waiter_label = _get_waiter_display_name(request, staff)

    report = _build_waiter_shift_report(request, business, staff=staff)
    _clear_staff_session(request, business, staff=staff)

    return render(request, 'reporte_turno_garzon.html', {
        'business': business,
        'report': report,
        'waiter_display_name': waiter_label,
        'shift_closed': True,
    })


@user_passes_test(_is_superadmin, login_url='panel_login')
@require_POST
def superadmin_platform_settings(request):
    cfg = PlatformSettings.get_solo()
    cfg.site_name = request.POST.get('site_name', cfg.site_name).strip() or 'MarketCity'
    cfg.site_tagline = request.POST.get('site_tagline', '').strip()
    cfg.footer_description = request.POST.get('footer_description', '').strip()
    cfg.support_email = request.POST.get('support_email', '').strip()
    cfg.support_whatsapp = request.POST.get('support_whatsapp', '').strip()
    cfg.instagram_url = request.POST.get('instagram_url', '').strip()
    cfg.facebook_url = request.POST.get('facebook_url', '').strip()
    cfg.copyright_text = request.POST.get('copyright_text', '').strip()
    cfg.google_oauth_client_id = request.POST.get('google_oauth_client_id', '').strip()

    if request.POST.get('clear_google_oauth_client_secret') == 'on':
        cfg.google_oauth_client_secret = ''
    else:
        submitted_secret = request.POST.get('google_oauth_client_secret', '').strip()
        if submitted_secret:
            cfg.google_oauth_client_secret = submitted_secret

    if request.POST.get('remove_logo') == 'on':
        cfg.logo = None
    elif request.FILES.get('logo'):
        f_err = _validate_uploaded_file(request.FILES['logo'], _ALLOWED_IMAGE_EXTS, _ALLOWED_IMAGE_MIMES, max_mb=5, label='logo de plataforma')
        if f_err:
            if not _wants_json(request):
                messages.error(request, f_err)
            return _json_or_redirect(request, {'ok': False, 'error': f_err}, '/superadmin/?tab=modulos', status=400)
        cfg.logo = request.FILES['logo']

    if request.POST.get('remove_favicon') == 'on':
        cfg.favicon = None
    elif request.FILES.get('favicon'):
        fav_exts = _ALLOWED_IMAGE_EXTS | {'.ico', '.svg'}
        fav_mimes = _ALLOWED_IMAGE_MIMES | {'image/x-icon', 'image/vnd.microsoft.icon', 'image/svg+xml'}
        f_err = _validate_uploaded_file(request.FILES['favicon'], fav_exts, fav_mimes, max_mb=2, label='favicon')
        if f_err:
            if not _wants_json(request):
                messages.error(request, f_err)
            return _json_or_redirect(request, {'ok': False, 'error': f_err}, '/superadmin/?tab=modulos', status=400)
        cfg.favicon = request.FILES['favicon']

    cfg.save()
    msg = "✅ Identidad, footer y credenciales OAuth de la plataforma actualizados."
    if not _wants_json(request):
        messages.success(request, msg)
    return _json_or_redirect(request, {'ok': True, 'message': msg}, '/superadmin/?tab=modulos')


def sitemap_xml(request):
    """Sitemap XML dinámico para indexación de directorios, fichas y cartas en Google e IA."""
    from django.utils.html import escape
    base_url = f"{request.scheme}://{request.get_host()}"
    urls = [
        (f"{base_url}{reverse('explore_directory')}", 'hourly', '1.0'),
        (f"{base_url}{reverse('flash_deals_list')}", 'hourly', '0.9'),
    ]
    active_businesses = Business.objects.filter(
        is_active=True, is_approved=True
    ).only('slug', 'updated_at', 'show_catalog', 'admin_show_catalog', 'membership_plan')
    for biz in active_businesses:
        urls.append((f"{base_url}{reverse('business_profile', args=[biz.slug])}", 'daily', '0.8'))
        if biz.can_use_catalog and biz.show_catalog:
            urls.append((f"{base_url}{reverse('public_menu', args=[biz.slug])}", 'daily', '0.7'))

    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, freq, prio in urls:
        lines.append(f"  <url><loc>{escape(loc)}</loc><changefreq>{freq}</changefreq><priority>{prio}</priority></url>")
    lines.append('</urlset>')
    return HttpResponse('\n'.join(lines), content_type='application/xml; charset=utf-8')