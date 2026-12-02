from django.contrib import admin
from .models import (
    BusinessCategory,
    OperationType,
    MembershipPlan,
    UserProfile,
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
)


# ==============================================================================
# 0. MANTENEDORES DINÁMICOS GLOBALES
# ==============================================================================
@admin.register(BusinessCategory)
class BusinessCategoryAdmin(admin.ModelAdmin):
    list_display = ('icon', 'name', 'slug', 'display_order', 'is_active')
    list_editable = ('display_order', 'is_active')
    search_fields = ('name', 'slug')
    prepopulated_fields = {'slug': ('name',)}


@admin.register(OperationType)
class OperationTypeAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug', 'is_mobile', 'is_active')
    list_editable = ('is_mobile', 'is_active')
    search_fields = ('name', 'slug')
    prepopulated_fields = {'slug': ('name',)}


@admin.register(MembershipPlan)
class MembershipPlanAdmin(admin.ModelAdmin):
    list_display = (
        'tier_level',
        'name',
        'show_ads',
        'allow_catalog',
        'allow_prices',
        'allow_promos',
        'allow_orders',
        'is_active',
    )
    list_editable = (
        'show_ads',
        'allow_catalog',
        'allow_prices',
        'allow_promos',
        'allow_orders',
        'is_active',
    )
    search_fields = ('name',)


# ==============================================================================
# INLINES
# ==============================================================================
class BusinessScheduleInline(admin.TabularInline):
    model = BusinessSchedule
    extra = 1
    fields = ('day', 'opening_time', 'closing_time', 'is_closed')


class SpecialClosureInline(admin.TabularInline):
    model = SpecialClosure
    extra = 0
    fields = ('date', 'reason')


class BusinessLinkInline(admin.TabularInline):
    model = BusinessLink
    extra = 0
    fields = ('link_group', 'platform', 'label', 'url', 'is_active')


class ProductCategoryInline(admin.TabularInline):
    model = ProductCategory
    extra = 1
    fields = ('name', 'display_order')


class ProductInline(admin.TabularInline):
    model = Product
    extra = 1
    fields = ('name', 'category', 'price', 'is_available', 'is_star_item')


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ('subtotal',)
    fields = ('product', 'product_name', 'quantity', 'unit_price', 'subtotal')


class PromotionItemInline(admin.TabularInline):
    model = PromotionItem
    extra = 0
    fields = ('product', 'quantity')


# ==============================================================================
# 1. ADMINISTRACIÓN PRINCIPAL DE COMERCIOS
# ==============================================================================
@admin.register(Business)
class BusinessAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'business_category',
        'operation_type',
        'membership_plan',
        'current_status',
        'commune',
        'is_approved',
        'is_active',
    )
    list_filter = (
        'business_category',
        'operation_type',
        'membership_plan',
        'institutional_badge',
        'current_status',
        'commune',
        'is_approved',
        'is_featured',
        'is_active',
    )
    search_fields = ('name', 'commune', 'address', 'search_tags', 'owner__username')
    list_editable = ('is_approved', 'is_active')
    prepopulated_fields = {'slug': ('name',)}
    inlines = [
        BusinessScheduleInline,
        SpecialClosureInline,
        BusinessLinkInline,
        ProductCategoryInline,
        ProductInline,
    ]

    fieldsets = (
        ('Identidad y Rubro Dinámico', {
            'fields': (
                'owner', 'name', 'slug', 'business_category', 'operation_type',
                'institutional_badge', 'description', 'search_tags', 'logo', 'cover_photo',
            )
        }),
        ('Contacto y Ubicación', {
            'fields': (
                ('phone_whatsapp', 'show_whatsapp'),
                ('phone_call', 'show_phone'),
                ('website', 'show_website'),
                'address', 'commune', 'location_reference',
                'latitude', 'longitude', 'last_gps_update',
            )
        }),
        ('Semáforo y Operación Automática', {
            'fields': (
                'current_status', 'auto_open', 'auto_close', 'current_shift_ends_at',
            )
        }),
        ('Plan y Overrides Administrativos', {
            'fields': (
                'membership_plan',
                ('admin_show_catalog', 'admin_show_prices', 'admin_show_promos'),
                ('admin_show_orders', 'admin_show_ads'),
            )
        }),
        ('Preferencias del Locatario (Capa 3)', {
            'fields': (
                ('show_catalog', 'show_prices', 'show_promos', 'show_orders'),
            )
        }),
        ('Modalidades de Atención, Mesas y Medios de Pago', {
            'fields': (
                ('accepts_dine_in', 'table_count', 'accepts_pickup', 'accepts_delivery'),
                ('accepts_cash', 'accepts_transfer', 'accepts_debit', 'accepts_credit'),
            )
        }),
        ('Moderación y Campos Legado', {
            'classes': ('collapse',),
            'fields': (
                'is_approved', 'is_featured', 'is_active',
                'operation_mode', 'category', 'membership_tier',
            )
        }),
    )


# ==============================================================================
# 2. CATÁLOGO Y ÓRDENES
# ==============================================================================
@admin.register(ProductCategory)
class ProductCategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'business', 'display_order')
    list_filter = ('business',)
    search_fields = ('name', 'business__name')


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ('name', 'business', 'category', 'price', 'is_star_item', 'is_available')
    list_filter = ('business', 'is_available', 'is_star_item', 'category')
    list_editable = ('price', 'is_star_item', 'is_available')
    search_fields = ('name', 'business__name')


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = (
        'order_code',
        'business',
        'customer_name',
        'delivery_type',
        'payment_method',
        'is_paid',
        'total_amount',
        'status',
        'created_at',
    )
    list_filter = ('status', 'is_paid', 'delivery_type', 'payment_method', 'business')
    list_editable = ('is_paid', 'status')
    search_fields = ('order_code', 'customer_name', 'customer_phone', 'business__name')
    readonly_fields = ('order_code', 'created_at', 'updated_at')
    date_hierarchy = 'created_at'
    inlines = [OrderItemInline]


# ==============================================================================
# 3. PROMOCIONES, PUBLICIDAD SEGMENTADA Y TELEMETRÍA
# ==============================================================================
@admin.register(Promotion)
class PromotionAdmin(admin.ModelAdmin):
    list_display = (
        'title',
        'business',
        'promo_type',
        'discount_pct',
        'promo_price',
        'stock_limit',
        'valid_from',
        'valid_until',
        'is_active',
    )
    list_filter = ('promo_type', 'is_active', 'business')
    search_fields = ('title', 'business__name')
    inlines = [PromotionItemInline]


@admin.register(AdBanner)
class AdBannerAdmin(admin.ModelAdmin):
    list_display = ('advertiser_name', 'title', 'target_commune', 'valid_until', 'is_active')
    list_filter = ('target_commune', 'is_active')
    search_fields = ('advertiser_name', 'title')
    filter_horizontal = ('target_categories', 'excluded_categories')


@admin.register(AnalyticsEvent)
class AnalyticsEventAdmin(admin.ModelAdmin):
    list_display = ('business', 'event_type', 'source', 'product', 'created_at')
    list_filter = ('event_type', 'source', 'business')
    date_hierarchy = 'created_at'


# ==============================================================================
# 4. USUARIOS, CLIENTES Y OPERACIÓN
# ==============================================================================
@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'rut', 'phone', 'role')
    list_filter = ('role',)
    search_fields = ('user__username', 'user__email', 'rut')


@admin.register(CustomerProfile)
class CustomerProfileAdmin(admin.ModelAdmin):
    list_display = ('name', 'phone', 'updated_at')
    search_fields = ('name', 'phone')


@admin.register(SpecialClosure)
class SpecialClosureAdmin(admin.ModelAdmin):
    list_display = ('date', 'business', 'reason')
    list_filter = ('business', 'date')
    search_fields = ('business__name', 'reason')


@admin.register(OperatingLog)
class OperatingLogAdmin(admin.ModelAdmin):
    list_display = ('business', 'opened_at', 'closed_at')
    list_filter = ('business',)
    date_hierarchy = 'opened_at'