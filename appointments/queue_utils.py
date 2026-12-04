from django.db.models import Count

from .models import Appointment

OPD_QUEUE_EXCLUDED_STATUSES = (
    Appointment.Status.CANCELLED,
    Appointment.Status.RESCHEDULED,
)

# Ordered clinical workflow statuses with UI color tone names (mapped statically in template)
OPD_STATUS_TAB_ORDER = (
    (Appointment.Status.IN_CONSULT, "In Consultation", "indigo"),
    (Appointment.Status.CHECKED_IN, "Checked-In", "blue"),
    (Appointment.Status.OPTOMETRY, "With Optometrist", "sky"),
    (Appointment.Status.CALLED, "Token Called", "purple"),
    (Appointment.Status.PROCEDURE, "In Procedure", "orange"),
    (Appointment.Status.BILLING_PENDING, "Billing Pending", "amber"),
    (Appointment.Status.BOOKED, "Booked", "cyan"),
    (Appointment.Status.CONFIRMED, "Confirmed", "teal"),
    (Appointment.Status.NO_SHOW, "No-Show", "rose"),
    (Appointment.Status.COMPLETED, "Completed", "emerald"),
)

# Core anchor tabs always kept visible even when their count is 0
ALWAYS_VISIBLE_OPD_TABS = {
    Appointment.Status.IN_CONSULT,
    Appointment.Status.COMPLETED,
}


def apply_opd_queue_status_tabs(request, base_qs, default_status=Appointment.Status.IN_CONSULT):
    """Apply default/selected status filter and build live colored status tabs from `base_qs`."""
    scoped_qs = base_qs.exclude(status__in=OPD_QUEUE_EXCLUDED_STATUSES)

    raw_counts = dict(
        scoped_qs.order_by().values("status").annotate(c=Count("id")).values_list("status", "c")
    )
    total_count = sum(raw_counts.values())

    valid_statuses = {code: label for code, label, _ in OPD_STATUS_TAB_ORDER}
    requested = (request.GET.get("status") or "").strip().upper()
    if requested == "ALL":
        status_filter = "ALL"
    elif requested in valid_statuses:
        status_filter = requested
    else:
        status_filter = default_status

    status_tabs = []
    active_status_label = "All"
    for code, label, tone in OPD_STATUS_TAB_ORDER:
        cnt = raw_counts.get(code, 0)
        is_active = status_filter == code
        if is_active:
            active_status_label = label
        if cnt > 0 or code in ALWAYS_VISIBLE_OPD_TABS or is_active:
            status_tabs.append(
                {
                    "value": code,
                    "label": label,
                    "count": cnt,
                    "tone": tone,
                    "is_active": is_active,
                }
            )

    status_tabs.append(
        {
            "value": "ALL",
            "label": "All",
            "count": total_count,
            "tone": "navy",
            "is_active": status_filter == "ALL",
        }
    )

    filtered_qs = scoped_qs if status_filter == "ALL" else scoped_qs.filter(status=status_filter)
    return filtered_qs, {
        "status_filter": status_filter,
        "status_tabs": status_tabs,
        "active_status_label": active_status_label,
        "total_queue_count": total_count,
    }
