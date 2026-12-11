from django.contrib import admin
from .models import MessageTemplate, NotificationLog, WhatsAppConfig


@admin.register(WhatsAppConfig)
class WhatsAppConfigAdmin(admin.ModelAdmin):
    list_display = ('provider', 'dispatch_mode', 'is_enabled', 'bridge_endpoint', 'updated_at')


@admin.register(MessageTemplate)
class MessageTemplateAdmin(admin.ModelAdmin):
    list_display = ('event_key', 'title', 'delivery_mode', 'updated_at')
    list_filter = ('delivery_mode',)


@admin.register(NotificationLog)
class NotificationLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'message_type', 'status', 'recipient_name', 'recipient_mobile', 'dispatch_trigger', 'entity_ref')
    list_filter = ('status', 'message_type', 'dispatch_trigger', 'provider')
    search_fields = ('recipient_name', 'recipient_mobile', 'entity_ref', 'message_text')
    readonly_fields = ('created_at',)
