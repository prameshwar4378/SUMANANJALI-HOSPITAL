from urllib.parse import urlencode
from django import template

register = template.Library()

STATUS_BADGE_MAP = {
    # Green / Success
    "PAID": "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20",
    "COMPLETED": "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20",
    "DISPENSED": "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20",
    "DELIVERED": "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20",
    "CONFIRMED": "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20",
    "READY": "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20",
    "ACTIVE": "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20",
    # Blue / In Progress
    "PARTIAL": "bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/20",
    "BOOKED": "bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/20",
    "CHECKED_IN": "bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/20",
    "CALLED": "bg-indigo-600/15 text-indigo-700 dark:text-indigo-300 border-indigo-500/30",
    "OPTOMETRY": "bg-sky-500/10 text-sky-600 dark:text-sky-400 border-sky-500/20",
    "IN_CONSULT": "bg-indigo-500/10 text-indigo-600 dark:text-indigo-400 border-indigo-500/20",
    "ORDERED": "bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/20",
    "SENT_TO_LAB": "bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/20",
    "IN_PROGRESS": "bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/20",
    # Amber / Warning / Pending
    "PENDING": "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20",
    "BILLING_PENDING": "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20",
    "PROCEDURE": "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20",
    "TRIAL_READY": "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20",
    "RESCHEDULED": "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20",
    "MILD": "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20",
    "MODERATE": "bg-orange-500/10 text-orange-600 dark:text-orange-400 border-orange-500/20",
    # Rose / Destructive / Urgent
    "UNPAID": "bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/20",
    "CANCELLED": "bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/20",
    "NO_SHOW": "bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/20",
    "SEVERE": "bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/20",
    "ANAPHYLAXIS": "bg-rose-600/15 text-rose-700 dark:text-rose-300 border-rose-600/30",
    "REFUNDED": "bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/20",
    "MISSED": "bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/20",
}

DEFAULT_BADGE = "bg-muted text-muted-foreground border-border"


@register.simple_tag(takes_context=True)
def query_transform(context, **kwargs):
    """Preserve current GET query params while updating or removing specified keys."""
    request = context.get("request")
    if not request:
        return urlencode(kwargs)
    params = request.GET.copy()
    for k, v in kwargs.items():
        if v is None or v == "":
            params.pop(k, None)
        else:
            params[k] = str(v)
    return params.urlencode()


@register.filter
def status_badge_classes(status_value):
    if not status_value:
        return DEFAULT_BADGE
    return STATUS_BADGE_MAP.get(str(status_value).upper(), DEFAULT_BADGE)


@register.filter
def get_item(mapping, key):
    if isinstance(mapping, dict):
        return mapping.get(key)
    return None


@register.simple_tag(takes_context=True)
def sort_url(context, field_name):
    """Return query string toggling sort direction between asc and desc for field_name."""
    request = context.get("request")
    current_sort = request.GET.get("sort", "") if request else ""
    next_sort = f"-{field_name}" if current_sort == field_name else field_name
    return query_transform(context, sort=next_sort, page=1)


@register.filter
def has_feature(user, feature_key):
    """Check whether authenticated user has a dynamic feature permission key."""
    if not user or not getattr(user, "is_authenticated", False):
        return False
    return user.has_feature(feature_key)


@register.filter
def can_access_unit(user, unit_or_code):
    """Check whether user has access to a given BillingUnit or unit code."""
    if not user or not getattr(user, "is_authenticated", False):
        return False
    return user.can_access_unit(unit_or_code)


@register.filter
def effective_unit_logo(unit, fallback_logo=None):
    """Return unit's custom logo URL when present, else fall back to hospital logo URL."""
    for candidate in (getattr(unit, "logo", None), fallback_logo):
        if candidate:
            try:
                url = candidate.url
                if url:
                    return url
            except ValueError:
                continue
    return ""

