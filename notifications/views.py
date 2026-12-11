import json
from functools import wraps
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core.utils import log_audit, paginate_queryset
from .bridge_client import (
    fetch_bridge_health,
    fetch_bridge_qr,
    send_bridge_action,
)
from .forms import MessageTemplateForm, WhatsAppConfigForm
from .models import EVENT_CHOICES, MessageTemplate, NotificationLog, WhatsAppConfig
from .services import (
    build_event_payload,
    dispatch_whatsapp_message,
    resolve_entity,
)


ADMIN_WA_FEATURES = ('admin.whatsapp', 'admin.hospital_branding')
MANUAL_WA_FEATURES = (
    'admin.whatsapp',
    'admin.hospital_branding',
    'patients.view',
    'patients.manage',
    'appointments.view',
    'appointments.book',
    'dental.queue',
    'dental.clinical',
    'eye.queue',
    'eye.optometry',
    'eye.exam',
    'billing.orders',
    'billing.invoices',
    'billing.create_invoice',
    'sharing.medical_rx',
    'sharing.optical_rx',
)


def any_feature_required(*features, json_error=False):
    """Authorize users having ANY of the given dynamic features (or superuser/developer)."""
    def decorator(view_func):
        @wraps(view_func)
        @login_required
        def _wrapped(request, *args, **kwargs):
            if request.user.has_any_feature(*features):
                return view_func(request, *args, **kwargs)
            if json_error:
                return JsonResponse(
                    {'success': False, 'error': 'Permission denied: feature access required.'},
                    status=403,
                )
            raise PermissionDenied('You do not have permission to access this feature.')
        return _wrapped
    return decorator


def handle_whatsapp_settings_tab(request, redirect_url_name='notifications:whatsapp_settings'):
    """Shared handler returning (redirect_response_or_None, context) for the WhatsApp Settings tab."""
    if not request.user.has_any_feature(*ADMIN_WA_FEATURES):
        raise PermissionDenied('You do not have permission to configure WhatsApp settings.')

    config = WhatsAppConfig.get_settings()
    MessageTemplate.ensure_defaults()

    if request.method == 'POST':
        form = WhatsAppConfigForm(request.POST, instance=config)
        if form.is_valid():
            form.save()
            log_audit(
                request,
                'WHATSAPP_CONFIG_UPDATED',
                config,
                f"Updated WhatsApp Bridge settings (mode={config.dispatch_mode}, provider={config.provider}, active={config.is_enabled})",
            )
            messages.success(request, 'WhatsApp Bridge & Global Dispatch settings saved successfully.')
            if redirect_url_name == 'core:settings':
                from django.urls import reverse
                return redirect(f"{reverse('core:settings')}?tab=whatsapp"), None
            return redirect(redirect_url_name), None
        messages.error(request, 'Please fix the errors highlighted below.')
    else:
        form = WhatsAppConfigForm(instance=config)

    templates_list = list(MessageTemplate.objects.all())
    health = fetch_bridge_health(config=config, timeout=1.5)
    logs_count = NotificationLog.objects.count()
    sent_count = NotificationLog.objects.filter(status='SENT').count()
    failed_count = NotificationLog.objects.filter(status='FAILED').count()

    return None, {
        'config': config,
        'wa_form': form,
        'form': form,
        'templates_list': templates_list,
        'health': health,
        'logs_count': logs_count,
        'sent_count': sent_count,
        'failed_count': failed_count,
    }


@any_feature_required(*ADMIN_WA_FEATURES)
def whatsapp_settings_view(request):
    """Render WhatsApp Bridge & Messaging configuration inside the unified Settings Hub."""
    from core.views import settings_hub_view
    return settings_hub_view(request, forced_tab='whatsapp')


@any_feature_required(*MANUAL_WA_FEATURES, json_error=True)
def bridge_health_api(request):
    """AJAX JSON proxy for live WhatsApp Bridge health (status pill + QR sync)."""
    config = WhatsAppConfig.get_settings()
    health = fetch_bridge_health(config=config, timeout=2.0)
    return JsonResponse(health)


@any_feature_required(*ADMIN_WA_FEATURES, json_error=True)
def bridge_qr_api(request):
    """JSON/HTML proxy for QR code polling inside WhatsApp Console."""
    config = WhatsAppConfig.get_settings()
    mode = 'json' if request.GET.get('format', 'json') == 'json' else 'html'
    code, ctype, body = fetch_bridge_qr(mode=mode, config=config, timeout=2.5)
    if mode == 'json':
        return JsonResponse(body, status=code)
    return HttpResponse(body, content_type=ctype, status=code)


@any_feature_required(*ADMIN_WA_FEATURES)
def bridge_qr_image(request):
    """Binary PNG proxy for the live WhatsApp QR code image."""
    config = WhatsAppConfig.get_settings()
    code, ctype, img_bytes = fetch_bridge_qr(mode='img', config=config, timeout=2.5)
    if code == 200 and img_bytes:
        resp = HttpResponse(img_bytes, content_type=ctype)
        resp['Cache-Control'] = 'no-store'
        return resp
    return HttpResponse(status=204)


@any_feature_required(*ADMIN_WA_FEATURES, json_error=True)
@require_POST
def bridge_action_api(request):
    """Proxy POST administrative commands (unlink / restart) to the local Node.js Bridge."""
    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else request.POST
    except Exception:
        data = request.POST
    action = (data.get('action') or 'logout').strip().lower()
    if action not in ('unlink', 'logout', 'reset', 'restart'):
        return JsonResponse({'success': False, 'error': 'Invalid action requested.'}, status=400)

    config = WhatsAppConfig.get_settings()
    status_code, resp_data = send_bridge_action(action, config=config, timeout=5.0)
    log_audit(request, 'WHATSAPP_BRIDGE_ACTION', config, f"Triggered bridge action '{action}' (HTTP {status_code})")
    return JsonResponse(resp_data, status=status_code)


@any_feature_required(*ADMIN_WA_FEATURES, json_error=True)
@require_POST
def template_edit_api(request, pk):
    """Update a per-transaction MessageTemplate delivery mode & body via AJAX/Form POST."""
    tpl = get_object_or_404(MessageTemplate, pk=pk)
    try:
        if request.content_type and 'application/json' in request.content_type:
            payload = json.loads(request.body.decode('utf-8'))
        else:
            payload = request.POST
    except Exception:
        payload = request.POST

    form = MessageTemplateForm(payload, instance=tpl)
    if form.is_valid():
        form.save()
        log_audit(
            request,
            'WHATSAPP_TEMPLATE_UPDATED',
            tpl,
            f"Updated template '{tpl.event_key}' (mode={tpl.delivery_mode})",
        )
        return JsonResponse({
            'success': True,
            'event_key': tpl.event_key,
            'delivery_mode': tpl.delivery_mode,
            'delivery_mode_display': tpl.get_delivery_mode_display(),
            'body_template': tpl.body_template,
            'message': f"Saved '{tpl.title}' template.",
        })
    return JsonResponse({'success': False, 'errors': form.errors}, status=400)


@any_feature_required(*ADMIN_WA_FEATURES, json_error=True)
@require_POST
def template_reset_api(request, pk):
    """Restore default message text and 'inherit' mode for a MessageTemplate."""
    tpl = get_object_or_404(MessageTemplate, pk=pk)
    tpl.body_template = tpl.default_body
    tpl.delivery_mode = 'inherit'
    tpl.save(update_fields=['body_template', 'delivery_mode', 'updated_at'])
    log_audit(request, 'WHATSAPP_TEMPLATE_RESET', tpl, f"Reset template '{tpl.event_key}' to factory default")
    return JsonResponse({
        'success': True,
        'event_key': tpl.event_key,
        'delivery_mode': tpl.delivery_mode,
        'delivery_mode_display': tpl.get_delivery_mode_display(),
        'body_template': tpl.body_template,
        'message': f"Restored '{tpl.title}' to default template.",
    })


@any_feature_required(*ADMIN_WA_FEATURES, json_error=True)
@require_POST
def api_send_test_whatsapp(request):
    """Send a test WhatsApp message to verify live session delivery."""
    try:
        data = json.loads(request.body.decode('utf-8')) if request.content_type == 'application/json' else request.POST
    except Exception:
        data = request.POST

    phone = (data.get('phone') or '').strip()
    custom_msg = (data.get('message') or '').strip()
    if not custom_msg:
        from core.models import HospitalSettings
        hs = HospitalSettings.get_solo()
        custom_msg = (
            f"🏥 *{hs.hospital_name or 'Sumanajali Hospital'}*\n"
            "────────────────────────\n"
            "✅ *WhatsApp Bridge Test Successful!*\n\n"
            "Your self-hosted WhatsApp gateway is live and ready to send "
            "OPD Tokens, Prescriptions, Optical Updates & Billing Receipts."
        )

    res = dispatch_whatsapp_message(
        recipient_phone=phone,
        message_text=custom_msg,
        message_type='SYSTEM_TEST',
        recipient_name='Admin Test Recipient',
        entity_ref='TEST-PING',
        sent_by=request.user,
        dispatch_trigger='manual',
    )
    return JsonResponse(res, status=200 if res.get('success') else 400)


@any_feature_required(*MANUAL_WA_FEATURES, json_error=True)
def api_preview_whatsapp(request):
    """Return rendered message preview + recipient phone options for the Manual WhatsApp Modal."""
    event_key = (request.GET.get('event_key') or 'CUSTOM_MESSAGE').strip()
    entity_type = (request.GET.get('entity_type') or '').strip()
    entity_id = (request.GET.get('entity_id') or '').strip()

    obj = resolve_entity(entity_type, entity_id)
    payload = build_event_payload(event_key, obj=obj, extra={
        'phone': request.GET.get('phone', ''),
        'custom_text': request.GET.get('custom_text', ''),
    })
    config = WhatsAppConfig.get_settings()

    return JsonResponse({
        'success': True,
        'event_key': event_key,
        'event_title': payload['template'].title if payload['template'] else event_key,
        'provider': config.provider,
        'can_send': config.is_manual_enabled_for(event_key, template=payload['template']),
        'patient_id': payload['patient'].id if payload['patient'] else None,
        'recipient_name': payload['recipient_name'],
        'recipient_phone': payload['recipient_phone'],
        'phone_choices': payload['phone_choices'],
        'entity_ref': payload['entity_ref'],
        'message': payload['rendered_message'],
        'deeplink_url': payload['deeplink_url'],
    })


@any_feature_required(*MANUAL_WA_FEATURES, json_error=True)
@require_POST
def api_send_whatsapp(request):
    """Dispatch a manual message from any clinical, appointment, optical, pharmacy, or billing modal."""
    try:
        data = json.loads(request.body.decode('utf-8')) if request.content_type == 'application/json' else request.POST
    except Exception:
        data = request.POST

    config = WhatsAppConfig.get_settings()
    if not config.is_enabled or config.dispatch_mode == 'off':
        return JsonResponse(
            {'success': False, 'error': 'WhatsApp messaging is currently disabled in settings.'},
            status=400,
        )

    event_key = str(data.get('event_key') or 'CUSTOM_MESSAGE').strip()
    template = MessageTemplate.get_for_event(event_key)
    if not config.is_manual_enabled_for(event_key=event_key, template=template):
        return JsonResponse(
            {'success': False, 'error': 'Manual WhatsApp sending is disabled for this event in Settings.'},
            status=403,
        )

    phone = str(data.get('phone') or '').strip()
    message_text = str(data.get('message') or '').strip()
    entity_type = str(data.get('entity_type') or '').strip()
    entity_id = str(data.get('entity_id') or '').strip()
    mark_manual_only = bool(data.get('manual_deeplink'))

    obj = resolve_entity(entity_type, entity_id)
    patient = None
    recipient_name = str(data.get('recipient_name') or 'Patient').strip()
    entity_ref = str(data.get('entity_ref') or '').strip()

    if obj is not None:
        payload = build_event_payload(event_key, obj=obj)
        patient = payload['patient']
        if not phone:
            phone = payload['recipient_phone']
        if recipient_name == 'Patient' and payload['recipient_name']:
            recipient_name = payload['recipient_name']
        if not entity_ref:
            entity_ref = payload['entity_ref']
        if not message_text:
            message_text = payload['rendered_message']

    if not message_text:
        return JsonResponse({'success': False, 'error': 'Message body cannot be empty.'}, status=400)

    res = dispatch_whatsapp_message(
        recipient_phone=phone,
        message_text=message_text,
        message_type=event_key,
        recipient_name=recipient_name,
        patient=patient,
        entity_ref=entity_ref,
        sent_by=request.user,
        dispatch_trigger='manual',
        mark_manual_only=mark_manual_only,
        entity_obj=obj,
    )
    return JsonResponse(res, status=200 if res.get('success') else 400)


@any_feature_required(*ADMIN_WA_FEATURES)
def notification_logs_view(request):
    """Filterable & searchable WhatsApp Message Audit Log console."""
    qs = NotificationLog.objects.select_related('patient', 'sent_by').all()

    status_filter = (request.GET.get('status') or 'ALL').strip()
    type_filter = (request.GET.get('type') or 'ALL').strip()
    trigger_filter = (request.GET.get('trigger') or 'ALL').strip()
    search = (request.GET.get('q') or '').strip()

    if status_filter and status_filter != 'ALL':
        qs = qs.filter(status=status_filter)
    if type_filter and type_filter != 'ALL':
        qs = qs.filter(message_type=type_filter)
    if trigger_filter and trigger_filter != 'ALL':
        qs = qs.filter(dispatch_trigger=trigger_filter)
    if search:
        qs = qs.filter(
            Q(recipient_name__icontains=search)
            | Q(recipient_mobile__icontains=search)
            | Q(entity_ref__icontains=search)
            | Q(message_text__icontains=search)
        )

    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    all_qs = NotificationLog.objects.all()

    return render(
        request,
        'notifications/notification_logs.html',
        {
            'page_obj': page_obj,
            'page_size': page_size,
            'status_filter': status_filter,
            'type_filter': type_filter,
            'trigger_filter': trigger_filter,
            'search': search,
            'event_choices': [('SYSTEM_TEST', 'Bridge Connection Test')] + EVENT_CHOICES,
            'total_logs': all_qs.count(),
            'sent_count': all_qs.filter(status='SENT').count(),
            'failed_count': all_qs.filter(status='FAILED').count(),
            'manual_count': all_qs.filter(status='MANUAL').count(),
        },
    )


@any_feature_required(*ADMIN_WA_FEATURES)
@require_POST
def resend_notification_view(request, pk):
    """Retry/resend an existing WhatsApp log entry."""
    orig = get_object_or_404(NotificationLog, pk=pk)
    res = dispatch_whatsapp_message(
        recipient_phone=orig.recipient_mobile,
        message_text=orig.message_text,
        message_type=orig.message_type,
        recipient_name=orig.recipient_name,
        patient=orig.patient,
        entity_ref=orig.entity_ref,
        sent_by=request.user,
        dispatch_trigger='manual',
    )
    if res.get('success'):
        messages.success(request, f"Resent WhatsApp message to +{orig.recipient_mobile}.")
    else:
        messages.error(request, f"Resend failed: {res.get('error', 'Bridge offline')}")
    return redirect('notifications:logs')
