from django.shortcuts import render

from accounts.mixins import feature_required
from core.utils import log_audit
from .exporters import export_report_excel, export_report_pdf
from .services import build_hospital_report_data


@feature_required("reports.view")
def overview_report_view(request):
    """Comprehensive Hospital Reports & Analytics Dashboard with filter-synced PDF/Excel exports."""
    data = build_hospital_report_data(request)
    export_fmt = (request.GET.get("export") or "").strip().lower()
    if export_fmt == "xlsx":
        log_audit(request, "REPORT_EXPORTED", None, f"Exported Excel workbook ({data['filter_summary_label']})")
        return export_report_excel(request, data)
    if export_fmt == "pdf":
        scope = (request.GET.get("scope") or "tab").strip().lower()
        log_audit(request, "REPORT_EXPORTED", None, f"Exported PDF ({scope}) ({data['filter_summary_label']})")
        return export_report_pdf(request, data, scope=scope)
    return render(request, "reports/overview.html", data)


@feature_required("reports.view")
def report_export_excel_view(request):
    data = build_hospital_report_data(request)
    log_audit(request, "REPORT_EXPORTED", None, f"Exported Excel workbook ({data['filter_summary_label']})")
    return export_report_excel(request, data)


@feature_required("reports.view")
def report_export_pdf_view(request):
    data = build_hospital_report_data(request)
    scope = (request.GET.get("scope") or "tab").strip().lower()
    log_audit(request, "REPORT_EXPORTED", None, f"Exported PDF ({scope}) ({data['filter_summary_label']})")
    return export_report_pdf(request, data, scope=scope)
