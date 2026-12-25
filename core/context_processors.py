from .models import PlatformSettings


def platform_settings(request):
    try:
        settings_obj = PlatformSettings.get_solo()
    except Exception:
        settings_obj = None
    return {'platform_settings': settings_obj}