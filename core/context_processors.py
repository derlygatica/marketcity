from .models import Business, PlatformSettings


def platform_settings(request):
    try:
        settings_obj = PlatformSettings.get_solo()
    except Exception:
        settings_obj = None

    can_access_panel = False
    user = getattr(request, 'user', None)
    if user and user.is_authenticated:
        if user.is_superuser or user.is_staff:
            can_access_panel = True
        elif hasattr(user, 'profile') and user.profile.role in ('comerciante', 'admin'):
            can_access_panel = True
        else:
            try:
                can_access_panel = Business.objects.filter(owner=user, is_active=True).exists()
            except Exception:
                can_access_panel = False

    return {
        'platform_settings': settings_obj,
        'user_can_access_panel': can_access_panel,
    }