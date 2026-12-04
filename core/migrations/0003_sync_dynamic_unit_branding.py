from django.conf import settings
from django.db import migrations


def sync_legacy_branding(apps, schema_editor):
    HospitalSettings = apps.get_model("core", "HospitalSettings")
    BillingUnit = apps.get_model("core", "BillingUnit")

    hs = HospitalSettings.objects.order_by("pk").first()
    if hs is None:
        hs = HospitalSettings.objects.create(
            hospital_name=getattr(settings, "DEFAULT_HOSPITAL_NAME", "CarePlus Hospital"),
            short_code=getattr(settings, "DEFAULT_HOSPITAL_SHORT_CODE", "CP"),
            tagline=getattr(settings, "DEFAULT_HOSPITAL_TAGLINE", "Dental • Eye • Medical • Opticals"),
            uhid_prefix=getattr(settings, "DEFAULT_UHID_PREFIX", "UH"),
        )

    raw_name = (hs.hospital_name or "").strip()
    if raw_name.lower().endswith(" hospital") and raw_name[:-9].strip():
        stem = raw_name[:-9].strip().upper()
    else:
        stem = (raw_name or "Hospital").upper()

    footer = (hs.default_print_footer or "Thank you for visiting. Get well soon!").strip()
    suffix_map = {
        "DENTAL": "DENTAL HOSPITAL",
        "EYE": "EYE HOSPITAL",
        "MEDICAL": "MEDICALS",
        "OPTICAL": "OPTICALS",
    }

    for unit in BillingUnit.objects.all():
        updated_fields = []
        title = (unit.billing_title or "").strip()
        if not title or "sumanajali" in title.lower():
            suffix = suffix_map.get(unit.code)
            if suffix:
                unit.billing_title = f"{stem} {suffix}".strip()
                updated_fields.append("billing_title")
        if not (unit.footer_notes or "").strip() or "sumanajali" in unit.footer_notes.lower():
            unit.footer_notes = footer
            updated_fields.append("footer_notes")
        if updated_fields:
            unit.save(update_fields=updated_fields)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0002_hospitalsettings_alter_billingunit_footer_notes"),
    ]

    operations = [
        migrations.RunPython(sync_legacy_branding, migrations.RunPython.noop),
    ]
