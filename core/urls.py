from django.contrib.auth import views as auth_views
from django.urls import path
from . import views

urlpatterns = [
    # --------------------------------------------------------------------------
    # 1. CAPA PÚBLICA: DIRECTORIO HIPERLOCAL (/ y /explorar/) Y FICHAS QR
    # --------------------------------------------------------------------------
    path('', views.explore_directory, name='home_directory'),
    path('explorar/', views.explore_directory, name='explore_directory'),
    path('t/<slug:slug>/', views.business_profile, name='business_profile'),
    path('t/<slug:slug>/carta/', views.public_menu, name='public_menu'),

    # Autenticación Propia de Locatarios (Separada de /admin/)
    path(
        'panel/login/',
        auth_views.LoginView.as_view(
            template_name='login.html',
            redirect_authenticated_user=True,
        ),
        name='panel_login',
    ),
    path('salir/', views.user_logout, name='user_logout'),

    # --------------------------------------------------------------------------
    # 2. CAPA DEL LOCATARIO (Panel Multi-Local Modular)
    # --------------------------------------------------------------------------
    path('panel/', views.owner_dashboard, name='owner_dashboard'),
    path('panel/switch-business/', views.switch_active_business, name='switch_active_business'),
    path('panel/update-status/', views.update_status, name='update_status'),
    path('panel/update-gps/', views.update_gps, name='update_gps'),
    path('panel/geocode-address/', views.geocode_address_view, name='geocode_address_view'),
    path('panel/schedule/save/', views.save_automation_and_schedule, name='save_automation_and_schedule'),
    path('panel/closure/add/', views.add_special_closure, name='add_special_closure'),
    path('panel/closure/<uuid:closure_id>/delete/', views.delete_special_closure, name='delete_special_closure'),

    # Gestión de Reservas / Pedidos (Modularizado por Plan)
    path('panel/order/<uuid:order_id>/status/', views.update_order_status, name='update_order_status'),

    # Gestión Completa de Carta (CRUD + Buscador/Paginación)
    path('panel/category/add/', views.add_category, name='add_category'),
    path('panel/category/<uuid:category_id>/edit/', views.edit_category, name='edit_category'),
    path('panel/category/<uuid:category_id>/delete/', views.delete_category, name='delete_category'),

    path('panel/product/add/', views.add_product, name='add_product'),
    path('panel/product/<uuid:product_id>/edit/', views.edit_product, name='edit_product'),
    path('panel/product/<uuid:product_id>/toggle/', views.toggle_product_status, name='toggle_product_status'),
    path('panel/product/<uuid:product_id>/delete/', views.delete_product, name='delete_product'),

    # Motor de Promos, Combos 2x1 y Lotes de Rescate (Editar y Republicar)
    path('panel/promo/add/', views.add_promotion, name='add_promotion'),
    path('panel/promo/<uuid:promo_id>/edit/', views.edit_promotion, name='edit_promotion'),
    path('panel/promo/<uuid:promo_id>/toggle/', views.toggle_promotion, name='toggle_promotion'),
    path('panel/promo/<uuid:promo_id>/delete/', views.delete_promotion, name='delete_promotion'),

    # Perfil, Preferencias Capa 3 y Enlaces Ilimitados (Redes / Delivery)
    path('panel/profile/update/', views.update_business_profile, name='update_business_profile'),
    path('panel/preferences/update/', views.update_business_preferences, name='update_business_preferences'),
    path('panel/link/add/', views.add_business_link, name='add_business_link'),
    path('panel/link/<uuid:link_id>/toggle/', views.toggle_business_link, name='toggle_business_link'),
    path('panel/link/<uuid:link_id>/delete/', views.delete_business_link, name='delete_business_link'),

    # --------------------------------------------------------------------------
    # 3. APIs INTERNAS (Vigía 5s, Telemetría, Checkout y Autocompletado Real)
    # --------------------------------------------------------------------------
    path('api/status/<uuid:business_id>/', views.api_check_status, name='api_check_status'),
    path('api/telemetry/<uuid:business_id>/', views.api_record_telemetry, name='api_record_telemetry'),
    path('api/order/<uuid:business_id>/', views.api_create_order, name='api_create_order'),
    path('api/geocode/suggest/', views.api_geocode_suggest, name='api_geocode_suggest'),
]