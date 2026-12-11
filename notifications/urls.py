from django.urls import path
from . import views

app_name = 'notifications'

urlpatterns = [
    path('settings/', views.whatsapp_settings_view, name='whatsapp_settings'),
    path('logs/', views.notification_logs_view, name='logs'),
    path('logs/<int:pk>/resend/', views.resend_notification_view, name='resend_log'),

    # Local WhatsApp Bridge API proxies
    path('api/health/', views.bridge_health_api, name='bridge_health_api'),
    path('api/qr/', views.bridge_qr_api, name='bridge_qr_api'),
    path('api/qr.png', views.bridge_qr_image, name='bridge_qr_image'),
    path('api/bridge-action/', views.bridge_action_api, name='bridge_action_api'),

    # Per-transaction Message Template endpoints
    path('api/templates/<int:pk>/save/', views.template_edit_api, name='template_edit_api'),
    path('api/templates/<int:pk>/reset/', views.template_reset_api, name='template_reset_api'),

    # Messaging endpoints
    path('api/test-send/', views.api_send_test_whatsapp, name='api_test_send'),
    path('api/preview/', views.api_preview_whatsapp, name='api_preview'),
    path('api/send/', views.api_send_whatsapp, name='api_send'),
]
