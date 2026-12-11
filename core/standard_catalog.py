"""
Shared non-destructive standard hospital definitions (Billing Units, Service Tariffs,
and Dynamic Role templates) reused safely by both `seed_hospital_data` and Settings setup.
"""
from decimal import Decimal
from django.db import transaction

from accounts.models import DynamicRole
from billing.models import ServiceItem
from core.models import BillingUnit, HospitalSettings
from prescriptions.models import MedicineGroup, MedicineGroupItem, MedicineItem


STANDARD_SERVICES_SPECS = [
    (BillingUnit.Code.DENTAL, "CONSULTATION", "DEN-CON-01", "Dental OPD Consultation", Decimal("300.00")),
    (BillingUnit.Code.DENTAL, "DIAGNOSTIC", "DEN-XRY-01", "Digital RVG / IOPA X-Ray", Decimal("250.00")),
    (BillingUnit.Code.DENTAL, "DIAGNOSTIC", "DEN-XRY-02", "OPG Full Mouth X-Ray", Decimal("700.00")),
    (BillingUnit.Code.DENTAL, "PROCEDURE", "DEN-PRO-01", "Scaling & Polishing", Decimal("1200.00")),
    (BillingUnit.Code.DENTAL, "PROCEDURE", "DEN-PRO-02", "Composite Tooth Filling", Decimal("1500.00")),
    (BillingUnit.Code.DENTAL, "PROCEDURE", "DEN-RCT-01", "Root Canal Treatment (RCT)", Decimal("4500.00")),
    (BillingUnit.Code.DENTAL, "SURGERY", "DEN-SUR-01", "Simple Tooth Extraction", Decimal("800.00")),
    (BillingUnit.Code.DENTAL, "SURGERY", "DEN-SUR-02", "Surgical Impaction / Wisdom Tooth Extraction", Decimal("3500.00")),
    (BillingUnit.Code.DENTAL, "PACKAGE", "DEN-CRN-01", "Zirconia Crown (Per Unit)", Decimal("6500.00")),
    (BillingUnit.Code.DENTAL, "PACKAGE", "DEN-ORT-01", "Orthodontic Braces Package", Decimal("28000.00")),
    (BillingUnit.Code.DENTAL, "SURGERY", "DEN-IMP-01", "Dental Implant Placement", Decimal("22000.00")),
    (BillingUnit.Code.EYE, "CONSULTATION", "EYE-CON-01", "Ophthalmology OPD Consultation", Decimal("400.00")),
    (BillingUnit.Code.EYE, "DIAGNOSTIC", "EYE-OPT-01", "Optometry & Refraction Workup", Decimal("200.00")),
    (BillingUnit.Code.EYE, "DIAGNOSTIC", "EYE-DIA-01", "A-Scan / Biometry (IOL Power)", Decimal("800.00")),
    (BillingUnit.Code.EYE, "DIAGNOSTIC", "EYE-DIA-02", "OCT Macula / Disc Scan", Decimal("1800.00")),
    (BillingUnit.Code.EYE, "DIAGNOSTIC", "EYE-DIA-03", "Automated Visual Field (Perimetry)", Decimal("1500.00")),
    (BillingUnit.Code.EYE, "PROCEDURE", "EYE-PRO-01", "Corneal Foreign Body Removal", Decimal("900.00")),
    (BillingUnit.Code.EYE, "PROCEDURE", "EYE-PRO-02", "Nd:YAG Laser Capsulotomy", Decimal("2500.00")),
    (BillingUnit.Code.EYE, "PROCEDURE", "EYE-PRO-03", "Intravitreal Anti-VEGF Injection", Decimal("8500.00")),
    (BillingUnit.Code.EYE, "SURGERY", "EYE-SUR-01", "Phacoemulsification + Monofocal IOL Package", Decimal("18000.00")),
    (BillingUnit.Code.EYE, "SURGERY", "EYE-SUR-02", "Phacoemulsification + Toric/Multifocal IOL", Decimal("35000.00")),
    (BillingUnit.Code.EYE, "SURGERY", "EYE-SUR-03", "Pterygium Excision + Autograft", Decimal("7500.00")),
]

STANDARD_ROLE_SPECS = [
    {
        "name": "Dental Hospital Super Admin",
        "description": "Full administrative, clinical, billing, tariff, and reporting access restricted strictly to Dental Hospital.",
        "unit_codes": [BillingUnit.Code.DENTAL],
        "features": [
            "patients.view",
            "patients.manage",
            "patients.medical_history",
            "appointments.view",
            "appointments.book",
            "appointments.schedules",
            "dental.queue",
            "dental.clinical",
            "dental.lab_orders",
            "billing.orders",
            "billing.invoices",
            "billing.create_invoice",
            "billing.cancel_invoice",
            "billing.services",
            "sharing.referrals",
            "prescriptions.medicines",
            "prescriptions.medicine_groups",
            "reports.view",
            "admin.staff",
        ],
    },
    {
        "name": "Eye Hospital Super Admin",
        "description": "Full administrative, clinical, billing, tariff, and reporting access restricted strictly to Eye Hospital.",
        "unit_codes": [BillingUnit.Code.EYE],
        "features": [
            "patients.view",
            "patients.manage",
            "patients.medical_history",
            "appointments.view",
            "appointments.book",
            "appointments.schedules",
            "eye.queue",
            "eye.optometry",
            "eye.exam",
            "eye.surgery",
            "billing.orders",
            "billing.invoices",
            "billing.create_invoice",
            "billing.cancel_invoice",
            "billing.services",
            "sharing.referrals",
            "prescriptions.medicines",
            "prescriptions.medicine_groups",
            "reports.view",
            "admin.staff",
        ],
    },
    {
        "name": "Dual-Hospital Receptionist",
        "description": "Customized front-desk registration, appointment desk, and counter billing across both Dental & Eye hospitals.",
        "unit_codes": [BillingUnit.Code.DENTAL, BillingUnit.Code.EYE],
        "features": [
            "patients.view",
            "patients.manage",
            "patients.medical_history",
            "appointments.view",
            "appointments.book",
            "appointments.schedules",
            "billing.orders",
            "billing.invoices",
            "billing.create_invoice",
            "sharing.referrals",
        ],
    },
    {
        "name": "Dentist",
        "description": "Dental OPD clinician with odontogram EMR, lab orders, prescriptions, and follow-up recalls.",
        "unit_codes": [BillingUnit.Code.DENTAL],
        "features": [
            "patients.view",
            "patients.medical_history",
            "appointments.view",
            "appointments.book",
            "appointments.schedules",
            "appointments.is_doctor",
            "dental.queue",
            "dental.clinical",
            "dental.lab_orders",
            "billing.orders",
            "billing.invoices",
            "billing.create_invoice",
            "sharing.referrals",
            "prescriptions.medicines",
            "prescriptions.medicine_groups",
        ],
    },
    {
        "name": "Optometrist",
        "description": "Eye pre-check clinician for VA/IOP/refraction workups and optical glass prescriptions.",
        "unit_codes": [BillingUnit.Code.EYE],
        "features": [
            "patients.view",
            "patients.medical_history",
            "appointments.view",
            "appointments.schedules",
            "eye.queue",
            "eye.optometry",
            "sharing.referrals",
        ],
    },
    {
        "name": "Ophthalmologist",
        "description": "Eye specialist consultant and surgeon with slit-lamp/fundus EMR and OT register.",
        "unit_codes": [BillingUnit.Code.EYE],
        "features": [
            "patients.view",
            "patients.medical_history",
            "appointments.view",
            "appointments.book",
            "appointments.schedules",
            "appointments.is_doctor",
            "eye.queue",
            "eye.optometry",
            "eye.exam",
            "eye.surgery",
            "billing.orders",
            "billing.invoices",
            "billing.create_invoice",
            "sharing.referrals",
            "prescriptions.medicines",
            "prescriptions.medicine_groups",
        ],
    },
    {
        "name": "Billing Cashier",
        "description": "Unit-isolated billing desk for pending orders, invoice generation, payment collection, and tariffs.",
        "unit_codes": [BillingUnit.Code.DENTAL, BillingUnit.Code.EYE],
        "features": [
            "patients.view",
            "billing.orders",
            "billing.invoices",
            "billing.create_invoice",
            "billing.services",
            "reports.view",
        ],
    },
    {
        "name": "Medical / Pharmacy Staff",
        "description": "Dispensing queue for Medicine Prescriptions shared by Dental and Eye doctors.",
        "unit_codes": [BillingUnit.Code.MEDICAL],
        "features": ["patients.view", "sharing.medical_rx"],
    },
    {
        "name": "Opticals Staff",
        "description": "Optical dispensing queue for spectacle and lens prescriptions shared by Eye Hospital.",
        "unit_codes": [BillingUnit.Code.OPTICAL],
        "features": ["patients.view", "sharing.optical_rx"],
    },
]

STANDARD_MEDICINES_SPECS = [
    (BillingUnit.Code.DENTAL, "TABLET", "Tab Amoxicillin 500mg", "Amoxicillin", "500 mg", "Oral / Dental", "1-0-1", "5 Days", "After food"),
    (BillingUnit.Code.DENTAL, "TABLET", "Tab Aceclofenac + Paracetamol", "Aceclofenac 100mg + PCM 325mg", "1 Tab", "Oral / Dental", "1-0-1", "3 Days", "After food"),
    (BillingUnit.Code.DENTAL, "TABLET", "Tab Metronidazole 400mg", "Metronidazole", "400 mg", "Oral / Dental", "1-0-1", "5 Days", "After food"),
    (BillingUnit.Code.DENTAL, "TABLET", "Cap Pantoprazole 40mg", "Pantoprazole", "40 mg", "Oral / Dental", "1-0-0", "5 Days", "Before breakfast"),
    (BillingUnit.Code.DENTAL, "MOUTHWASH", "Chlorhexidine 0.2% Mouthwash", "Chlorhexidine Gluconate", "10 ml", "Oral / Dental", "1-0-1", "7 Days", "Swish 30 sec and spit"),
    (BillingUnit.Code.EYE, "EYE_DROP", "Moxifloxacin 0.5% Eye Drops", "Moxifloxacin", "1 drop", "Both Eyes (OU)", "QID", "2 Weeks", "Keep 5 min gap between drops"),
    (BillingUnit.Code.EYE, "EYE_DROP", "Prednisolone Acetate 1% Eye Drops", "Prednisolone", "1 drop", "Both Eyes (OU)", "QID Taper", "4 Weeks", "Shake well before use"),
    (BillingUnit.Code.EYE, "EYE_DROP", "Carboxymethylcellulose 0.5% Eye Drops", "CMC Lubricant", "1 drop", "Both Eyes (OU)", "QID", "1 Month", "Tear substitute"),
    (BillingUnit.Code.EYE, "EYE_DROP", "Nepafenac 0.1% Eye Drops", "Nepafenac", "1 drop", "Both Eyes (OU)", "TDS", "3 Weeks", "Post-op anti-inflammatory"),
]

STANDARD_MED_GROUPS_SPECS = [
    (
        BillingUnit.Code.DENTAL,
        "Post-Extraction & Surgery Kit",
        "Extraction / Impaction",
        "Warm saline gargle after 24 hours; soft diet for 48 hours.",
        [
            ("Tab Amoxicillin 500mg", "500 mg", "Oral / Dental", "1-0-1", "5 Days", "After food"),
            ("Tab Aceclofenac + Paracetamol", "1 Tab", "Oral / Dental", "1-0-1", "3 Days", "After food"),
            ("Cap Pantoprazole 40mg", "40 mg", "Oral / Dental", "1-0-0", "5 Days", "Before breakfast"),
            ("Chlorhexidine 0.2% Mouthwash", "10 ml", "Oral / Dental", "1-0-1", "7 Days", "From Day 2"),
        ],
    ),
    (
        BillingUnit.Code.DENTAL,
        "Root Canal Pain & Infection Kit",
        "Endodontics / Abscess",
        "Complete full antibiotic course before next sitting.",
        [
            ("Tab Amoxicillin 500mg", "500 mg", "Oral / Dental", "1-0-1", "5 Days", "After food"),
            ("Tab Metronidazole 400mg", "400 mg", "Oral / Dental", "1-0-1", "5 Days", "After food"),
            ("Tab Aceclofenac + Paracetamol", "1 Tab", "Oral / Dental", "1-0-1", "3 Days", "SOS for pain"),
            ("Cap Pantoprazole 40mg", "40 mg", "Oral / Dental", "1-0-0", "5 Days", "Before breakfast"),
        ],
    ),
    (
        BillingUnit.Code.EYE,
        "Post-Phaco Cataract Drop Kit",
        "Cataract Surgery Post-Op",
        "Wear protective dark glasses; do not rub or splash water in operated eye.",
        [
            ("Moxifloxacin 0.5% Eye Drops", "1 drop", "Right Eye (OD)", "QID", "2 Weeks", "5 min gap between drops"),
            ("Prednisolone Acetate 1% Eye Drops", "1 drop", "Right Eye (OD)", "QID Taper", "4 Weeks", "Shake bottle well"),
            ("Nepafenac 0.1% Eye Drops", "1 drop", "Right Eye (OD)", "TDS", "3 Weeks", "Post-op comfort"),
            ("Carboxymethylcellulose 0.5% Eye Drops", "1 drop", "Right Eye (OD)", "QID", "1 Month", "Lubricating drop"),
        ],
    ),
    (
        BillingUnit.Code.EYE,
        "Dry Eye & Computer Strain Kit",
        "Dry Eye / Blepharitis",
        "Follow 20-20-20 screen break rule.",
        [
            ("Carboxymethylcellulose 0.5% Eye Drops", "1 drop", "Both Eyes (OU)", "QID", "1 Month", "Instill during work hours"),
        ],
    ),
]


def build_standard_unit_specs(hs=None):
    if hs is None:
        hs = HospitalSettings.get_solo()
    stem = hs.brand_stem().upper()
    footer = hs.default_print_footer or "Thank you for visiting. Get well soon!"
    campus_addr = hs.address or "Main Hospital Campus"
    return [
        {
            "code": BillingUnit.Code.DENTAL,
            "name": "Dental Hospital",
            "billing_title": f"{stem} DENTAL HOSPITAL",
            "subtitle": "Comprehensive Dental Care, Endodontics & Implant Centre",
            "address": campus_addr,
            "phone": hs.phone or "+91 77768 24564",
            "registration_no": "DCI-REG-01",
            "invoice_prefix": "DEN",
            "token_prefix": "D",
            "footer_notes": footer,
            "accent_color": "#28375C",
            "is_clinical": True,
            "is_billing_active": True,
            "display_order": 1,
        },
        {
            "code": BillingUnit.Code.EYE,
            "name": "Eye Hospital",
            "billing_title": f"{stem} EYE HOSPITAL",
            "subtitle": "Ophthalmology, Cataract Microsurgery & Vision Care",
            "address": campus_addr,
            "phone": hs.phone or "+91 93734 53785",
            "registration_no": "EYE-REG-02",
            "invoice_prefix": "EYE",
            "token_prefix": "E",
            "footer_notes": footer,
            "accent_color": "#1E3A5F",
            "is_clinical": True,
            "is_billing_active": True,
            "display_order": 2,
        },
        {
            "code": BillingUnit.Code.MEDICAL,
            "name": "Medical / Pharmacy",
            "billing_title": f"{stem} MEDICALS",
            "subtitle": "Hospital Pharmacy & Dispensary",
            "address": campus_addr,
            "phone": hs.phone or "+91 77768 24564",
            "invoice_prefix": "MED",
            "token_prefix": "M",
            "footer_notes": footer,
            "accent_color": "#0F766E",
            "is_clinical": False,
            "is_billing_active": False,
            "display_order": 3,
        },
        {
            "code": BillingUnit.Code.OPTICAL,
            "name": "Opticals",
            "billing_title": f"{stem} OPTICALS",
            "subtitle": "Prescription Eyewear & Contact Lens Studio",
            "address": campus_addr,
            "phone": hs.phone or "+91 93734 53785",
            "invoice_prefix": "OPT",
            "token_prefix": "O",
            "footer_notes": footer,
            "accent_color": "#1D4ED8",
            "is_clinical": False,
            "is_billing_active": False,
            "display_order": 4,
        },
    ]


@transaction.atomic
def ensure_standard_units_catalog_and_roles(*, sync_role_units=False):
    """
    Idempotently create any missing standard Billing Units, Service Tariff Items,
    and Dynamic Role Templates without overwriting existing records or touching user accounts.
    """
    hs = HospitalSettings.get_solo()
    units = {}
    created_units = 0
    for data in build_standard_unit_specs(hs):
        unit, created = BillingUnit.objects.get_or_create(code=data["code"], defaults=data)
        if created:
            created_units += 1
        units[data["code"]] = unit

    created_services = 0
    for unit_code, cat, code, name, price in STANDARD_SERVICES_SPECS:
        target_unit = units.get(unit_code)
        if not target_unit:
            continue
        _, srv_created = ServiceItem.objects.get_or_create(
            code=code,
            defaults={
                "billing_unit": target_unit,
                "category": cat,
                "name": name,
                "default_price": price,
                "tax_percent": Decimal("0.00"),
            },
        )
        if srv_created:
            created_services += 1

    roles = {}
    created_roles = 0
    for rspec in STANDARD_ROLE_SPECS:
        role_obj, role_created = DynamicRole.objects.get_or_create(
            name=rspec["name"],
            defaults={
                "description": rspec["description"],
                "features": rspec["features"],
                "is_active": True,
            },
        )
        if role_created:
            created_roles += 1
        if role_created or sync_role_units:
            role_obj.default_units.set([units[c] for c in rspec["unit_codes"] if c in units])
        roles[role_obj.name] = role_obj

    med_lookup = {}
    created_medicines = 0
    for unit_code, mtype, name, generic, dosage, site, freq, dur, inst in STANDARD_MEDICINES_SPECS:
        target_unit = units.get(unit_code)
        if not target_unit:
            continue
        med_obj, med_created = MedicineItem.objects.get_or_create(
            billing_unit=target_unit,
            name=name,
            defaults={
                "generic_name": generic,
                "medicine_type": mtype,
                "default_dosage": dosage,
                "default_site_or_eye": site,
                "default_frequency": freq,
                "default_duration": dur,
                "default_instructions": inst,
                "is_active": True,
            },
        )
        if med_created:
            created_medicines += 1
        med_lookup[(unit_code, name)] = med_obj

    created_med_groups = 0
    for unit_code, title, purpose, default_notes, item_specs in STANDARD_MED_GROUPS_SPECS:
        target_unit = units.get(unit_code)
        if not target_unit:
            continue
        grp_obj, grp_created = MedicineGroup.objects.get_or_create(
            billing_unit=target_unit,
            title=title,
            defaults={
                "purpose": purpose,
                "default_notes": default_notes,
                "is_active": True,
            },
        )
        if grp_created:
            created_med_groups += 1
            for idx, (mname, dosage, site, freq, dur, inst) in enumerate(item_specs, start=1):
                MedicineGroupItem.objects.create(
                    group=grp_obj,
                    medicine_item=med_lookup.get((unit_code, mname)),
                    medicine_name=mname,
                    dosage=dosage,
                    site_or_eye=site,
                    frequency=freq,
                    duration=dur,
                    instructions=inst,
                    sort_order=idx,
                )

    return {
        "units": units,
        "roles": roles,
        "created_units": created_units,
        "created_services": created_services,
        "created_roles": created_roles,
        "created_medicines": created_medicines,
        "created_med_groups": created_med_groups,
    }
