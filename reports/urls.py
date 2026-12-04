from django.urls import path
from . import views

app_name = "reports"

urlpatterns = [
    path("", views.overview_report_view, name="overview"),
    path("export/excel/", views.report_export_excel_view, name="export_excel"),
    path("export/pdf/", views.report_export_pdf_view, name="export_pdf"),
]
