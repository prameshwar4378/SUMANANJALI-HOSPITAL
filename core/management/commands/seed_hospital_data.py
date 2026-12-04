from datetime import time
from decimal import Decimal
from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import DynamicRole, User
from accounts.permissions import ALL_FEATURE_KEYS
from appointments.models import DoctorSchedule
from billing.models import ServiceItem
from core.models import BillingUnit, HospitalSettings


class Command(BaseCommand):
    help = "Seed Hospital Branding, Billing Units, Service Tariffs, Staff Roles, and Schedules."

    def add_arguments(self, parser):
        parser.add_argument("--hospital-name", type=str, default=None)
        parser.add_argument("--short-code", type=str, default=None)
        parser.add_argument("--uhid-prefix", type=str, default=None)

    @transaction.atomic
    def handle(self, *args, **options):
        hs = HospitalSettings.get_solo()
        changed = False
        if options.get("hospital_name"):
            hs.hospital_name = options["hospital_name"].strip()
            changed = True
        if options.get("short_code"):
            hs.short_code = options["short_code"].strip().upper()
            changed = True
        if options.get("uhid_prefix"):
            hs.uhid_prefix = options["uhid_prefix"].strip().upper()
            changed = True
        if changed:
            hs.save()

        stem = hs.brand_stem().upper()
        footer = hs.default_print_footer or "Thank you for visiting. Get well soon!"
        campus_addr = hs.address or "Main Hospital Campus"

        units_data = [
            {
                "code": BillingUnit.Code.DENTAL,
                "name": "Dental Hospital",
                "billing_title": f"{stem} DENTAL HOSPITAL",
                "subtitle": "Comprehensive Dental Care, Endodontics & Implant Centre",
                "address": campus_addr,
                "phone": hs.phone or "+91 98000 11101",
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
                "phone": hs.phone or "+91 98000 11102",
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
                "phone": hs.phone or "+91 98000 11103",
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
                "phone": hs.phone or "+91 98000 11104",
                "invoice_prefix": "OPT",
                "token_prefix": "O",
                "footer_notes": footer,
                "accent_color": "#1D4ED8",
                "is_clinical": False,
                "is_billing_active": False,
                "display_order": 4,
            },
        ]

        units = {}
        for data in units_data:
            unit, created = BillingUnit.objects.get_or_create(code=data["code"], defaults=data)
            if not created:
                changed_unit = []
                if not unit.billing_title or "sumanajali" in unit.billing_title.lower():
                    unit.billing_title = data["billing_title"]
                    changed_unit.append("billing_title")
                if not unit.footer_notes or "sumanajali" in unit.footer_notes.lower():
                    unit.footer_notes = data["footer_notes"]
                    changed_unit.append("footer_notes")
                if changed_unit:
                    unit.save(update_fields=[*changed_unit, "updated_at"])
            units[data["code"]] = unit

        services = [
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
        for unit_code, cat, code, name, price in services:
            ServiceItem.objects.get_or_create(
                code=code,
                defaults={
                    "billing_unit": units[unit_code],
                    "category": cat,
                    "name": name,
                    "default_price": price,
                    "tax_percent": Decimal("0.00"),
                },
            )

        role_specs = [
            {
                "name": "Dental Hospital Super Admin",
                "description": "Full administrative, clinical, billing, tariff, and reporting access restricted strictly to Dental Hospital.",
                "units": [units[BillingUnit.Code.DENTAL]],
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
                    "reports.view",
                    "admin.staff",
                ],
            },
            {
                "name": "Eye Hospital Super Admin",
                "description": "Full administrative, clinical, billing, tariff, and reporting access restricted strictly to Eye Hospital.",
                "units": [units[BillingUnit.Code.EYE]],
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
                    "reports.view",
                    "admin.staff",
                ],
            },
            {
                "name": "Dual-Hospital Receptionist",
                "description": "Customized front-desk registration, appointment desk, and counter billing across both Dental & Eye hospitals.",
                "units": [units[BillingUnit.Code.DENTAL], units[BillingUnit.Code.EYE]],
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
                "units": [units[BillingUnit.Code.DENTAL]],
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
                ],
            },
            {
                "name": "Optometrist",
                "description": "Eye pre-check clinician for VA/IOP/refraction workups and optical glass prescriptions.",
                "units": [units[BillingUnit.Code.EYE]],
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
                "units": [units[BillingUnit.Code.EYE]],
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
                ],
            },
            {
                "name": "Billing Cashier",
                "description": "Unit-isolated billing desk for pending orders, invoice generation, payment collection, and tariffs.",
                "units": [units[BillingUnit.Code.DENTAL], units[BillingUnit.Code.EYE]],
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
                "units": [units[BillingUnit.Code.MEDICAL]],
                "features": ["patients.view", "sharing.medical_rx"],
            },
            {
                "name": "Opticals Staff",
                "description": "Optical dispensing queue for spectacle and lens prescriptions shared by Eye Hospital.",
                "units": [units[BillingUnit.Code.OPTICAL]],
                "features": ["patients.view", "sharing.optical_rx"],
            },
        ]

        roles = {}
        for rspec in role_specs:
            r_units = rspec.pop("units")
            role_obj, _ = DynamicRole.objects.get_or_create(
                name=rspec["name"],
                defaults={
                    "description": rspec["description"],
                    "features": rspec["features"],
                    "is_active": True,
                },
            )
            role_obj.default_units.set(r_units)
            roles[role_obj.name] = role_obj

        staff_specs = [
            {
                "username": "developer",
                "first_name": "Platform",
                "last_name": "Developer",
                "job_title": "SaaS Developer / Master Control",
                "is_developer": True,
                "is_staff": True,
                "is_superuser": True,
                "max_discount_percent": Decimal("100.00"),
                "granted_features": [f for f in ALL_FEATURE_KEYS if f != "appointments.is_doctor"],
                "units": list(units.values()),
            },
            {
                "username": "dental_admin",
                "first_name": "Dental",
                "last_name": "Super Admin",
                "job_title": "Dental Hospital Super Admin",
                "custom_role": roles["Dental Hospital Super Admin"],
                "max_discount_percent": Decimal("100.00"),
                "units": [units[BillingUnit.Code.DENTAL]],
            },
            {
                "username": "eye_admin",
                "first_name": "Eye",
                "last_name": "Super Admin",
                "job_title": "Eye Hospital Super Admin",
                "custom_role": roles["Eye Hospital Super Admin"],
                "max_discount_percent": Decimal("100.00"),
                "units": [units[BillingUnit.Code.EYE]],
            },
            {
                "username": "reception",
                "first_name": "Front Desk",
                "last_name": "Reception",
                "job_title": "Dual-Hospital Receptionist",
                "custom_role": roles["Dual-Hospital Receptionist"],
                "units": [units[BillingUnit.Code.DENTAL], units[BillingUnit.Code.EYE]],
            },
            {
                "username": "dr_dental",
                "first_name": "Dr. Ananya",
                "last_name": "Deshmukh",
                "job_title": "Senior Dentist",
                "custom_role": roles["Dentist"],
                "qualification": "MDS (Endodontics)",
                "registration_number": "DCI-MH-44210",
                "consultation_fee": Decimal("300.00"),
                "units": [units[BillingUnit.Code.DENTAL]],
            },
            {
                "username": "optometrist",
                "first_name": "Rohan",
                "last_name": "Kulkarni",
                "job_title": "Optometrist",
                "custom_role": roles["Optometrist"],
                "qualification": "B.Optom",
                "registration_number": "OPT-1189",
                "units": [units[BillingUnit.Code.EYE]],
            },
            {
                "username": "dr_eye",
                "first_name": "Dr. Vikram",
                "last_name": "Patil",
                "job_title": "Ophthalmologist & Surgeon",
                "custom_role": roles["Ophthalmologist"],
                "qualification": "MS (Ophthalmology), Phaco Surgeon",
                "registration_number": "MMC-2015-08912",
                "consultation_fee": Decimal("400.00"),
                "units": [units[BillingUnit.Code.EYE]],
            },
            {
                "username": "cashier",
                "first_name": "Billing",
                "last_name": "Cashier",
                "job_title": "Billing Desk",
                "custom_role": roles["Billing Cashier"],
                "max_discount_percent": Decimal("10.00"),
                "units": [units[BillingUnit.Code.DENTAL], units[BillingUnit.Code.EYE]],
            },
            {
                "username": "medical_staff",
                "first_name": "Medical",
                "last_name": "Pharmacist",
                "job_title": "Pharmacist",
                "custom_role": roles["Medical / Pharmacy Staff"],
                "units": [units[BillingUnit.Code.MEDICAL]],
            },
            {
                "username": "optical_staff",
                "first_name": "Opticals",
                "last_name": "Optician",
                "job_title": "Optician",
                "custom_role": roles["Opticals Staff"],
                "units": [units[BillingUnit.Code.OPTICAL]],
            },
        ]

        created_users = {}
        for spec in staff_specs:
            unit_list = spec.pop("units")
            username = spec["username"]
            user, created = User.objects.get_or_create(username=username, defaults=spec)
            if created:
                user.set_password("hospital123")
                user.save()
            elif spec.get("custom_role") and not user.custom_role and not user.override_role_features:
                user.custom_role = spec["custom_role"]
                user.save(update_fields=["custom_role"])
            user.assigned_units.set(unit_list)
            created_users[username] = user

        clinician_schedules = [
            (created_users["dr_dental"], units[BillingUnit.Code.DENTAL]),
            (created_users["dr_eye"], units[BillingUnit.Code.EYE]),
        ]
        for doc, unit in clinician_schedules:
            for weekday in range(0, 6):
                DoctorSchedule.objects.get_or_create(
                    doctor=doc,
                    weekday=weekday,
                    start_time=time(9, 30),
                    defaults={
                        "billing_unit": unit,
                        "end_time": time(13, 30),
                        "slot_duration_minutes": 15,
                        "max_walkins": 5,
                    },
                )
                DoctorSchedule.objects.get_or_create(
                    doctor=doc,
                    weekday=weekday,
                    start_time=time(16, 30),
                    defaults={
                        "billing_unit": unit,
                        "end_time": time(20, 0),
                        "slot_duration_minutes": 15,
                        "max_walkins": 5,
                    },
                )

        self.stdout.write(
            self.style.SUCCESS(f"Seeded HMS tenant '{hs.hospital_name}' units, tariffs, roles, and schedules.")
        )
