from datetime import time
from decimal import Decimal
from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import User
from accounts.permissions import ALL_FEATURE_KEYS
from appointments.models import DoctorSchedule
from core.models import BillingUnit, HospitalSettings
from core.standard_catalog import build_standard_unit_specs, ensure_standard_units_catalog_and_roles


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

        setup_res = ensure_standard_units_catalog_and_roles(sync_role_units=True)
        units = setup_res["units"]
        roles = setup_res["roles"]
        for data in build_standard_unit_specs(hs):
            unit = units[data["code"]]
            changed_unit = []
            if not unit.billing_title or "sumanajali" in unit.billing_title.lower():
                unit.billing_title = data["billing_title"]
                changed_unit.append("billing_title")
            if not unit.footer_notes or "sumanajali" in unit.footer_notes.lower():
                unit.footer_notes = data["footer_notes"]
                changed_unit.append("footer_notes")
            if changed_unit:
                unit.save(update_fields=[*changed_unit, "updated_at"])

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
                "max_discount_percent": Decimal("100.00"),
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
                "max_discount_percent": Decimal("100.00"),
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
