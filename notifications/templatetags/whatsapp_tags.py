from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def wa_can_manual(context, event_key: str) -> bool:
    """
    Returns True if manual WhatsApp send button should be rendered for `event_key`
    given global WhatsAppConfig and per-event MessageTemplate settings.
    """
    cfg = context.get('wa_config')
    if cfg is None:
        return False
    templates = context.get('wa_templates') or {}
    tpl = templates.get(event_key)
    return bool(cfg.is_manual_enabled_for(event_key=event_key, template=tpl))
