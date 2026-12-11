from django.db.utils import OperationalError, ProgrammingError


def whatsapp_settings(request):
    """
    Expose WhatsAppConfig & cached per-event MessageTemplate rules globally to templates
    for {% wa_can_manual 'EVENT_KEY' %} and topbar bridge badge rendering.
    """
    if not getattr(request, 'user', None) or not request.user.is_authenticated:
        return {'wa_config': None, 'wa_templates': {}}
    try:
        from .models import MessageTemplate, WhatsAppConfig
        cfg = WhatsAppConfig.get_settings()
        MessageTemplate.ensure_defaults()
        templates_map = {t.event_key: t for t in MessageTemplate.objects.all()}
        return {
            'wa_config': cfg,
            'wa_templates': templates_map,
        }
    except (OperationalError, ProgrammingError):
        return {'wa_config': None, 'wa_templates': {}}
