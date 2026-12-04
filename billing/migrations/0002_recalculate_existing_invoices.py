from decimal import Decimal
from django.db import migrations


def recalculate_existing_invoices(apps, schema_editor):
    """Repair any historical invoice totals/statuses that drifted due to prefetched reads."""
    Invoice = apps.get_model("billing", "Invoice")
    InvoiceItem = apps.get_model("billing", "InvoiceItem")
    PaymentTransaction = apps.get_model("billing", "PaymentTransaction")

    for inv in Invoice.objects.exclude(status="CANCELLED"):
        items = list(InvoiceItem.objects.filter(invoice_id=inv.pk))
        subtotal = sum((item.unit_price * item.quantity for item in items), Decimal("0.00"))
        tax_total = sum((item.line_tax for item in items), Decimal("0.00"))
        discount = min(inv.discount_amount or Decimal("0.00"), subtotal + tax_total)
        net_total = max(Decimal("0.00"), (subtotal + tax_total) - discount)

        txs = list(PaymentTransaction.objects.filter(invoice_id=inv.pk))
        paid = sum(
            (tx.amount for tx in txs if tx.transaction_type in ("PAYMENT", "ADVANCE")),
            Decimal("0.00"),
        )
        refunded = sum(
            (tx.amount for tx in txs if tx.transaction_type == "REFUND"),
            Decimal("0.00"),
        )
        effective_paid = max(Decimal("0.00"), paid - refunded)
        due = max(Decimal("0.00"), net_total - effective_paid)

        if refunded > 0 and effective_paid == 0 and net_total > 0:
            status = "REFUNDED"
        elif due <= Decimal("0.00") and net_total > Decimal("0.00"):
            status = "PAID"
        elif effective_paid > Decimal("0.00"):
            status = "PARTIAL"
        else:
            status = "UNPAID"

        inv.subtotal = subtotal.quantize(Decimal("0.01"))
        inv.tax_amount = tax_total.quantize(Decimal("0.01"))
        inv.discount_amount = discount.quantize(Decimal("0.01"))
        inv.net_total = net_total.quantize(Decimal("0.01"))
        inv.paid_amount = effective_paid.quantize(Decimal("0.01"))
        inv.refunded_amount = refunded.quantize(Decimal("0.01"))
        inv.due_amount = due.quantize(Decimal("0.01"))
        inv.status = status
        inv.save(
            update_fields=[
                "subtotal",
                "tax_amount",
                "discount_amount",
                "net_total",
                "paid_amount",
                "refunded_amount",
                "due_amount",
                "status",
            ]
        )


class Migration(migrations.Migration):
    dependencies = [
        ("billing", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(recalculate_existing_invoices, migrations.RunPython.noop),
    ]
