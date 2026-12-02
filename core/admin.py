from django.contrib import admin
from .models import (
    UserProfile, BusinessCategory, OperationType, MembershipPlan,
    Business, BusinessSchedule, SpecialClosure, OperatingLog, BusinessLink,
    ProductCategory, Product, ProductComponent, Promotion, PromotionItem,
    CustomerProfile, Order, OrderItem, AdBanner, AnalyticsEvent
)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'rut', 'phone', 'role')
    list_filter = ('role',)
    search_fields = ('user__username', 'user__email', 'rut', 'phone')


@admin.register(BusinessCategory)
class BusinessCategoryAdmin(admin.ModelAdmin):
    list_display = ('icon', 'name', 'slug', 'is_active')
    list_editable = ('is_active',)
    prepopulated_fields = {'slug': ('name',)}


@admin.register(OperationType)
class OperationTypeAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'is_dynamic_gps', 'is_active')
    list_editable = ('is_dynamic_gps', 'is_active')


@admin.register(MembershipPlan)
class MembershipPlanAdmin(admin.ModelAdmin):
    list_display = ('name', 'tier_level', 'can_use_catalog', 'can_use_prices', 'can_use_promos', 'can_use_orders', 'hide_ads', 'is_active')
    list_editable = ('tier_level', 'can_use_catalog', 'can_use_prices', 'can_use_promos', 'can_use_orders', 'hide_ads', 'is_active')


class BusinessScheduleInline(admin.TabularInline):
    model = BusinessSchedule
    extra = 1


class SpecialClosureInline(admin.TabularInline):
    model = SpecialClosure
    extra = 0


class ProductCategoryInline(admin.TabularInline):
    model = ProductCategory
    extra = 1


class ProductInline(admin.TabularInline):
    model = Product
    extra = 1
    fields = ('name', 'category', 'base_price', 'is_available', 'is_star_item')


@admin.register(Business)
class BusinessAdmin(admin.ModelAdmin):
    list_display = (
        'name', 'owner', 'category', 'operation_type', 'membership_plan',
        'commune', 'current_status', 'is_approved', 'is_featured', 'is_active'
    )
    list_filter = ('is_approved', 'is_featured', 'is_active', 'category', 'operation_type', 'membership_plan', 'commune')
    search_fields = ('name', 'slug', 'owner__username', 'commune', 'search_tags')
    list_editable = ('membership_plan', 'is_approved', 'is_featured', 'is_active')
    prepopulated_fields = {'slug': ('name',)}
    inlines = [BusinessScheduleInline, SpecialClosureInline, ProductCategoryInline, ProductInline]


@admin.register(Promotion)
class PromotionAdmin(admin.ModelAdmin):
    list_display = ('title', 'business', 'promo_type', 'original_price', 'discount_pct', 'promo_price', 'valid_from', 'valid_until', 'is_active')
    list_filter = ('promo_type', 'is_active')
    search_fields = ('title', 'business__name')


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ('short_code', 'business', 'customer_name', 'delivery_type', 'payment_method', 'total_amount', 'is_paid', 'status', 'created_at')
    list_filter = ('status', 'is_paid', 'delivery_type', 'payment_method', 'created_at')
    search_fields = ('short_code', 'business__name', 'customer_name', 'customer_phone')
    list_editable = ('is_paid', 'status')
    inlines = [OrderItemInline]


@admin.register(AdBanner)
class AdBannerAdmin(admin.ModelAdmin):
    list_display = ('title', 'target_commune', 'valid_until', 'is_active')
    list_filter = ('is_active', 'target_commune')
    filter_horizontal = ('target_categories', 'excluded_categories')


@admin.register(AnalyticsEvent)
class AnalyticsEventAdmin(admin.ModelAdmin):
    list_display = ('business', 'event_type', 'source', 'created_at')
    list_filter = ('event_type', 'source', 'created_at')
    search_fields = ('business__name',)


admin.site.register(OperatingLog)
admin.site.register(BusinessLink)
admin.site.register(ProductComponent)
admin.site.register(PromotionItem)
admin.site.register(CustomerProfile)