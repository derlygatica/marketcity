from django import forms
from django.contrib import admin
from .models import (
    AdBanner,
    AdClickEvent,
    AdFormat,
    AdRechargeRequest,
    AdWallet,
    AdWalletTransaction,
    AnalyticsEvent,
    Business,
    BusinessApplication,
    BusinessCategory,
    BusinessFollower,
    BusinessLink,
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
    ProductComponent,
    Promotion,
    PromotionItem,
    ScreenPairingSession,
    ScreenPlan,
    ScreenPlaylistItem,
    ScreenQuotaRequest,
    SpecialClosure,
    SystemModuleVersion,
    TerritoryCommune,
    TurnLoginToken,
    UserProfile,
)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'rut', 'phone', 'role', 'email_verified')
    list_filter = ('role', 'email_verified')
    search_fields = ('user__username', 'user__email', 'rut', 'phone')


@admin.register(TurnLoginToken)
class TurnLoginTokenAdmin(admin.ModelAdmin):
    list_display = ('user', 'staff', 'code', 'is_active', 'verified_at', 'revoked_at', 'expires_at', 'created_at')
    list_filter = ('is_active',)
    search_fields = ('user__username', 'user__email', 'staff__username', 'staff__email', 'code')


@admin.register(BusinessApplication)
class BusinessApplicationAdmin(admin.ModelAdmin):
    list_display = ('business_name', 'entity_type', 'owner_rut', 'email', 'phone', 'commune', 'status', 'email_verified', 'created_at')
    list_filter = ('entity_type', 'status', 'email_verified', 'region', 'commune')
    search_fields = ('business_name', 'owner_rut', 'email', 'phone', 'username')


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
    list_display = (
        'name', 'tier_level', 'can_use_catalog', 'can_use_prices',
        'can_use_promos', 'can_use_orders', 'allow_table_orders',
        'allow_waiter_panel', 'hide_ads', 'is_active'
    )
    list_editable = (
        'tier_level', 'can_use_catalog', 'can_use_prices',
        'can_use_promos', 'can_use_orders', 'allow_table_orders',
        'allow_waiter_panel', 'hide_ads', 'is_active'
    )


class BusinessStaffInline(admin.TabularInline):
    model = BusinessStaff
    extra = 0
    fields = ('username', 'first_name', 'email', 'staff_role', 'is_active')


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
        'name', 'entity_type', 'owner', 'category', 'operation_type', 'membership_plan',
        'region', 'commune', 'current_status', 'is_approved', 'is_featured', 'is_active'
    )
    list_filter = (
        'entity_type', 'is_approved', 'is_featured', 'is_active', 'category',
        'operation_type', 'membership_plan', 'region', 'commune'
    )
    search_fields = ('name', 'slug', 'owner__username', 'commune', 'search_tags')
    list_editable = ('membership_plan', 'is_approved', 'is_featured', 'is_active')
    prepopulated_fields = {'slug': ('name',)}
    inlines = [
        BusinessStaffInline, BusinessScheduleInline, SpecialClosureInline,
        ProductCategoryInline, ProductInline
    ]


@admin.register(BusinessStaff)
class BusinessStaffAdmin(admin.ModelAdmin):
    list_display = ('username', 'first_name', 'email', 'business', 'staff_role', 'is_active', 'created_at')
    list_filter = ('staff_role', 'is_active', 'business')
    search_fields = ('username', 'first_name', 'email', 'business__name', 'user__username')


@admin.register(Promotion)
class PromotionAdmin(admin.ModelAdmin):
    list_display = (
        'title', 'business', 'promo_type', 'channel', 'original_price',
        'discount_pct', 'promo_price', 'is_sponsored', 'priority_weight',
        'sponsored_until', 'valid_from', 'valid_until', 'is_active'
    )
    list_filter = ('promo_type', 'channel', 'is_sponsored', 'is_active')
    list_editable = ('is_sponsored', 'priority_weight', 'is_active')
    search_fields = ('title', 'business__name')


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = (
        'short_code', 'business', 'waiter', 'waiter_staff', 'customer_name', 'delivery_type',
        'table_number', 'payment_method', 'tip_amount', 'total_amount', 'is_paid',
        'status', 'created_at'
    )
    list_filter = ('status', 'is_paid', 'delivery_type', 'payment_method', 'created_at')
    search_fields = ('short_code', 'business__name', 'customer_name', 'customer_phone', 'table_number')
    list_editable = ('is_paid', 'status')
    inlines = [OrderItemInline]


@admin.register(KitchenTicket)
class KitchenTicketAdmin(admin.ModelAdmin):
    list_display = ('order', 'business', 'ticket_number', 'station', 'is_addon', 'status', 'created_at', 'ready_at')
    list_filter = ('station', 'status', 'is_addon', 'created_at')
    search_fields = ('order__short_code', 'order__table_number', 'business__name')


@admin.register(AdFormat)
class AdFormatAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'aspect_ratio', 'recommended_width', 'recommended_height', 'cpc_clp', 'cpv_clp', 'is_active', 'order')
    list_filter = ('aspect_ratio', 'is_active')
    list_editable = ('cpc_clp', 'cpv_clp', 'is_active', 'order')
    search_fields = ('name', 'code')


@admin.register(AdBanner)
class AdBannerAdmin(admin.ModelAdmin):
    list_display = (
        'title', 'owner', 'slot', 'reach_scope', 'approval_status',
        'is_cpc_enabled', 'budget_clp', 'spent_clp', 'clicks_count', 'is_active', 'valid_until'
    )
    list_filter = ('slot', 'approval_status', 'reach_scope', 'is_cpc_enabled', 'is_dual_split', 'is_national', 'is_active', 'target_region', 'target_commune')
    list_editable = ('approval_status', 'is_active')
    search_fields = ('title', 'subtitle', 'keywords', 'owner__username', 'business__name')
    filter_horizontal = ('target_categories', 'excluded_categories')


@admin.register(AnalyticsEvent)
class AnalyticsEventAdmin(admin.ModelAdmin):
    list_display = ('business', 'event_type', 'source', 'created_at')
    list_filter = ('event_type', 'source', 'created_at')
    search_fields = ('business__name',)


@admin.register(SystemModuleVersion)
class SystemModuleVersionAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'active_version', 'stage', 'is_enabled_globally', 'updated_at')
    list_filter = ('stage', 'is_enabled_globally')
    list_editable = ('active_version', 'stage', 'is_enabled_globally')
    search_fields = ('name', 'code', 'notes')
    filter_horizontal = ('pilot_businesses',)


class PlatformSettingsAdminForm(forms.ModelForm):
    class Meta:
        model = PlatformSettings
        fields = '__all__'
        widgets = {
            'google_oauth_client_secret': forms.PasswordInput(render_value=True),
            'google_places_api_key': forms.PasswordInput(render_value=True),
        }


@admin.register(PlatformSettings)
class PlatformSettingsAdmin(admin.ModelAdmin):
    form = PlatformSettingsAdminForm
    list_display = ('site_name', 'site_tagline', 'support_email', 'google_oauth_client_id', 'updated_at')
    readonly_fields = ('updated_at',)


@admin.register(TerritoryCommune)
class TerritoryCommuneAdmin(admin.ModelAdmin):
    list_display = ('region', 'commune', 'is_active', 'order')
    list_filter = ('region', 'is_active')
    list_editable = ('is_active',)
    search_fields = ('region', 'commune')


admin.site.register(OperatingLog)
admin.site.register(BusinessLink)
admin.site.register(ProductComponent)
admin.site.register(PromotionItem)
admin.site.register(CustomerProfile)
admin.site.register(BusinessFollower)
@admin.register(BusinessMission)
class BusinessMissionAdmin(admin.ModelAdmin):
    list_display = ('title', 'business', 'condition_type', 'reward_type', 'max_completions_per_user', 'non_stackable', 'expires_at', 'is_active')
    list_filter = ('is_active', 'non_stackable', 'condition_type', 'reward_type')
    search_fields = ('title', 'business__name')


admin.site.register(CustomerMissionProgress)


@admin.register(CustomerCoupon)
class CustomerCouponAdmin(admin.ModelAdmin):
    list_display = ('code', 'user', 'business', 'discount_type', 'discount_value', 'non_stackable', 'expires_at', 'is_used')
    list_filter = ('is_used', 'non_stackable', 'discount_type', 'redeem_channel')
    search_fields = ('code', 'user__username', 'business__name')


@admin.register(AdWallet)
class AdWalletAdmin(admin.ModelAdmin):
    list_display = ('user', 'balance_clp', 'total_recharged_clp', 'total_spent_clp', 'updated_at')
    search_fields = ('user__username', 'user__email')
    readonly_fields = ('updated_at',)


@admin.register(AdRechargeRequest)
class AdRechargeRequestAdmin(admin.ModelAdmin):
    list_display = ('id', 'user', 'amount_clp', 'transfer_code', 'status', 'reviewed_by', 'created_at')
    list_filter = ('status', 'created_at')
    search_fields = ('user__username', 'transfer_code')
    readonly_fields = ('created_at', 'reviewed_at')


@admin.register(AdWalletTransaction)
class AdWalletTransactionAdmin(admin.ModelAdmin):
    list_display = ('wallet', 'tx_type', 'amount_clp', 'balance_after_clp', 'ad_banner', 'created_at')
    list_filter = ('tx_type', 'created_at')
    search_fields = ('wallet__user__username', 'note')
    readonly_fields = ('wallet', 'tx_type', 'amount_clp', 'balance_after_clp', 'ad_banner', 'note', 'created_by', 'created_at')


@admin.register(AdClickEvent)
class AdClickEventAdmin(admin.ModelAdmin):
    list_display = ('ad_banner', 'user', 'charged_clp', 'created_at')
    list_filter = ('created_at',)
    readonly_fields = ('ad_banner', 'user', 'session_key', 'ip_hash', 'charged_clp', 'created_at')


@admin.register(ScreenPlan)
class ScreenPlanAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'free_screens_included', 'extra_screen_price_clp', 'allow_video', 'is_active')
    list_filter = ('is_active', 'allow_video')
    search_fields = ('name', 'code')


@admin.register(DigitalScreen)
class DigitalScreenAdmin(admin.ModelAdmin):
    list_display = ('name', 'business', 'orientation', 'bound_device_name', 'content_version', 'last_synced_version', 'last_heartbeat_at', 'approval_status', 'is_active')
    list_filter = ('orientation', 'approval_status', 'is_active', 'is_free_slot')
    search_fields = ('name', 'business__name', 'bound_device_id', 'bound_device_name')


@admin.register(ScreenPlaylistItem)
class ScreenPlaylistItemAdmin(admin.ModelAdmin):
    list_display = ('screen', 'item_type', 'title', 'duration_seconds', 'order', 'is_active')
    list_filter = ('item_type', 'is_active')
    search_fields = ('title', 'subtitle', 'screen__name')


@admin.register(ScreenPairingSession)
class ScreenPairingSessionAdmin(admin.ModelAdmin):
    list_display = ('pairing_code', 'device_id', 'device_name', 'linked_screen', 'status', 'expires_at')
    list_filter = ('status',)
    search_fields = ('pairing_code', 'device_id', 'device_name')


@admin.register(ScreenQuotaRequest)
class ScreenQuotaRequestAdmin(admin.ModelAdmin):
    list_display = ('business', 'requested_extra_screens', 'status', 'created_at')
    list_filter = ('status',)
    search_fields = ('business__name',)