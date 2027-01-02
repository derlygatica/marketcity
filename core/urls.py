from django.urls import path
from django.http import HttpResponse
from django.shortcuts import redirect
from . import views, views_screens
from .models import PlatformSettings


def _favicon_svg(request):
    cfg = PlatformSettings.objects.first()
    if cfg and cfg.favicon_url:
        return redirect(cfg.favicon_url)
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="14" fill="#06b6d4"/>'
        '<text x="32" y="44" text-anchor="middle" font-family="system-ui,sans-serif" '
        'font-size="36" font-weight="900" fill="#0f172a">M</text>'
        '</svg>'
    )
    return HttpResponse(svg, content_type='image/svg+xml')


urlpatterns = [
    path('favicon.ico', _favicon_svg, name='favicon'),
    path('sitemap.xml', views.sitemap_xml, name='sitemap_xml'),
    # Capa Pública (Comensal / Vecino)
    path('', views.explore_directory, name='home'),
    path('explorar/', views.explore_directory, name='explore_directory'),
    path('ofertas-flash/', views.flash_deals_list, name='flash_deals_list'),
    path('publicidad/', views.ad_studio_view, name='ad_studio'),
    path('ad/click/<int:ad_id>/', views.ad_click_redirect_view, name='ad_click_redirect'),
    path('t/<slug:slug>/', views.business_profile, name='business_profile'),
    path('t/<slug:slug>/carta/', views.public_menu, name='public_menu'),
    path('t/<slug:slug>/seguir/', views.toggle_follow_business, name='toggle_follow_business'),
    path('panel/mission/save/', views.save_business_mission, name='save_business_mission'),
    path('panel/mission/<int:mission_id>/toggle/', views.toggle_business_mission, name='toggle_business_mission'),
    path('panel/mission/<int:mission_id>/delete/', views.delete_business_mission, name='delete_business_mission'),
    path('panel/coupon/<uuid:coupon_id>/block/', views.toggle_business_coupon_block, name='toggle_business_coupon_block'),
    path('t/<slug:slug>/cupon/validar/', views.staff_validate_coupon_api, name='staff_validate_coupon_api'),

    # Autenticación y Registro de Locatarios y Clientes
    path('accesos/', views.auth_hub_view, name='auth_hub'),
    path('api/personal/buscar-local/', views.api_search_staff_businesses, name='api_search_staff_businesses'),
    path('clientes/login/', views.client_login_view, name='client_login'),
    path('clientes/registro/', views.client_register_view, name='client_register'),
    path('clientes/activar/<str:token>/', views.client_activate_email_view, name='client_activate_email'),
    path('clientes/recuperar-clave/', views.client_password_reset_view, name='client_password_reset'),
    path('clientes/restablecer-clave/<str:token>/', views.client_password_reset_confirm_view, name='client_password_reset_confirm'),
    path('mi-cuenta/', views.my_account_view, name='my_account'),
    path('mi-cuenta/confirmar-correo/<str:token>/', views.confirm_email_change_view, name='confirm_email_change'),
    path('auth/google/login/', views.google_oauth_login, name='google_oauth_login'),
    path('auth/google/callback/', views.google_oauth_callback, name='google_oauth_callback'),
    path('registro/', views.register_business, name='register_business'),
    path('registro/apelar/<uuid:app_id>/', views.appeal_application, name='appeal_application'),
    path('registro/verificar-correo/<str:token>/', views.verify_application_email, name='verify_application_email'),
    path('panel/login/', views.RoleBasedLoginView.as_view(), name='panel_login'),
    path('panel/login/verificar-codigo/', views.verify_turn_login_code, name='verify_turn_login_code'),
    path('panel/login/verificar-enlace/<str:link_token>/', views.verify_turn_login_link, name='verify_turn_login_link'),
    path('panel/logout/', views.user_logout, name='user_logout'),

    # Panel Operativo del Locatario (Multi-Local)
    path('panel/', views.owner_dashboard, name='owner_dashboard'),
    path('panel/apelar/', views.appeal_business_status, name='appeal_business_status'),
    path('panel/nuevo-local/', views.register_additional_business, name='register_additional_business'),
    path('panel/switch-business/', views.switch_active_business, name='switch_active_business'),
    path('panel/update-status/', views.update_status, name='update_status'),
    path('panel/update-location/', views.update_location, name='update_location'),
    path('panel/save-schedule/', views.save_schedule, name='save_schedule'),
    path('panel/add-closure/', views.add_special_closure, name='add_special_closure'),
    path('panel/delete-closure/<int:closure_id>/', views.delete_special_closure, name='delete_special_closure'),
    path('panel/save-product/', views.save_product, name='save_product'),
    path('panel/toggle-product/<int:product_id>/', views.toggle_product, name='toggle_product'),
    path('panel/delete-product/<int:product_id>/', views.delete_product, name='delete_product'),
    path('panel/save-category/', views.save_category, name='save_category'),
    path('panel/delete-category/<int:cat_id>/', views.delete_category, name='delete_category'),
    path('panel/save-promotion/', views.save_promotion, name='save_promotion'),
    path('panel/mantenimiento-pos/', views.owner_pos_kitchen_maintenance, name='owner_pos_kitchen_maintenance'),
    path('panel/pos-config/save/', views.owner_save_pos_settings, name='owner_save_pos_settings'),
    path('panel/pos-config/terminal-token/', views.owner_regenerate_terminal_token, name='owner_regenerate_terminal_token'),
    path('panel/toggle-promotion/<int:promo_id>/', views.toggle_promotion, name='toggle_promotion'),
    path('panel/delete-promotion/<int:promo_id>/', views.delete_promotion, name='delete_promotion'),
    path('panel/update-settings/', views.update_profile_settings, name='update_profile_settings'),
    path('panel/order/<uuid:order_id>/edit/', views.edit_order, name='edit_order'),
    path('panel/order/<uuid:order_id>/status/', views.update_order_status, name='update_order_status'),
    path('panel/order/<uuid:order_id>/confirm-whatsapp/', views.confirm_order_whatsapp, name='confirm_order_whatsapp'),
    path('panel/order/<uuid:order_id>/toggle-paid/', views.toggle_order_paid, name='toggle_order_paid'),
    path('panel/qr-imprimible/', views.printable_qr_view, name='printable_qr'),

    # Gestión de Personal / Garzones desde Panel del Locatario
    path('panel/staff/save/', views.save_business_staff, name='save_business_staff'),
    path('panel/staff/<int:staff_id>/update/', views.update_business_staff, name='update_business_staff'),
    path('panel/staff/toggle-email-token/', views.toggle_business_staff_email_token, name='toggle_business_staff_email_token'),
    path('panel/staff/<int:staff_id>/toggle-email-token/', views.toggle_business_staff_user_email_token, name='toggle_business_staff_user_email_token'),
    path('panel/staff/<int:staff_id>/toggle/', views.toggle_business_staff, name='toggle_business_staff'),
    path('panel/staff/<int:staff_id>/delete/', views.delete_business_staff, name='delete_business_staff'),

    # Panel Aislado de Garzones por Comercio (usando slug del local)
    path('t/<slug:slug>/garzones/login/', views.staff_login_view, name='staff_login'),
    path('t/<slug:slug>/garzones/login/recuperar/', views.staff_password_reset_view, name='staff_password_reset'),
    path('t/<slug:slug>/garzones/login/recuperar/<str:token>/', views.staff_password_reset_confirm, name='staff_password_reset_confirm'),
    path('t/<slug:slug>/garzones/login/verificar/', views.staff_verify_code, name='staff_verify_code'),
    path('t/<slug:slug>/garzones/login/enlace/<str:link_token>/', views.staff_verify_link, name='staff_verify_link'),
    path('t/<slug:slug>/garzones/logout/', views.staff_logout, name='staff_logout'),
    path('t/<slug:slug>/garzones/', views.waiter_dashboard, name='waiter_dashboard'),
    path('t/<slug:slug>/garzones/poll/', views.waiter_live_poll, name='waiter_live_poll'),
    path('t/<slug:slug>/garzones/mesa/relevar/', views.waiter_takeover_table, name='waiter_takeover_table'),
    path('t/<slug:slug>/garzones/pedido/crear/', views.waiter_create_order, name='waiter_create_order'),
    path('t/<slug:slug>/garzones/pedido/<uuid:order_id>/editar/', views.waiter_edit_order, name='waiter_edit_order'),
    path('t/<slug:slug>/garzones/pedido/<uuid:order_id>/validar-qr/', views.waiter_validate_qr_order, name='waiter_validate_qr_order'),
    path('t/<slug:slug>/garzones/pedido/<uuid:order_id>/reactivar-qr/', views.waiter_reactivate_qr_order, name='waiter_reactivate_qr_order'),
    path('t/<slug:slug>/garzones/pedido/<uuid:order_id>/descartar-qr/', views.waiter_discard_qr_order, name='waiter_discard_qr_order'),
    path('t/<slug:slug>/garzones/pedido/<uuid:order_id>/estado/', views.waiter_update_order_status, name='waiter_update_order_status'),
    path('t/<slug:slug>/garzones/ticket/<uuid:ticket_id>/entregar/', views.waiter_deliver_ticket, name='waiter_deliver_ticket'),
    path('t/<slug:slug>/cocina/', views.kitchen_dashboard, name='kitchen_dashboard'),
    path('t/<slug:slug>/cocina/poll/', views.kitchen_live_poll, name='kitchen_live_poll'),
    path('t/<slug:slug>/cocina/ticket/<uuid:ticket_id>/avanzar/', views.kitchen_ticket_advance, name='kitchen_ticket_advance'),
    path('t/<slug:slug>/barra/', views.bar_dashboard, name='bar_dashboard'),
    path('t/<slug:slug>/barra/poll/', views.bar_live_poll, name='bar_live_poll'),
    path('t/<slug:slug>/barra/ticket/<uuid:ticket_id>/avanzar/', views.bar_ticket_advance, name='bar_ticket_advance'),
    path('t/<slug:slug>/pantalla-pedidos/', views.order_display_screen, name='order_display_screen'),
    path('t/<slug:slug>/caja/', views.cashier_dashboard, name='cashier_dashboard'),
    path('t/<slug:slug>/caja/venta-rapida/', views.cashier_quick_sale, name='cashier_quick_sale'),
    path('t/<slug:slug>/caja/cierre-reporte/', views.cashier_closing_report, name='cashier_closing_report'),
    path('t/<slug:slug>/caja/pedido/<uuid:order_id>/cobrar/', views.cashier_checkout_order, name='cashier_checkout_order'),
    path('t/<slug:slug>/caja/pedido/<uuid:order_id>/agregar/', views.cashier_add_items, name='cashier_add_items'),
    path('t/<slug:slug>/caja/pedido/<uuid:order_id>/anular/', views.cashier_void_order, name='cashier_void_order'),
    path('t/<slug:slug>/ticket/<uuid:ticket_id>/imprimir/', views.pos_print_ticket, name='pos_print_ticket'),
    path('t/<slug:slug>/pedido/<uuid:order_id>/imprimir/', views.pos_print_order_receipt, name='pos_print_order_receipt'),
    path('t/<slug:slug>/garzones/pedido/<uuid:order_id>/cobrar/', views.waiter_checkout_order, name='waiter_checkout_order'),
    path('t/<slug:slug>/garzones/pedido/<uuid:order_id>/admin-accion/', views.waiter_admin_table_action, name='waiter_admin_table_action'),
    path('t/<slug:slug>/garzones/reporte/', views.waiter_shift_report, name='waiter_shift_report'),
    path('t/<slug:slug>/garzones/cerrar-turno/', views.waiter_close_shift_with_report, name='waiter_close_shift_with_report'),

    # Consola Visual SuperAdmin MarketCity
    path('superadmin/', views.superadmin_dashboard, name='superadmin_dashboard'),
    path('superadmin/plataforma/', views.superadmin_platform_settings, name='superadmin_platform_settings'),
    path('superadmin/postulacion/<uuid:app_id>/accion/', views.superadmin_application_action, name='superadmin_application_action'),
    path('superadmin/comercios/buscar/', views.superadmin_search_businesses, name='superadmin_search_businesses'),
    path('superadmin/comercio/<uuid:business_id>/accion/', views.superadmin_business_action, name='superadmin_business_action'),
    path('superadmin/promo/<int:promo_id>/accion/', views.superadmin_promo_action, name='superadmin_promo_action'),
    path('superadmin/banner/<int:banner_id>/accion/', views.superadmin_banner_action, name='superadmin_banner_action'),
    path('superadmin/ads/costos/', views.superadmin_ad_settings_action, name='superadmin_ad_settings_action'),
    path('superadmin/ads/formato/<int:fmt_id>/accion/', views.superadmin_ad_format_action, name='superadmin_ad_format_action'),
    path('superadmin/ads/recarga/<int:req_id>/accion/', views.superadmin_ad_recharge_action, name='superadmin_ad_recharge_action'),
    path('superadmin/ads/revision/<int:ad_id>/accion/', views.superadmin_ad_review_action, name='superadmin_ad_review_action'),
    path('superadmin/catalogo/accion/', views.superadmin_catalog_action, name='superadmin_catalog_action'),
    path('superadmin/territorios/accion/', views.superadmin_territory_action, name='superadmin_territory_action'),
    path('superadmin/modulo/<int:module_id>/accion/', views.superadmin_module_action, name='superadmin_module_action'),
    path('superadmin/usuarios/buscar/', views.superadmin_search_users, name='superadmin_search_users'),
    path('superadmin/usuario/<int:user_id>/accion/', views.superadmin_user_action, name='superadmin_user_action'),
    path('superadmin/pedido/<uuid:order_id>/accion/', views.superadmin_order_action, name='superadmin_order_action'),

    # APIs JSON, Geocodificación & Telemetría Silenciosa
    path('api/geocode/suggest/', views.api_geocode_suggest, name='api_geocode_suggest'),

    # Módulo Pantallas Digitales / Cartelería TV (QR Pairing + Sync + Web Player + Gestión)
    path('api/pantallas/pairing/start/', views_screens.screen_pairing_start, name='screen_pairing_start'),
    path('api/pantallas/pairing/status/<str:pairing_token>/', views_screens.screen_pairing_status, name='screen_pairing_status'),
    path('api/pantallas/fcm/register/', views_screens.screen_api_register_fcm, name='screen_api_register_fcm'),
    path('api/pantallas/sync/', views_screens.screen_api_sync, name='screen_api_sync'),
    path('pantallas/vincular/<str:pairing_token>/', views_screens.screen_pairing_confirm_view, name='screen_pairing_confirm'),
    path('pantallas/player/', views_screens.screen_web_player, name='screen_web_player'),
    path('panel/pantallas/save/', views_screens.owner_screen_save, name='owner_screen_save'),
    path('panel/pantallas/<uuid:screen_id>/accion/', views_screens.owner_screen_action, name='owner_screen_action'),
    path('panel/pantallas/<uuid:screen_id>/item/save/', views_screens.owner_screen_item_save, name='owner_screen_item_save'),
    path('panel/pantallas/item/<uuid:item_id>/delete/', views_screens.owner_screen_item_delete, name='owner_screen_item_delete'),
    path('panel/pantallas/cupos/solicitar/', views_screens.owner_screen_quota_request, name='owner_screen_quota_request'),
    path('superadmin/pantallas/planes/save/', views_screens.superadmin_screen_plan_save, name='superadmin_screen_plan_save'),
    path('superadmin/pantallas/planes/<int:plan_id>/delete/', views_screens.superadmin_screen_plan_delete, name='superadmin_screen_plan_delete'),
    path('superadmin/pantallas/cupos/<int:req_id>/accion/', views_screens.superadmin_screen_quota_action, name='superadmin_screen_quota_action'),
    path('superadmin/pantallas/admin-accion/', views_screens.superadmin_screen_admin_action, name='superadmin_screen_admin_action'),
    path('api/geocode/reverse/', views.api_geocode_reverse, name='api_geocode_reverse'),
    path('api/status/<uuid:business_id>/', views.api_check_status, name='api_check_status'),
    path('api/telemetry/<uuid:business_id>/', views.api_telemetry, name='api_telemetry'),
    path('api/order/<uuid:business_id>/', views.api_create_order, name='api_create_order'),
]