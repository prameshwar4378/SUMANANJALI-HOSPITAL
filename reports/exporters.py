import os
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image as RLImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from core.models import BillingUnit, HospitalSettings


def _resolve_logo_png_bytes(hs, unit_code="ALL", box_px=96):
    """Load unit or hospital logo and composite onto a crisp white PNG square for PDF/Excel headers."""
    candidate_path = None
    if unit_code and unit_code != "ALL":
        unit = BillingUnit.objects.filter(code=unit_code).only("logo").first()
        if unit and unit.logo:
            try:
                p = unit.logo.path
                if p and os.path.exists(p):
                    candidate_path = p
            except Exception:
                candidate_path = None

    if not candidate_path and hs and hs.logo:
        try:
            p = hs.logo.path
            if p and os.path.exists(p):
                candidate_path = p
        except Exception:
            candidate_path = None

    if not candidate_path:
        return None

    try:
        with PILImage.open(candidate_path) as im:
            im = im.convert("RGBA")
            pad = max(4, box_px // 12)
            inner = box_px - (2 * pad)
            im.thumbnail((inner, inner), PILImage.Resampling.LANCZOS)
            canvas = PILImage.new("RGBA", (box_px, box_px), (255, 255, 255, 255))
            x = (box_px - im.width) // 2
            y = (box_px - im.height) // 2
            canvas.paste(im, (x, y), im)
            out = BytesIO()
            canvas.convert("RGB").save(out, format="PNG")
            return out.getvalue()
    except Exception:
        return None


CURRENCY_NUMBER_FORMAT = '"₹"#,##0.00'
INTEGER_NUMBER_FORMAT = "#,##0"


def _safe_excel_value(val):
    """Prevent spreadsheet formula injection while preserving native numbers/dates."""
    if val is None:
        return ""
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (int, float)):
        return val
    s = str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def _style_sheet_table(ws, start_row, headers, rows, totals_row=None, currency_cols=(), int_cols=(), col_alignments=None):
    """Write a styled header, body rows, optional totals row, and auto-fit column widths."""
    navy_fill = PatternFill(start_color="28375C", end_color="28375C", fill_type="solid")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    total_fill = PatternFill(start_color="EEF2FF", end_color="EEF2FF", fill_type="solid")
    thin_side = Side(border_style="thin", color="CBD5E1")
    navy_side = Side(border_style="medium", color="28375C")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    total_border = Border(left=thin_side, right=thin_side, top=navy_side, bottom=navy_side)

    header_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10, color="0F172A")
    total_font = Font(name="Calibri", size=10, bold=True, color="1E293B")
    col_alignments = col_alignments or {}

    for c_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=start_row, column=c_idx, value=_safe_excel_value(h))
        cell.font = header_font
        cell.fill = navy_fill
        cell.border = cell_border
        align_dir = col_alignments.get(c_idx, "right" if c_idx in currency_cols else ("center" if c_idx in int_cols else "left"))
        cell.alignment = Alignment(horizontal=align_dir, vertical="center", wrap_text=True)
    ws.row_dimensions[start_row].height = 24

    cur_row = start_row + 1
    for r_idx, row_vals in enumerate(rows):
        for c_idx, raw_val in enumerate(row_vals, start=1):
            val = _safe_excel_value(raw_val)
            cell = ws.cell(row=cur_row, column=c_idx, value=val)
            cell.font = body_font
            cell.border = cell_border
            if r_idx % 2 == 1:
                cell.fill = zebra_fill
            if c_idx in currency_cols and isinstance(val, (int, float)):
                cell.number_format = CURRENCY_NUMBER_FORMAT
                cell.alignment = Alignment(horizontal="right", vertical="center")
            elif c_idx in int_cols and isinstance(val, (int, float)):
                cell.number_format = INTEGER_NUMBER_FORMAT
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.alignment = Alignment(
                    horizontal=col_alignments.get(c_idx, "left"),
                    vertical="center",
                    wrap_text=True,
                )
        cur_row += 1

    if not rows:
        cell = ws.cell(row=cur_row, column=1, value="No records found for selected filters.")
        cell.font = Font(name="Calibri", size=10, italic=True, color="64748B")
        cur_row += 1

    if totals_row:
        for c_idx, raw_val in enumerate(totals_row, start=1):
            val = _safe_excel_value(raw_val)
            cell = ws.cell(row=cur_row, column=c_idx, value=val)
            cell.font = total_font
            cell.fill = total_fill
            cell.border = total_border
            if c_idx in currency_cols and isinstance(val, (int, float)):
                cell.number_format = CURRENCY_NUMBER_FORMAT
                cell.alignment = Alignment(horizontal="right", vertical="center")
            elif c_idx in int_cols and isinstance(val, (int, float)):
                cell.number_format = INTEGER_NUMBER_FORMAT
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.alignment = Alignment(horizontal=col_alignments.get(c_idx, "left"), vertical="center")
        ws.row_dimensions[cur_row].height = 22
        cur_row += 1

    # Adjust column widths safely across existing sheet content
    for c_idx in range(1, len(headers) + 1):
        col_letter = get_column_letter(c_idx)
        max_len = len(str(headers[c_idx - 1]))
        for r in range(start_row + 1, cur_row):
            v = ws.cell(row=r, column=c_idx).value
            if v is not None:
                max_len = max(max_len, len(str(v)))
        existing = ws.column_dimensions[col_letter].width or 0
        ws.column_dimensions[col_letter].width = max(existing, min(42, max(12, max_len + 4)))

    return cur_row


def _init_excel_sheet(wb, title, hospital_name, subtitle, filter_summary, freeze_cell="A5"):
    ws = wb.create_sheet(title=title[:31])
    ws["A1"] = f"{hospital_name} — {subtitle}"
    ws["A1"].font = Font(name="Calibri", size=13, bold=True, color="28375C")
    ws["A2"] = f"Filters: {filter_summary}  |  Generated: {timezone.localtime().strftime('%d %b %Y, %I:%M %p')}"
    ws["A2"].font = Font(name="Calibri", size=9.5, italic=True, color="475569")
    ws.views.sheetView[0].showGridLines = True
    if freeze_cell:
        ws.freeze_panes = freeze_cell
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    return ws


def export_report_excel(request, data):
    """Export complete, formatted multi-sheet Excel (.xlsx) Hospital Management Report."""
    hs = HospitalSettings.get_solo()
    hospital_name = hs.hospital_name
    flt = data["filter_summary_label"]

    wb = Workbook()
    # Remove default blank sheet cleanly after creating structured sheets
    default_ws = wb.active

    # 1. Executive Summary
    ws_exec = _init_excel_sheet(wb, "Executive Summary", hospital_name, "Executive Report Summary", flt, freeze_cell="A5")
    k = data["kpis"]
    kpi_rows = [
        ["Invoices Issued (Period)", k["total_invoices"], ""],
        ["Gross Billed Amount", k["gross_billed"], "Before discount"],
        ["Total Tax", k["total_tax"], "Included in Net Billed"],
        ["Total Discount Granted", k["total_discount"], ""],
        ["Net Billed Amount", k["net_billed"], "Invoiced net total"],
        ["Total Collected (Credited in Period)", k["total_collected"], f"Collection Rate: {k['collection_rate_pct']}%"],
        ["Total Refunded in Period", k["total_refunded"], ""],
        ["Pending Unbilled Orders (Counter)", k["unbilled_orders_total"], f"{k['unbilled_orders_count']} pending order(s)"],
        ["Full Unpaid Invoices Due", k["unpaid_invoice_due"], "Invoices with Rs.0 collected"],
        ["Actual / Full Pending Total", k["actual_full_pending"], "Unbilled Orders + Unpaid Invoices"],
        ["Partial Payment Remaining Due", k["partial_invoice_due"], "Balance on partial bills"],
        ["Combined Total Pending", k["total_pending_all"], "Actual Pending + Partial Due"],
        ["OPD Appointments in Period", k["total_appointments"], f"Completed: {k['completed_appointments']} | No-Show: {k['no_show_count']}"],
        ["Average OPD Wait Time (mins)", k["avg_wait_mins"] if k["avg_wait_mins"] is not None else "N/A", "Checked-in to clinical start"],
        ["New Patient Registrations (UHID)", k["new_patients_count"], ""],
    ]
    r_next = _style_sheet_table(
        ws_exec,
        4,
        ["Key Operational / Financial Metric", "Value", "Notes"],
        kpi_rows,
        currency_cols=(),
        int_cols=(),
        col_alignments={2: "right"},
    )
    # Apply explicit formats row-by-row on KPI column B
    for row_idx in range(5, 5 + len(kpi_rows)):
        label_val = str(ws_exec.cell(row=row_idx, column=1).value or "")
        cell_b = ws_exec.cell(row=row_idx, column=2)
        if "Wait Time" in label_val or "(mins)" in label_val:
            if isinstance(cell_b.value, float):
                cell_b.number_format = "0.0"
            elif isinstance(cell_b.value, int):
                cell_b.number_format = INTEGER_NUMBER_FORMAT
        elif isinstance(cell_b.value, float):
            cell_b.number_format = CURRENCY_NUMBER_FORMAT
        elif isinstance(cell_b.value, int):
            cell_b.number_format = INTEGER_NUMBER_FORMAT

    # Unit Revenue Table on Executive Summary
    ws_exec.cell(row=r_next + 1, column=1, value="Revenue & Pending Breakdown by Billing Title").font = Font(
        name="Calibri", size=11, bold=True, color="28375C"
    )
    unit_rows = [
        [
            row["unit"].billing_title,
            row["count"],
            row["gross"],
            row["discount"],
            row["tax"],
            row["net"],
            row["collected"],
            row["actual_pending"],
            row["partial_due"],
            row["total_pending"],
        ]
        for row in data["unit_revenue"]
    ]
    gt = data["grand_totals"]
    unit_totals = [
        "Combined Hospital Total",
        gt["count"],
        gt["gross"],
        gt["discount"],
        gt["tax"],
        gt["net"],
        gt["paid"],
        gt["actual_pending"],
        gt["partial_due"],
        gt["total_pending"],
    ]
    r_next = _style_sheet_table(
        ws_exec,
        r_next + 2,
        [
            "Billing Title",
            "Invoices",
            "Gross",
            "Discount",
            "Tax",
            "Net Billed",
            "Collected (Period)",
            "Actual / Full Pending",
            "Partial Due Remaining",
            "Total Pending",
        ],
        unit_rows,
        totals_row=unit_totals,
        int_cols=(2,),
        currency_cols=(3, 4, 5, 6, 7, 8, 9, 10),
    )

    # Payment Mode Summary
    ws_exec.cell(row=r_next + 1, column=1, value="Collections by Payment Mode").font = Font(
        name="Calibri", size=11, bold=True, color="28375C"
    )
    mode_rows = [[m["payment_mode_label"], m["count"], m["total"], f"{m['pct']}%"] for m in data["mode_totals"]]
    _style_sheet_table(
        ws_exec,
        r_next + 2,
        ["Payment Mode", "Transactions", "Collected Amount", "Share"],
        mode_rows,
        int_cols=(2,),
        currency_cols=(3,),
        col_alignments={4: "right"},
    )

    # 2. Invoices Register
    ws_inv = _init_excel_sheet(wb, "Invoices Register", hospital_name, "Unit-Wise Invoices Register", flt)
    inv_rows = [
        [
            inv.invoice_number,
            inv.invoice_date.strftime("%d-%b-%Y"),
            inv.billing_unit.billing_title,
            inv.patient.uhid,
            inv.patient.full_name,
            inv.patient.phone,
            inv.doctor.display_name if inv.doctor else "—",
            inv.subtotal,
            inv.discount_amount,
            inv.tax_amount,
            inv.net_total,
            inv.paid_amount,
            inv.due_amount,
            inv.get_status_display(),
        ]
        for inv in data["invoices"]
    ]
    inv_totals = [
        "Total",
        f"{len(inv_rows)} inv(s)",
        "",
        "",
        "",
        "",
        "",
        sum((i.subtotal for i in data["invoices"]), Decimal("0.00")),
        sum((i.discount_amount for i in data["invoices"]), Decimal("0.00")),
        sum((i.tax_amount for i in data["invoices"]), Decimal("0.00")),
        sum((i.net_total for i in data["invoices"]), Decimal("0.00")),
        sum((i.paid_amount for i in data["invoices"]), Decimal("0.00")),
        sum((i.due_amount for i in data["invoices"]), Decimal("0.00")),
        "",
    ]
    _style_sheet_table(
        ws_inv,
        4,
        [
            "Invoice No",
            "Date",
            "Billing Title",
            "UHID",
            "Patient Name",
            "Phone",
            "Doctor",
            "Gross",
            "Discount",
            "Tax",
            "Net Total",
            "Paid",
            "Balance Due",
            "Status",
        ],
        inv_rows,
        totals_row=inv_totals if inv_rows else None,
        currency_cols=(8, 9, 10, 11, 12, 13),
    )

    # 3. Payment Receipts
    ws_tx = _init_excel_sheet(wb, "Payment Receipts", hospital_name, "Receipts & Refunds Register", flt)
    tx_rows = [
        [
            tx.receipt_number,
            timezone.localtime(tx.paid_at).strftime("%d-%b-%Y %I:%M %p"),
            tx.invoice.invoice_number,
            tx.invoice.billing_unit.billing_title,
            tx.invoice.patient.uhid,
            tx.invoice.patient.full_name,
            tx.get_transaction_type_display(),
            tx.get_payment_mode_display(),
            tx.reference_no or "—",
            tx.received_by.display_name if tx.received_by else "—",
            -tx.amount if tx.transaction_type == "REFUND" else tx.amount,
        ]
        for tx in data["transactions"]
    ]
    tx_net_sum = sum(
        (-tx.amount if tx.transaction_type == "REFUND" else tx.amount for tx in data["transactions"]),
        Decimal("0.00"),
    )
    tx_totals = ["Net Receipts", f"{len(tx_rows)} entry(s)", "", "", "", "", "", "", "", "", tx_net_sum]
    _style_sheet_table(
        ws_tx,
        4,
        ["Receipt No", "Paid Date & Time", "Invoice No", "Billing Title", "UHID", "Patient", "Type", "Mode", "Ref / UTR", "Received By", "Net Amount"],
        tx_rows,
        totals_row=tx_totals if tx_rows else None,
        currency_cols=(11,),
    )

    # 4. Pending Dues & Unbilled Counter
    ws_dues = _init_excel_sheet(wb, "Pending Dues", hospital_name, "Pending Dues (Unpaid + Partial) & Unbilled Orders", flt)
    ws_dues.cell(row=4, column=1, value="A. Outstanding Invoices (Full Unpaid + Partial Remaining)").font = Font(
        name="Calibri", size=11, bold=True, color="28375C"
    )
    due_rows = [
        [
            inv.invoice_number,
            inv.invoice_date.strftime("%d-%b-%Y"),
            inv.billing_unit.billing_title,
            inv.patient.uhid,
            inv.patient.full_name,
            inv.patient.phone,
            "Partial Remaining" if inv.status == "PARTIAL" else "Full Unpaid Due",
            inv.net_total,
            inv.paid_amount,
            inv.due_amount,
        ]
        for inv in data["pending_due_invoices"]
    ]
    due_totals = [
        "Total Invoice Dues",
        f"{len(due_rows)} bill(s)",
        "",
        "",
        "",
        "",
        "",
        sum((i.net_total for i in data["pending_due_invoices"]), Decimal("0.00")),
        sum((i.paid_amount for i in data["pending_due_invoices"]), Decimal("0.00")),
        sum((i.due_amount for i in data["pending_due_invoices"]), Decimal("0.00")),
    ]
    r_ord = _style_sheet_table(
        ws_dues,
        5,
        ["Invoice No", "Invoice Date", "Billing Title", "UHID", "Patient", "Phone", "Due Category", "Net Total", "Paid So Far", "Balance Due"],
        due_rows,
        totals_row=due_totals if due_rows else None,
        currency_cols=(8, 9, 10),
    )

    ws_dues.cell(row=r_ord + 1, column=1, value="B. Pending Unbilled Orders (Waiting at Billing Counter)").font = Font(
        name="Calibri", size=11, bold=True, color="28375C"
    )
    ord_rows = [
        [
            timezone.localtime(o.created_at).strftime("%d-%b-%Y %I:%M %p"),
            o.billing_unit.billing_title,
            o.patient.uhid,
            o.patient.full_name,
            o.patient.phone,
            o.description,
            o.quantity,
            o.unit_price,
            o.estimated_total,
            o.ordered_by.display_name if o.ordered_by else "—",
        ]
        for o in data["pending_orders_list"]
    ]
    ord_totals = [
        "Total Unbilled Orders",
        f"{len(ord_rows)} order(s)",
        "",
        "",
        "",
        "",
        sum((o.quantity for o in data["pending_orders_list"]), 0),
        "",
        sum((o.estimated_total for o in data["pending_orders_list"]), Decimal("0.00")),
        "",
    ]
    _style_sheet_table(
        ws_dues,
        r_ord + 2,
        ["Queued At", "Billing Title", "UHID", "Patient", "Phone", "Service / Description", "Qty", "Rate", "Estimated Total", "Ordered By"],
        ord_rows,
        totals_row=ord_totals if ord_rows else None,
        int_cols=(7,),
        currency_cols=(8, 9),
    )

    # 5. Service Analysis
    ws_srv = _init_excel_sheet(wb, "Service Analysis", hospital_name, "Procedure & Tariff Revenue Breakdown", flt)
    srv_rows = [
        [s["unit_title"], s["code"], s["name"], s["category"], s["qty"], s["tax"], s["revenue"], f"{s['share_pct']}%"]
        for s in data["service_revenue"]
    ]
    srv_totals = [
        "Total",
        "",
        f"{len(srv_rows)} service(s)",
        "",
        sum((s["qty"] for s in data["service_revenue"]), 0),
        sum((s["tax"] for s in data["service_revenue"]), Decimal("0.00")),
        sum((s["revenue"] for s in data["service_revenue"]), Decimal("0.00")),
        "100.0%" if srv_rows else "0%",
    ]
    _style_sheet_table(
        ws_srv,
        4,
        ["Billing Title", "Code", "Service / Procedure", "Category", "Qty", "Tax", "Revenue", "Share"],
        srv_rows,
        totals_row=srv_totals if srv_rows else None,
        int_cols=(5,),
        currency_cols=(6, 7),
        col_alignments={8: "right"},
    )

    # 6. Doctor Performance
    ws_doc = _init_excel_sheet(wb, "Doctor Performance", hospital_name, "Doctor-Wise Clinical & Revenue Summary", flt)
    doc_rows = [
        [
            d["name"],
            d["role"],
            d["units"],
            d["apts_total"],
            d["apts_completed"],
            d["apts_no_show"],
            d["avg_wait"] if d["avg_wait"] is not None else "—",
            d["invoices_count"],
            d["net_billed"],
            d["paid"],
            d["due"],
        ]
        for d in data["doctor_performance"]
    ]
    doc_totals = [
        "Total",
        "",
        "",
        sum((d["apts_total"] for d in data["doctor_performance"]), 0),
        sum((d["apts_completed"] for d in data["doctor_performance"]), 0),
        sum((d["apts_no_show"] for d in data["doctor_performance"]), 0),
        "",
        sum((d["invoices_count"] for d in data["doctor_performance"]), 0),
        sum((d["net_billed"] for d in data["doctor_performance"]), Decimal("0.00")),
        sum((d["paid"] for d in data["doctor_performance"]), Decimal("0.00")),
        sum((d["due"] for d in data["doctor_performance"]), Decimal("0.00")),
    ]
    _style_sheet_table(
        ws_doc,
        4,
        ["Doctor", "Title / Role", "Units", "OPD Visits", "Completed", "No-Show", "Avg Wait (m)", "Invoices", "Net Billed", "Collected", "Invoice Due"],
        doc_rows,
        totals_row=doc_totals if doc_rows else None,
        int_cols=(4, 5, 6, 8),
        currency_cols=(9, 10, 11),
        col_alignments={7: "right"},
    )

    # 7. OPD & Clinical Ops
    ws_ops = _init_excel_sheet(wb, "OPD & Clinical Ops", hospital_name, "Department OPD & Clinical Operations", flt)
    apt_rows = [
        [
            a["unit"].name,
            a["total"],
            a["completed"],
            a["in_consult"],
            a["waiting"],
            a["no_show"],
            a["cancelled"],
            a["avg_wait"] if a["avg_wait"] is not None else "—",
        ]
        for a in data["apt_stats"]
    ]
    r_c = _style_sheet_table(
        ws_ops,
        4,
        ["Department", "Total OPD", "Completed", "In Care", "Waiting", "No-Show", "Cancelled", "Avg Wait (m)"],
        apt_rows,
        int_cols=(2, 3, 4, 5, 6, 7),
        col_alignments={8: "right"},
    )
    ops_summary_rows = []
    if data["dental_ops"]:
        do = data["dental_ops"]
        ops_summary_rows.extend([
            ["Dental Hospital", "Dental Consultations", do["consultations"]],
            ["Dental Hospital", "Treatment Plans Created", do["plans_total"]],
            ["Dental Hospital", "Treatment Plans Completed", do["plans_completed"]],
            ["Dental Hospital", "Dental Lab Orders (Period)", do["labs_in_period"]],
            ["Dental Hospital", "Active Dental Lab Orders Pending", do["labs_pending_active"]],
        ])
    if data["eye_ops"]:
        eo = data["eye_ops"]
        ops_summary_rows.extend([
            ["Eye Hospital", "Optometry Pre-Checks", eo["optometry_workups"]],
            ["Eye Hospital", "Ophthalmology Clinical Exams", eo["clinical_exams"]],
            ["Eye Hospital", "Eye Diagnostics / Scans", eo["diagnostics"]],
            ["Eye Hospital", "Eye Surgeries Recorded", eo["surgeries_total"]],
            ["Eye Hospital", "Eye Surgeries Completed", eo["surgeries_completed"]],
        ])
    so = data["sharing_ops"]
    ops_summary_rows.extend([
        ["Sharing Portals", "Medicine Prescriptions (Total / Pending / Dispensed)", f"{so['med_rx_total']} / {so['med_rx_pending']} / {so['med_rx_dispensed']}"],
        ["Sharing Portals", "Optical Prescriptions (Total / Pending / Delivered)", f"{so['optical_rx_total']} / {so['optical_rx_pending']} / {so['optical_rx_delivered']}"],
        ["Sharing Portals", "Cross-Department Referrals (Total / Pending)", f"{so['referrals_total']} / {so['referrals_pending']}"],
    ])
    ws_ops.cell(row=r_c + 1, column=1, value="Clinical & Cross-Department Workflow Summary").font = Font(
        name="Calibri", size=11, bold=True, color="28375C"
    )
    _style_sheet_table(ws_ops, r_c + 2, ["Module / Unit", "Operational Metric", "Count / Value"], ops_summary_rows)

    # 8. Patients Register
    ws_pt = _init_excel_sheet(wb, "Patients Register", hospital_name, "Patient Registrations & Demographics", flt)
    pt_rows = [
        [
            pt.uhid,
            pt.full_name,
            pt.get_gender_display(),
            pt.display_age,
            pt.phone,
            pt.city or "—",
            timezone.localtime(pt.created_at).strftime("%d-%b-%Y %I:%M %p"),
        ]
        for pt in data["new_patients"]
    ]
    _style_sheet_table(
        ws_pt,
        4,
        ["UHID", "Patient Name", "Gender", "Age", "Phone", "City", "Registered At"],
        pt_rows,
    )

    wb.remove(default_ws)
    excel_logo = _resolve_logo_png_bytes(hs, unit_code=data.get("unit_filter", "ALL"), box_px=72)
    if excel_logo:
        for ws in wb.worksheets:
            try:
                ws.row_dimensions[1].height = 24
                ws.row_dimensions[2].height = 18
                ws["A1"].alignment = Alignment(indent=5, vertical="center")
                ws["A2"].alignment = Alignment(indent=5, vertical="center")
                img = XLImage(BytesIO(excel_logo))
                img.width = 34
                img.height = 34
                ws.add_image(img, "A1")
            except Exception:
                continue

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    filename = f"Hospital_Report_{data['unit_filter']}_{data['from_date']}_to_{data['to_date']}.xlsx"
    response = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def _register_pdf_fonts():
    """Register Unicode TTF fonts supporting the Rupee sign when available, else fallback safely."""
    candidates = [
        ("C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/segoeuib.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ]
    for reg_path, bold_path in candidates:
        if os.path.exists(reg_path):
            try:
                if "HospitalUI" not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont("HospitalUI", reg_path))
                bold_name = "HospitalUI"
                if os.path.exists(bold_path):
                    if "HospitalUIBold" not in pdfmetrics.getRegisteredFontNames():
                        pdfmetrics.registerFont(TTFont("HospitalUIBold", bold_path))
                    bold_name = "HospitalUIBold"
                return "HospitalUI", bold_name, "₹"
            except Exception:
                continue
    return "Helvetica", "Helvetica-Bold", "Rs. "


def export_report_pdf(request, data, scope="tab"):
    """Export print-ready formatted Landscape A4 PDF Hospital Report via ReportLab."""
    hs = HospitalSettings.get_solo()
    hospital_name = hs.hospital_name
    font_reg, font_bold, cur_sym = _register_pdf_fonts()

    def money(val):
        num = Decimal(val or 0).quantize(Decimal("0.01"))
        return f"{cur_sym}{num:,.2f}"

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=10 * mm,
        bottomMargin=12 * mm,
        title=f"{hospital_name} — Management Report",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("RptTitle", parent=styles["Normal"], fontName=font_bold, fontSize=14, leading=18, textColor=colors.white)
    sub_style = ParagraphStyle("RptSub", parent=styles["Normal"], fontName=font_reg, fontSize=8.5, leading=12, textColor=colors.HexColor("#E2E8F0"))
    sec_style = ParagraphStyle("RptSec", parent=styles["Normal"], fontName=font_bold, fontSize=10.5, leading=14, textColor=colors.HexColor("#28375C"), spaceBefore=6, spaceAfter=4)
    cell_style = ParagraphStyle("RptCell", parent=styles["Normal"], fontName=font_reg, fontSize=7.5, leading=9.5, textColor=colors.HexColor("#0F172A"))
    cell_bold = ParagraphStyle("RptCellB", parent=cell_style, fontName=font_bold)
    cell_right = ParagraphStyle("RptCellR", parent=cell_style, alignment=2)
    cell_right_bold = ParagraphStyle("RptCellRB", parent=cell_bold, alignment=2)
    hdr_style = ParagraphStyle("RptHdr", parent=styles["Normal"], fontName=font_bold, fontSize=7.8, leading=10, textColor=colors.white)
    hdr_right = ParagraphStyle("RptHdrR", parent=hdr_style, alignment=2)
    hdr_center = ParagraphStyle("RptHdrC", parent=hdr_style, alignment=1)

    tab_titles = dict(data["tabs"])
    report_scope = "full" if scope == "full" else data["active_tab"]
    subtitle_label = (
        "Complete Hospital Operations & Financial Report"
        if report_scope == "full"
        else f"{tab_titles.get(report_scope, 'Executive Overview')} Report"
    )

    story = []
    pdf_logo = _resolve_logo_png_bytes(hs, unit_code=data.get("unit_filter", "ALL"), box_px=120)
    if pdf_logo:
        logo_flowable = RLImage(BytesIO(pdf_logo), width=13 * mm, height=13 * mm, kind="proportional")
        banner = Table(
            [
                [
                    logo_flowable,
                    Paragraph(escape(f"{hospital_name} — {subtitle_label}"), title_style),
                    Paragraph(
                        f"Generated: {timezone.localtime().strftime('%d %b %Y, %I:%M %p')}<br/>By: {escape(request.user.display_name)}",
                        sub_style,
                    ),
                ],
                [
                    "",
                    Paragraph(escape(f"Filters Applied: {data['filter_summary_label']}"), sub_style),
                    "",
                ],
            ],
            colWidths=[18 * mm, 177 * mm, 82 * mm],
        )
        banner.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#28375C")),
                    ("SPAN", (0, 0), (0, 1)),
                    ("SPAN", (1, 1), (2, 1)),
                    ("LEFTPADDING", (0, 0), (-1, -1), 10),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                    ("TOPPADDING", (0, 0), (-1, 0), 8),
                    ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
                    ("TOPPADDING", (0, 1), (-1, 1), 0),
                    ("BOTTOMPADDING", (0, 1), (-1, 1), 8),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ALIGN", (0, 0), (0, 1), "CENTER"),
                    ("ALIGN", (2, 0), (2, 0), "RIGHT"),
                ]
            )
        )
    else:
        banner = Table(
            [
                [
                    Paragraph(escape(f"{hospital_name} — {subtitle_label}"), title_style),
                    Paragraph(
                        f"Generated: {timezone.localtime().strftime('%d %b %Y, %I:%M %p')}<br/>By: {escape(request.user.display_name)}",
                        sub_style,
                    ),
                ],
                [
                    Paragraph(escape(f"Filters Applied: {data['filter_summary_label']}"), sub_style),
                    "",
                ],
            ],
            colWidths=[195 * mm, 82 * mm],
        )
        banner.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#28375C")),
                    ("SPAN", (0, 1), (-1, 1)),
                    ("LEFTPADDING", (0, 0), (-1, -1), 10),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                    ("TOPPADDING", (0, 0), (-1, 0), 8),
                    ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
                    ("TOPPADDING", (0, 1), (-1, 1), 0),
                    ("BOTTOMPADDING", (0, 1), (-1, 1), 8),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                ]
            )
        )
    story.append(banner)
    story.append(Spacer(1, 5 * mm))

    def build_table(headers, rows, col_widths, right_cols=(), center_cols=(), total_row=None):
        tbl_rows = []
        hdr_cells = []
        for idx, h in enumerate(headers):
            st = hdr_right if idx in right_cols else (hdr_center if idx in center_cols else hdr_style)
            hdr_cells.append(Paragraph(escape(str(h)), st))
        tbl_rows.append(hdr_cells)

        for r in rows:
            c_list = []
            for idx, v in enumerate(r):
                st = cell_right if idx in right_cols else cell_style
                c_list.append(Paragraph(escape(str(v)) if v is not None else "—", st))
            tbl_rows.append(c_list)

        if not rows:
            empty_cells = [Paragraph("No records found for selected filters.", cell_style)] + [""] * (len(headers) - 1)
            tbl_rows.append(empty_cells)

        if total_row:
            tot_cells = []
            for idx, v in enumerate(total_row):
                st = cell_right_bold if idx in right_cols else cell_bold
                tot_cells.append(Paragraph(escape(str(v)) if v is not None else "", st))
            tbl_rows.append(tot_cells)

        t = Table(tbl_rows, colWidths=col_widths, repeatRows=1)
        style_cmds = [
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#28375C")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]
        if not rows:
            style_cmds.append(("SPAN", (0, 1), (-1, 1)))
        if total_row:
            style_cmds.extend(
                [
                    ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#EEF2FF")),
                    ("LINEABOVE", (0, -1), (-1, -1), 1.0, colors.HexColor("#28375C")),
                    ("LINEBELOW", (0, -1), (-1, -1), 1.0, colors.HexColor("#28375C")),
                ]
            )
        t.setStyle(TableStyle(style_cmds))
        return t

    # KPI Summary Strip
    k = data["kpis"]
    kpi_tbl = Table(
        [
            [
                Paragraph("<b>Net Billed</b><br/>" + money(k["net_billed"]), cell_style),
                Paragraph(f"<b>Collected ({k['collection_rate_pct']}%)</b><br/>{money(k['total_collected'])}", cell_style),
                Paragraph(f"<b>Actual / Full Pending</b><br/>{money(k['actual_full_pending'])}", cell_style),
                Paragraph(f"<b>Partial Due Remain</b><br/>{money(k['partial_invoice_due'])}", cell_style),
                Paragraph(f"<b>Total Pending</b><br/>{money(k['total_pending_all'])}", cell_style),
                Paragraph(f"<b>OPD / New Patients</b><br/>{k['total_appointments']} visits / {k['new_patients_count']} UHID", cell_style),
            ]
        ],
        colWidths=[46 * mm] * 6,
    )
    kpi_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F1F5F9")),
                ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#CBD5E1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(kpi_tbl)
    story.append(Spacer(1, 4 * mm))

    include_all = report_scope == "full"

    if include_all or report_scope == "overview":
        story.append(Paragraph("Revenue & Pending Summary by Billing Title", sec_style))
        gt = data["grand_totals"]
        u_rows = [
            [
                r["unit"].billing_title,
                r["count"],
                money(r["gross"]),
                money(r["discount"]),
                money(r["net"]),
                money(r["collected"]),
                money(r["actual_pending"]),
                money(r["partial_due"]),
                money(r["total_pending"]),
            ]
            for r in data["unit_revenue"]
        ]
        u_tot = [
            "Combined Total",
            gt["count"],
            money(gt["gross"]),
            money(gt["discount"]),
            money(gt["net"]),
            money(gt["paid"]),
            money(gt["actual_pending"]),
            money(gt["partial_due"]),
            money(gt["total_pending"]),
        ]
        story.append(
            build_table(
                ["Billing Title", "Inv", "Gross", "Disc", "Net Billed", "Collected", "Actual/Full Pending", "Partial Due", "Total Pending"],
                u_rows,
                [56 * mm, 14 * mm, 29 * mm, 24 * mm, 30 * mm, 30 * mm, 34 * mm, 30 * mm, 30 * mm],
                right_cols=(2, 3, 4, 5, 6, 7, 8),
                center_cols=(1,),
                total_row=u_tot,
            )
        )
        story.append(Spacer(1, 3 * mm))

        story.append(Paragraph("Collections by Payment Mode", sec_style))
        m_rows = [[m["payment_mode_label"], m["count"], money(m["total"]), f"{m['pct']}%"] for m in data["mode_totals"]]
        story.append(
            build_table(
                ["Payment Mode", "Transactions", "Amount Collected", "Share %"],
                m_rows,
                [110 * mm, 45 * mm, 65 * mm, 57 * mm],
                right_cols=(2, 3),
                center_cols=(1,),
            )
        )
        story.append(Spacer(1, 3 * mm))

    if include_all or report_scope == "financial":
        story.append(Paragraph("Top Procedures & Services Revenue", sec_style))
        s_rows = [
            [s["unit_title"], s["code"], s["name"], s["category"], s["qty"], money(s["tax"]), money(s["revenue"]), f"{s['share_pct']}%"]
            for s in data["service_revenue"][:60]
        ]
        story.append(
            build_table(
                ["Billing Title", "Code", "Service / Procedure", "Category", "Qty", "Tax", "Revenue", "Share"],
                s_rows,
                [52 * mm, 26 * mm, 76 * mm, 36 * mm, 16 * mm, 24 * mm, 29 * mm, 18 * mm],
                right_cols=(5, 6, 7),
                center_cols=(4,),
            )
        )
        story.append(Spacer(1, 3 * mm))

        story.append(Paragraph("Invoices Register", sec_style))
        i_rows = [
            [
                inv.invoice_number,
                inv.invoice_date.strftime("%d %b %Y"),
                inv.billing_unit.billing_title,
                f"{inv.patient.full_name} ({inv.patient.uhid})",
                inv.doctor.display_name if inv.doctor else "—",
                money(inv.net_total),
                money(inv.paid_amount),
                money(inv.due_amount),
                inv.get_status_display(),
            ]
            for inv in data["invoices"][:150]
        ]
        story.append(
            build_table(
                ["Invoice No", "Date", "Billing Title", "Patient", "Doctor", "Net Total", "Paid", "Due", "Status"],
                i_rows,
                [28 * mm, 22 * mm, 45 * mm, 55 * mm, 35 * mm, 24 * mm, 24 * mm, 22 * mm, 22 * mm],
                right_cols=(5, 6, 7),
            )
        )
        story.append(Spacer(1, 3 * mm))

    if include_all or report_scope == "dues":
        story.append(Paragraph("Outstanding Invoices (Full Unpaid & Partial Due Remaining)", sec_style))
        d_rows = [
            [
                inv.invoice_number,
                inv.invoice_date.strftime("%d %b %Y"),
                inv.billing_unit.billing_title,
                f"{inv.patient.full_name} ({inv.patient.phone})",
                "Partial Remain" if inv.status == "PARTIAL" else "Full Unpaid",
                money(inv.net_total),
                money(inv.paid_amount),
                money(inv.due_amount),
            ]
            for inv in data["pending_due_invoices"][:120]
        ]
        story.append(
            build_table(
                ["Invoice No", "Date", "Billing Title", "Patient & Phone", "Due Type", "Net Total", "Paid", "Balance Due"],
                d_rows,
                [28 * mm, 22 * mm, 50 * mm, 66 * mm, 29 * mm, 27 * mm, 27 * mm, 28 * mm],
                right_cols=(5, 6, 7),
            )
        )
        story.append(Spacer(1, 3 * mm))

        story.append(Paragraph("Pending Unbilled Counter Orders", sec_style))
        o_rows = [
            [
                timezone.localtime(o.created_at).strftime("%d %b %Y"),
                o.billing_unit.billing_title,
                f"{o.patient.full_name} ({o.patient.uhid})",
                o.description,
                o.quantity,
                money(o.estimated_total),
                o.ordered_by.display_name if o.ordered_by else "—",
            ]
            for o in data["pending_orders_list"][:120]
        ]
        story.append(
            build_table(
                ["Queued Date", "Billing Title", "Patient", "Service / Description", "Qty", "Est. Total", "Ordered By"],
                o_rows,
                [26 * mm, 52 * mm, 56 * mm, 71 * mm, 14 * mm, 28 * mm, 30 * mm],
                right_cols=(5,),
                center_cols=(4,),
            )
        )
        story.append(Spacer(1, 3 * mm))

    if include_all or report_scope == "doctor":
        story.append(Paragraph("Doctor-Wise OPD & Billing Performance", sec_style))
        doc_rows = [
            [
                d["name"],
                d["role"],
                d["units"],
                d["apts_total"],
                d["apts_completed"],
                d["apts_no_show"],
                f"{d['avg_wait']}m" if d["avg_wait"] is not None else "—",
                d["invoices_count"],
                money(d["net_billed"]),
                money(d["paid"]),
                money(d["due"]),
            ]
            for d in data["doctor_performance"]
        ]
        story.append(
            build_table(
                ["Doctor", "Role", "Units", "OPD", "Done", "No-Show", "Wait", "Inv", "Billed", "Paid", "Due"],
                doc_rows,
                [38 * mm, 36 * mm, 36 * mm, 14 * mm, 14 * mm, 18 * mm, 16 * mm, 14 * mm, 31 * mm, 31 * mm, 29 * mm],
                right_cols=(8, 9, 10),
                center_cols=(3, 4, 5, 6, 7),
            )
        )
        story.append(Spacer(1, 3 * mm))

    if include_all or report_scope == "clinical" or report_scope == "overview":
        story.append(Paragraph("OPD Appointment & Clinical Queue Performance", sec_style))
        opd_rows = [
            [
                a["unit"].name,
                a["total"],
                a["completed"],
                a["in_consult"],
                a["waiting"],
                a["no_show"],
                a["cancelled"],
                f"{a['avg_wait']} mins" if a["avg_wait"] is not None else "—",
            ]
            for a in data["apt_stats"]
        ]
        story.append(
            build_table(
                ["Department", "Total Visits", "Completed", "In Care", "Waiting", "No-Show", "Cancelled", "Avg Wait"],
                opd_rows,
                [77 * mm, 28 * mm, 28 * mm, 25 * mm, 25 * mm, 28 * mm, 28 * mm, 38 * mm],
                right_cols=(7,),
                center_cols=(1, 2, 3, 4, 5, 6),
            )
        )
        story.append(Spacer(1, 3 * mm))

    if report_scope == "clinical" or include_all:
        clin_rows = []
        if data["dental_ops"]:
            do = data["dental_ops"]
            clin_rows.extend([
                ["Dental Hospital", "Consultations Recorded", do["consultations"]],
                ["Dental Hospital", "Treatment Plans Created / Completed", f"{do['plans_total']} / {do['plans_completed']} (Est: {money(do['plans_est_value'])})"],
                ["Dental Hospital", "Dental Lab Orders (Period / Active Pending)", f"{do['labs_in_period']} / {do['labs_pending_active']}"],
            ])
        if data["eye_ops"]:
            eo = data["eye_ops"]
            clin_rows.extend([
                ["Eye Hospital", "Optometry Pre-Checks / Clinical Exams", f"{eo['optometry_workups']} / {eo['clinical_exams']}"],
                ["Eye Hospital", "Eye Diagnostics & Imaging Reports", eo["diagnostics"]],
                ["Eye Hospital", "Eye Surgeries (Total / Scheduled / Completed)", f"{eo['surgeries_total']} / {eo['surgeries_scheduled']} / {eo['surgeries_completed']}"],
            ])
        so = data["sharing_ops"]
        clin_rows.extend([
            ["Medicine / Pharmacy", "Medical Rx (Total / Pending / Dispensed)", f"{so['med_rx_total']} / {so['med_rx_pending']} / {so['med_rx_dispensed']}"],
            ["Opticals", "Optical Rx (Total / Pending / Delivered)", f"{so['optical_rx_total']} / {so['optical_rx_pending']} / {so['optical_rx_delivered']}"],
            ["Referrals", "Cross-Department Referrals (Total / Pending)", f"{so['referrals_total']} / {so['referrals_pending']}"],
        ])
        story.append(Paragraph("Clinical & Cross-Department Workflow Summary", sec_style))
        story.append(build_table(["Department", "Metric", "Volume / Summary"], clin_rows, [65 * mm, 125 * mm, 87 * mm]))
        story.append(Spacer(1, 3 * mm))

    if include_all or report_scope == "patients":
        ps = data["patient_stats"]
        story.append(Paragraph(f"New Patient Registrations ({ps['new_count']} in Period)", sec_style))
        pt_rows = [
            [
                pt.uhid,
                pt.full_name,
                pt.get_gender_display(),
                pt.display_age,
                pt.phone,
                pt.city or "—",
                timezone.localtime(pt.created_at).strftime("%d %b %Y"),
            ]
            for pt in data["new_patients"][:120]
        ]
        story.append(
            build_table(
                ["UHID", "Patient Name", "Gender", "Age", "Phone", "City", "Registered"],
                pt_rows,
                [35 * mm, 72 * mm, 24 * mm, 32 * mm, 38 * mm, 42 * mm, 34 * mm],
            )
        )

    def _draw_footer(canvas_obj, doc_obj):
        canvas_obj.saveState()
        canvas_obj.setFont(font_reg, 7.5)
        canvas_obj.setFillColor(colors.HexColor("#64748B"))
        canvas_obj.drawString(10 * mm, 6.5 * mm, f"{hospital_name} — Confidential Management Report")
        canvas_obj.drawRightString(landscape(A4)[0] - 10 * mm, 6.5 * mm, f"Page {doc_obj.page}")
        canvas_obj.restoreState()

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    buf.seek(0)

    filename = f"Hospital_Report_{report_scope}_{data['unit_filter']}_{data['from_date']}_to_{data['to_date']}.pdf"
    response = HttpResponse(buf.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
