from django.contrib import admin
from .models import Subscription, Charge, ProviderNotification, IdeamartEvent


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ['masked_phone', 'user', 'status', 'renewal_enabled', 'daily_amount', 'paid_through']
    list_filter = ['status', 'renewal_enabled']
    search_fields = ['phone_number', 'user__username']
    readonly_fields = [field.name for field in Subscription._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Charge)
class ChargeAdmin(admin.ModelAdmin):
    list_display = ['external_transaction_id', 'subscription', 'amount', 'status', 'created_at']
    list_filter = ['status']
    search_fields = ['external_transaction_id', 'internal_transaction_id']
    readonly_fields = [field.name for field in Charge._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ProviderNotification)
class ProviderNotificationAdmin(admin.ModelAdmin):
    list_display = ['subscription', 'provider_status', 'received_at']
    readonly_fields = [field.name for field in ProviderNotification._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(IdeamartEvent)
class IdeamartEventAdmin(admin.ModelAdmin):
    list_display = ['kind', 'state', 'attempts', 'received_at', 'processed_at']
    list_filter = ['kind', 'state']
    readonly_fields = [field.name for field in IdeamartEvent._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
