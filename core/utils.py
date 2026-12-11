from datetime import date
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from .models import AuditLog


def parse_iso_date(raw_val, fallback=None):
    """Safely parse YYYY-MM-DD query strings without crashing on malformed parameters."""
    text = (raw_val or "").strip()
    if not text:
        return fallback
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return fallback


ALLOWED_PAGE_SIZES = (10, 25, 50, 100)


def get_client_ip(request):
    if not request:
        return None
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def log_audit(request_or_user, action, instance=None, summary="", changes=None):
    """Record an immutable audit entry."""
    actor = None
    ip = None
    if request_or_user is not None:
        if hasattr(request_or_user, "user"):
            actor = request_or_user.user if request_or_user.user.is_authenticated else None
            ip = get_client_ip(request_or_user)
        elif getattr(request_or_user, "is_authenticated", False):
            actor = request_or_user

    AuditLog.objects.create(
        actor=actor,
        action=action,
        model_name=instance.__class__.__name__ if instance is not None else "",
        object_id=str(getattr(instance, "pk", "") or ""),
        summary=summary[:500],
        changes=changes or {},
        ip_address=ip,
    )


def paginate_queryset(request, queryset, default_size=25):
    """Paginate queryset using ?page_size= (10/25/50/100) and ?page=."""
    try:
        page_size = int(request.GET.get("page_size", default_size))
    except (TypeError, ValueError):
        page_size = default_size
    if page_size not in ALLOWED_PAGE_SIZES:
        page_size = default_size

    paginator = Paginator(queryset, page_size)
    page_number = request.GET.get("page", 1)
    page_obj = paginator.get_page(page_number)
    return page_obj, page_size


def is_modal_request(request) -> bool:
    """True when form view is requested inside the persistent FormModal popup."""
    return request.headers.get("X-Modal-Form") == "1" or request.GET.get("modal") == "1"


def modal_or_page_render(request, modal_template, page_template, context, status=200):
    """Return modal fragment for AJAX popups or full page (with modal card) for direct URLs."""
    is_popup = is_modal_request(request)
    ctx = {**context, "is_modal_popup": is_popup, "modal_body_template": modal_template}
    tpl = modal_template if is_popup else page_template
    return render(request, tpl, ctx, status=(status if is_popup else 200))


def modal_or_redirect(request, redirect_url):
    """Return JSON redirect instruction for popup submits or 302 redirect for direct submits."""
    if is_modal_request(request):
        return JsonResponse({"ok": True, "redirect": str(redirect_url)})
    return redirect(redirect_url)


def safe_next_url(request, default_url):
    """Return validated internal `next` target from POST/GET or fall back safely."""
    candidate = (request.POST.get("next") or request.GET.get("next") or "").strip()
    if candidate and url_has_allowed_host_and_scheme(candidate, allowed_hosts={request.get_host()}):
        return candidate
    return default_url


def filter_by_search_tokens(queryset, query: str, fields):
    """Filter queryset using whitespace-separated AND tokens across `fields` (e.g. phone + name)."""
    cleaned = (query or "").strip()
    if not cleaned:
        return queryset
    for token in cleaned.split():
        token_q = Q()
        for field in fields:
            token_q |= Q(**{f"{field}__icontains": token})
        queryset = queryset.filter(token_q)
    return queryset
