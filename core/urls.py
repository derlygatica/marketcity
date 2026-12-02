from django.contrib.auth import views as auth_views
from django.urls import path
from . import views

urlpatterns = [
    path('', views.explore_directory, name='home'),
    path('explorar/', views.explore_directory, name='explore_directory'),
    path(
        'panel/login/',
        auth_views.LoginView.as_view(
            template_name='login.html',
            redirect_authenticated_user=True,
        ),
        name='panel_login',
    ),
    path('salir/', views.user_logout, name='user_logout'),

    path('t/<slug:slug>/', views.business_profile, name='business_profile'),
    path('t/<slug:slug>/carta/', views.public_menu, name='public_menu'),

    path('panel/', views.owner_dashboard, name='owner_dashboard'),
    path('panel/cambiar-local/', views.switch_active_business, name='switch_active_business'),
    path('panel/estado/', views.update_status, name='update_status'),
    path('panel/gps/', views.update_gps, name='update_gps'),
    path('panel/geocodificar/', views.geocode_address_view, name='geocode_address_view'),
    path('panel/horarios-automatizacion/', views.save_automation_and_schedule, name='save_automation_and_schedule'),
    path('panel/cierre-especial/agregar/', views.add_special_closure, name='add_special_closure'),
    path('panel/cierre-especial/<uuid:closure_id>/eliminar/', views.delete_special_closure, name='delete_special_closure'),

    # Pedidos / Reservas
    path('panel/pedido/<uuid:order_id>/estado/', views.update_order_status, name='update_order_status'),
    path('panel/pedido/<uuid:order_id>/editar/', views.edit_order, name='edit_order'),
    path('panel/pedido/<uuid:order_id>/pago/', views.toggle_order_paid, name='toggle_order_paid'),

    # Carta
    path('panel/categoria/agregar/', views.add_category, name='add_category'),
    path('panel/categoria/<uuid:category_id>/editar/', views.edit_category, name='edit_category'),
    path('panel/categoria/<uuid:category_id>/eliminar/', views.delete_category, name='delete_category'),
    path('panel/producto/agregar/', views.add_product, name='add_product'),
    path('panel/producto/<uuid:product_id>/editar/', views.edit_product, name='edit_product'),
    path('panel/producto/<uuid:product_id>/toggle/', views.toggle_product_status, name='toggle_product_status'),
    path('panel/producto/<uuid:product_id>/eliminar/', views.delete_product, name='delete_product'),

    # Promociones
    path('panel/promo/agregar/', views.add_promotion, name='add_promotion'),
    path('panel/promo/<uuid:promo_id>/editar/', views.edit_promotion, name='edit_promotion'),
    path('panel/promo/<uuid:promo_id>/toggle/', views.toggle_promotion, name='toggle_promotion'),
    path('panel/promo/<uuid:promo_id>/eliminar/', views.delete_promotion, name='delete_promotion'),

    # Perfil, enlaces y QR imprimible
    path('panel/perfil/', views.update_business_profile, name='update_business_profile'),
    path('panel/preferencias/', views.update_business_preferences, name='update_business_preferences'),
    path('panel/enlace/agregar/', views.add_business_link, name='add_business_link'),
    path('panel/enlace/<uuid:link_id>/toggle/', views.toggle_business_link, name='toggle_business_link'),
    path('panel/enlace/<uuid:link_id>/eliminar/', views.delete_business_link, name='delete_business_link'),
    path('panel/qr-imprimible/', views.printable_qr_view, name='printable_qr'),

    # Panel Visual SuperAdmin y Gestión Directa de Módulos / Catálogos
    path('superadmin/', views.superadmin_dashboard, name='superadmin_dashboard'),
    path('superadmin/comercio/<uuid:business_id>/accion/', views.superadmin_business_action, name='superadmin_business_action'),
    path('superadmin/pedido/<uuid:order_id>/accion/', views.superadmin_order_action, name='superadmin_order_action'),
    path('superadmin/promo/<uuid:promo_id>/accion/', views.superadmin_promo_action, name='superadmin_promo_action'),
    path('superadmin/banner/crear/', views.superadmin_banner_create, name='superadmin_banner_create'),
    path('superadmin/banner/<uuid:banner_id>/accion/', views.superadmin_banner_action, name='superadmin_banner_action'),
    path('superadmin/plan/guardar/', views.superadmin_plan_save, name='superadmin_plan_save'),
    path('superadmin/plan/<int:plan_id>/eliminar/', views.superadmin_plan_delete, name='superadmin_plan_delete'),
    path('superadmin/rubro/guardar/', views.superadmin_category_save, name='superadmin_category_save'),
    path('superadmin/rubro/<int:category_id>/eliminar/', views.superadmin_category_delete, name='superadmin_category_delete'),
    path('superadmin/modalidad/guardar/', views.superadmin_operation_save, name='superadmin_operation_save'),
    path('superadmin/modalidad/<int:operation_id>/eliminar/', views.superadmin_operation_delete, name='superadmin_operation_delete'),

    # APIs
    path('api/geocode/suggest/', views.api_geocode_suggest, name='api_geocode_suggest'),
    path('api/estado/<uuid:business_id>/', views.api_check_status, name='api_check_status'),
    path('api/telemetria/<uuid:business_id>/', views.api_record_telemetry, name='api_record_telemetry'),
    path('api/order/<uuid:business_id>/', views.api_create_order, name='api_create_order'),
]