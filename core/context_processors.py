import os
from django.conf import settings
from .models import Business, PlatformSettings, SystemModuleVersion


def _ctx_module_enabled(code: str, default: bool = True) -> bool:
    try:
        mod = SystemModuleVersion.objects.filter(code=code).first()
        if mod is None:
            return default
        return bool(mod.is_enabled_globally)
    except Exception:
        return default


def platform_settings(request):
    try:
        settings_obj = PlatformSettings.get_solo()
    except Exception:
        settings_obj = None

    can_access_panel = False
    user_entity_types = []
    user = getattr(request, 'user', None)
    if user and user.is_authenticated:
        if user.is_superuser or user.is_staff:
            can_access_panel = True
        elif hasattr(user, 'profile') and user.profile.role in ('comerciante', 'admin'):
            can_access_panel = True
        try:
            owned_types = list(
                Business.objects.filter(owner=user).values_list('entity_type', flat=True).distinct()
            )
            if owned_types:
                can_access_panel = True
                user_entity_types = owned_types
        except Exception:
            pass

    client_auth_enabled = _ctx_module_enabled('client_auth', default=True)
    google_oauth_enabled = _ctx_module_enabled('google_oauth', default=False)
    isolated_staff_auth_enabled = _ctx_module_enabled('isolated_staff_auth', default=True)

    g_client_id = (
        (settings_obj.google_oauth_client_id if settings_obj else '')
        or os.environ.get('GOOGLE_OAUTH_CLIENT_ID', '')
        or getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '')
    ).strip()
    g_client_secret = (
        (settings_obj.google_oauth_client_secret if settings_obj else '')
        or os.environ.get('GOOGLE_OAUTH_CLIENT_SECRET', '')
        or getattr(settings, 'GOOGLE_OAUTH_CLIENT_SECRET', '')
    ).strip()
    google_oauth_operational = bool(
        client_auth_enabled and google_oauth_enabled and g_client_id and g_client_secret
    )

    return {
        'platform_settings': settings_obj,
        'user_can_access_panel': can_access_panel,
        'user_entity_types': user_entity_types,
        'client_auth_enabled': client_auth_enabled,
        'google_oauth_enabled': google_oauth_enabled,
        'google_oauth_operational': google_oauth_operational,
        'isolated_staff_auth_enabled': isolated_staff_auth_enabled,
    }