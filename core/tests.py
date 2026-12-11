from datetime import date, time, timedelta
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import DynamicRole, User
from appointments.models import (
    Appointment,
    AppointmentReminderLog,
    DoctorBlockout,
    DoctorSchedule,
    FollowUpPlan,
)
from billing.models import BillableOrder, Invoice, InvoiceItem, PaymentTransaction, ServiceItem
from core.models import BillingUnit, HospitalSettings
from dental.models import (
    DentalConsultation,
    DentalLabOrder,
    DentalTreatmentPlan,
    DentalTreatmentSitting,
    ToothChartEntry,
)
from ophthalmology.models import EyeClinicalExam, EyeDiagnosticReport, EyeSurgeryRecord, OptometryWorkup
from patients.models import Patient, PatientAllergy, PatientMedicalHistoryLog
from prescriptions.models import CrossReferral, MedicinePrescription, OpticalPrescription


class HospitalEndToEndTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_hospital_data")
        from notifications.models import WhatsAppConfig

        wa_cfg = WhatsAppConfig.get_settings()
        wa_cfg.is_enabled = False
        wa_cfg.provider = "SIMULATOR"
        wa_cfg.dispatch_mode = "off"
        wa_cfg.save()

        cls.dental_unit = BillingUnit.objects.get(code=BillingUnit.Code.DENTAL)
        cls.eye_unit = BillingUnit.objects.get(code=BillingUnit.Code.EYE)
        cls.medical_unit = BillingUnit.objects.get(code=BillingUnit.Code.MEDICAL)
        cls.optical_unit = BillingUnit.objects.get(code=BillingUnit.Code.OPTICAL)

        cls.developer = User.objects.get(username="admin")
        cls.master_admin = cls.developer
        cls.dental_admin = User.objects.get(username="dental_admin")
        cls.eye_admin = User.objects.get(username="eye_admin")
        cls.reception = User.objects.get(username="reception")
        cls.dentist = User.objects.get(username="dr_dental")
        cls.optometrist = User.objects.get(username="optometrist")
        cls.ophthalmologist = User.objects.get(username="dr_eye")
        cls.cashier = User.objects.get(username="cashier")
        cls.medical = User.objects.get(username="medical_staff")
        cls.optical = User.objects.get(username="optical_staff")

    def test_separate_billing_titles_and_unit_isolation(self):
        """Dental and Eye bills use separate Billing Titles, prefixes, and disallow cross-unit items."""
        patient = Patient.objects.create(full_name="Aarav Sharma", phone="7776824564", age_years=34)
        expected_prefix = HospitalSettings.get_solo().uhid_prefix + "-"
        self.assertTrue(patient.uhid.startswith(expected_prefix))

        dental_srv = ServiceItem.objects.filter(billing_unit=self.dental_unit).first()
        eye_srv = ServiceItem.objects.filter(billing_unit=self.eye_unit).first()

        den_inv = Invoice.objects.create(
            billing_unit=self.dental_unit,
            patient=patient,
            doctor=self.dentist,
            created_by=self.cashier,
        )
        eye_inv = Invoice.objects.create(
            billing_unit=self.eye_unit,
            patient=patient,
            doctor=self.ophthalmologist,
            created_by=self.cashier,
        )

        self.assertTrue(den_inv.invoice_number.startswith("DEN-"))
        self.assertTrue(eye_inv.invoice_number.startswith("EYE-"))

        InvoiceItem.objects.create(
            invoice=den_inv,
            service_item=dental_srv,
            description=dental_srv.name,
            quantity=1,
            unit_price=Decimal("1000.00"),
        )
        den_inv.recalculate_totals()
        self.assertEqual(den_inv.status, Invoice.Status.UNPAID)
        self.assertEqual(den_inv.due_amount, Decimal("1000.00"))

        PaymentTransaction.objects.create(
            invoice=den_inv,
            transaction_type=PaymentTransaction.TransactionType.ADVANCE,
            payment_mode=PaymentTransaction.PaymentMode.CASH,
            amount=Decimal("400.00"),
            received_by=self.cashier,
        )
        den_inv.refresh_from_db()
        self.assertEqual(den_inv.status, Invoice.Status.PARTIAL)
        self.assertEqual(den_inv.due_amount, Decimal("600.00"))

        PaymentTransaction.objects.create(
            invoice=den_inv,
            transaction_type=PaymentTransaction.TransactionType.PAYMENT,
            payment_mode=PaymentTransaction.PaymentMode.UPI,
            amount=Decimal("600.00"),
            received_by=self.cashier,
        )
        den_inv.refresh_from_db()
        self.assertEqual(den_inv.status, Invoice.Status.PAID)
        self.assertEqual(den_inv.due_amount, Decimal("0.00"))

        with self.assertRaises(ValidationError):
            InvoiceItem.objects.create(
                invoice=den_inv,
                service_item=eye_srv,
                description="Cross unit item",
                quantity=1,
                unit_price=Decimal("400.00"),
            )

        self.client.force_login(self.cashier)
        den_print = self.client.get(reverse("billing:invoice_print", args=[den_inv.pk]))
        eye_print = self.client.get(reverse("billing:invoice_print", args=[eye_inv.pk]))
        self.assertContains(den_print, self.dental_unit.billing_title)
        self.assertNotContains(den_print, self.eye_unit.billing_title)
        self.assertContains(eye_print, self.eye_unit.billing_title)

    def test_billing_view_order_conversion_and_discount_cap(self):
        """Pending BillableOrders convert cleanly into unit-specific invoices and enforce discount caps."""
        patient = Patient.objects.create(full_name="Riya Kulkarni", phone="9373453785", age_years=26)
        srv = ServiceItem.objects.get(code="DEN-CON-01")
        order = BillableOrder.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            service_item=srv,
            description=srv.name,
            quantity=1,
            unit_price=Decimal("500.00"),
            ordered_by=self.reception,
        )

        self.client.force_login(self.cashier)
        # Cashier cap is 10% (max ₹50 on ₹500). Trying ₹200 discount must be rejected.
        self.client.post(
            reverse("billing:invoice_create") + f"?orders={order.pk}",
            {
                "billing_unit": self.dental_unit.pk,
                "patient": patient.pk,
                "fulfilled_order_ids": [order.pk],
                "item_service_id": [srv.pk],
                "item_description": [srv.name],
                "item_quantity": ["1"],
                "item_price": ["500.00"],
                "item_tax": ["0.00"],
                "discount_amount": "200.00",
            },
        )
        order.refresh_from_db()
        self.assertEqual(order.status, BillableOrder.Status.PENDING)

        # Valid 10% discount (₹50) succeeds
        res = self.client.post(
            reverse("billing:invoice_create") + f"?orders={order.pk}",
            {
                "billing_unit": self.dental_unit.pk,
                "patient": patient.pk,
                "fulfilled_order_ids": [order.pk],
                "item_service_id": [srv.pk],
                "item_description": [srv.name],
                "item_quantity": ["1"],
                "item_price": ["500.00"],
                "item_tax": ["0.00"],
                "discount_amount": "50.00",
                "initial_payment_amount": "450.00",
                "initial_payment_mode": "UPI",
            },
        )
        self.assertEqual(res.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, BillableOrder.Status.BILLED)
        self.assertEqual(order.invoice.net_total, Decimal("450.00"))
        self.assertEqual(order.invoice.status, Invoice.Status.PAID)

    def test_patient_history_audit_and_duplicate_guard(self):
        """Multiple family members can share one mobile number directly and remain searchable by phone or name; allergy & medical updates log immutable history."""
        self.client.force_login(self.reception)
        res = self.client.post(
            reverse("patients:patient_create"),
            {"full_name": "Meera Joshi", "gender": "F", "age_years": 45, "phone": "7776824564"},
            follow=True,
        )
        self.assertEqual(res.status_code, 200)
        p1 = Patient.objects.get(phone="7776824564")

        # Registering another family member with the same mobile succeeds directly in 1 step
        res_family = self.client.post(
            reverse("patients:patient_create"),
            {"full_name": "Meera Child", "gender": "F", "age_years": 12, "phone": "7776824564"},
            follow=True,
        )
        self.assertEqual(res_family.status_code, 200)
        self.assertEqual(Patient.objects.filter(phone="7776824564").count(), 2)
        p2 = Patient.objects.get(phone="7776824564", full_name="Meera Child")
        self.assertNotEqual(p1.uhid, p2.uhid)

        # Searching by shared phone returns all family members; searching phone + name narrows cleanly
        search_phone = self.client.get(reverse("patients:patient_search_json") + "?q=7776824564").json()
        self.assertEqual(len(search_phone["results"]), 2)
        search_combo = self.client.get(reverse("patients:patient_search_json") + "?q=7776824564+Child").json()
        self.assertEqual(len(search_combo["results"]), 1)
        self.assertEqual(search_combo["results"][0]["id"], p2.pk)

        self.client.post(
            reverse("patients:allergy_add", args=[p1.pk]),
            {"allergen_name": "Penicillin", "category": "DRUG", "severity": "SEVERE", "reaction_notes": "Rash"},
        )
        self.client.post(
            reverse("patients:medical_profile_edit", args=[p1.pk]),
            {"has_diabetes": "on", "on_blood_thinners": "on", "past_dental_history": "RCT #36 in 2023"},
        )
        self.assertEqual(PatientAllergy.objects.filter(patient=p1, is_active=True).count(), 1)
        self.assertGreaterEqual(PatientMedicalHistoryLog.objects.filter(patient=p1).count(), 2)

        detail_url = reverse("patients:patient_detail", args=[p1.pk])
        detail = self.client.get(detail_url)
        self.assertContains(detail, "Penicillin")
        self.assertContains(detail, "ON BLOOD THINNERS")
        self.assertContains(detail, "Same Mobile (1)")
        self.assertContains(detail, p2.uhid)

        directory = self.client.get(reverse("patients:patient_list") + "?q=7776824564")
        self.assertContains(directory, f'data-row-href="{detail_url}"')
        self.assertContains(directory, "2 on same mobile")

    def test_appointments_slots_blockouts_reschedule_and_followups(self):
        """Doctor blockouts hide slots, reschedule preserves chain, and followups convert cleanly."""
        patient = Patient.objects.create(full_name="Kabir Rao", phone="7776824564", age_years=29)
        today = timezone.localdate()
        days_ahead = (0 - today.weekday()) % 7 or 7
        next_monday = today + timedelta(days=days_ahead)

        DoctorBlockout.objects.create(
            doctor=self.dentist,
            block_date=next_monday,
            start_time=time(10, 0),
            end_time=time(11, 0),
            block_type=DoctorBlockout.BlockType.OT,
            reason="Implant Surgery",
        )
        slots = Appointment.get_available_slots(self.dentist, next_monday)
        slot_10 = next((s for s in slots if s["value"] == "10:00"), None)
        slot_0930 = next((s for s in slots if s["value"] == "09:30"), None)
        self.assertEqual(slot_10["state"], "blocked")
        self.assertEqual(slot_0930["state"], "available")

        self.client.force_login(self.reception)
        res_blocked = self.client.post(
            reverse("appointments:appointment_book"),
            {
                "patient": patient.pk,
                "billing_unit": self.dental_unit.pk,
                "doctor": self.dentist.pk,
                "appointment_date": next_monday.isoformat(),
                "slot_time": "10:15",
                "appointment_type": "NEW_CONSULT",
                "source": "PHONE",
            },
        )
        self.assertEqual(res_blocked.status_code, 200)
        self.assertEqual(Appointment.objects.filter(patient=patient).count(), 0)

        res_ok = self.client.post(
            reverse("appointments:appointment_book"),
            {
                "patient": patient.pk,
                "billing_unit": self.dental_unit.pk,
                "doctor": self.dentist.pk,
                "appointment_date": next_monday.isoformat(),
                "slot_time": "09:30",
                "appointment_type": "NEW_CONSULT",
                "source": "PHONE",
                "push_consult_fee": "1",
            },
        )
        self.assertEqual(res_ok.status_code, 302)
        apt = Appointment.objects.get(patient=patient)
        self.assertTrue(BillableOrder.objects.filter(appointment=apt, billing_unit=self.dental_unit).exists())

        # Reschedule links old -> new
        self.client.post(
            reverse("appointments:appointment_reschedule", args=[apt.pk]),
            {
                "reschedule_reason": "Patient requested afternoon",
                "patient": patient.pk,
                "billing_unit": self.dental_unit.pk,
                "doctor": self.dentist.pk,
                "appointment_date": next_monday.isoformat(),
                "slot_time": "16:30",
                "appointment_type": "NEW_CONSULT",
                "source": "PHONE",
            },
        )
        apt.refresh_from_db()
        self.assertEqual(apt.status, Appointment.Status.RESCHEDULED)
        new_apt = apt.rescheduled_to.first()
        self.assertIsNotNone(new_apt)

        self.client.post(reverse("appointments:appointment_status", args=[new_apt.pk]), {"action": "CHECK_IN"})
        new_apt.refresh_from_db()
        self.assertEqual(new_apt.status, Appointment.Status.CHECKED_IN)
        self.assertTrue(new_apt.token_number.startswith("D-"))

        # FollowUpPlan conversion
        fu = FollowUpPlan.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            recommended_date=next_monday + timedelta(days=7),
            purpose="RCT Sitting 2",
        )
        self.client.post(
            reverse("appointments:appointment_book") + f"?followup={fu.pk}",
            {
                "patient": patient.pk,
                "billing_unit": self.dental_unit.pk,
                "doctor": self.dentist.pk,
                "appointment_date": (next_monday + timedelta(days=7)).isoformat(),
                "slot_time": "09:45",
                "appointment_type": "FOLLOW_UP",
                "source": "FOLLOW_UP",
            },
        )
        fu.refresh_from_db()
        self.assertEqual(fu.status, FollowUpPlan.Status.BOOKED)
        self.assertIsNotNone(fu.linked_appointment)

    def test_rbac_isolation_and_clinical_handoffs(self):
        """Enforce strict role isolation across Dental, Eye, Billing, Medical, Opticals, and Cross-Referrals."""
        patient = Patient.objects.create(full_name="Sunita Verma", phone="7776824564", age_years=58)
        today = timezone.localdate()
        den_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today,
            status=Appointment.Status.CHECKED_IN,
        )
        eye_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=today,
            status=Appointment.Status.CHECKED_IN,
        )

        self.client.force_login(self.medical)
        self.assertEqual(self.client.get(reverse("prescriptions:medical_queue")).status_code, 200)
        self.assertEqual(self.client.get(reverse("prescriptions:optical_queue")).status_code, 403)
        self.assertEqual(self.client.get(reverse("dental:consult", args=[den_apt.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("ophthalmology:exam", args=[eye_apt.pk])).status_code, 403)

        self.client.force_login(self.optical)
        self.assertEqual(self.client.get(reverse("prescriptions:optical_queue")).status_code, 200)
        self.assertEqual(self.client.get(reverse("prescriptions:medical_queue")).status_code, 403)

        self.client.force_login(self.optometrist)
        self.assertEqual(self.client.get(reverse("ophthalmology:optometry", args=[eye_apt.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("ophthalmology:exam", args=[eye_apt.pk])).status_code, 403)

        self.client.force_login(self.dentist)
        self.client.post(
            reverse("dental:consult", args=[den_apt.pk]),
            {"action": "save_tooth", "tooth_number": "36", "surface": "Occlusal", "condition": "CARIES", "notes": "Deep"},
        )
        self.assertTrue(ToothChartEntry.objects.filter(patient=patient, tooth_number="36", condition="CARIES").exists())

        dental_rct = ServiceItem.objects.get(code="DEN-RCT-01")
        self.client.post(
            reverse("dental:consult", args=[den_apt.pk]),
            {
                "action": "add_plan",
                "service_item": dental_rct.pk,
                "procedure_name": "Root Canal Treatment",
                "tooth_numbers": "36",
                "estimated_cost": "4500.00",
                "total_sittings": 3,
                "push_to_billing": "on",
            },
        )
        self.assertTrue(BillableOrder.objects.filter(appointment=den_apt, billing_unit=self.dental_unit).exists())

        self.client.post(
            reverse("dental:consult", args=[den_apt.pk]),
            {
                "action": "add_med_rx",
                "med_name": ["Amoxicillin"],
                "med_dosage": ["500 mg"],
                "med_frequency": ["1-0-1"],
                "med_duration": ["5 Days"],
                "med_instructions": ["After food"],
            },
        )
        med_rx = MedicinePrescription.objects.get(patient=patient, source_unit=self.dental_unit)

        self.client.post(
            reverse("dental:consult", args=[den_apt.pk]),
            {"action": "add_referral", "to_unit": self.eye_unit.pk, "priority": "URGENT", "reason": "Orbital pain evaluation"},
        )
        self.assertTrue(CrossReferral.objects.filter(patient=patient, from_unit=self.dental_unit, to_unit=self.eye_unit).exists())

        self.client.force_login(self.ophthalmologist)
        self.client.post(
            reverse("ophthalmology:exam", args=[eye_apt.pk]),
            {
                "action": "save_optical_rx",
                "od_dist_sph": "-1.50",
                "od_dist_cyl": "-0.50",
                "od_dist_axis": "90",
                "os_dist_sph": "-1.25",
                "lens_type": "BLUE_CUT",
                "ipd_mm": "62",
            },
        )
        opt_rx = OpticalPrescription.objects.get(patient=patient, lens_type="BLUE_CUT")

        phaco_srv = ServiceItem.objects.get(code="EYE-SUR-01")
        self.client.post(
            reverse("ophthalmology:exam", args=[eye_apt.pk]),
            {
                "action": "add_surgery",
                "service_item": phaco_srv.pk,
                "procedure_type": "PHACO",
                "procedure_name": "Phaco + Monofocal IOL",
                "eye_side": "OD",
                "surgery_date": today.isoformat(),
                "iol_brand_model": "Alcon AcrySof",
                "iol_power": "+21.5 D",
                "pre_op_fitness_cleared": "on",
                "consent_signed": "on",
                "status": "COMPLETED",
                "push_to_billing": "on",
                "auto_schedule_postop": "on",
            },
        )
        self.assertTrue(EyeSurgeryRecord.objects.filter(patient=patient, status="COMPLETED").exists())
        self.assertEqual(FollowUpPlan.objects.filter(patient=patient, billing_unit=self.eye_unit).count(), 3)

        # Print Rx & JSON API endpoints
        self.client.force_login(self.developer)
        self.assertEqual(self.client.get(reverse("prescriptions:rx_print", args=[med_rx.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("prescriptions:optical_rx_print", args=[opt_rx.pk])).status_code, 200)
        pat_json = self.client.get(reverse("patients:patient_search_json") + "?q=Sunita")
        self.assertEqual(pat_json.status_code, 200)
        p_results = pat_json.json()["results"]
        self.assertEqual(len(p_results), 1)
        self.assertIn("Sunita Verma", p_results[0]["label"])
        self.assertEqual(p_results[0]["url"], reverse("patients:patient_detail", args=[patient.pk]))
        self.assertEqual(self.client.get(reverse("billing:service_search_json") + f"?unit={self.dental_unit.pk}").status_code, 200)
        self.assertEqual(
            self.client.get(reverse("appointments:slots_json") + f"?doctor={self.dentist.pk}&date={today.isoformat()}").status_code,
            200,
        )

        for url_name in [
            "core:dashboard",
            "core:hospital_settings",
            "core:billing_unit_list",
            "core:audit_log_list",
            "accounts:role_list",
            "accounts:staff_list",
            "patients:patient_list",
            "appointments:appointment_list",
            "appointments:followup_list",
            "appointments:schedule_list",
            "dental:queue",
            "dental:lab_orders",
            "ophthalmology:queue",
            "ophthalmology:surgeries",
            "billing:pending_orders",
            "billing:invoice_list",
            "billing:service_list",
            "prescriptions:medical_queue",
            "prescriptions:optical_queue",
            "prescriptions:referral_list",
            "reports:overview",
        ]:
            resp = self.client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200, f"Failed rendering {url_name}")

    def test_sidebar_default_collapsed_and_single_active_group(self):
        """All groups start collapsed on Dashboard; navigating to a page expands ONLY its group."""
        self.client.force_login(self.developer)

        # Dashboard: 0 accordion groups expanded
        dash = self.client.get(reverse("core:dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertTrue(dash.context["sidebar_nav"]["dashboard_active"])
        active_groups = [g["key"] for g in dash.context["sidebar_nav"]["groups"] if g["is_active"]]
        self.assertEqual(active_groups, [])
        self.assertNotContains(dash, 'aria-expanded="true"')
        self.assertContains(dash, 'id="hardRefreshBtn"')
        self.assertContains(dash, "lg:sticky lg:top-0 lg:bottom-auto lg:h-screen lg:self-start")

        # Route -> Expected single expanded group key
        route_expect = [
            ("patients:patient_list", "patients_opd"),
            ("appointments:followup_list", "patients_opd"),
            ("dental:queue", "dental"),
            ("ophthalmology:surgeries", "eye"),
            ("billing:pending_orders", "billing"),
            ("prescriptions:medical_queue", "sharing"),
            ("reports:overview", "management"),
            ("accounts:role_list", "management"),
            ("accounts:staff_list", "management"),
        ]
        for url_name, expected_key in route_expect:
            res = self.client.get(reverse(url_name))
            self.assertEqual(res.status_code, 200)
            nav = res.context["sidebar_nav"]
            self.assertFalse(nav["dashboard_active"])
            open_keys = [g["key"] for g in nav["groups"] if g["is_active"]]
            self.assertEqual(open_keys, [expected_key], f"Expected only {expected_key} open on {url_name}")
            self.assertEqual(res.content.decode().count('aria-expanded="true"'), 1)

        # Feature filtering check: Medical staff only sees Patients & OPD + Sharing Portals
        self.client.force_login(self.medical)
        med_res = self.client.get(reverse("prescriptions:medical_queue"))
        visible_keys = [g["key"] for g in med_res.context["sidebar_nav"]["groups"]]
        self.assertEqual(visible_keys, ["patients_opd", "sharing"])

        # Pure form links (Register Patient, Book/Walk-In, New Unit Invoice) stay out of sidebar; actions live on list pages
        self.client.force_login(self.developer)
        dev_dash = self.client.get(reverse("core:dashboard"))
        sidebar_urls = {
            item["url_name"]
            for grp in dev_dash.context["sidebar_nav"]["groups"]
            for item in grp["items"]
        }
        self.assertNotIn("patients:patient_create", sidebar_urls)
        self.assertNotIn("appointments:appointment_book", sidebar_urls)
        self.assertNotIn("billing:invoice_create", sidebar_urls)

        pat_list = self.client.get(reverse("patients:patient_list"))
        self.assertContains(pat_list, reverse("patients:patient_create"))
        apt_list = self.client.get(reverse("appointments:appointment_list"))
        self.assertContains(apt_list, reverse("appointments:appointment_book"))
        inv_list = self.client.get(reverse("billing:invoice_list"))
        self.assertContains(inv_list, reverse("billing:invoice_create"))

    def test_persistent_modal_form_requests_and_validation(self):
        """Form views return modal fragments with X-Modal-Form: 1, stay open (422) on errors, and return JSON redirect on success."""
        self.client.force_login(self.developer)

        # GET with X-Modal-Form: 1 returns modal fragment (no full HTML <html> shell)
        get_res = self.client.get(
            reverse("patients:patient_create"),
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(get_res.status_code, 200)
        self.assertNotContains(get_res, "<html")
        self.assertContains(get_res, "FormModal.close()")
        self.assertContains(get_res, "data-ajax-modal-form")

        # Invalid POST with X-Modal-Form: 1 returns 422 fragment with errors (does not close)
        bad_res = self.client.post(
            reverse("patients:patient_create"),
            {"full_name": "", "gender": "M", "phone": ""},
            HTTP_X_MODAL_FORM="1",
        )
        self.assertContains(bad_res, "data-ajax-modal-form", status_code=422)

        # Valid POST with X-Modal-Form: 1 returns JSON {"ok": true, "redirect": ...}
        ok_res = self.client.post(
            reverse("patients:patient_create"),
            {"full_name": "Modal Test Patient", "gender": "M", "age_years": 30, "phone": "7776824564"},
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(ok_res.status_code, 200)
        payload = ok_res.json()
        self.assertTrue(payload["ok"])
        self.assertIn("/patients/", payload["redirect"])

        # Also check Appointment Book, Role Create, Staff Create, Service Create, Invoice Create modal fragments
        for url_name in [
            "appointments:appointment_book",
            "accounts:role_create",
            "accounts:staff_create",
            "billing:service_create",
            "billing:invoice_create",
            "core:hospital_settings",
        ]:
            mres = self.client.get(reverse(url_name), HTTP_X_MODAL_FORM="1")
            self.assertEqual(mres.status_code, 200)
            self.assertContains(mres, "FormModal.close()")
            self.assertContains(mres, "data-ajax-modal-form")

        # Direct page load wraps modal with Escape cancel URL fallback
        page_res = self.client.get(reverse("patients:patient_create"))
        self.assertEqual(page_res.status_code, 200)
        self.assertContains(page_res, "data-page-modal-wrapper")
        self.assertContains(page_res, 'data-cancel-url="/patients/"')

    def test_dynamic_hospital_settings_branding(self):
        """Updating HospitalSettings dynamically updates sidebar, login, UHIDs, printouts, and optionally BillingUnit titles."""
        self.client.force_login(self.developer)
        res = self.client.post(
            reverse("core:hospital_settings"),
            {
                "hospital_name": "Apex Care Hospital",
                "short_code": "AC",
                "tagline": "Multi-Specialty Care",
                "uhid_prefix": "AC",
                "phone": "+91 77768 24564",
                "address": "Suite 10, Health Plaza",
                "default_print_footer": "Thank you for choosing Apex Care!",
                "sync_unit_titles": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["ok"])

        # Sidebar & Dashboard reflect new tenant name & monogram immediately
        dash = self.client.get(reverse("core:dashboard"))
        self.assertContains(dash, "Apex Care Hospital")
        self.assertContains(dash, "AC")

        # Newly registered patient uses updated UHID prefix
        new_patient = Patient.objects.create(full_name="Tenant Test Patient", phone="9373453785", age_years=22)
        self.assertTrue(new_patient.uhid.startswith("AC-"))

        # Unit titles synced dynamically
        self.dental_unit.refresh_from_db()
        self.eye_unit.refresh_from_db()
        self.assertEqual(self.dental_unit.billing_title, "APEX CARE DENTAL HOSPITAL")
        self.assertEqual(self.eye_unit.billing_title, "APEX CARE EYE HOSPITAL")

        # Subsequent hospital rename without checkbox still auto-updates units tracking previous stem
        res2 = self.client.post(
            reverse("core:hospital_settings"),
            {
                "hospital_name": "Sunrise Care Hospital",
                "short_code": "SC",
                "tagline": "Multi-Specialty Care",
                "uhid_prefix": "SC",
                "default_print_footer": "Thank you for visiting Sunrise Care!",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(res2.status_code, 200)
        self.dental_unit.refresh_from_db()
        self.eye_unit.refresh_from_db()
        self.assertEqual(self.dental_unit.billing_title, "SUNRISE CARE DENTAL HOSPITAL")
        self.assertEqual(self.eye_unit.billing_title, "SUNRISE CARE EYE HOSPITAL")

        # Login screen shows dynamic tenant branding when logged out
        self.client.logout()
        login_res = self.client.get(reverse("accounts:login"))
        self.assertContains(login_res, "Sunrise Care Hospital")
        self.assertContains(login_res, "Multi-Specialty Care")

    def test_developer_dynamic_role_and_per_user_access_control(self):
        """Developer can build dynamic role templates and grant/override custom features per user without fixed roles."""
        self.client.force_login(self.developer)

        # Create a custom combined role template via Developer Panel
        role_res = self.client.post(
            reverse("accounts:role_create"),
            {
                "name": "Pharmacy & Optical Lead",
                "description": "Combined dispensing lead",
                "default_units": [self.medical_unit.pk, self.optical_unit.pk],
                "features": ["patients.view", "sharing.medical_rx", "sharing.optical_rx"],
                "is_active": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(role_res.status_code, 200)
        custom_role = DynamicRole.objects.get(name="Pharmacy & Optical Lead")

        # Create user inheriting that dynamic role
        staff_res = self.client.post(
            reverse("accounts:staff_create"),
            {
                "username": "combo_lead",
                "first_name": "Combo",
                "last_name": "Lead",
                "job_title": "Pharmacy & Optical Lead",
                "custom_role": custom_role.pk,
                "assigned_units": [self.medical_unit.pk, self.optical_unit.pk],
                "features": ["patients.view", "sharing.medical_rx", "sharing.optical_rx"],
                "consultation_fee": "0",
                "max_discount_percent": "0",
                "is_active": "on",
                "password": "pass12345",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(staff_res.status_code, 200)
        combo_user = User.objects.get(username="combo_lead")

        self.client.force_login(combo_user)
        self.assertEqual(self.client.get(reverse("patients:patient_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("prescriptions:medical_queue")).status_code, 200)
        self.assertEqual(self.client.get(reverse("prescriptions:optical_queue")).status_code, 200)
        self.assertEqual(self.client.get(reverse("dental:queue")).status_code, 403)
        self.assertEqual(self.client.get(reverse("billing:invoice_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("accounts:role_list")).status_code, 403)

        # Developer overrides user's permissions on the fly (adds Dental + Reports, removes Opticals)
        self.client.force_login(self.developer)
        edit_res = self.client.post(
            reverse("accounts:staff_edit", args=[combo_user.pk]),
            {
                "username": "combo_lead",
                "first_name": "Combo",
                "last_name": "Lead",
                "job_title": "Medical & Reports Lead",
                "custom_role": custom_role.pk,
                "override_role_features": "on",
                "assigned_units": [self.medical_unit.pk, self.dental_unit.pk],
                "features": ["patients.view", "sharing.medical_rx", "reports.view"],
                "consultation_fee": "0",
                "max_discount_percent": "0",
                "is_active": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(edit_res.status_code, 200)

        self.client.force_login(combo_user)
        self.assertEqual(self.client.get(reverse("reports:overview")).status_code, 200)
        self.assertEqual(self.client.get(reverse("prescriptions:medical_queue")).status_code, 200)
        self.assertEqual(self.client.get(reverse("prescriptions:optical_queue")).status_code, 403)

    def test_dental_super_admin_unit_isolation_and_dual_receptionist(self):
        """Dental Super Admin has full Dental control but is blocked from Eye/Developer views; Receptionist spans Dental+Eye safely."""
        patient = Patient.objects.create(full_name="Unit Scope Patient", phone="7776824564", age_years=40)
        dental_inv = Invoice.objects.create(
            billing_unit=self.dental_unit, patient=patient, invoice_date=timezone.localdate(), created_by=self.developer
        )
        eye_inv = Invoice.objects.create(
            billing_unit=self.eye_unit, patient=patient, invoice_date=timezone.localdate(), created_by=self.developer
        )

        # Dental Super Admin verification
        self.client.force_login(self.dental_admin)
        self.assertEqual(self.client.get(reverse("dental:queue")).status_code, 200)
        self.assertEqual(self.client.get(reverse("dental:lab_orders")).status_code, 200)
        self.assertEqual(self.client.get(reverse("reports:overview")).status_code, 200)

        inv_list = self.client.get(reverse("billing:invoice_list"))
        self.assertEqual(inv_list.status_code, 200)
        self.assertContains(inv_list, dental_inv.invoice_number)
        self.assertNotContains(inv_list, eye_inv.invoice_number)

        staff_list = self.client.get(reverse("accounts:staff_list"))
        self.assertEqual(staff_list.status_code, 200)
        self.assertContains(staff_list, self.dentist.username)
        self.assertNotContains(staff_list, f">{self.developer.username}<")
        self.assertNotContains(staff_list, self.ophthalmologist.username)

        # Cross-unit and Developer-only endpoints return 403
        for denied_url in [
            reverse("ophthalmology:queue"),
            reverse("ophthalmology:surgeries"),
            reverse("prescriptions:medical_queue"),
            reverse("prescriptions:optical_queue"),
            reverse("accounts:role_list"),
            reverse("core:hospital_settings"),
            reverse("billing:invoice_detail", args=[eye_inv.pk]),
        ]:
            self.assertEqual(self.client.get(denied_url).status_code, 403, f"Expected 403 on {denied_url}")

        self.assertEqual(self.client.post(reverse("billing:invoice_cancel", args=[eye_inv.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("billing:invoice_cancel", args=[dental_inv.pk])).status_code, 302)
        dental_inv.refresh_from_db()
        self.assertEqual(dental_inv.status, Invoice.Status.CANCELLED)

        # Non-developer cannot assign Eye unit or Eye feature when creating staff
        esc_res = self.client.post(
            reverse("accounts:staff_create"),
            {
                "username": "dental_clerk",
                "first_name": "Dental",
                "last_name": "Clerk",
                "assigned_units": [self.dental_unit.pk, self.eye_unit.pk],
                "features": ["patients.view", "eye.exam"],
                "consultation_fee": "0",
                "max_discount_percent": "0",
                "is_active": "on",
                "password": "pass12345",
            },
            HTTP_X_MODAL_FORM="1",
        )
        # Eye unit is outside dental_admin's ModelMultipleChoiceField queryset -> rejected with 422
        self.assertEqual(esc_res.status_code, 422)

        # Dual-Hospital Receptionist verification
        self.client.force_login(self.reception)
        self.assertEqual(self.client.get(reverse("appointments:appointment_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("appointments:appointment_book")).status_code, 200)
        self.assertEqual(self.client.get(reverse("billing:invoice_create")).status_code, 200)
        self.assertEqual(self.client.get(reverse("prescriptions:referral_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("dental:queue")).status_code, 403)
        self.assertEqual(self.client.get(reverse("ophthalmology:queue")).status_code, 403)
        self.assertEqual(self.client.get(reverse("accounts:staff_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("reports:overview")).status_code, 403)

    def test_fixed_single_doctor_default_selection_and_multi_doctor_expansion(self):
        """Each unit auto-selects its single consulting doctor by default, while supporting additional future doctors."""
        from appointments.forms import get_clinical_doctors_queryset

        # Only the two dedicated doctors (Dentist in Dental, Ophthalmologist in Eye) appear by default
        dental_docs = list(get_clinical_doctors_queryset(unit=self.dental_unit))
        eye_docs = list(get_clinical_doctors_queryset(unit=self.eye_unit))
        self.assertEqual([d.username for d in dental_docs], ["dr_dental"])
        self.assertEqual([d.username for d in eye_docs], ["dr_eye"])

        # Developer account is never treated as a consulting doctor unless explicitly enabled
        self.assertFalse(self.developer.is_consulting_doctor)
        self.assertFalse(self.optometrist.is_consulting_doctor)

        self.client.force_login(self.reception)
        # Default booking form auto-selects Dental Hospital + Dr. Ananya Deshmukh
        book_den = self.client.get(reverse("appointments:appointment_book"), HTTP_X_MODAL_FORM="1")
        self.assertEqual(book_den.status_code, 200)
        self.assertEqual(book_den.context["form"].initial.get("doctor"), self.dentist.pk)

        # Opening booking form scoped to Eye Hospital auto-selects Eye's sole doctor (Dr. Vikram Patil)
        book_eye = self.client.get(
            reverse("appointments:appointment_book") + f"?unit={self.eye_unit.pk}",
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(book_eye.status_code, 200)
        self.assertEqual(book_eye.context["form"].initial.get("doctor"), self.ophthalmologist.pk)

        # Invoice create modal also defaults consulting doctor per selected unit
        inv_eye = self.client.get(
            reverse("billing:invoice_create") + f"?unit={self.eye_unit.pk}",
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(inv_eye.status_code, 200)
        self.assertEqual(inv_eye.context["selected_doctor_id"], self.ophthalmologist.pk)

        # Adding a 2nd Dental doctor in future automatically surfaces both in Dental doctor dropdown
        second_doc = User.objects.create_user(
            username="dr_dental_2",
            password="pass12345",
            first_name="Dr. Meera",
            last_name="Joshi",
            override_role_features=True,
            granted_features=["appointments.is_doctor", "dental.clinical"],
        )
        second_doc.assigned_units.add(self.dental_unit)
        updated_dental_docs = list(get_clinical_doctors_queryset(unit=self.dental_unit))
        self.assertEqual({d.username for d in updated_dental_docs}, {"dr_dental", "dr_dental_2"})

    def test_appointment_management_clarity_timeline_and_controls(self):
        """Verify live wait metrics, queue KPIs, patient overlap guard, detail timeline, recall status & schedule lifecycle."""
        patient = Patient.objects.create(full_name="Clarity Test Patient", phone="7776824564", age_years=35)
        today = timezone.localdate()
        days_ahead = (0 - today.weekday()) % 7 or 7
        next_monday = today + timedelta(days=days_ahead)

        self.client.force_login(self.reception)
        # Book Dental visit at 10:00
        res1 = self.client.post(
            reverse("appointments:appointment_book"),
            {
                "patient": patient.pk,
                "billing_unit": self.dental_unit.pk,
                "doctor": self.dentist.pk,
                "appointment_date": next_monday.isoformat(),
                "slot_time": "10:00",
                "appointment_type": "NEW_CONSULT",
                "source": "PHONE",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(res1.status_code, 200)
        apt1 = Appointment.objects.get(patient=patient, billing_unit=self.dental_unit)

        # Cross-department double-booking at same exact slot_time blocked without override
        res_dup = self.client.post(
            reverse("appointments:appointment_book"),
            {
                "patient": patient.pk,
                "billing_unit": self.eye_unit.pk,
                "doctor": self.ophthalmologist.pk,
                "appointment_date": next_monday.isoformat(),
                "slot_time": "10:00",
                "appointment_type": "NEW_CONSULT",
                "source": "PHONE",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(res_dup.status_code, 422)

        # Slots JSON includes summary counts and enforces unit scope
        slots_res = self.client.get(
            reverse("appointments:slots_json") + f"?doctor={self.dentist.pk}&date={next_monday.isoformat()}"
        )
        self.assertEqual(slots_res.status_code, 200)
        s_payload = slots_res.json()
        self.assertGreaterEqual(s_payload["summary"]["booked"], 1)
        self.assertIn("available", s_payload["summary"])

        # Check-in -> live wait minutes -> detail timeline modal + log reminder
        apt1.checked_in_at = timezone.now() - timedelta(minutes=25)
        apt1.status = Appointment.Status.CHECKED_IN
        apt1.save(update_fields=["checked_in_at", "status"])
        self.assertTrue(apt1.is_actively_waiting)
        self.assertGreaterEqual(apt1.live_wait_minutes, 24)

        list_res = self.client.get(
            reverse("appointments:appointment_list") + f"?date={next_monday.isoformat()}&queue=WAITING"
        )
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(list_res.context["kpi"]["waiting"], 1)
        self.assertContains(list_res, apt1.appointment_no)

        detail_get = self.client.get(
            reverse("appointments:appointment_detail", args=[apt1.pk]),
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(detail_get.status_code, 200)
        self.assertContains(detail_get, "Visit Journey")

        rem_post = self.client.post(
            reverse("appointments:appointment_detail", args=[apt1.pk]),
            {"channel": "WHATSAPP", "status": "CONFIRMED", "notes": "Confirmed via WhatsApp"},
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(rem_post.status_code, 200)
        rem_obj = AppointmentReminderLog.objects.get(appointment=apt1, channel="WHATSAPP")
        self.assertContains(rem_post, reverse("appointments:reminder_delete", args=[apt1.pk, rem_obj.pk]))

        rem_del = self.client.post(
            reverse("appointments:reminder_delete", args=[apt1.pk, rem_obj.pk]),
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(rem_del.status_code, 200)
        self.assertFalse(AppointmentReminderLog.objects.filter(pk=rem_obj.pk).exists())

        # Cancel with captured reason
        cancel_res = self.client.post(
            reverse("appointments:appointment_status", args=[apt1.pk]),
            {"action": "CANCEL", "reason": "Rescheduled for personal work"},
        )
        self.assertEqual(cancel_res.status_code, 302)
        apt1.refresh_from_db()
        self.assertEqual(apt1.cancellation_reason, "Rescheduled for personal work")

        # Follow-Up recall KPI funnel + Mark Missed
        fu_overdue = FollowUpPlan.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            recommended_date=today - timedelta(days=3),
            purpose="Crown trial",
        )
        fu_res = self.client.get(reverse("appointments:followup_list") + "?window=OVERDUE")
        self.assertEqual(fu_res.status_code, 200)
        self.assertGreaterEqual(fu_res.context["kpi"]["overdue"], 1)
        self.assertContains(fu_res, "Crown trial")

        self.client.post(reverse("appointments:followup_status", args=[fu_overdue.pk]), {"status": "MISSED"})
        fu_overdue.refresh_from_db()
        self.assertEqual(fu_overdue.status, FollowUpPlan.Status.MISSED)

        # Schedule toggle & blockout removal unit-scoped
        self.client.force_login(self.dental_admin)
        self.assertEqual(
            self.client.get(reverse("appointments:slots_json") + f"?doctor={self.ophthalmologist.pk}&date={next_monday.isoformat()}").status_code,
            403,
        )
        sched = DoctorSchedule.objects.filter(billing_unit=self.dental_unit).first()
        self.assertGreater(sched.slot_capacity, 0)
        was_active = sched.is_active
        self.client.post(reverse("appointments:schedule_toggle", args=[sched.pk]))
        sched.refresh_from_db()
        self.assertEqual(sched.is_active, not was_active)
        self.client.post(reverse("appointments:schedule_toggle", args=[sched.pk]))

        blk = DoctorBlockout.objects.create(
            doctor=self.dentist,
            block_date=next_monday + timedelta(days=7),
            block_type=DoctorBlockout.BlockType.LEAVE,
            reason="Conference",
        )
        self.client.post(reverse("appointments:blockout_delete", args=[blk.pk]))
        self.assertFalse(DoctorBlockout.objects.filter(pk=blk.pk).exists())

    def test_reception_quick_walkin_token_and_waiting_queue_flow(self):
        """1-step walk-in register creates UHID+token, repeat patients skip re-entry, and Call Next moves patient to office."""
        self.client.force_login(self.reception)

        # 1. Modal opens with quick 1-step form and auto-selected Dental doctor
        qget = self.client.get(reverse("appointments:quick_walkin"), HTTP_X_MODAL_FORM="1")
        self.assertEqual(qget.status_code, 200)
        self.assertContains(qget, "1-Step Walk-In")
        self.assertEqual(qget.context["form"].initial.get("doctor"), self.dentist.pk)

        # 2. Brand-new walk-in patient registered & queued in 1 atomic submit (Dental)
        qpost1 = self.client.post(
            reverse("appointments:quick_walkin"),
            {
                "full_name": "Kiran Mehta",
                "phone": "7776824564",
                "age_years": "42",
                "gender": "M",
                "billing_unit": self.dental_unit.pk,
                "doctor": self.dentist.pk,
                "chief_reason": "Severe toothache",
                "push_consult_fee": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(qpost1.status_code, 200)
        self.assertTrue(qpost1.json()["ok"])

        pat = Patient.objects.get(phone="7776824564")
        den_apt = Appointment.objects.get(patient=pat, billing_unit=self.dental_unit)
        self.assertEqual(den_apt.status, Appointment.Status.CHECKED_IN)
        self.assertTrue(den_apt.token_number.startswith("D-"))
        self.assertTrue(BillableOrder.objects.filter(appointment=den_apt, billing_unit=self.dental_unit).exists())

        # 3. Same returning patient walks into Eye Hospital later -> zero re-registration needed!
        qpost2 = self.client.post(
            reverse("appointments:quick_walkin"),
            {
                "existing_patient": pat.pk,
                "billing_unit": self.eye_unit.pk,
                "doctor": self.ophthalmologist.pk,
                "chief_reason": "Vision blur",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(qpost2.status_code, 200)
        self.assertTrue(qpost2.json()["ok"])
        eye_apt = Appointment.objects.get(patient=pat, billing_unit=self.eye_unit)
        self.assertEqual(eye_apt.status, Appointment.Status.CHECKED_IN)
        self.assertTrue(eye_apt.token_number.startswith("E-"))
        self.assertEqual(Patient.objects.filter(phone="7776824564").count(), 1)

        # 4. Reception views Waiting Token Queue board & clicks Call Next for Dental
        board_res = self.client.get(reverse("appointments:token_queue"))
        self.assertEqual(board_res.status_code, 200)
        self.assertContains(board_res, den_apt.token_number)
        self.assertContains(board_res, eye_apt.token_number)

        call_res = self.client.post(reverse("appointments:call_next_token", args=[self.dental_unit.pk]))
        self.assertEqual(call_res.status_code, 302)
        den_apt.refresh_from_db()
        self.assertEqual(den_apt.status, Appointment.Status.CALLED)
        self.assertIsNotNone(den_apt.called_at)

        # 5. Lobby display route has been removed
        self.assertEqual(self.client.get("/appointments/token-display/").status_code, 404)

        # 6. Dentist opens EMR for CALLED token -> automatically transitions into IN_CONSULT (Inside Office)
        self.client.force_login(self.dentist)
        emr_res = self.client.get(reverse("dental:consult", args=[den_apt.pk]))
        self.assertEqual(emr_res.status_code, 200)
        den_apt.refresh_from_db()
        self.assertEqual(den_apt.status, Appointment.Status.IN_CONSULT)
        self.assertIsNotNone(den_apt.consult_started_at)

        # 7. Unit isolation: Dental Super Admin cannot Call Next on Eye Hospital queue
        self.client.force_login(self.dental_admin)
        self.assertEqual(
            self.client.post(reverse("appointments:call_next_token", args=[self.eye_unit.pk])).status_code,
            403,
        )

    def test_patient_360_last_visit_treatments_sitting_and_orders(self):
        """360 profile exposes last visit, applied treatment sittings, lab/diagnostics, referrals, and orders cleanly."""
        patient = Patient.objects.create(
            full_name="Meera Joshi",
            phone="7776824564",
            age_years=48,
            city="Nashik",
            emergency_contact_name="Rohan Joshi",
            emergency_contact_phone="9373453785",
        )
        today = timezone.localdate()
        den_past = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today - timedelta(days=3),
            status=Appointment.Status.COMPLETED,
            chief_reason="Molar pain",
        )
        dc = DentalConsultation.objects.create(
            appointment=den_past,
            patient=patient,
            dentist=self.dentist,
            chief_complaint="Lower right molar pain",
            diagnosis="Irreversible Pulpitis #46",
            treatment_notes="Access opening & pulpectomy performed",
            post_op_instructions="Avoid hard food on right side",
        )
        den_srv = ServiceItem.objects.filter(billing_unit=self.dental_unit).first()
        plan = DentalTreatmentPlan.objects.create(
            patient=patient,
            consultation=dc,
            service_item=den_srv,
            procedure_name="Root Canal Treatment #46",
            tooth_numbers="46",
            estimated_cost=Decimal("4500.00"),
            total_sittings=2,
            status=DentalTreatmentPlan.Status.IN_PROGRESS,
        )
        DentalTreatmentSitting.objects.create(
            treatment_plan=plan,
            sitting_number=1,
            sitting_date=today - timedelta(days=3),
            stage_notes="BMP & Ca(OH)2 dressing placed",
            performed_by=self.dentist,
            is_completed=True,
        )
        lab_order = DentalLabOrder.objects.create(
            patient=patient,
            consultation=dc,
            tooth_numbers="46",
            prosthesis_type="Zirconia Crown",
            shade="A2",
            lab_name="SmileCraft Lab",
            status=DentalLabOrder.Status.SENT_TO_LAB,
        )

        eye_past = Appointment.objects.create(
            patient=patient,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=today - timedelta(days=1),
            status=Appointment.Status.COMPLETED,
            chief_reason="Blurred distance vision",
        )
        OptometryWorkup.objects.create(
            appointment=eye_past,
            patient=patient,
            recorded_by=self.optometrist,
            od_ucva="6/24",
            od_bcva="6/9",
            os_ucva="6/18",
            os_bcva="6/6",
            od_iop=Decimal("16.0"),
            os_iop=Decimal("15.0"),
        )
        EyeClinicalExam.objects.create(
            appointment=eye_past,
            patient=patient,
            ophthalmologist=self.ophthalmologist,
            chief_complaint="Cataract evaluation",
            diagnosis="Immature Senile Cataract OD",
            advice_plan="Advised Phaco + Foldable IOL OD",
        )
        EyeDiagnosticReport.objects.create(
            patient=patient,
            test_type=EyeDiagnosticReport.TestType.BIOMETRY,
            eye_side="OD",
            k1="43.5D",
            k2="44.2D",
            axial_length="23.40mm",
            iol_power="+21.50 D",
            uploaded_by=self.optometrist,
        )
        eye_sr = EyeSurgeryRecord.objects.create(
            patient=patient,
            surgeon=self.ophthalmologist,
            procedure_name="Phaco + IOL",
            eye_side="OD",
            scheduled_date=today + timedelta(days=5),
            status=EyeSurgeryRecord.Status.SCHEDULED,
        )
        CrossReferral.objects.create(
            patient=patient,
            from_unit=self.dental_unit,
            to_unit=self.eye_unit,
            referred_by=self.dentist,
            reason="Diabetic retinopathy screening",
        )
        BillableOrder.objects.create(
            patient=patient,
            appointment=den_past,
            billing_unit=self.dental_unit,
            service_item=den_srv,
            description="RCT Package #46",
            unit_price=Decimal("4500.00"),
            tax_percent=Decimal("10.00"),
            ordered_by=self.dentist,
        )
        FollowUpPlan.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            recommended_date=today + timedelta(days=4),
            purpose="Obturation & Crown Prep",
        )

        # 1. Developer sees full 360 profile without redundant self-link
        self.client.force_login(self.developer)
        full_res = self.client.get(reverse("patients:patient_detail", args=[patient.pk]) + "?tab=tab-dental")
        self.assertEqual(full_res.status_code, 200)
        self.assertNotContains(full_res, "View 360° History →")
        self.assertContains(full_res, "Rohan Joshi")
        self.assertContains(full_res, "Immature Senile Cataract OD")
        self.assertContains(full_res, "Advised Phaco + Foldable IOL OD")
        self.assertContains(full_res, "Access opening &amp; pulpectomy performed")
        self.assertContains(full_res, "BMP &amp; Ca(OH)2 dressing placed")
        self.assertContains(full_res, "Zirconia Crown")
        self.assertContains(full_res, "+21.50 D")
        self.assertContains(full_res, "Diabetic retinopathy screening")
        self.assertContains(full_res, "RCT Package #46")
        self.assertEqual(full_res.context["billing_summary"]["pending_orders_total"], Decimal("4950.00"))
        self.assertContains(full_res, "Unbilled Orders: ₹4950.00")

        # 2. Dentist can log Sitting #2 directly from Patient 360 -> auto-completes plan
        self.client.force_login(self.dentist)
        sit_modal = self.client.get(
            reverse("patients:dental_sitting_add", args=[patient.pk, plan.pk]),
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(sit_modal.status_code, 200)
        self.assertContains(sit_modal, "Log Applied Treatment Sitting")

        sit_post = self.client.post(
            reverse("patients:dental_sitting_add", args=[patient.pk, plan.pk]),
            {
                "sitting_number": 2,
                "sitting_date": today.isoformat(),
                "stage_notes": "Obturation completed with AH Plus",
                "is_completed": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(sit_post.status_code, 200)
        self.assertTrue(sit_post.json()["ok"])
        self.assertIn("tab=tab-dental", sit_post.json()["redirect"])
        plan.refresh_from_db()
        self.assertEqual(plan.completed_sittings, 2)
        self.assertEqual(plan.status, DentalTreatmentPlan.Status.COMPLETED)

        # 3. Dental lab status update honors validated `next` redirect back to Patient 360
        next_dental = f"{reverse('patients:patient_detail', args=[patient.pk])}?tab=tab-dental"
        lab_res = self.client.post(
            reverse("dental:lab_order_status", args=[lab_order.pk]),
            {"status": DentalLabOrder.Status.TRIAL_READY, "next": next_dental},
        )
        self.assertRedirects(lab_res, next_dental, fetch_redirect_response=False)
        lab_order.refresh_from_db()
        self.assertEqual(lab_order.status, DentalLabOrder.Status.TRIAL_READY)

        # 4. Unit RBAC: Ophthalmologist cannot log Dental sittings or see Dental notes; can update Eye surgery back to 360
        self.client.force_login(self.ophthalmologist)
        self.assertEqual(
            self.client.post(
                reverse("patients:dental_sitting_add", args=[patient.pk, plan.pk]),
                {"sitting_number": 3, "sitting_date": today.isoformat(), "stage_notes": "Intrusion"},
            ).status_code,
            403,
        )
        eye_res = self.client.get(reverse("patients:patient_detail", args=[patient.pk]))
        self.assertEqual(eye_res.status_code, 200)
        self.assertNotContains(eye_res, "Irreversible Pulpitis #46")
        self.assertContains(eye_res, "Immature Senile Cataract OD")

        next_eye = f"{reverse('patients:patient_detail', args=[patient.pk])}?tab=tab-eye"
        sr_res = self.client.post(
            reverse("ophthalmology:surgery_update", args=[eye_sr.pk]),
            {"status": EyeSurgeryRecord.Status.COMPLETED, "next": next_eye},
        )
        self.assertRedirects(sr_res, next_eye, fetch_redirect_response=False)
        eye_sr.refresh_from_db()
        self.assertEqual(eye_sr.status, EyeSurgeryRecord.Status.COMPLETED)

    def test_simplified_daily_workflows_dashboard_clinical_billing_and_rx(self):
        """Streamlined role-scoped dashboard, 1-click clinical handoffs, grouped billing & Rx filter persistence."""
        patient = Patient.objects.create(full_name="Ananya Deshmukh", phone="7776824564", age_years=32)
        today = timezone.localdate()

        # 1. Role-scoped Dashboard quick desk actions
        self.client.force_login(self.dentist)
        d_dash = self.client.get(reverse("core:dashboard"))
        self.assertContains(d_dash, reverse("dental:queue"))
        self.assertNotContains(d_dash, reverse("prescriptions:medical_queue"))

        self.client.force_login(self.medical)
        m_dash = self.client.get(reverse("core:dashboard"))
        self.assertContains(m_dash, reverse("prescriptions:medical_queue"))

        # 2. Dental Queue clickable rows + 1-click Finish Visit
        den_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today,
            status=Appointment.Status.CHECKED_IN,
            token_number="D-050",
        )
        self.client.force_login(self.dentist)
        dq = self.client.get(reverse("dental:queue"), {"status": "CHECKED_IN"})
        self.assertContains(dq, f'data-row-href="{reverse("dental:consult", args=[den_apt.pk])}"')
        fin_den = self.client.post(
            reverse("dental:consult", args=[den_apt.pk]),
            {"action": "complete_visit"},
        )
        self.assertRedirects(fin_den, reverse("dental:queue"), fetch_redirect_response=False)
        den_apt.refresh_from_db()
        self.assertEqual(den_apt.status, Appointment.Status.COMPLETED)

        # 3. Eye Queue dynamic row target (Optometry first -> Eye Exam after workup) + 1-click Forward & Finish
        eye_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=today,
            status=Appointment.Status.CHECKED_IN,
            token_number="E-050",
        )
        self.client.force_login(self.optometrist)
        eq1 = self.client.get(reverse("ophthalmology:queue"), {"status": "CHECKED_IN"})
        self.assertContains(eq1, f'data-row-href="{reverse("ophthalmology:optometry", args=[eye_apt.pk])}"')

        fwd_res = self.client.post(
            reverse("ophthalmology:optometry", args=[eye_apt.pk]),
            {"action": "ready_for_doctor"},
        )
        self.assertRedirects(fwd_res, reverse("ophthalmology:queue"), fetch_redirect_response=False)
        eye_apt.refresh_from_db()
        self.assertEqual(eye_apt.status, Appointment.Status.IN_CONSULT)

        self.client.force_login(self.ophthalmologist)
        eq2 = self.client.get(reverse("ophthalmology:queue"))
        self.assertContains(eq2, f'data-row-href="{reverse("ophthalmology:exam", args=[eye_apt.pk])}"')
        fin_eye = self.client.post(
            reverse("ophthalmology:exam", args=[eye_apt.pk]),
            {"action": "complete_visit"},
        )
        self.assertRedirects(fin_eye, reverse("ophthalmology:queue"), fetch_redirect_response=False)
        eye_apt.refresh_from_db()
        self.assertEqual(eye_apt.status, Appointment.Status.COMPLETED)

        # 4. Billing: 2+ pending orders for same patient/unit expose Bill All button + Save & Print Receipt path
        den_srv = ServiceItem.objects.filter(billing_unit=self.dental_unit).first()
        o1 = BillableOrder.objects.create(
            patient=patient,
            appointment=den_apt,
            billing_unit=self.dental_unit,
            service_item=den_srv,
            description="Consult Fee",
            unit_price=Decimal("300.00"),
            ordered_by=self.dentist,
        )
        o2 = BillableOrder.objects.create(
            patient=patient,
            appointment=den_apt,
            billing_unit=self.dental_unit,
            service_item=den_srv,
            description="IOPA X-Ray",
            unit_price=Decimal("250.00"),
            ordered_by=self.dentist,
        )
        self.client.force_login(self.cashier)
        po_res = self.client.get(reverse("billing:pending_orders"))
        self.assertContains(po_res, "Bill All (2)")
        self.assertContains(po_res, f"orders={o2.pk}&amp;orders={o1.pk}")

        inv_post = self.client.post(
            reverse("billing:invoice_create"),
            {
                "billing_unit": self.dental_unit.pk,
                "patient": patient.pk,
                "doctor": self.dentist.pk,
                "item_service_id": [str(den_srv.pk)],
                "item_description": ["Combined Consult + X-Ray"],
                "item_quantity": ["1"],
                "item_price": ["550.00"],
                "item_tax": ["0.00"],
                "initial_payment_amount": "550.00",
                "initial_payment_mode": "UPI",
                "fulfilled_order_ids": [str(o1.pk), str(o2.pk)],
                "save_and_print": "1",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(inv_post.status_code, 200)
        created_inv = Invoice.objects.get(patient=patient, billing_unit=self.dental_unit)
        self.assertEqual(inv_post.json()["redirect"], reverse("billing:invoice_print", args=[created_inv.pk]))
        self.assertEqual(created_inv.status, Invoice.Status.PAID)

        inv_list_res = self.client.get(reverse("billing:invoice_list"))
        self.assertContains(inv_list_res, f'data-row-href="{reverse("billing:invoice_detail", args=[created_inv.pk])}"')

        # 5. Medical & Optical Rx queues preserve query filters via validated `next`
        med_rx = MedicinePrescription.objects.create(
            patient=patient,
            source_unit=self.eye_unit,
            prescribed_by=self.ophthalmologist,
        )
        opt_rx = OpticalPrescription.objects.create(
            patient=patient,
            prescribed_by=self.ophthalmologist,
            od_dist_sph="-1.00",
        )
        self.client.force_login(self.medical)
        med_next = f"{reverse('prescriptions:medical_queue')}?status=ALL&q=Ananya"
        m_res = self.client.post(
            reverse("prescriptions:medical_dispense", args=[med_rx.pk]),
            {"dispense_status": MedicinePrescription.DispenseStatus.DISPENSED, "next": med_next},
        )
        self.assertRedirects(m_res, med_next, fetch_redirect_response=False)

        self.client.force_login(self.optical)
        opt_next = f"{reverse('prescriptions:optical_queue')}?status=ALL&q=Ananya"
        op_res = self.client.post(
            reverse("prescriptions:optical_status", args=[opt_rx.pk]),
            {"order_status": OpticalPrescription.OrderStatus.ORDERED, "next": opt_next},
        )
        self.assertRedirects(op_res, opt_next, fetch_redirect_response=False)

    def test_dob_auto_calculates_age_years_and_months(self):
        """Date of Birth auto-computes exact years and months on modal UI and form submission."""
        self.assertEqual(Patient.calculate_age_ymd(date(2000, 6, 15), ref_date=date(2026, 12, 3)), (26, 5))
        self.assertEqual(Patient.calculate_age_ymd(date(2000, 12, 20), ref_date=date(2026, 12, 3)), (25, 11))
        self.assertEqual(Patient.calculate_age_ymd(date(2026, 12, 2), ref_date=date(2026, 12, 3)), (0, 0))

        self.client.force_login(self.reception)
        modal_res = self.client.get(reverse("patients:patient_create"), HTTP_X_MODAL_FORM="1")
        self.assertEqual(modal_res.status_code, 200)
        self.assertContains(modal_res, 'id="id_date_of_birth"')
        self.assertContains(modal_res, 'id="id_age_years"')
        self.assertContains(modal_res, 'id="id_age_months"')
        self.assertContains(modal_res, 'id="dobAgePreview"')
        self.assertFalse(modal_res.context["form"].fields["age_years"].widget.attrs.get("readonly"))
        self.assertTrue(modal_res.context["form"].fields["age_months"].widget.attrs.get("readonly"))

        # Manual age_years entry without DOB succeeds cleanly
        manual_res = self.client.post(
            reverse("patients:patient_create"),
            {
                "full_name": "Manual Age Patient",
                "gender": "F",
                "phone": "7776824564",
                "age_years": "42",
                "date_of_birth": "",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(manual_res.status_code, 200)
        self.assertTrue(manual_res.json()["ok"])
        self.assertEqual(Patient.objects.get(full_name="Manual Age Patient").age_years, 42)

        today = timezone.localdate()
        future_res = self.client.post(
            reverse("patients:patient_create"),
            {
                "full_name": "Future Test",
                "gender": "M",
                "phone": "7776824564",
                "date_of_birth": (today + timedelta(days=5)).isoformat(),
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(future_res.status_code, 422)
        self.assertContains(future_res, "Date of birth cannot be in the future.", status_code=422)

        sample_dob = date(today.year - 5, today.month, 1)
        exp_yrs, exp_mos = Patient.calculate_age_ymd(sample_dob, ref_date=today)
        ok_res = self.client.post(
            reverse("patients:patient_create"),
            {
                "full_name": "Suresh Pawar",
                "gender": "M",
                "phone": "9373453785",
                "date_of_birth": sample_dob.isoformat(),
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(ok_res.status_code, 200)
        self.assertTrue(ok_res.json()["ok"])
        created = Patient.objects.get(phone="9373453785")
        self.assertEqual(created.age_years, exp_yrs)
        self.assertEqual(created.age_months, exp_mos)

    def test_inline_quick_new_patient_in_booking_and_billing_modals(self):
        """Appointment & Billing modals provide inline Quick New Patient creation without leaving the form."""
        self.client.force_login(self.reception)
        book_modal = self.client.get(reverse("appointments:appointment_book"), HTTP_X_MODAL_FORM="1")
        self.assertEqual(book_modal.status_code, 200)
        self.assertContains(book_modal, "data-quick-new-patient")
        self.assertContains(book_modal, "FormModal.openNested")

        self.client.force_login(self.developer)
        inv_modal = self.client.get(reverse("billing:invoice_create"), HTTP_X_MODAL_FORM="1")
        self.assertEqual(inv_modal.status_code, 200)
        self.assertContains(inv_modal, 'id="invQuickNewPatientBtn"')

        self.client.force_login(self.reception)
        inline_get = self.client.get(
            f"{reverse('patients:patient_create')}?inline=1&name=Ramesh",
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(inline_get.status_code, 200)
        self.assertContains(inline_get, 'value="Ramesh"')
        self.assertContains(inline_get, "Save &amp; Select Patient")
        self.assertContains(inline_get, "FormModal.closeNested()")

        inline_post = self.client.post(
            f"{reverse('patients:patient_create')}?inline=1",
            {
                "inline": "1",
                "full_name": "Ramesh Verma",
                "gender": "M",
                "phone": "7776824564",
                "age_years": 35,
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(inline_post.status_code, 200)
        payload = inline_post.json()
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["inline"])
        self.assertEqual(payload["patient"]["name"], "Ramesh Verma")
        self.assertEqual(payload["patient"]["label"], f"Ramesh Verma ({payload['patient']['uhid']})")

        self.assertContains(inline_get, "sharedPhoneHint")

        # Shared family mobile in inline mode creates a new UHID immediately without blocking
        shared_inline = self.client.post(
            f"{reverse('patients:patient_create')}?inline=1",
            {
                "inline": "1",
                "full_name": "Sunita Verma",
                "gender": "F",
                "phone": "7776824564",
                "age_years": 31,
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(shared_inline.status_code, 200)
        shared_payload = shared_inline.json()
        self.assertTrue(shared_payload["ok"])
        self.assertEqual(shared_payload["patient"]["name"], "Sunita Verma")
        self.assertEqual(Patient.objects.filter(phone="7776824564").count(), 2)
        self.assertIn("7776824564", shared_payload["patient"]["option_label"])

    def test_tooth_chart_entry_persists_prefills_and_renders_summary(self):
        """Tagging adult/pediatric teeth persists records, updates cleanly in-visit, and prefills modal data."""
        patient = Patient.objects.create(full_name="Kabir Dental", phone="7776824564", age_years=10)
        apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=timezone.localdate(),
            status=Appointment.Status.CHECKED_IN,
        )
        self.client.force_login(self.dentist)

        # Save Adult Tooth #15
        res1 = self.client.post(
            reverse("dental:consult", args=[apt.pk]),
            {"action": "save_tooth", "tooth_number": "15", "surface": "Distal", "condition": "CARIES", "notes": "Deep decay"},
            follow=True,
        )
        self.assertEqual(res1.status_code, 200)
        self.assertContains(res1, 'data-tooth="15"')
        self.assertContains(res1, 'data-surface="Distal"')
        self.assertContains(res1, 'data-condition="CARIES"')
        self.assertContains(res1, 'data-notes="Deep decay"')
        self.assertContains(res1, 'data-has-entry="1"')
        self.assertContains(res1, "Recorded Tooth Conditions (1)")
        self.assertContains(res1, "Deep decay")

        # Update same Tooth #15 in same consult -> updates existing record instead of duplicating
        res2 = self.client.post(
            reverse("dental:consult", args=[apt.pk]),
            {"action": "save_tooth", "tooth_number": "15", "surface": "MOD", "condition": "FILLED", "notes": "Composite filled"},
            follow=True,
        )
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(ToothChartEntry.objects.filter(patient=patient, tooth_number="15").count(), 1)
        self.assertContains(res2, 'data-surface="MOD"')
        self.assertContains(res2, 'data-condition="FILLED"')
        self.assertContains(res2, "Composite filled")

        # Pediatric tooth #55 also shows condition & prefill metadata
        res3 = self.client.post(
            reverse("dental:consult", args=[apt.pk]),
            {"action": "save_tooth", "tooth_number": "55", "surface": "Occlusal", "condition": "RCT", "notes": "Pulpectomy"},
            follow=True,
        )
        self.assertEqual(res3.status_code, 200)
        self.assertContains(res3, 'data-tooth="55"')
        self.assertContains(res3, "Pulpectomy")
        self.assertContains(res3, "Recorded Tooth Conditions (2)")

    def test_invoice_sequential_payments_refunds_and_transaction_delete_recalculate(self):
        """Sequential prefetched invoice payments recalculate exact totals, guard overpay/refund, and allow receipt removal."""
        patient = Patient.objects.create(full_name="Suresh Billing", phone="7776824564", age_years=30)
        inv = Invoice.objects.create(
            billing_unit=self.dental_unit,
            patient=patient,
            doctor=self.dentist,
            created_by=self.cashier,
        )
        InvoiceItem.objects.create(invoice=inv, description="Root Canal Step", quantity=1, unit_price=Decimal("500.00"))
        InvoiceItem.objects.create(invoice=inv, description="Consultation", quantity=1, unit_price=Decimal("300.00"))
        inv.recalculate_totals()
        self.assertEqual(inv.net_total, Decimal("800.00"))
        self.assertEqual(inv.due_amount, Decimal("800.00"))

        self.client.force_login(self.cashier)
        detail_url = reverse("billing:invoice_detail", args=[inv.pk])

        # Sequential payments reproducing ₹200 + ₹200 + ₹100 + ₹100 = ₹600 paid, ₹200 due
        for amt in ("200.00", "200.00", "100.00", "100.00"):
            res = self.client.post(
                detail_url,
                {
                    "transaction_type": PaymentTransaction.TransactionType.PAYMENT,
                    "payment_mode": PaymentTransaction.PaymentMode.CASH,
                    "amount": amt,
                    "reference_no": "",
                    "notes": f"Part payment {amt}",
                },
            )
            self.assertEqual(res.status_code, 302)

        inv.refresh_from_db()
        self.assertEqual(inv.payments.count(), 4)
        self.assertEqual(inv.paid_amount, Decimal("600.00"))
        self.assertEqual(inv.due_amount, Decimal("200.00"))
        self.assertEqual(inv.status, Invoice.Status.PARTIAL)

        page = self.client.get(detail_url)
        self.assertContains(page, "Total Paid: ₹600.00")
        self.assertContains(page, "Balance Due: ₹200.00")
        self.assertContains(page, "Payment & Receipt History (4)")

        # Reject overpayment above remaining ₹200.00
        overpay = self.client.post(
            detail_url,
            {
                "transaction_type": PaymentTransaction.TransactionType.PAYMENT,
                "payment_mode": PaymentTransaction.PaymentMode.UPI,
                "amount": "250.00",
                "reference_no": "UPI-OVER",
            },
        )
        self.assertEqual(overpay.status_code, 200)
        self.assertContains(overpay, "exceeds remaining balance due")
        inv.refresh_from_db()
        self.assertEqual(inv.paid_amount, Decimal("600.00"))

        # Reject over-refund above collected ₹600.00
        over_refund = self.client.post(
            detail_url,
            {
                "transaction_type": PaymentTransaction.TransactionType.REFUND,
                "payment_mode": PaymentTransaction.PaymentMode.CASH,
                "amount": "650.00",
            },
        )
        self.assertEqual(over_refund.status_code, 200)
        self.assertContains(over_refund, "exceeds net collected amount")

        # Partial refund ₹100.00 -> net paid ₹500.00, refunded ₹100.00, due ₹300.00
        res_refund = self.client.post(
            detail_url,
            {
                "transaction_type": PaymentTransaction.TransactionType.REFUND,
                "payment_mode": PaymentTransaction.PaymentMode.CASH,
                "amount": "100.00",
                "notes": "Returned excess",
            },
        )
        self.assertEqual(res_refund.status_code, 302)
        inv.refresh_from_db()
        self.assertEqual(inv.paid_amount, Decimal("500.00"))
        self.assertEqual(inv.refunded_amount, Decimal("100.00"))
        self.assertEqual(inv.due_amount, Decimal("300.00"))

        # Removing the ₹100 refund receipt restores ₹600.00 paid, ₹200.00 due
        refund_tx = inv.payments.get(transaction_type=PaymentTransaction.TransactionType.REFUND)
        res_del = self.client.post(reverse("billing:transaction_delete", args=[inv.pk, refund_tx.pk]))
        self.assertEqual(res_del.status_code, 302)
        inv.refresh_from_db()
        self.assertEqual(inv.paid_amount, Decimal("600.00"))
        self.assertEqual(inv.refunded_amount, Decimal("0.00"))
        self.assertEqual(inv.due_amount, Decimal("200.00"))

    def test_dashboard_collections_billed_credited_and_due_lifecycle(self):
        """Dashboard tracks Billed Today, Credited Today (all receipts today), and reduces Pending Due whenever payments are received."""
        patient = Patient.objects.create(full_name="Dashboard Billing Patient", phone="7776824564", age_years=40)
        srv = ServiceItem.objects.filter(billing_unit=self.dental_unit).first()

        # Yesterday's unpaid invoice (₹400.00 due)
        old_inv = Invoice.objects.create(
            billing_unit=self.dental_unit,
            patient=patient,
            doctor=self.dentist,
            invoice_date=timezone.localdate() - timedelta(days=1),
            created_by=self.cashier,
        )
        InvoiceItem.objects.create(invoice=old_inv, service_item=srv, description="Previous Visit", quantity=1, unit_price=Decimal("400.00"))
        old_inv.recalculate_totals()

        self.client.force_login(self.cashier)
        # Creating invoice with initial_payment_amount > net_total must be rejected (422)
        bad_inv = self.client.post(
            reverse("billing:invoice_create"),
            {
                "billing_unit": self.dental_unit.pk,
                "patient": patient.pk,
                "item_service_id": [str(srv.pk)],
                "item_description": ["Consult"],
                "item_quantity": ["1"],
                "item_price": ["300.00"],
                "item_tax": ["0.00"],
                "initial_payment_amount": "500.00",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(bad_inv.status_code, 422)

        # Today's unpaid credit invoice (₹300.00 billed, ₹0.00 credited, ₹300.00 due -> total due ₹700.00)
        self.client.post(
            reverse("billing:invoice_create"),
            {
                "billing_unit": self.dental_unit.pk,
                "patient": patient.pk,
                "item_service_id": [str(srv.pk)],
                "item_description": ["Credit Procedure"],
                "item_quantity": ["1"],
                "item_price": ["300.00"],
                "item_tax": ["0.00"],
                "initial_payment_amount": "0.00",
            },
        )
        # Today's full-paid invoice (₹500.00 billed, ₹500.00 credited, ₹0.00 due)
        self.client.post(
            reverse("billing:invoice_create"),
            {
                "billing_unit": self.dental_unit.pk,
                "patient": patient.pk,
                "item_service_id": [str(srv.pk)],
                "item_description": ["Paid Procedure"],
                "item_quantity": ["1"],
                "item_price": ["500.00"],
                "item_tax": ["0.00"],
                "initial_payment_amount": "500.00",
            },
        )

        dash1 = self.client.get(reverse("core:dashboard"))
        den_stats1 = next(x for x in dash1.context["unit_collections"] if x["unit"].pk == self.dental_unit.pk)
        self.assertEqual(den_stats1["count"], 2)
        self.assertEqual(den_stats1["billed"], Decimal("800.00"))
        self.assertEqual(den_stats1["collected"], Decimal("500.00"))
        self.assertEqual(den_stats1["due"], Decimal("700.00"))

        # Collecting ₹250.00 today against yesterday's invoice must increase Credited Today (+₹250) and reduce Due (-₹250)
        self.client.post(
            reverse("billing:invoice_detail", args=[old_inv.pk]),
            {
                "transaction_type": PaymentTransaction.TransactionType.PAYMENT,
                "payment_mode": PaymentTransaction.PaymentMode.CASH,
                "amount": "250.00",
            },
        )
        dash2 = self.client.get(reverse("core:dashboard"))
        den_stats2 = next(x for x in dash2.context["unit_collections"] if x["unit"].pk == self.dental_unit.pk)
        self.assertEqual(den_stats2["billed"], Decimal("800.00"))
        self.assertEqual(den_stats2["collected"], Decimal("750.00"))
        self.assertEqual(den_stats2["due"], Decimal("450.00"))
        self.assertEqual(den_stats2["unpaid_invoice_due"], Decimal("300.00"))
        self.assertEqual(den_stats2["partial_due"], Decimal("150.00"))
        self.assertEqual(den_stats2["actual_pending"], Decimal("300.00"))
        self.assertEqual(den_stats2["total_pending"], Decimal("450.00"))

        # Queuing an unbilled order sent to Billing Counter must add to Actual / Full Pending & Total Pending
        BillableOrder.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            service_item=srv,
            description="Pending Queue Procedure",
            quantity=1,
            unit_price=Decimal("950.00"),
            tax_percent=Decimal("0.00"),
            ordered_by=self.dentist,
            status=BillableOrder.Status.PENDING,
        )
        dash3 = self.client.get(reverse("core:dashboard"))
        den_stats3 = next(x for x in dash3.context["unit_collections"] if x["unit"].pk == self.dental_unit.pk)
        self.assertEqual(den_stats3["unbilled_total"], Decimal("950.00"))
        self.assertEqual(den_stats3["unbilled_count"], 1)
        self.assertEqual(den_stats3["actual_pending"], Decimal("1250.00"))
        self.assertEqual(den_stats3["partial_due"], Decimal("150.00"))
        self.assertEqual(den_stats3["total_pending"], Decimal("1400.00"))
        self.assertContains(dash3, "Actual / Full Pending:")
        self.assertContains(dash3, "Partial Due Remaining:")
        self.assertContains(dash3, f"unit={self.dental_unit.code}&status=UNPAID")
        self.assertContains(dash3, f"unit={self.dental_unit.code}&status=PARTIAL")
        self.assertContains(dash3, f"{reverse('billing:pending_orders')}?unit={self.dental_unit.code}")

        # PENDING_DUE filter shows both unpaid today's invoice and partial yesterday's invoice
        due_list = self.client.get(reverse("billing:invoice_list") + f"?unit={self.dental_unit.code}&status=PENDING_DUE")
        self.assertContains(due_list, old_inv.invoice_number)

    def test_service_item_delete_restricted_when_linked_records_exist(self):
        """ServiceItem deletion succeeds when unused and is blocked with a clear message when linked records exist."""
        self.client.force_login(self.dental_admin)
        unused_srv = ServiceItem.objects.create(
            billing_unit=self.dental_unit,
            category=ServiceItem.Category.PROCEDURE,
            code="DEN-TMP-01",
            name="Temporary Cleanup Service",
            default_price=Decimal("250.00"),
        )
        used_srv = ServiceItem.objects.get(code="DEN-CON-01")
        patient = Patient.objects.create(full_name="Tariff Guard Patient", phone="7776824564", age_years=28)
        BillableOrder.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            service_item=used_srv,
            description=used_srv.name,
            unit_price=used_srv.default_price,
            ordered_by=self.dental_admin,
        )

        # GET modal on used service shows restriction warning without delete button
        used_modal = self.client.get(reverse("billing:service_delete", args=[used_srv.pk]), HTTP_X_MODAL_FORM="1")
        self.assertEqual(used_modal.status_code, 200)
        self.assertContains(used_modal, "Deletion Restricted")
        self.assertContains(used_modal, "billable order(s)")
        self.assertNotContains(used_modal, "Yes, Delete Service")

        # Used service must not be deleted and returns clear restriction message
        blocked = self.client.post(
            reverse("billing:service_delete", args=[used_srv.pk]),
            follow=True,
        )
        self.assertEqual(blocked.status_code, 200)
        self.assertTrue(ServiceItem.objects.filter(pk=used_srv.pk).exists())
        self.assertContains(blocked, "Cannot delete")
        self.assertContains(blocked, "billable order(s)")

        # GET modal on unused service shows warning and confirm button, then POST deletes cleanly
        unused_modal = self.client.get(reverse("billing:service_delete", args=[unused_srv.pk]), HTTP_X_MODAL_FORM="1")
        self.assertEqual(unused_modal.status_code, 200)
        self.assertContains(unused_modal, "Yes, Delete Service")

        deleted = self.client.post(
            reverse("billing:service_delete", args=[unused_srv.pk]),
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()["ok"])
        self.assertFalse(ServiceItem.objects.filter(pk=unused_srv.pk).exists())

    def test_invoice_modal_send_to_billing_counter_and_doctor_invoice_flexibility(self):
        """Doctors and billing staff can send items from Generate Unit Invoice directly to Billing Counter or generate an invoice immediately."""
        patient = Patient.objects.create(full_name="Sandip Billing Flow", phone="7776824564", age_years=25)
        den_srv = ServiceItem.objects.get(code="DEN-PRO-02")

        # 1. Dentist sees + New Invoice on Patient 360 and sees BOTH Send to Billing Counter & Generate Invoice
        self.client.force_login(self.dentist)
        p360 = self.client.get(reverse("patients:patient_detail", args=[patient.pk]))
        self.assertContains(p360, reverse("billing:invoice_create"))

        modal_get = self.client.get(
            reverse("billing:invoice_create") + f"?patient={patient.pk}",
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(modal_get.status_code, 200)
        self.assertContains(modal_get, "Send to Billing Counter")
        self.assertContains(modal_get, "Generate &amp; Save Invoice")
        modal_html = modal_get.content.decode()
        self.assertGreater(modal_html.index('id="addLineBtn"'), modal_html.index("</table>"))
        self.assertNotIn('name="item_service_id" data-no-search', modal_html)

        # 2. Doctor sends catalog + custom items to Billing Counter -> queues BillableOrders without creating Invoice
        send_res = self.client.post(
            reverse("billing:invoice_create") + f"?patient={patient.pk}",
            {
                "billing_unit": self.dental_unit.pk,
                "patient": patient.pk,
                "doctor": self.dentist.pk,
                "submit_action": "send_to_billing",
                "item_service_id": [str(den_srv.pk), ""],
                "item_description": [den_srv.name, "Custom Chairside Procedure"],
                "item_quantity": ["1", "2"],
                "item_price": [str(den_srv.default_price), "450.00"],
                "item_tax": ["0.00", "5.00"],
                "initial_payment_amount": "2445.00",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(send_res.status_code, 200)
        self.assertTrue(send_res.json()["ok"])
        self.assertEqual(Invoice.objects.filter(patient=patient).count(), 0)
        self.assertEqual(
            BillableOrder.objects.filter(patient=patient, billing_unit=self.dental_unit, status=BillableOrder.Status.PENDING).count(),
            2,
        )

        # 3. Cashier sees queued items in Pending Orders and generates invoice
        self.client.force_login(self.cashier)
        pending_res = self.client.get(reverse("billing:pending_orders"))
        self.assertContains(pending_res, "Custom Chairside Procedure")
        self.assertContains(pending_res, "Bill All (2)")

        # 4. Doctor can also directly generate an invoice when desired
        self.client.force_login(self.dentist)
        dr_inv = self.client.post(
            reverse("billing:invoice_create"),
            {
                "billing_unit": self.dental_unit.pk,
                "patient": patient.pk,
                "doctor": self.dentist.pk,
                "submit_action": "create_invoice",
                "item_service_id": [str(den_srv.pk)],
                "item_description": [den_srv.name],
                "item_quantity": ["1"],
                "item_price": [str(den_srv.default_price)],
                "item_tax": ["0.00"],
                "initial_payment_amount": str(den_srv.default_price),
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(dr_inv.status_code, 200)
        self.assertEqual(Invoice.objects.filter(patient=patient, status=Invoice.Status.PAID).count(), 1)

        # 5. Restricted clinician without billing.create_invoice (optometrist) can Send to Billing Counter, cannot finalize Invoice (403)
        self.client.force_login(self.optometrist)
        opto_modal = self.client.get(reverse("billing:invoice_create") + f"?patient={patient.pk}", HTTP_X_MODAL_FORM="1")
        self.assertEqual(opto_modal.status_code, 200)
        self.assertContains(opto_modal, "Send to Billing Counter")
        self.assertNotContains(opto_modal, "Generate &amp; Save Invoice")

        opto_send = self.client.post(
            reverse("billing:invoice_create"),
            {
                "billing_unit": self.eye_unit.pk,
                "patient": patient.pk,
                "submit_action": "send_to_billing",
                "item_service_id": [""],
                "item_description": ["Refraction Followup Fee"],
                "item_quantity": ["1"],
                "item_price": ["200.00"],
                "item_tax": ["0.00"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(opto_send.status_code, 200)
        self.assertTrue(
            BillableOrder.objects.filter(patient=patient, billing_unit=self.eye_unit, description="Refraction Followup Fee").exists()
        )

        opto_block = self.client.post(
            reverse("billing:invoice_create"),
            {
                "billing_unit": self.eye_unit.pk,
                "patient": patient.pk,
                "submit_action": "create_invoice",
                "item_service_id": [""],
                "item_description": ["Refraction Followup Fee"],
                "item_quantity": ["1"],
                "item_price": ["200.00"],
                "item_tax": ["0.00"],
            },
        )
        self.assertEqual(opto_block.status_code, 403)

    def test_optical_rx_prefills_updates_single_record_and_deletes_cleanly(self):
        """Optical Glass Prescription form prefills existing visit Rx, updates it in place instead of duplicating, and allows delete."""
        patient = Patient.objects.create(full_name="Kabir Opticals", phone="7776824564", age_years=29)
        apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=timezone.localdate(),
            status=Appointment.Status.CHECKED_IN,
        )
        self.client.force_login(self.optometrist)
        url = reverse("ophthalmology:optometry", args=[apt.pk])

        # 1. Initially empty form (Issue mode)
        res_empty = self.client.get(url)
        self.assertEqual(res_empty.status_code, 200)
        self.assertContains(res_empty, "Issue Optical Rx")
        self.assertNotContains(res_empty, "Update Optical Rx")

        # 2. Submit new Optical Rx -> saved and prefilled on subsequent reload
        res_create = self.client.post(
            url,
            {
                "action": "save_optical_rx",
                "od_dist_sph": "-1.25",
                "os_dist_sph": "-1.50",
                "ipd_mm": "62",
                "lens_type": OpticalPrescription.LensType.BLUE_CUT,
                "remarks": "Constant wear",
            },
            follow=True,
        )
        self.assertEqual(res_create.status_code, 200)
        self.assertEqual(OpticalPrescription.objects.filter(appointment=apt).count(), 1)
        orx = OpticalPrescription.objects.get(appointment=apt)
        self.assertContains(res_create, "Update Optical Rx")
        self.assertContains(res_create, 'value="-1.25"')
        self.assertContains(res_create, 'value="-1.50"')
        self.assertContains(res_create, "Constant wear")

        # 3. Updating on same form edits existing record in place without creating duplicates
        res_update = self.client.post(
            url,
            {
                "action": "save_optical_rx",
                "optical_rx_id": orx.pk,
                "od_dist_sph": "-2.00",
                "os_dist_sph": "-2.25",
                "ipd_mm": "63",
                "lens_type": OpticalPrescription.LensType.PROGRESSIVE,
                "remarks": "Updated power",
            },
            follow=True,
        )
        self.assertEqual(res_update.status_code, 200)
        self.assertEqual(OpticalPrescription.objects.filter(appointment=apt).count(), 1)
        orx.refresh_from_db()
        self.assertEqual(orx.od_dist_sph, "-2.00")
        self.assertEqual(orx.lens_type, OpticalPrescription.LensType.PROGRESSIVE)
        self.assertContains(res_update, 'value="-2.00"')

        # 4. Delete clears record and restores empty Issue mode
        res_del = self.client.post(
            url,
            {"action": "delete_optical_rx", "optical_rx_id": orx.pk},
            follow=True,
        )
        self.assertEqual(res_del.status_code, 200)
        self.assertEqual(OpticalPrescription.objects.filter(appointment=apt).count(), 0)
        self.assertContains(res_del, "Issue Optical Rx")
        self.assertNotContains(res_del, 'value="-2.00"')

    def test_opd_queue_status_tabs_and_default_in_consult_filter(self):
        """Dental & Eye OPD queues show dynamic colored top status tabs and default to In Consultation."""
        today = timezone.localdate()
        p_in = Patient.objects.create(full_name="Queue Consult Patient", phone="7776824564", age_years=30)
        p_wait = Patient.objects.create(full_name="Queue Waiting Patient", phone="9373453785", age_years=31)
        p_done = Patient.objects.create(full_name="Queue Done Patient", phone="7776824564", age_years=32)

        Appointment.objects.create(
            patient=p_in,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today,
            status=Appointment.Status.IN_CONSULT,
            token_number="D-101",
        )
        Appointment.objects.create(
            patient=p_wait,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today,
            status=Appointment.Status.CHECKED_IN,
            token_number="D-102",
        )
        Appointment.objects.create(
            patient=p_done,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today,
            status=Appointment.Status.COMPLETED,
            token_number="D-103",
        )

        # Default load filters strictly to In Consultation and exposes live status tabs
        self.client.force_login(self.dentist)
        res_default = self.client.get(reverse("dental:queue"))
        self.assertEqual(res_default.status_code, 200)
        self.assertEqual(res_default.context["status_filter"], Appointment.Status.IN_CONSULT)
        self.assertContains(res_default, "Queue Consult Patient")
        self.assertNotContains(res_default, "Queue Waiting Patient")
        self.assertNotContains(res_default, "Queue Done Patient")
        self.assertContains(res_default, "Checked-In")
        self.assertContains(res_default, "Completed")
        self.assertNotContains(res_default, "Billing Pending")

        # Switching to Completed & All tabs displays matching rows cleanly
        res_done = self.client.get(reverse("dental:queue"), {"status": Appointment.Status.COMPLETED})
        self.assertEqual(res_done.context["status_filter"], Appointment.Status.COMPLETED)
        self.assertContains(res_done, "Queue Done Patient")
        self.assertNotContains(res_done, "Queue Consult Patient")

        res_all = self.client.get(reverse("dental:queue"), {"status": "ALL"})
        self.assertContains(res_all, "Queue Consult Patient")
        self.assertContains(res_all, "Queue Waiting Patient")
        self.assertContains(res_all, "Queue Done Patient")

        # Status filter persists with search query & updates tab counts
        res_search = self.client.get(
            reverse("dental:queue"),
            {"status": Appointment.Status.COMPLETED, "q": "Queue Done Patient"},
        )
        self.assertEqual(res_search.context["status_filter"], Appointment.Status.COMPLETED)
        self.assertEqual(res_search.context["total_queue_count"], 1)
        self.assertContains(res_search, "Queue Done Patient")

        # Eye OPD queue also defaults to In Consultation & dynamically exposes With Optometrist
        Appointment.objects.create(
            patient=p_in,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=today,
            status=Appointment.Status.IN_CONSULT,
            token_number="E-201",
        )
        Appointment.objects.create(
            patient=p_wait,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=today,
            status=Appointment.Status.OPTOMETRY,
            token_number="E-202",
        )
        self.client.force_login(self.ophthalmologist)
        res_eye = self.client.get(reverse("ophthalmology:queue"))
        self.assertEqual(res_eye.context["status_filter"], Appointment.Status.IN_CONSULT)
        self.assertContains(res_eye, "Queue Consult Patient")
        self.assertNotContains(res_eye, "Queue Waiting Patient")
        self.assertContains(res_eye, "With Optometrist")
        res_eye_opt = self.client.get(reverse("ophthalmology:queue"), {"status": Appointment.Status.OPTOMETRY})
        self.assertContains(res_eye_opt, "Queue Waiting Patient")

    def test_dental_treatment_plan_details_update_and_delete(self):
        """Dental EMR and Patient 360 expose full Treatment Plan Details modal with sitting log, edit, and delete."""
        patient = Patient.objects.create(full_name="Plan Details Patient", phone="7776824564", age_years=35)
        today = timezone.localdate()
        apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today,
            status=Appointment.Status.IN_CONSULT,
            token_number="D-222",
        )
        den_srv = ServiceItem.objects.get(code="DEN-RCT-01")

        self.client.force_login(self.dentist)
        # 1. Create plan via Dental EMR with notes & billing sync
        create_res = self.client.post(
            reverse("dental:consult", args=[apt.pk]),
            {
                "action": "add_plan",
                "service_item": den_srv.pk,
                "procedure_name": "Root Canal Molar",
                "tooth_numbers": "36",
                "estimated_cost": "4500.00",
                "total_sittings": "3",
                "notes": "Requires 3 visits including obturation and crown prep",
                "push_to_billing": "on",
            },
            follow=True,
        )
        self.assertEqual(create_res.status_code, 200)
        plan = DentalTreatmentPlan.objects.get(patient=patient, procedure_name="Root Canal Molar")
        self.assertContains(create_res, reverse("dental:plan_detail", args=[plan.pk]))
        self.assertContains(create_res, "Requires 3 visits including obturation")

        # 2. Log a sitting and open Plan Details modal
        self.client.post(
            reverse("dental:consult", args=[apt.pk]),
            {
                "action": "add_sitting",
                "plan_id": plan.pk,
                "sitting_number": "1",
                "sitting_date": today.isoformat(),
                "stage_notes": "Access opening and BMP complete",
                "is_completed": "on",
            },
        )
        detail_res = self.client.get(reverse("dental:plan_detail", args=[plan.pk]), HTTP_X_MODAL_FORM="1")
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "Treatment Plan Details")
        self.assertContains(detail_res, "DEN-RCT-01")
        self.assertContains(detail_res, "Access opening and BMP complete")
        self.assertContains(detail_res, "Requires 3 visits including obturation and crown prep")

        # 3. Patient 360 also links to Plan Details modal
        p360 = self.client.get(reverse("patients:patient_detail", args=[patient.pk]))
        self.assertContains(p360, reverse("dental:plan_detail", args=[plan.pk]))

        # 4. Update plan details & status cleanly
        upd_res = self.client.post(
            reverse("dental:plan_detail", args=[plan.pk]),
            {
                "action": "update_plan",
                "status": DentalTreatmentPlan.Status.IN_PROGRESS,
                "service_item": den_srv.pk,
                "procedure_name": "Root Canal Molar Updated",
                "tooth_numbers": "36, 37",
                "estimated_cost": "4800.00",
                "total_sittings": "4",
                "notes": "Updated clinical notes for RCT",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(upd_res.status_code, 200)
        self.assertTrue(upd_res.json()["ok"])
        plan.refresh_from_db()
        self.assertEqual(plan.procedure_name, "Root Canal Molar Updated")
        self.assertEqual(plan.total_sittings, 4)
        self.assertEqual(plan.notes, "Updated clinical notes for RCT")

        # 5. Eye doctor is blocked (403); Dental user can delete plan cleanly
        self.client.force_login(self.ophthalmologist)
        self.assertEqual(self.client.get(reverse("dental:plan_detail", args=[plan.pk])).status_code, 403)

        self.client.force_login(self.dentist)
        del_res = self.client.post(
            reverse("dental:plan_detail", args=[plan.pk]),
            {"action": "delete_plan"},
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(del_res.status_code, 200)
        self.assertFalse(DentalTreatmentPlan.objects.filter(pk=plan.pk).exists())

    def test_comprehensive_reports_dashboard_filters_excel_and_pdf_exports(self):
        """Reports dashboard supports all tabs, multi-filters, RBAC scoping, Excel (.xlsx), and PDF exports."""
        from io import BytesIO
        from openpyxl import load_workbook

        today = timezone.localdate()
        patient = Patient.objects.create(
            full_name="Report Export & Patient",
            phone="7776824564",
            age_years=42,
            city="Pune",
        )
        den_srv = ServiceItem.objects.get(code="DEN-PRO-01")  # Scaling & Polishing (tests XML '&' escaping)
        eye_srv = ServiceItem.objects.get(code="EYE-CON-01")

        # Dental appointment + invoice (partial payment + unbilled order)
        den_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today,
            status=Appointment.Status.COMPLETED,
            token_number="D-301",
            checked_in_at=timezone.now() - timedelta(minutes=25),
            consult_started_at=timezone.now() - timedelta(minutes=10),
        )
        den_inv = Invoice.objects.create(
            billing_unit=self.dental_unit,
            patient=patient,
            appointment=den_apt,
            doctor=self.dentist,
            invoice_date=today,
            created_by=self.cashier,
        )
        InvoiceItem.objects.create(
            invoice=den_inv,
            service_item=den_srv,
            description=den_srv.name,
            quantity=1,
            unit_price=Decimal("1200.00"),
        )
        den_inv.recalculate_totals()
        PaymentTransaction.objects.create(
            invoice=den_inv,
            transaction_type=PaymentTransaction.TransactionType.PAYMENT,
            payment_mode=PaymentTransaction.PaymentMode.UPI,
            amount=Decimal("500.00"),
            reference_no="=TEST-UTR-123",
            received_by=self.cashier,
        )
        BillableOrder.objects.create(
            patient=patient,
            appointment=den_apt,
            billing_unit=self.dental_unit,
            service_item=den_srv,
            description="Pending Followup Scaling",
            quantity=1,
            unit_price=Decimal("600.00"),
            ordered_by=self.dentist,
            status=BillableOrder.Status.PENDING,
        )

        # Eye invoice (must be excluded when filtering unit=DENTAL or logged in as dental_admin)
        eye_inv = Invoice.objects.create(
            billing_unit=self.eye_unit,
            patient=patient,
            doctor=self.ophthalmologist,
            invoice_date=today,
            created_by=self.cashier,
        )
        InvoiceItem.objects.create(
            invoice=eye_inv,
            service_item=eye_srv,
            description=eye_srv.name,
            quantity=1,
            unit_price=Decimal("400.00"),
        )
        eye_inv.recalculate_totals()

        # 1. Developer visits all 6 report tabs cleanly
        self.client.force_login(self.developer)
        for tab_key in ("overview", "financial", "dues", "doctor", "clinical", "patients"):
            r = self.client.get(reverse("reports:overview"), {"tab": tab_key, "preset": "today", "apply_preset": "1"})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.context["active_tab"], tab_key)

        # Verify financial KPIs + filter scoping on Dental unit + UPI payment mode
        den_rpt = self.client.get(
            reverse("reports:overview"),
            {"unit": "DENTAL", "payment_mode": "UPI", "from_date": today.isoformat(), "to_date": today.isoformat()},
        )
        self.assertEqual(den_rpt.status_code, 200)
        self.assertEqual(den_rpt.context["kpis"]["net_billed"], Decimal("1200.00"))
        self.assertEqual(den_rpt.context["kpis"]["total_collected"], Decimal("500.00"))
        self.assertEqual(den_rpt.context["kpis"]["partial_invoice_due"], Decimal("700.00"))
        self.assertEqual(den_rpt.context["kpis"]["unbilled_orders_total"], Decimal("600.00"))
        self.assertEqual(den_rpt.context["kpis"]["total_pending_all"], Decimal("1300.00"))

        # Malformed / reversed dates must never error
        safe_res = self.client.get(
            reverse("reports:overview"),
            {"from_date": "2026-12-15", "to_date": "2026-12-01", "q": "Scaling"},
        )
        self.assertEqual(safe_res.status_code, 200)
        self.assertEqual(safe_res.context["from_date"], "2026-12-01")
        self.assertEqual(safe_res.context["to_date"], "2026-12-15")

        # 2. Excel (.xlsx) Export verification (valid workbook, sheets, numeric values, formula sanitization)
        xlsx_res = self.client.get(
            reverse("reports:export_excel"),
            {"unit": "DENTAL", "from_date": today.isoformat(), "to_date": today.isoformat()},
        )
        self.assertEqual(xlsx_res.status_code, 200)
        self.assertIn("spreadsheetml.sheet", xlsx_res["Content-Type"])
        wb = load_workbook(BytesIO(xlsx_res.content))
        for sheet_name in (
            "Executive Summary",
            "Invoices Register",
            "Payment Receipts",
            "Pending Dues",
            "Service Analysis",
            "Doctor Performance",
            "OPD & Clinical Ops",
            "Patients Register",
        ):
            self.assertIn(sheet_name, wb.sheetnames)
        ws_tx = wb["Payment Receipts"]
        self.assertEqual(ws_tx.cell(row=5, column=9).value, "'=TEST-UTR-123")

        # 3. PDF Export verification (tab scopes + full executive scope, including '&' XML escaping)
        for tab_key in ("overview", "financial", "dues", "doctor", "clinical", "patients"):
            pdf_res = self.client.get(
                reverse("reports:export_pdf"),
                {"tab": tab_key, "scope": "tab", "from_date": today.isoformat(), "to_date": today.isoformat()},
            )
            self.assertEqual(pdf_res.status_code, 200)
            self.assertEqual(pdf_res["Content-Type"], "application/pdf")
            self.assertTrue(pdf_res.content.startswith(b"%PDF"))

        full_pdf = self.client.get(reverse("reports:overview"), {"export": "pdf", "scope": "full"})
        self.assertEqual(full_pdf.status_code, 200)
        self.assertTrue(full_pdf.content.startswith(b"%PDF"))

        # 4. Unit-restricted admin (dental_admin) sees Dental data only in reports & exports
        self.client.force_login(self.dental_admin)
        d_rpt = self.client.get(reverse("reports:overview"))
        self.assertEqual(d_rpt.status_code, 200)
        unit_codes = [row["unit"].code for row in d_rpt.context["unit_revenue"]]
        self.assertIn(BillingUnit.Code.DENTAL, unit_codes)
        self.assertNotIn(BillingUnit.Code.EYE, unit_codes)

    def test_patient_customer_details_modal_and_edit_update_flow(self):
        """Patient Directory and 360 Profile expose full registration details modal and edit/update flow with ?next= redirect."""
        patient = Patient.objects.create(
            full_name="Anita Verma",
            gender="F",
            date_of_birth=date(1992, 5, 14),
            age_years=34,
            age_months=6,
            phone="7776824564",
            alt_phone="9373453785",
            email="anita.verma@example.com",
            blood_group="B+",
            address="Flat 402, Lotus Residency, MG Road",
            city="Pune",
            emergency_contact_name="Rajesh Verma",
            emergency_contact_phone="07776824564",
            family_relation="Spouse",
            created_by=self.reception,
        )

        self.client.force_login(self.reception)

        # 1. Directory row exposes Details and Edit buttons
        dir_url = reverse("patients:patient_list")
        dir_res = self.client.get(dir_url)
        self.assertEqual(dir_res.status_code, 200)
        info_url = reverse("patients:patient_info", args=[patient.pk])
        edit_url = reverse("patients:patient_edit", args=[patient.pk])
        self.assertContains(dir_res, info_url)
        self.assertContains(dir_res, edit_url)

        # 2. Details modal displays every customer registration field + Edit button
        modal_info_res = self.client.get(info_url, HTTP_X_MODAL_FORM="1")
        self.assertEqual(modal_info_res.status_code, 200)
        for expected in (
            patient.uhid,
            "Anita Verma",
            "7776824564",
            "9373453785",
            "anita.verma@example.com",
            "Flat 402, Lotus Residency, MG Road",
            "Pune",
            "14 May 1992",
            "B+",
            "Rajesh Verma",
            "07776824564",
            "Spouse",
            "Edit / Update Details",
        ):
            self.assertContains(modal_info_res, expected)

        # Direct non-AJAX GET renders cleanly via wrapper page
        page_info_res = self.client.get(info_url)
        self.assertEqual(page_info_res.status_code, 200)
        self.assertContains(page_info_res, "Flat 402, Lotus Residency, MG Road")

        # 3. 360 Profile displays View Details, Edit / Update buttons, and Registration Details card
        detail_url = reverse("patients:patient_detail", args=[patient.pk])
        detail_res = self.client.get(detail_url)
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "View Details")
        self.assertContains(detail_res, "Edit / Update")
        self.assertContains(detail_res, "Customer &amp; Registration Details")
        self.assertContains(detail_res, "Flat 402, Lotus Residency, MG Road")
        self.assertContains(detail_res, "anita.verma@example.com")
        self.assertContains(detail_res, "Rajesh Verma")

        # 4. Edit modal preserves ?next= and persists updates cleanly
        edit_get = self.client.get(edit_url, {"next": dir_url}, HTTP_X_MODAL_FORM="1")
        self.assertEqual(edit_get.status_code, 200)
        self.assertContains(edit_get, f'name="next" value="{dir_url}"')

        edit_post = self.client.post(
            edit_url,
            {
                "full_name": "Anita R. Verma",
                "gender": "F",
                "date_of_birth": "1992-05-14",
                "age_years": 34,
                "age_months": 6,
                "phone": "9373453785",
                "alt_phone": "7776824564",
                "email": "anita.updated@example.com",
                "blood_group": "O+",
                "address": "Suite 901, Phoenix Tower, Camp",
                "city": "Nashik",
                "emergency_contact_name": "Sunita Verma",
                "emergency_contact_phone": "+91 77768 24564",
                "family_relation": "Self",
                "next": dir_url,
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(edit_post.status_code, 200)
        self.assertEqual(edit_post.json(), {"ok": True, "redirect": dir_url})

        patient.refresh_from_db()
        self.assertEqual(patient.full_name, "Anita R. Verma")
        self.assertEqual(patient.phone, "9373453785")
        self.assertEqual(patient.alt_phone, "7776824564")
        self.assertEqual(patient.email, "anita.updated@example.com")
        self.assertEqual(patient.blood_group, "O+")
        self.assertEqual(patient.address, "Suite 901, Phoenix Tower, Camp")
        self.assertEqual(patient.city, "Nashik")
        self.assertEqual(patient.emergency_contact_name, "Sunita Verma")
        self.assertEqual(patient.emergency_contact_phone, "+91 77768 24564")
        self.assertEqual(patient.family_relation, "Self")

    def test_branding_logos_favicon_billing_prints_and_reports(self):
        """Developer-panel hospital/unit logos propagate to favicon, software header, login, billing, Rx prints, and reports."""
        import tempfile
        from io import BytesIO
        from django.core.files.uploadedfile import SimpleUploadedFile
        import tempfile
        from django.test import override_settings
        from PIL import Image
        from prescriptions.models import MedicinePrescriptionItem

        def make_png_bytes(color):
            buf = BytesIO()
            Image.new("RGBA", (32, 32), color).save(buf, format="PNG")
            return buf.getvalue()

        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                # 1. Without uploaded logo, /favicon.ico returns SVG fallback
                fav_fallback = self.client.get(reverse("core:favicon"))
                self.assertEqual(fav_fallback.status_code, 200)
                self.assertEqual(fav_fallback["Content-Type"], "image/svg+xml")

                # 2. Upload global Hospital Software Logo from Developer Panel (HospitalSettings)
                self.client.force_login(self.developer)
                hs_post = self.client.post(
                    reverse("core:hospital_settings"),
                    {
                        "hospital_name": "CarePlus Hospital",
                        "short_code": "CP",
                        "tagline": "Dental • Eye • Medical • Opticals",
                        "uhid_prefix": "UH",
                        "logo": SimpleUploadedFile("dev_logo.png", make_png_bytes((40, 55, 92, 255)), content_type="image/png"),
                    },
                )
                self.assertEqual(hs_post.status_code, 302)
                hs = HospitalSettings.get_solo()
                self.assertTrue(bool(hs.logo))
                hs_logo_url = hs.logo.url

                # /favicon.ico now serves the uploaded PNG directly
                fav_uploaded = self.client.get(reverse("core:favicon"))
                self.assertEqual(fav_uploaded.status_code, 200)
                self.assertEqual(fav_uploaded["Content-Type"], "image/png")

                # Login page & authenticated pages render favicon + software logo
                self.client.logout()
                login_res = self.client.get(reverse("accounts:login"))
                self.assertEqual(login_res.status_code, 200)
                self.assertContains(login_res, hs_logo_url)
                self.assertContains(login_res, 'rel="icon"')

                self.client.force_login(self.developer)
                dash_res = self.client.get(reverse("core:dashboard"))
                self.assertContains(dash_res, hs_logo_url)

                # 3. Create patient, invoice, and prescriptions using Dental Unit (with NO custom unit logo -> inherits Hospital Logo)
                patient = Patient.objects.create(full_name="Logo Test Patient", phone="7776824564", age_years=30)
                inv = Invoice.objects.create(
                    billing_unit=self.dental_unit,
                    patient=patient,
                    doctor=self.dentist,
                    created_by=self.cashier,
                )
                rx = MedicinePrescription.objects.create(
                    patient=patient,
                    source_unit=self.dental_unit,
                    prescribed_by=self.dentist,
                )
                MedicinePrescriptionItem.objects.create(
                    prescription=rx,
                    medicine_name="Amoxicillin 500mg",
                    dosage="1 tab",
                    frequency="TID",
                    duration="5 days",
                )
                orx = OpticalPrescription.objects.create(
                    patient=patient,
                    prescribed_by=self.ophthalmologist,
                    od_dist_sph="-1.00",
                )

                # Billing modal, invoice detail, and invoice print inherit Hospital Logo automatically
                inv_modal = self.client.get(reverse("billing:invoice_create"), HTTP_X_MODAL_FORM="1")
                self.assertContains(inv_modal, hs_logo_url)

                inv_detail = self.client.get(reverse("billing:invoice_detail", args=[inv.pk]))
                self.assertContains(inv_detail, hs_logo_url)

                inv_print = self.client.get(reverse("billing:invoice_print", args=[inv.pk]))
                self.assertContains(inv_print, hs_logo_url)
                self.assertContains(inv_print, 'rel="icon"')

                rx_print = self.client.get(reverse("prescriptions:rx_print", args=[rx.pk]))
                self.assertContains(rx_print, hs_logo_url)
                self.assertContains(rx_print, 'rel="icon"')

                orx_print = self.client.get(reverse("prescriptions:optical_rx_print", args=[orx.pk]))
                self.assertContains(orx_print, hs_logo_url)
                self.assertContains(orx_print, 'rel="icon"')

                # 4. Reports overview + Excel (.xlsx with embedded image) + PDF (with embedded logo)
                rpt_res = self.client.get(reverse("reports:overview"))
                self.assertContains(rpt_res, hs_logo_url)

                xlsx_res = self.client.get(reverse("reports:export_excel"))
                self.assertEqual(xlsx_res.status_code, 200)
                from openpyxl import load_workbook

                wb = load_workbook(BytesIO(xlsx_res.content))
                self.assertGreaterEqual(len(wb["Executive Summary"]._images), 1)

                pdf_res = self.client.get(reverse("reports:export_pdf"), {"scope": "tab", "tab": "overview"})
                self.assertEqual(pdf_res.status_code, 200)
                self.assertTrue(pdf_res.content.startswith(b"%PDF"))

                # 5. Custom unit logo override on Dental Unit overrides Hospital Logo in billing printout
                self.dental_unit.logo = SimpleUploadedFile(
                    "dental_unit_logo.png",
                    make_png_bytes((16, 185, 129, 255)),
                    content_type="image/png",
                )
                self.dental_unit.save()
                dental_logo_url = self.dental_unit.logo.url
                inv_print_override = self.client.get(reverse("billing:invoice_print", args=[inv.pk]))
                self.assertContains(inv_print_override, dental_logo_url)
                self.assertContains(inv_print_override, hs_logo_url)  # favicon stays hospital logo

    def test_sqlite_concurrency_hardening_and_invoice_double_bill_guard(self):
        """SQLite WAL/IMMEDIATE options are active, notifications run outside atomic locks, and duplicate order billing returns 422."""
        from unittest.mock import patch
        from django.conf import settings
        from django.db import connection

        opts = settings.DATABASES["default"].get("OPTIONS", {})
        self.assertGreaterEqual(opts.get("timeout", 0), 30)
        self.assertEqual(opts.get("transaction_mode"), "IMMEDIATE")
        self.assertIn("journal_mode=WAL", opts.get("init_command", ""))
        self.assertIn("busy_timeout=30000", opts.get("init_command", ""))

        with connection.cursor() as cur:
            busy_ms = cur.execute("PRAGMA busy_timeout").fetchone()[0]
        self.assertEqual(busy_ms, 30000)

        patient = Patient.objects.create(full_name="Concurrency Patient", phone="7776824564", age_years=29)
        srv = ServiceItem.objects.filter(billing_unit=self.dental_unit).first()
        order = BillableOrder.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            service_item=srv,
            description=srv.name,
            quantity=1,
            unit_price=Decimal("777.00"),
            ordered_by=self.dentist,
        )

        # Ensure invoice_create_view exits its own transaction.atomic() block BEFORE triggering external HTTP notifications
        expected_atomic_depth = len(connection.atomic_blocks)
        observed_depths = []

        def _capture_depth(*args, **kwargs):
            observed_depths.append(len(connection.atomic_blocks))
            return []

        self.client.force_login(self.cashier)
        post_payload = {
            "billing_unit": self.dental_unit.pk,
            "patient": patient.pk,
            "fulfilled_order_ids": [order.pk],
            "item_service_id": [srv.pk],
            "item_description": [srv.name],
            "item_quantity": ["1"],
            "item_price": ["777.00"],
            "item_tax": ["0.00"],
            "discount_amount": "0.00",
            "initial_payment_amount": "777.00",
            "initial_payment_mode": "CASH",
        }
        with patch("notifications.services.trigger_auto_notification", side_effect=_capture_depth):
            first_res = self.client.post(
                reverse("billing:invoice_create") + f"?orders={order.pk}",
                post_payload,
                HTTP_X_MODAL_FORM="1",
            )
            self.assertEqual(first_res.status_code, 200)
            self.assertTrue(first_res.json().get("ok"))
            self.assertEqual(observed_depths, [expected_atomic_depth, expected_atomic_depth])

            # Duplicate submission for already-billed order must fail cleanly with 422 instead of double billing
            second_res = self.client.post(
                reverse("billing:invoice_create") + f"?orders={order.pk}",
                post_payload,
                HTTP_X_MODAL_FORM="1",
            )
            self.assertEqual(second_res.status_code, 422)
            self.assertContains(second_res, "already been billed", status_code=422)

    def test_billing_unit_full_crud_create_view_edit_delete_and_rbac(self):
        """Developer can Create, View Details, Edit/Toggle Active, and safely Delete BillingUnits with dependency guards."""
        self.client.force_login(self.developer)
        units_url = f"{reverse('core:settings')}?tab=units"

        # 1. Settings Hub -> Billing Units tab displays Add Billing Unit button + filters
        hub_res = self.client.get(reverse("core:settings"), {"tab": "units"})
        self.assertEqual(hub_res.status_code, 200)
        self.assertContains(hub_res, "+ Add Billing Unit")
        self.assertContains(hub_res, reverse("core:billing_unit_create"))

        # 2. Duplicate code check returns 422 validation error cleanly
        create_url = reverse("core:billing_unit_create")
        dup_res = self.client.post(
            create_url,
            {
                "code": "dental",
                "name": "Duplicate Dental",
                "billing_title": "DUP DENTAL",
                "invoice_prefix": "DEN",
                "next_invoice_seq": 1,
                "token_prefix": "D",
                "display_order": 5,
                "accent_color": "#28375C",
                "is_active": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(dup_res.status_code, 422)
        self.assertContains(dup_res, "already exists", status_code=422)

        # 3. Create custom BillingUnit ("LAB")
        create_res = self.client.post(
            create_url,
            {
                "code": "lab",
                "name": "Pathology & Diagnostics",
                "billing_title": "CAREPLUS LAB & DIAGNOSTICS",
                "subtitle": "Hematology & Biochemistry Lab",
                "invoice_prefix": "lab",
                "next_invoice_seq": 100,
                "token_prefix": "l",
                "display_order": 6,
                "phone": "7776824564",
                "tax_id": "27LABGST123",
                "accent_color": "#0F766E",
                "footer_notes": "Reports ready within 24 hours.",
                "is_clinical": "",
                "is_billing_active": "on",
                "is_active": "on",
                "next": units_url,
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(create_res.status_code, 200)
        self.assertEqual(create_res.json(), {"ok": True, "redirect": units_url})

        lab_unit = BillingUnit.objects.get(code="LAB")
        self.assertEqual(lab_unit.invoice_prefix, "LAB")
        self.assertEqual(lab_unit.token_prefix, "L")
        self.assertEqual(lab_unit.next_invoice_seq, 100)

        # Search & View Details modal
        search_res = self.client.get(reverse("core:settings"), {"tab": "units", "q": "Pathology"})
        self.assertContains(search_res, "CAREPLUS LAB &amp; DIAGNOSTICS")
        detail_res = self.client.get(reverse("core:billing_unit_detail", args=[lab_unit.pk]), HTTP_X_MODAL_FORM="1")
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "27LABGST123")
        self.assertContains(detail_res, "CAREPLUS LAB &amp; DIAGNOSTICS")

        # 4. Edit & mark inactive -> remains manageable in Settings Hub (ALL / INACTIVE) while code stays immutable
        edit_res = self.client.post(
            reverse("core:billing_unit_edit", args=[lab_unit.pk]),
            {
                "code": "HACKED",
                "name": "Pathology Lab Updated",
                "billing_title": "CAREPLUS PATHOLOGY LAB",
                "invoice_prefix": "PAT",
                "next_invoice_seq": 105,
                "token_prefix": "P",
                "display_order": 7,
                "accent_color": "#28375C",
                "is_clinical": "",
                "is_billing_active": "on",
                "is_active": "",
                "next": units_url,
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(edit_res.status_code, 200)
        lab_unit.refresh_from_db()
        self.assertEqual(lab_unit.code, "LAB")
        self.assertEqual(lab_unit.name, "Pathology Lab Updated")
        self.assertEqual(lab_unit.invoice_prefix, "PAT")
        self.assertFalse(lab_unit.is_active)

        inact_res = self.client.get(reverse("core:settings"), {"tab": "units", "status": "INACTIVE"})
        self.assertContains(inact_res, "Pathology Lab Updated")

        # 5. Linked service blocks delete with warning popup; removing dependency allows clean delete
        srv = ServiceItem.objects.create(
            billing_unit=lab_unit,
            category=ServiceItem.Category.DIAGNOSTIC,
            code="LAB-CBC-01",
            name="Complete Blood Count",
            default_price=Decimal("350.00"),
        )
        del_url = reverse("core:billing_unit_delete", args=[lab_unit.pk])
        blocked_get = self.client.get(del_url, HTTP_X_MODAL_FORM="1")
        self.assertContains(blocked_get, "Cannot Delete Billing Unit")
        self.assertContains(blocked_get, "1 service tariff item(s)")
        blocked_post = self.client.post(del_url, {"next": units_url}, HTTP_X_MODAL_FORM="1")
        self.assertEqual(blocked_post.status_code, 422)
        self.assertTrue(BillingUnit.objects.filter(pk=lab_unit.pk).exists())

        srv.delete()
        ok_get = self.client.get(del_url, HTTP_X_MODAL_FORM="1")
        self.assertContains(ok_get, "Confirm Delete Billing Unit")
        ok_post = self.client.post(del_url, {"next": units_url}, HTTP_X_MODAL_FORM="1")
        self.assertEqual(ok_post.status_code, 200)
        self.assertEqual(ok_post.json(), {"ok": True, "redirect": units_url})
        self.assertFalse(BillingUnit.objects.filter(pk=lab_unit.pk).exists())

        # 6. Cross-unit isolation: dental_admin cannot manage Eye unit
        self.client.force_login(self.dental_admin)
        self.assertEqual(self.client.get(reverse("core:billing_unit_detail", args=[self.eye_unit.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:billing_unit_edit", args=[self.eye_unit.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:billing_unit_delete", args=[self.eye_unit.pk])).status_code, 403)

    def test_quick_walkin_inline_consulting_doctor_quick_add(self):
        """Quick Walk-In Token Consulting Doctor dropdown offers inline '+ Add New Consulting Doctor' modal creation for admin.staff users."""
        import json

        walkin_url = reverse("appointments:quick_walkin")
        staff_create_url = reverse("accounts:staff_create")

        # 1. Reception (without admin.staff) does not receive inline doctor quick-add controls
        self.client.force_login(self.reception)
        rec_resp = self.client.get(walkin_url, HTTP_X_MODAL_FORM="1")
        self.assertEqual(rec_resp.status_code, 200)
        self.assertNotContains(rec_resp, "data-quick-add-url")
        self.assertNotContains(rec_resp, "Consulting Doctor *")

        # 2. Developer (with admin.staff) receives data-quick-add-* attributes on Consulting Doctor
        self.client.force_login(self.developer)
        dev_resp = self.client.get(walkin_url, HTTP_X_MODAL_FORM="1")
        self.assertEqual(dev_resp.status_code, 200)
        self.assertContains(dev_resp, f'data-quick-add-url="{staff_create_url}?inline=1&amp;doctor=1"')
        self.assertContains(dev_resp, 'data-quick-add-label="Add New Consulting Doctor"')
        self.assertContains(dev_resp, 'data-quick-add-unit-selector="#id_billing_unit"')
        self.assertNotContains(dev_resp, "Consulting Doctor *")

        # 3. Opening inline doctor preset modal pre-fills name, doctor flag, and clinical unit
        preset_url = f"{staff_create_url}?inline=1&doctor=1&unit={self.dental_unit.pk}&name=Dr.+Anil+Patel"
        preset_get = self.client.get(preset_url, HTTP_X_MODAL_FORM="1")
        self.assertEqual(preset_get.status_code, 200)
        self.assertContains(preset_get, "Add New Consulting Doctor")
        self.assertContains(preset_get, "Save &amp; Select Doctor")
        self.assertContains(preset_get, 'value="Dr."')
        self.assertContains(preset_get, 'value="Anil Patel"')
        self.assertIn("appointments.is_doctor", preset_get.context["selected_features"])

        # 4. Inline doctor preset rejects submissions lacking appointments.is_doctor
        invalid_post = self.client.post(
            f"{staff_create_url}?inline=1&doctor=1&unit={self.dental_unit.pk}",
            {
                "inline": "1",
                "doctor_preset": "1",
                "preset_unit": str(self.dental_unit.pk),
                "username": "non_doc_user",
                "first_name": "Not",
                "last_name": "Doctor",
                "password": "TestPassword@123",
                "override_role_features": "on",
                "assigned_units": [str(self.dental_unit.pk)],
                "consultation_fee": "0",
                "max_discount_percent": "0",
                "is_active": "on",
                "features": ["patients.view"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(invalid_post.status_code, 422)
        self.assertFalse(User.objects.filter(username="non_doc_user").exists())

        # 5. Valid inline doctor submission returns JSON payload for auto-selection & closes nested modal
        valid_post = self.client.post(
            f"{staff_create_url}?inline=1&doctor=1&unit={self.dental_unit.pk}",
            {
                "inline": "1",
                "doctor_preset": "1",
                "preset_unit": str(self.dental_unit.pk),
                "username": "dr_anil_quick",
                "first_name": "Dr. Anil",
                "last_name": "Patel",
                "password": "TestPassword@123",
                "job_title": "Consulting Doctor",
                "override_role_features": "on",
                "assigned_units": [str(self.dental_unit.pk)],
                "consultation_fee": "500.00",
                "max_discount_percent": "10",
                "is_active": "on",
                "features": [
                    "appointments.is_doctor",
                    "patients.view",
                    "appointments.view",
                    "dental.queue",
                    "dental.clinical",
                ],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(valid_post.status_code, 200)
        payload = valid_post.json()
        new_doc = User.objects.get(username="dr_anil_quick")
        self.assertTrue(new_doc.is_consulting_doctor)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["inline"])
        self.assertEqual(payload["doctor"]["id"], str(new_doc.pk))
        self.assertEqual(payload["doctor"]["unit_ids"], [str(self.dental_unit.pk)])
        self.assertTrue(payload["doctor"]["is_consulting_doctor"])

        # 6. Quick Walk-In Token unit_doctors_json includes the newly created doctor
        walkin_after = self.client.get(walkin_url, HTTP_X_MODAL_FORM="1")
        unit_map = json.loads(walkin_after.context["unit_doctors_json"])
        dental_ids = [str(d["id"]) for d in unit_map.get(str(self.dental_unit.pk), [])]
        self.assertIn(str(new_doc.pk), dental_ids)

    def test_inline_quick_add_enabled_across_key_relational_dropdowns(self):
        """Important relational dropdowns (units, services, roles, doctors, patients) expose selective inline quick-add."""
        patient = Patient.objects.create(full_name="Meera Nair", phone="9373453785", age_years=30)
        apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=timezone.localdate(),
            created_by=self.reception,
        )
        eye_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=timezone.localdate(),
            created_by=self.reception,
        )
        consult = DentalConsultation.objects.create(patient=patient, appointment=apt, dentist=self.dentist)
        plan = DentalTreatmentPlan.objects.create(
            patient=patient,
            consultation=consult,
            procedure_name="Composite Restoration",
            estimated_cost=Decimal("1500.00"),
        )

        # 1. Billing Unit inline creation + ServiceItemForm / Booking / Invoice / Referral wiring
        self.client.force_login(self.developer)
        unit_create_url = reverse("core:billing_unit_create")
        srv_create_url = reverse("billing:service_create")
        role_create_url = reverse("accounts:role_create")
        staff_create_url = reverse("accounts:staff_create")
        patient_create_url = reverse("patients:patient_create")

        unit_inline_get = self.client.get(
            f"{unit_create_url}?inline=1&clinical=1&name=Ortho+Lab",
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(unit_inline_get.status_code, 200)
        self.assertContains(unit_inline_get, "Create &amp; Select Unit")
        self.assertContains(unit_inline_get, 'value="Ortho Lab"')

        # Clinical preset rejects non-clinical inline submission
        bad_unit_post = self.client.post(
            f"{unit_create_url}?inline=1&clinical=1",
            {
                "inline": "1",
                "clinical_preset": "1",
                "code": "BADCLIN",
                "name": "Non Clinical",
                "billing_title": "Non Clinical",
                "invoice_prefix": "BAD",
                "next_invoice_seq": "1",
                "token_prefix": "B",
                "display_order": "99",
                "accent_color": "#28375C",
                "is_billing_active": "on",
                "is_active": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(bad_unit_post.status_code, 422)

        ok_unit_post = self.client.post(
            f"{unit_create_url}?inline=1&clinical=1",
            {
                "inline": "1",
                "clinical_preset": "1",
                "code": "PHYSIO",
                "name": "Physiotherapy Unit",
                "billing_title": "CarePlus Physiotherapy Clinic",
                "invoice_prefix": "PHY",
                "next_invoice_seq": "1",
                "token_prefix": "P",
                "display_order": "12",
                "accent_color": "#28375C",
                "is_clinical": "on",
                "is_billing_active": "on",
                "is_active": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(ok_unit_post.status_code, 200)
        unit_payload = ok_unit_post.json()
        new_unit = BillingUnit.objects.get(code="PHYSIO")
        self.assertTrue(unit_payload["ok"])
        self.assertEqual(unit_payload["record"]["id"], str(new_unit.pk))
        self.assertEqual(unit_payload["record"]["invoice_label"], "CarePlus Physiotherapy Clinic (PHY-)")

        # Service create modal exposes Billing Unit quick-add; inline service create omits nested unit quick-add
        srv_modal = self.client.get(srv_create_url, HTTP_X_MODAL_FORM="1")
        self.assertContains(srv_modal, f'data-quick-add-url="{unit_create_url}?inline=1"')

        srv_inline_get = self.client.get(
            f"{srv_create_url}?inline=1&unit={self.dental_unit.pk}&name=Zirconia+Crown",
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(srv_inline_get.status_code, 200)
        self.assertContains(srv_inline_get, "Save &amp; Select Service")
        self.assertContains(srv_inline_get, 'value="Zirconia Crown"')
        self.assertNotContains(srv_inline_get, f'data-quick-add-url="{unit_create_url}')

        srv_inline_post = self.client.post(
            f"{srv_create_url}?inline=1&unit={self.dental_unit.pk}",
            {
                "inline": "1",
                "preset_unit": str(self.dental_unit.pk),
                "billing_unit": str(self.dental_unit.pk),
                "category": ServiceItem.Category.PROCEDURE,
                "code": "DEN-ZIR-99",
                "name": "Zirconia Crown Premium",
                "default_price": "7500.00",
                "tax_percent": "5.00",
                "is_active": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(srv_inline_post.status_code, 200)
        srv_payload = srv_inline_post.json()
        new_srv = ServiceItem.objects.get(code="DEN-ZIR-99")
        self.assertEqual(srv_payload["record"]["id"], str(new_srv.pk))
        self.assertEqual(srv_payload["record"]["price"], "7500.00")

        # 2. Dynamic Role inline creation & non-nested Staff modal role quick-add
        role_inline_get = self.client.get(f"{role_create_url}?inline=1&name=OPD+Coordinator", HTTP_X_MODAL_FORM="1")
        self.assertEqual(role_inline_get.status_code, 200)
        self.assertContains(role_inline_get, "Save &amp; Select Role")
        self.assertContains(role_inline_get, 'value="OPD Coordinator"')

        role_inline_post = self.client.post(
            f"{role_create_url}?inline=1",
            {
                "inline": "1",
                "name": "OPD Coordinator",
                "description": "Coordinates OPD desk",
                "default_units": [str(self.dental_unit.pk)],
                "is_active": "on",
                "features": ["patients.view", "appointments.view"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(role_inline_post.status_code, 200)
        role_payload = role_inline_post.json()
        new_role = DynamicRole.objects.get(name="OPD Coordinator")
        self.assertEqual(role_payload["record"]["id"], str(new_role.pk))
        self.assertEqual(role_payload["record"]["features"], ["patients.view", "appointments.view"])

        staff_modal = self.client.get(staff_create_url, HTTP_X_MODAL_FORM="1")
        self.assertContains(staff_modal, f'data-quick-add-url="{role_create_url}?inline=1"')
        # Inline staff doctor modal prevents nested-on-nested role creation
        staff_inline_modal = self.client.get(f"{staff_create_url}?inline=1&doctor=1", HTTP_X_MODAL_FORM="1")
        self.assertNotContains(staff_inline_modal, f'data-quick-add-url="{role_create_url}?inline=1"')

        # 3. Booking, Reschedule, Schedules, and Invoice modals wire appropriate relational quick-add controls
        book_resp = self.client.get(reverse("appointments:appointment_book"), HTTP_X_MODAL_FORM="1")
        self.assertContains(book_resp, f'data-quick-add-url="{unit_create_url}?inline=1&amp;clinical=1"')
        self.assertContains(book_resp, f'data-quick-add-url="{staff_create_url}?inline=1&amp;doctor=1"')
        self.assertContains(book_resp, f'data-quick-add-url="{patient_create_url}?inline=1"')

        resched_resp = self.client.get(reverse("appointments:appointment_reschedule", args=[apt.pk]), HTTP_X_MODAL_FORM="1")
        self.assertContains(resched_resp, f'data-quick-add-url="{staff_create_url}?inline=1&amp;doctor=1"')

        sched_resp = self.client.get(reverse("appointments:schedule_list"))
        self.assertContains(sched_resp, f'data-quick-add-url="{staff_create_url}?inline=1&amp;doctor=1"')
        self.assertContains(sched_resp, f'data-quick-add-url="{unit_create_url}?inline=1&amp;clinical=1"')

        inv_resp = self.client.get(reverse("billing:invoice_create"), HTTP_X_MODAL_FORM="1")
        self.assertContains(inv_resp, f'data-quick-add-url="{unit_create_url}?inline=1&amp;billing=1"')
        self.assertContains(inv_resp, f'data-quick-add-url="{staff_create_url}?inline=1&amp;doctor=1"')
        self.assertContains(inv_resp, f'data-quick-add-url="{patient_create_url}"')
        self.assertContains(inv_resp, srv_create_url)

        # 4. Clinical plans (Dental create/detail), Eye surgeries, and Cross-Referrals expose Service / Unit quick-add
        dental_consult_resp = self.client.get(reverse("dental:consult", args=[apt.pk]))
        self.assertContains(dental_consult_resp, f'data-quick-add-url="{srv_create_url}?inline=1&amp;unit={self.dental_unit.pk}"')
        self.assertContains(dental_consult_resp, f'data-quick-add-url="{unit_create_url}?inline=1&amp;clinical=1"')

        plan_detail_resp = self.client.get(reverse("dental:plan_detail", args=[plan.pk]), HTTP_X_MODAL_FORM="1")
        self.assertContains(plan_detail_resp, f'data-quick-add-url="{srv_create_url}?inline=1&amp;unit={self.dental_unit.pk}"')

        eye_exam_resp = self.client.get(reverse("ophthalmology:exam", args=[eye_apt.pk]))
        self.assertContains(eye_exam_resp, f'data-quick-add-url="{srv_create_url}?inline=1&amp;unit={self.eye_unit.pk}"')
        self.assertContains(eye_exam_resp, f'data-quick-add-url="{unit_create_url}?inline=1&amp;clinical=1"')

        # 5. Non-master filter/list pages remain free of unnecessary quick-add popups
        self.assertNotContains(self.client.get(reverse("appointments:appointment_list")), "data-quick-add-url")
        self.assertNotContains(self.client.get(reverse("billing:invoice_list")), "data-quick-add-url")

    def test_phase1_service_autocode_and_standard_catalog_sync(self):
        """Service create auto-suggests code and Settings Sync Standard Catalog & Roles runs idempotently without touching users."""
        import json
        from core.models import AuditLog

        srv_create_url = reverse("billing:service_create")
        sync_url = reverse("core:setup_standard_catalog")

        # Unauthorized users cannot trigger Sync Standard Catalog & Roles
        self.client.force_login(self.reception)
        self.assertEqual(self.client.post(sync_url).status_code, 403)
        self.client.force_login(self.dental_admin)
        self.assertEqual(self.client.post(sync_url).status_code, 403)

        # Service Tariff create pre-fills default billing unit & suggested code
        self.client.force_login(self.developer)
        create_resp = self.client.get(srv_create_url, HTTP_X_MODAL_FORM="1")
        self.assertEqual(create_resp.status_code, 200)
        initial_code = create_resp.context["form"].initial.get("code", "")
        self.assertTrue(initial_code.startswith("DEN-"), f"Expected DEN- prefix, got {initial_code}")
        suggestions = json.loads(create_resp.context["unit_code_suggestions_json"])
        self.assertIn(str(self.eye_unit.pk), suggestions)
        self.assertTrue(suggestions[str(self.eye_unit.pk)].startswith("EYE-"))

        # Remove one standard ServiceItem & one DynamicRole, snapshot reception user, then sync
        reception_pwd_before = self.reception.password
        reception_role_before = self.reception.custom_role_id
        ServiceItem.objects.filter(code="DEN-PRO-02").delete()
        DynamicRole.objects.filter(name="Opticals Staff").delete()

        settings_units = self.client.get(f"{reverse('core:settings')}?tab=units")
        self.assertContains(settings_units, sync_url)

        sync_resp = self.client.post(sync_url)
        self.assertEqual(sync_resp.status_code, 302)
        self.assertTrue(ServiceItem.objects.filter(code="DEN-PRO-02").exists())
        self.assertTrue(DynamicRole.objects.filter(name="Opticals Staff").exists())
        self.assertTrue(AuditLog.objects.filter(action="STANDARD_CATALOG_INITIALIZED").exists())

        self.reception.refresh_from_db()
        self.assertEqual(self.reception.password, reception_pwd_before)
        self.assertEqual(self.reception.custom_role_id, reception_role_before)

        # Repeat POST is strictly idempotent
        srv_count = ServiceItem.objects.count()
        role_count = DynamicRole.objects.count()
        unit_count = BillingUnit.objects.count()
        repeat_resp = self.client.post(sync_url)
        self.assertEqual(repeat_resp.status_code, 302)
        self.assertEqual(ServiceItem.objects.count(), srv_count)
        self.assertEqual(DynamicRole.objects.count(), role_count)
        self.assertEqual(BillingUnit.objects.count(), unit_count)

    def test_phase1_pending_billable_order_edit_and_delete(self):
        """Unbilled pending orders support edit, cross-unit validation, safe removal, and unit isolation."""
        from core.models import AuditLog

        patient = Patient.objects.create(full_name="Suresh Kulkarni", phone="7776824564", age_years=41)
        den_srv_1 = ServiceItem.objects.get(code="DEN-PRO-01")
        den_srv_2 = ServiceItem.objects.get(code="DEN-PRO-02")
        eye_srv = ServiceItem.objects.get(code="EYE-CON-01")

        ord_edit = BillableOrder.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            service_item=den_srv_1,
            description=den_srv_1.name,
            quantity=1,
            unit_price=Decimal("1200.00"),
            tax_percent=Decimal("0.00"),
            ordered_by=self.dentist,
        )
        ord_del = BillableOrder.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            service_item=den_srv_2,
            description=den_srv_2.name,
            quantity=1,
            unit_price=Decimal("1500.00"),
            tax_percent=Decimal("0.00"),
            ordered_by=self.dentist,
        )
        eye_ord = BillableOrder.objects.create(
            patient=patient,
            billing_unit=self.eye_unit,
            service_item=eye_srv,
            description=eye_srv.name,
            quantity=1,
            unit_price=Decimal("400.00"),
            tax_percent=Decimal("0.00"),
            ordered_by=self.ophthalmologist,
        )
        inv = Invoice.objects.create(
            billing_unit=self.dental_unit,
            patient=patient,
            doctor=self.dentist,
            created_by=self.dental_admin,
        )
        ord_billed = BillableOrder.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            service_item=den_srv_1,
            description="Already Billed Item",
            quantity=1,
            unit_price=Decimal("500.00"),
            status=BillableOrder.Status.BILLED,
            invoice=inv,
            ordered_by=self.dentist,
        )

        self.client.force_login(self.dental_admin)
        edit_url = reverse("billing:order_edit", args=[ord_edit.pk])
        del_url = reverse("billing:order_delete", args=[ord_del.pk])

        # Links render in both Pending Orders desk and Patient 360 Ledger
        queue_resp = self.client.get(reverse("billing:pending_orders"))
        self.assertContains(queue_resp, edit_url)
        self.assertContains(queue_resp, del_url)

        p360_resp = self.client.get(reverse("patients:patient_detail", args=[patient.pk]))
        self.assertContains(p360_resp, edit_url)
        self.assertContains(p360_resp, del_url)

        # Edit GET & cross-unit service rejection
        self.assertEqual(self.client.get(edit_url, HTTP_X_MODAL_FORM="1").status_code, 200)
        bad_edit = self.client.post(
            edit_url,
            {
                "service_item": str(eye_srv.pk),
                "description": "Wrong unit item",
                "quantity": "1",
                "unit_price": "400.00",
                "tax_percent": "0.00",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(bad_edit.status_code, 422)

        # Valid Edit POST updates record & logs audit
        ok_edit = self.client.post(
            edit_url,
            {
                "service_item": str(den_srv_2.pk),
                "description": "Composite Tooth Filling (Updated)",
                "quantity": "2",
                "unit_price": "1600.00",
                "tax_percent": "5.00",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(ok_edit.status_code, 200)
        self.assertTrue(ok_edit.json()["ok"])
        ord_edit.refresh_from_db()
        self.assertEqual(ord_edit.service_item_id, den_srv_2.pk)
        self.assertEqual(ord_edit.quantity, 2)
        self.assertEqual(ord_edit.unit_price, Decimal("1600.00"))
        self.assertTrue(AuditLog.objects.filter(action="BILLABLE_ORDER_UPDATED").exists())

        # Remove GET warning modal & POST deletion of unbilled order
        del_get = self.client.get(del_url, HTTP_X_MODAL_FORM="1")
        self.assertEqual(del_get.status_code, 200)
        self.assertContains(del_get, "Confirm Remove Pending Order")
        del_post = self.client.post(del_url, HTTP_X_MODAL_FORM="1")
        self.assertEqual(del_post.status_code, 200)
        self.assertTrue(del_post.json()["ok"])
        self.assertFalse(BillableOrder.objects.filter(pk=ord_del.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="BILLABLE_ORDER_DELETED").exists())

        # Billed order cannot be edited or deleted
        self.assertContains(
            self.client.get(reverse("billing:order_delete", args=[ord_billed.pk]), HTTP_X_MODAL_FORM="1"),
            "Cannot Remove Order",
        )
        self.client.post(reverse("billing:order_delete", args=[ord_billed.pk]), HTTP_X_MODAL_FORM="1")
        self.assertTrue(BillableOrder.objects.filter(pk=ord_billed.pk).exists())
        self.client.post(
            reverse("billing:order_edit", args=[ord_billed.pk]),
            {"description": "Hacked", "quantity": "1", "unit_price": "1.00", "tax_percent": "0"},
            HTTP_X_MODAL_FORM="1",
        )
        ord_billed.refresh_from_db()
        self.assertEqual(ord_billed.description, "Already Billed Item")

        # Cross-unit isolation: dental_admin cannot edit or remove Eye Hospital order
        self.assertEqual(self.client.get(reverse("billing:order_edit", args=[eye_ord.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("billing:order_delete", args=[eye_ord.pk])).status_code, 403)
        self.assertTrue(BillableOrder.objects.filter(pk=eye_ord.pk).exists())

    def test_phase1_styled_app_dialog_replaces_native_popups(self):
        """All templates and modal scripts use AppDialog / data-confirm-message instead of native confirm() or alert()."""
        import re
        from pathlib import Path
        from django.conf import settings

        root = Path(settings.BASE_DIR)
        base_html = (root / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn('id="appDialogModal"', base_html)
        modal_js = (root / "static" / "js" / "form-modal.js").read_text(encoding="utf-8")
        self.assertIn("window.AppDialog", modal_js)

        checked_templates = [
            root / "templates" / "accounts" / "role_list.html",
            root / "templates" / "appointments" / "schedule_list.html",
            root / "templates" / "appointments" / "_detail_modal.html",
            root / "templates" / "billing" / "invoice_detail.html",
            root / "templates" / "billing" / "pending_orders.html",
            root / "templates" / "ophthalmology" / "eye_exam.html",
            root / "templates" / "ophthalmology" / "optometry_form.html",
            root / "templates" / "ophthalmology" / "_optical_rx_modal.html",
        ]
        native_dialog_re = re.compile(r"(?<![.\w])(?:window\.)?(?:confirm|alert)\s*\((?!\s*opts\s*=)")
        self.assertIn("AppDialog.alert(", modal_js)
        self.assertIn("AppDialog.alert(", (root / "templates" / "billing" / "pending_orders.html").read_text(encoding="utf-8"))

        for path in checked_templates:
            text = path.read_text(encoding="utf-8")
            self.assertFalse(native_dialog_re.search(text), f"Native confirm()/alert() still present in {path.name}")

        for scan_dir in (root / "templates", root / "static" / "js"):
            for file_path in scan_dir.rglob("*"):
                if file_path.suffix in {".html", ".js"} and file_path.is_file():
                    text = file_path.read_text(encoding="utf-8")
                    self.assertFalse(
                        native_dialog_re.search(text),
                        f"Native confirm()/alert() found in {file_path.relative_to(root)}",
                    )

    def test_phase2_staff_and_role_crud_guards(self):
        """Staff detail, active toggle, safe delete dependency blockers, and DynamicRole clone flow enforce RBAC & safety."""
        from core.models import AuditLog

        unused_user = User.objects.create_user(
            username="temp_assistant",
            password="TempPassword@123",
            first_name="Temp",
            last_name="Assistant",
            job_title="Desk Assistant",
        )
        unused_user.assigned_units.add(self.dental_unit)

        busy_user = User.objects.create_user(
            username="busy_dentist",
            password="BusyPassword@123",
            first_name="Busy",
            last_name="Dentist",
            job_title="Associate Dentist",
            override_role_features=True,
            granted_features=["patients.view", "appointments.view", "appointments.is_doctor", "dental.clinical"],
        )
        busy_user.assigned_units.add(self.dental_unit)
        p = Patient.objects.create(full_name="Staff Guard Patient", phone="7776824564", age_years=32)
        Appointment.objects.create(
            patient=p,
            billing_unit=self.dental_unit,
            doctor=busy_user,
            appointment_date=timezone.localdate(),
            status=Appointment.Status.BOOKED,
            created_by=self.developer,
        )

        # Unit isolation: dental_admin cannot inspect, toggle, or delete ophthalmologist or developer
        self.client.force_login(self.dental_admin)
        self.assertEqual(self.client.get(reverse("accounts:staff_detail", args=[self.ophthalmologist.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("accounts:staff_toggle", args=[self.ophthalmologist.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("accounts:staff_delete", args=[self.developer.pk])).status_code, 403)

        # Staff detail GET renders role, units & feature badges cleanly
        detail_res = self.client.get(reverse("accounts:staff_detail", args=[unused_user.pk]), HTTP_X_MODAL_FORM="1")
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "Temp Assistant")
        self.assertContains(detail_res, self.dental_unit.name)

        # Staff toggle deactivates and reactivates unused_user; self-deactivation is blocked
        toggle_url = reverse("accounts:staff_toggle", args=[unused_user.pk])
        t1 = self.client.post(toggle_url)
        self.assertEqual(t1.status_code, 302)
        unused_user.refresh_from_db()
        self.assertFalse(unused_user.is_active)
        t2 = self.client.post(toggle_url)
        self.assertEqual(t2.status_code, 302)
        unused_user.refresh_from_db()
        self.assertTrue(unused_user.is_active)
        self.assertTrue(AuditLog.objects.filter(action="STAFF_STATUS_TOGGLED").exists())

        self.client.post(reverse("accounts:staff_toggle", args=[self.dental_admin.pk]))
        self.dental_admin.refresh_from_db()
        self.assertTrue(self.dental_admin.is_active)

        # Staff with linked Appointment cannot be deleted (422 + offers Deactivate option)
        busy_del_url = reverse("accounts:staff_delete", args=[busy_user.pk])
        busy_get = self.client.get(busy_del_url, HTTP_X_MODAL_FORM="1")
        self.assertEqual(busy_get.status_code, 200)
        self.assertContains(busy_get, "Cannot Delete Staff Account")
        self.assertContains(busy_get, reverse("accounts:staff_toggle", args=[busy_user.pk]))
        busy_post = self.client.post(busy_del_url, HTTP_X_MODAL_FORM="1")
        self.assertEqual(busy_post.status_code, 422)
        self.assertTrue(User.objects.filter(pk=busy_user.pk).exists())

        # Unused staff can be safely deleted
        unused_del_url = reverse("accounts:staff_delete", args=[unused_user.pk])
        ok_del = self.client.post(unused_del_url, HTTP_X_MODAL_FORM="1")
        self.assertEqual(ok_del.status_code, 200)
        self.assertTrue(ok_del.json()["ok"])
        self.assertFalse(User.objects.filter(pk=unused_user.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="STAFF_DELETED").exists())

        # Developer protections & DynamicRole Clone
        self.client.force_login(self.developer)
        dev_toggle = self.client.post(reverse("accounts:staff_toggle", args=[self.developer.pk]))
        self.assertEqual(dev_toggle.status_code, 302)
        self.developer.refresh_from_db()
        self.assertTrue(self.developer.is_active)

        # Admin branding check: UI pages show Master Admin / Full Admin / Admin Panel cleanly
        admin_staff_list = self.client.get(reverse("accounts:staff_list"))
        self.assertContains(admin_staff_list, "Full Admin")
        self.assertNotContains(admin_staff_list, "Full Developer")
        admin_detail = self.client.get(reverse("accounts:staff_detail", args=[self.developer.pk]), HTTP_X_MODAL_FORM="1")
        self.assertContains(admin_detail, "Master Admin")
        self.assertContains(admin_detail, "All Units (Admin)")
        self.assertNotContains(admin_detail, "Developer")
        admin_form_get = self.client.get(reverse("accounts:staff_create"), HTTP_X_MODAL_FORM="1")
        self.assertContains(admin_form_get, "Master Admin Access")
        profile_res = self.client.get(reverse("accounts:profile"))
        self.assertContains(profile_res, "All Units (Admin)")
        self.assertNotContains(profile_res, "Developer")

        src_role = DynamicRole.objects.filter(is_active=True).first()
        self.assertIsNotNone(src_role)
        role_list_res = self.client.get(reverse("accounts:role_list"))
        self.assertContains(role_list_res, f"?clone={src_role.pk}")
        clone_res = self.client.get(reverse("accounts:role_create") + f"?clone={src_role.pk}", HTTP_X_MODAL_FORM="1")
        self.assertEqual(clone_res.status_code, 200)
        self.assertContains(clone_res, f"{src_role.name} (Copy)")
        self.assertEqual(set(clone_res.context["selected_features"]), set(src_role.features or []))

    def test_phase2_appointments_schedules_followups_crud(self):
        """Appointment edit/delete, Schedule edit, and Follow-Up edit/delete enforce dependency guards and unit scope."""
        from core.models import AuditLog

        patient = Patient.objects.create(full_name="Appt CRUD Patient", phone="9373453785", age_years=36)
        today = timezone.localdate()

        extra_dentist = User.objects.create_user(
            username="dr_dental_two",
            password="DocPassword@123",
            first_name="Dr. Kavita",
            last_name="Mehta",
            override_role_features=True,
            granted_features=["patients.view", "appointments.view", "appointments.is_doctor", "dental.clinical"],
        )
        extra_dentist.assigned_units.add(self.dental_unit)

        booked_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today + timedelta(days=3),
            slot_time=time(11, 0),
            status=Appointment.Status.BOOKED,
            chief_reason="Tooth sensitivity",
            created_by=self.reception,
        )
        # Reminder log alone should NOT block deleting an erroneous empty BOOKED appointment
        AppointmentReminderLog.objects.create(
            appointment=booked_apt,
            channel=AppointmentReminderLog.Channel.CALL,
            status=AppointmentReminderLog.Status.SENT,
            notes="Confirming visit",
            logged_by=self.reception,
        )

        linked_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today + timedelta(days=4),
            slot_time=time(11, 30),
            status=Appointment.Status.BOOKED,
            created_by=self.reception,
        )
        dental_srv = ServiceItem.objects.filter(billing_unit=self.dental_unit).first()
        BillableOrder.objects.create(
            patient=patient,
            appointment=linked_apt,
            billing_unit=self.dental_unit,
            service_item=dental_srv,
            description=dental_srv.name,
            quantity=1,
            unit_price=Decimal("300.00"),
            ordered_by=self.reception,
        )

        completed_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today - timedelta(days=1),
            slot_time=time(10, 0),
            status=Appointment.Status.COMPLETED,
            created_by=self.reception,
        )
        eye_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=today + timedelta(days=2),
            slot_time=time(12, 0),
            status=Appointment.Status.BOOKED,
            created_by=self.reception,
        )

        self.client.force_login(self.dental_admin)
        # Unit isolation: dental_admin cannot edit or delete Eye appointment
        self.assertEqual(self.client.get(reverse("appointments:appointment_edit", args=[eye_apt.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("appointments:appointment_delete", args=[eye_apt.pk])).status_code, 403)

        # Appointment Edit updates doctor, visit type, chief_reason, notes
        edit_url = reverse("appointments:appointment_edit", args=[booked_apt.pk])
        self.assertEqual(self.client.get(edit_url, HTTP_X_MODAL_FORM="1").status_code, 200)
        # Reject cross-unit Eye doctor on Dental appointment
        bad_doc_edit = self.client.post(
            edit_url,
            {
                "doctor": str(self.ophthalmologist.pk),
                "appointment_type": Appointment.AppointmentType.FOLLOW_UP,
                "source": Appointment.Source.PHONE,
                "chief_reason": "Wrong doc test",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(bad_doc_edit.status_code, 422)

        ok_edit = self.client.post(
            edit_url,
            {
                "doctor": str(extra_dentist.pk),
                "appointment_type": Appointment.AppointmentType.FOLLOW_UP,
                "source": Appointment.Source.WALK_IN,
                "chief_reason": "Updated Sensitivity Check",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(ok_edit.status_code, 200)
        self.assertTrue(ok_edit.json()["ok"])
        booked_apt.refresh_from_db()
        self.assertEqual(booked_apt.doctor_id, extra_dentist.pk)
        self.assertEqual(booked_apt.appointment_type, Appointment.AppointmentType.FOLLOW_UP)
        self.assertEqual(booked_apt.chief_reason, "Updated Sensitivity Check")
        self.assertTrue(AuditLog.objects.filter(action="APPOINTMENT_UPDATED").exists())

        # Closed/completed appointment rejects edit with 422
        closed_edit = self.client.post(
            reverse("appointments:appointment_edit", args=[completed_apt.pk]),
            {
                "doctor": str(self.dentist.pk),
                "appointment_type": Appointment.AppointmentType.NEW_CONSULT,
                "source": Appointment.Source.PHONE,
                "chief_reason": "Should fail",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(closed_edit.status_code, 422)

        # Appointment with linked BillableOrder or COMPLETED status cannot be deleted (422)
        self.assertEqual(
            self.client.post(reverse("appointments:appointment_delete", args=[linked_apt.pk]), HTTP_X_MODAL_FORM="1").status_code,
            422,
        )
        self.assertEqual(
            self.client.post(reverse("appointments:appointment_delete", args=[completed_apt.pk]), HTTP_X_MODAL_FORM="1").status_code,
            422,
        )
        self.assertTrue(Appointment.objects.filter(pk=linked_apt.pk).exists())
        self.assertTrue(Appointment.objects.filter(pk=completed_apt.pk).exists())

        # Empty BOOKED appointment deletes cleanly
        ok_del = self.client.post(reverse("appointments:appointment_delete", args=[booked_apt.pk]), HTTP_X_MODAL_FORM="1")
        self.assertEqual(ok_del.status_code, 200)
        self.assertTrue(ok_del.json()["ok"])
        self.assertFalse(Appointment.objects.filter(pk=booked_apt.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="APPOINTMENT_DELETED").exists())

        # Doctor Schedule Edit & Validation
        sched = DoctorSchedule.objects.create(
            doctor=extra_dentist,
            billing_unit=self.dental_unit,
            weekday=DoctorSchedule.Weekday.SUNDAY,
            start_time=time(17, 0),
            end_time=time(19, 0),
            slot_duration_minutes=15,
            max_walkins=4,
            is_active=True,
        )
        sched_edit_url = reverse("appointments:schedule_edit", args=[sched.pk])
        self.assertEqual(self.client.get(sched_edit_url, HTTP_X_MODAL_FORM="1").status_code, 200)
        bad_sched = self.client.post(
            sched_edit_url,
            {
                "doctor": str(extra_dentist.pk),
                "billing_unit": str(self.dental_unit.pk),
                "weekday": str(DoctorSchedule.Weekday.SUNDAY),
                "start_time": "17:00",
                "end_time": "19:30",
                "slot_duration_minutes": "2",
                "max_walkins": "8",
                "is_active": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(bad_sched.status_code, 422)
        ok_sched = self.client.post(
            sched_edit_url,
            {
                "doctor": str(extra_dentist.pk),
                "billing_unit": str(self.dental_unit.pk),
                "weekday": str(DoctorSchedule.Weekday.SUNDAY),
                "start_time": "17:00",
                "end_time": "20:00",
                "slot_duration_minutes": "20",
                "max_walkins": "10",
                "is_active": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(ok_sched.status_code, 200)
        self.assertTrue(ok_sched.json()["ok"])
        sched.refresh_from_db()
        self.assertEqual(sched.slot_duration_minutes, 20)
        self.assertEqual(sched.max_walkins, 10)
        self.assertTrue(AuditLog.objects.filter(action="SCHEDULE_UPDATED").exists())

        eye_sched = DoctorSchedule.objects.filter(billing_unit=self.eye_unit).first()
        if eye_sched:
            self.assertEqual(self.client.get(reverse("appointments:schedule_edit", args=[eye_sched.pk])).status_code, 403)

        # FollowUp Edit & Delete Guards
        fu_unlinked = FollowUpPlan.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            recommended_date=today + timedelta(days=5),
            purpose="Scaling review",
        )
        fu_linked = FollowUpPlan.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            recommended_date=today + timedelta(days=6),
            purpose="Crown trial",
            status=FollowUpPlan.Status.BOOKED,
            linked_appointment=linked_apt,
        )
        fu_eye = FollowUpPlan.objects.create(
            patient=patient,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            recommended_date=today + timedelta(days=7),
            purpose="IOP recheck",
        )

        self.assertEqual(self.client.get(reverse("appointments:followup_edit", args=[fu_eye.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("appointments:followup_delete", args=[fu_eye.pk])).status_code, 403)

        fu_edit_res = self.client.post(
            reverse("appointments:followup_edit", args=[fu_unlinked.pk]),
            {
                "doctor": str(extra_dentist.pk),
                "recommended_date": (today + timedelta(days=9)).isoformat(),
                "purpose": "Deep Scaling Review (Updated)",
                "notes": "Morning slot preferred",
                "status": FollowUpPlan.Status.PENDING,
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(fu_edit_res.status_code, 200)
        fu_unlinked.refresh_from_db()
        self.assertEqual(fu_unlinked.doctor_id, extra_dentist.pk)
        self.assertEqual(fu_unlinked.purpose, "Deep Scaling Review (Updated)")

        # Linked followup cannot be deleted
        self.client.post(reverse("appointments:followup_delete", args=[fu_linked.pk]))
        self.assertTrue(FollowUpPlan.objects.filter(pk=fu_linked.pk).exists())

        # Unlinked followup deletes cleanly
        self.client.post(reverse("appointments:followup_delete", args=[fu_unlinked.pk]))
        self.assertFalse(FollowUpPlan.objects.filter(pk=fu_unlinked.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="FOLLOWUP_DELETED").exists())

    def test_phase2_unpaid_invoice_edit_and_guards(self):
        """Unpaid zero-payment invoices support item/doctor/discount editing with cap & unit guards; partial/paid lock out."""
        from core.models import AuditLog

        patient = Patient.objects.create(full_name="Invoice Edit Patient", phone="7776824564", age_years=44)
        den_srv_1 = ServiceItem.objects.get(code="DEN-CON-01")
        den_srv_2 = ServiceItem.objects.get(code="DEN-PRO-01")
        eye_srv = ServiceItem.objects.get(code="EYE-CON-01")

        den_inv = Invoice.objects.create(
            billing_unit=self.dental_unit,
            patient=patient,
            doctor=self.dentist,
            created_by=self.cashier,
        )
        InvoiceItem.objects.create(
            invoice=den_inv,
            service_item=den_srv_1,
            description=den_srv_1.name,
            quantity=1,
            unit_price=Decimal("500.00"),
            tax_percent=Decimal("0.00"),
        )
        den_inv.recalculate_totals()

        eye_inv = Invoice.objects.create(
            billing_unit=self.eye_unit,
            patient=patient,
            doctor=self.ophthalmologist,
            created_by=self.cashier,
        )

        # Unit isolation: dental_admin cannot edit Eye invoice
        self.client.force_login(self.dental_admin)
        self.assertEqual(self.client.get(reverse("billing:invoice_edit", args=[eye_inv.pk])).status_code, 403)

        self.client.force_login(self.cashier)
        edit_url = reverse("billing:invoice_edit", args=[den_inv.pk])
        detail_res = self.client.get(reverse("billing:invoice_detail", args=[den_inv.pk]))
        self.assertContains(detail_res, edit_url)
        self.assertEqual(self.client.get(edit_url, HTTP_X_MODAL_FORM="1").status_code, 200)

        # Empty line items -> 422
        empty_res = self.client.post(
            edit_url,
            {
                "doctor": str(self.dentist.pk),
                "discount_amount": "0.00",
                "item_service_id": [""],
                "item_description": ["   "],
                "item_quantity": ["1"],
                "item_price": ["100.00"],
                "item_tax": ["0.00"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(empty_res.status_code, 422)

        # Cross-unit ServiceItem -> 422
        cross_res = self.client.post(
            edit_url,
            {
                "doctor": str(self.dentist.pk),
                "discount_amount": "0.00",
                "item_service_id": [str(eye_srv.pk)],
                "item_description": [eye_srv.name],
                "item_quantity": ["1"],
                "item_price": ["400.00"],
                "item_tax": ["0.00"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(cross_res.status_code, 422)

        # Excessive discount > cashier max_discount_percent (10%) -> 422
        over_disc = self.client.post(
            edit_url,
            {
                "doctor": str(self.dentist.pk),
                "discount_amount": "500.00",
                "item_service_id": [str(den_srv_2.pk)],
                "item_description": [den_srv_2.name],
                "item_quantity": ["1"],
                "item_price": ["1000.00"],
                "item_tax": ["0.00"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(over_disc.status_code, 422)

        # Valid edit replaces lines, applies 10% tax + allowed ₹100 discount, updates net_total & due_amount
        ok_edit = self.client.post(
            edit_url,
            {
                "doctor": str(self.dentist.pk),
                "discount_amount": "100.00",
                "discount_reason": "Senior citizen",
                "notes": "Updated itemized bill",
                "item_service_id": [str(den_srv_2.pk), ""],
                "item_description": ["Ultrasonic Scaling", "Fluoride Gel Application"],
                "item_quantity": ["2", "1"],
                "item_price": ["1000.00", "200.00"],
                "item_tax": ["10.00", "0.00"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(ok_edit.status_code, 200)
        self.assertTrue(ok_edit.json()["ok"])
        den_inv.refresh_from_db()
        # subtotal = 2000 + 200 = 2200, tax = 200, disc = 100 -> net = 2300.00
        self.assertEqual(den_inv.items.count(), 2)
        self.assertEqual(den_inv.subtotal, Decimal("2200.00"))
        self.assertEqual(den_inv.tax_amount, Decimal("200.00"))
        self.assertEqual(den_inv.net_total, Decimal("2300.00"))
        self.assertEqual(den_inv.due_amount, Decimal("2300.00"))
        self.assertTrue(AuditLog.objects.filter(action="INVOICE_UPDATED").exists())

        # Once a payment exists (PARTIAL), invoice is locked against edits
        PaymentTransaction.objects.create(
            invoice=den_inv,
            transaction_type=PaymentTransaction.TransactionType.PAYMENT,
            payment_mode=PaymentTransaction.PaymentMode.CASH,
            amount=Decimal("500.00"),
            received_by=self.cashier,
        )
        den_inv.refresh_from_db()
        self.assertEqual(den_inv.status, Invoice.Status.PARTIAL)

        locked_get = self.client.get(edit_url, HTTP_X_MODAL_FORM="1")
        self.assertContains(locked_get, "Locked Invoice")
        locked_post = self.client.post(
            edit_url,
            {
                "doctor": str(self.dentist.pk),
                "discount_amount": "0.00",
                "item_service_id": [""],
                "item_description": ["Hacked Item"],
                "item_quantity": ["1"],
                "item_price": ["1.00"],
                "item_tax": ["0.00"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(locked_post.status_code, 422)
        den_inv.refresh_from_db()
        self.assertEqual(den_inv.net_total, Decimal("2300.00"))

    def test_phase2_dental_child_records_crud(self):
        """Dental tooth entries, treatment sittings (with status rollback), lab orders (delivered lock), and attachments support CRUD."""
        import tempfile
        from django.core.files.uploadedfile import SimpleUploadedFile
        import tempfile
        from django.test import override_settings
        from core.models import AuditLog
        from dental.models import DentalAttachment

        patient = Patient.objects.create(full_name="Dental CRUD Patient", phone="9373453785", age_years=27)
        today = timezone.localdate()
        den_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today,
            status=Appointment.Status.IN_CONSULT,
            created_by=self.reception,
        )
        consult = DentalConsultation.objects.create(
            patient=patient,
            appointment=den_apt,
            dentist=self.dentist,
            chief_complaint="Molar decay",
        )
        tooth = ToothChartEntry.objects.create(
            patient=patient,
            consultation=consult,
            tooth_number="46",
            surface="Distal",
            condition=ToothChartEntry.Condition.CARIES,
            notes="Initial caries",
            updated_by=self.dentist,
        )
        plan = DentalTreatmentPlan.objects.create(
            patient=patient,
            consultation=consult,
            procedure_name="Root Canal #46",
            tooth_numbers="46",
            estimated_cost=Decimal("4000.00"),
            total_sittings=2,
        )
        s1 = DentalTreatmentSitting.objects.create(
            treatment_plan=plan,
            sitting_number=1,
            sitting_date=today,
            stage_notes="Access opening & BMP",
            performed_by=self.dentist,
            is_completed=True,
        )
        s2 = DentalTreatmentSitting.objects.create(
            treatment_plan=plan,
            sitting_number=2,
            sitting_date=today,
            stage_notes="Obturation complete",
            performed_by=self.dentist,
            is_completed=True,
        )
        plan.refresh_from_db()
        self.assertEqual(plan.completed_sittings, 2)
        self.assertEqual(plan.status, DentalTreatmentPlan.Status.COMPLETED)

        lab_pend = DentalLabOrder.objects.create(
            patient=patient,
            consultation=consult,
            tooth_numbers="46",
            prosthesis_type="Zirconia Crown",
            shade="A2",
            lab_name="Apex Dental Lab",
            status=DentalLabOrder.Status.PENDING,
        )
        lab_deliv = DentalLabOrder.objects.create(
            patient=patient,
            consultation=consult,
            tooth_numbers="36",
            prosthesis_type="PFM Crown",
            shade="A3",
            lab_name="Apex Dental Lab",
            status=DentalLabOrder.Status.DELIVERED,
        )

        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                att = DentalAttachment.objects.create(
                    patient=patient,
                    consultation=consult,
                    attachment_type=DentalAttachment.AttachmentType.IOPA_RVG,
                    title="RVG #46 Pre-Op",
                    file=SimpleUploadedFile("rvg46.png", b"PNGDATA1234", content_type="image/png"),
                    uploaded_by=self.dentist,
                )
                att_storage = att.file.storage
                att_path_name = att.file.name
                self.assertTrue(att_storage.exists(att_path_name))

                # Cross-unit 403 for ophthalmologist
                self.client.force_login(self.ophthalmologist)
                for url in [
                    reverse("dental:tooth_edit", args=[tooth.pk]),
                    reverse("dental:sitting_edit", args=[s2.pk]),
                    reverse("dental:lab_order_edit", args=[lab_pend.pk]),
                    reverse("dental:attachment_edit", args=[att.pk]),
                ]:
                    self.assertEqual(self.client.get(url).status_code, 403)

                # Switch to dentist
                self.client.force_login(self.dentist)

                # Consult & Plan detail modal show edit/delete action links cleanly
                consult_html = self.client.get(reverse("dental:consult", args=[den_apt.pk]))
                self.assertContains(consult_html, reverse("dental:tooth_edit", args=[tooth.pk]))
                self.assertContains(consult_html, reverse("dental:attachment_delete", args=[att.pk]))
                plan_modal_html = self.client.get(reverse("dental:plan_detail", args=[plan.pk]), HTTP_X_MODAL_FORM="1")
                self.assertContains(plan_modal_html, reverse("dental:sitting_edit", args=[s2.pk]))

                # Tooth Edit & Delete
                t_edit = self.client.post(
                    reverse("dental:tooth_edit", args=[tooth.pk]),
                    {
                        "tooth_number": "46",
                        "surface": "MOD",
                        "condition": ToothChartEntry.Condition.RCT,
                        "notes": "Obturation verified",
                    },
                    HTTP_X_MODAL_FORM="1",
                )
                self.assertEqual(t_edit.status_code, 200)
                tooth.refresh_from_db()
                self.assertEqual(tooth.condition, ToothChartEntry.Condition.RCT)

                t_del = self.client.post(reverse("dental:tooth_delete", args=[tooth.pk]), HTTP_X_MODAL_FORM="1")
                self.assertEqual(t_del.status_code, 200)
                self.assertFalse(ToothChartEntry.objects.filter(pk=tooth.pk).exists())

                # Sitting Edit (uncheck is_completed -> rolls COMPLETED back to IN_PROGRESS)
                s_edit = self.client.post(
                    reverse("dental:sitting_edit", args=[s2.pk]),
                    {
                        "sitting_number": "2",
                        "sitting_date": today.isoformat(),
                        "stage_notes": "Obturation postponed",
                    },
                    HTTP_X_MODAL_FORM="1",
                )
                self.assertEqual(s_edit.status_code, 200)
                plan.refresh_from_db()
                self.assertEqual(plan.completed_sittings, 1)
                self.assertEqual(plan.status, DentalTreatmentPlan.Status.IN_PROGRESS)

                # Re-complete s2 then delete s1 -> should recalculate progress cleanly (1 sitting done -> IN_PROGRESS)
                self.client.post(
                    reverse("dental:sitting_edit", args=[s2.pk]),
                    {
                        "sitting_number": "2",
                        "sitting_date": today.isoformat(),
                        "stage_notes": "Obturation complete",
                        "is_completed": "on",
                    },
                    HTTP_X_MODAL_FORM="1",
                )
                plan.refresh_from_db()
                self.assertEqual(plan.status, DentalTreatmentPlan.Status.COMPLETED)

                self.client.post(reverse("dental:sitting_delete", args=[s1.pk]), HTTP_X_MODAL_FORM="1")
                plan.refresh_from_db()
                self.assertEqual(plan.completed_sittings, 1)
                self.assertEqual(plan.status, DentalTreatmentPlan.Status.IN_PROGRESS)

                # Delete last completed sitting s2 -> rolls back to PLANNED (0/2)
                self.client.post(reverse("dental:sitting_delete", args=[s2.pk]), HTTP_X_MODAL_FORM="1")
                plan.refresh_from_db()
                self.assertEqual(plan.completed_sittings, 0)
                self.assertEqual(plan.status, DentalTreatmentPlan.Status.PLANNED)

                # Lab order edit & delete; DELIVERED order blocked with 422
                lab_edit = self.client.post(
                    reverse("dental:lab_order_edit", args=[lab_pend.pk]),
                    {
                        "tooth_numbers": "46",
                        "prosthesis_type": "Monolithic Zirconia Crown",
                        "shade": "B1",
                        "lab_name": "Apex Dental Lab",
                        "status": DentalLabOrder.Status.SENT_TO_LAB,
                        "notes": "Urgent shade match",
                    },
                    HTTP_X_MODAL_FORM="1",
                )
                self.assertEqual(lab_edit.status_code, 200)
                lab_pend.refresh_from_db()
                self.assertEqual(lab_pend.shade, "B1")
                self.assertEqual(lab_pend.status, DentalLabOrder.Status.SENT_TO_LAB)

                self.assertEqual(
                    self.client.post(reverse("dental:lab_order_delete", args=[lab_deliv.pk]), HTTP_X_MODAL_FORM="1").status_code,
                    422,
                )
                self.assertTrue(DentalLabOrder.objects.filter(pk=lab_deliv.pk).exists())
                self.client.post(reverse("dental:lab_order_delete", args=[lab_pend.pk]), HTTP_X_MODAL_FORM="1")
                self.assertFalse(DentalLabOrder.objects.filter(pk=lab_pend.pk).exists())

                # Attachment edit & delete (with post-commit storage removal)
                att_edit = self.client.post(
                    reverse("dental:attachment_edit", args=[att.pk]),
                    {
                        "attachment_type": DentalAttachment.AttachmentType.OPG,
                        "title": "OPG Corrected Title",
                        "notes": "Post-RCT verification",
                    },
                    HTTP_X_MODAL_FORM="1",
                )
                self.assertEqual(att_edit.status_code, 200)
                att.refresh_from_db()
                self.assertEqual(att.title, "OPG Corrected Title")

                with self.captureOnCommitCallbacks(execute=True):
                    att_del = self.client.post(reverse("dental:attachment_delete", args=[att.pk]), HTTP_X_MODAL_FORM="1")
                self.assertEqual(att_del.status_code, 200)
                self.assertFalse(DentalAttachment.objects.filter(pk=att.pk).exists())
                self.assertFalse(att_storage.exists(att_path_name))
                self.assertTrue(AuditLog.objects.filter(action="DENTAL_ATTACHMENT_DELETED").exists())

    def test_phase2_ophthalmology_diagnostic_and_surgery_crud(self):
        """Eye diagnostic reports (with file replace/cleanup) and surgeries (PLANNED/CANCELLED delete, COMPLETED/SCHEDULED block) enforce guards."""
        import tempfile
        from django.core.files.uploadedfile import SimpleUploadedFile
        import tempfile
        from django.test import override_settings
        from core.models import AuditLog

        patient = Patient.objects.create(full_name="Eye CRUD Patient", phone="7776824564", age_years=61)
        today = timezone.localdate()
        eye_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=today,
            status=Appointment.Status.IN_CONSULT,
            created_by=self.reception,
        )
        exam = EyeClinicalExam.objects.create(
            patient=patient,
            appointment=eye_apt,
            ophthalmologist=self.ophthalmologist,
            chief_complaint="Blurred distance vision OD",
            diagnosis="Immature Senile Cataract OD",
        )
        eye_srv = ServiceItem.objects.get(code="EYE-SUR-01")

        sr_planned = EyeSurgeryRecord.objects.create(
            patient=patient,
            eye_exam=exam,
            surgeon=self.ophthalmologist,
            service_item=eye_srv,
            procedure_type=EyeSurgeryRecord.ProcedureType.PHACO,
            procedure_name="Phaco + IOL OD",
            eye_side=EyeDiagnosticReport.EyeSide.OD,
            status=EyeSurgeryRecord.Status.PLANNED,
        )
        sr_scheduled = EyeSurgeryRecord.objects.create(
            patient=patient,
            eye_exam=exam,
            surgeon=self.ophthalmologist,
            procedure_type=EyeSurgeryRecord.ProcedureType.SICS,
            procedure_name="SICS + PCIOL OS",
            eye_side=EyeDiagnosticReport.EyeSide.OS,
            scheduled_date=today + timedelta(days=5),
            status=EyeSurgeryRecord.Status.SCHEDULED,
        )
        sr_completed = EyeSurgeryRecord.objects.create(
            patient=patient,
            eye_exam=exam,
            surgeon=self.ophthalmologist,
            procedure_type=EyeSurgeryRecord.ProcedureType.YAG,
            procedure_name="YAG Capsulotomy",
            eye_side=EyeDiagnosticReport.EyeSide.OD,
            surgery_date=today - timedelta(days=10),
            status=EyeSurgeryRecord.Status.COMPLETED,
        )

        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                diag = EyeDiagnosticReport.objects.create(
                    patient=patient,
                    eye_exam=exam,
                    test_type=EyeDiagnosticReport.TestType.BIOMETRY,
                    eye_side=EyeDiagnosticReport.EyeSide.OD,
                    k1="43.50 D",
                    k2="44.25 D",
                    axial_length="23.40 mm",
                    iol_power="+21.5 D",
                    file=SimpleUploadedFile("biometry_v1.png", b"OLDBIOM1", content_type="image/png"),
                    uploaded_by=self.ophthalmologist,
                )
                storage = diag.file.storage
                old_file_name = diag.file.name

                # Cross-unit 403 for dentist
                self.client.force_login(self.dentist)
                self.assertEqual(self.client.get(reverse("ophthalmology:diagnostic_edit", args=[diag.pk])).status_code, 403)
                self.assertEqual(self.client.post(reverse("ophthalmology:surgery_delete", args=[sr_planned.pk])).status_code, 403)

                # Switch to ophthalmologist
                self.client.force_login(self.ophthalmologist)
                exam_html = self.client.get(reverse("ophthalmology:exam", args=[eye_apt.pk]))
                self.assertContains(exam_html, reverse("ophthalmology:diagnostic_edit", args=[diag.pk]))
                self.assertContains(exam_html, reverse("ophthalmology:surgery_edit", args=[sr_planned.pk]))
                surg_html = self.client.get(reverse("ophthalmology:surgeries"))
                self.assertContains(surg_html, reverse("ophthalmology:surgery_edit", args=[sr_planned.pk]))

                # Diagnostic edit + replacement file deletes old file on commit
                with self.captureOnCommitCallbacks(execute=True):
                    d_edit = self.client.post(
                        reverse("ophthalmology:diagnostic_edit", args=[diag.pk]),
                        {
                            "test_type": EyeDiagnosticReport.TestType.OCT,
                            "eye_side": EyeDiagnosticReport.EyeSide.OD,
                            "k1": "43.75 D",
                            "k2": "44.50 D",
                            "axial_length": "23.45 mm",
                            "iol_power": "+22.0 D",
                            "summary": "Updated optical biometry",
                            "file": SimpleUploadedFile("biometry_v2.png", b"NEWBIOM2", content_type="image/png"),
                        },
                        HTTP_X_MODAL_FORM="1",
                    )
                self.assertEqual(d_edit.status_code, 200)
                diag.refresh_from_db()
                self.assertEqual(diag.iol_power, "+22.0 D")
                self.assertEqual(diag.test_type, EyeDiagnosticReport.TestType.OCT)
                self.assertFalse(storage.exists(old_file_name))
                new_file_name = diag.file.name
                self.assertTrue(storage.exists(new_file_name))

                # Diagnostic delete removes DB row + physical file
                with self.captureOnCommitCallbacks(execute=True):
                    d_del = self.client.post(reverse("ophthalmology:diagnostic_delete", args=[diag.pk]), HTTP_X_MODAL_FORM="1")
                self.assertEqual(d_del.status_code, 200)
                self.assertFalse(EyeDiagnosticReport.objects.filter(pk=diag.pk).exists())
                self.assertFalse(storage.exists(new_file_name))

                # Surgery edit marks COMPLETED and auto-populates surgery_date when blank
                s_edit = self.client.post(
                    reverse("ophthalmology:surgery_edit", args=[sr_planned.pk]),
                    {
                        "service_item": str(eye_srv.pk),
                        "procedure_type": EyeSurgeryRecord.ProcedureType.PHACO,
                        "procedure_name": "Phaco + Foldable AcrySof",
                        "eye_side": EyeDiagnosticReport.EyeSide.OD,
                        "surgeon": str(self.ophthalmologist.pk),
                        "iol_brand_model": "Alcon SN60WF",
                        "iol_power": "+22.0 D",
                        "iol_batch_no": "BATCH-901",
                        "pre_op_fitness_cleared": "on",
                        "consent_signed": "on",
                        "surgery_notes": "Uneventful phaco",
                        "status": EyeSurgeryRecord.Status.COMPLETED,
                    },
                    HTTP_X_MODAL_FORM="1",
                )
                self.assertEqual(s_edit.status_code, 200)
                sr_planned.refresh_from_db()
                self.assertEqual(sr_planned.status, EyeSurgeryRecord.Status.COMPLETED)
                self.assertEqual(sr_planned.surgery_date, today)
                self.assertTrue(AuditLog.objects.filter(action="EYE_SURGERY_UPDATED").exists())

                # SCHEDULED and COMPLETED surgeries cannot be deleted (422)
                self.assertEqual(
                    self.client.post(reverse("ophthalmology:surgery_delete", args=[sr_scheduled.pk]), HTTP_X_MODAL_FORM="1").status_code,
                    422,
                )
                self.assertEqual(
                    self.client.post(reverse("ophthalmology:surgery_delete", args=[sr_completed.pk]), HTTP_X_MODAL_FORM="1").status_code,
                    422,
                )

                # Cancelling sr_scheduled via Edit allows safe delete
                self.client.post(
                    reverse("ophthalmology:surgery_edit", args=[sr_scheduled.pk]),
                    {
                        "procedure_type": EyeSurgeryRecord.ProcedureType.SICS,
                        "procedure_name": "SICS + PCIOL OS",
                        "eye_side": EyeDiagnosticReport.EyeSide.OS,
                        "surgeon": str(self.ophthalmologist.pk),
                        "status": EyeSurgeryRecord.Status.CANCELLED,
                    },
                    HTTP_X_MODAL_FORM="1",
                )
                s_del = self.client.post(reverse("ophthalmology:surgery_delete", args=[sr_scheduled.pk]), HTTP_X_MODAL_FORM="1")
                self.assertEqual(s_del.status_code, 200)
                self.assertFalse(EyeSurgeryRecord.objects.filter(pk=sr_scheduled.pk).exists())
                self.assertTrue(AuditLog.objects.filter(action="EYE_SURGERY_DELETED").exists())

    def test_phase2_patients_allergies_med_rx_and_referrals_crud(self):
        """Empty Patient safe delete, Allergy CRUD with history logs, Medicine Rx CRUD (PENDING-only), and Referral CRUD (PENDING/unbooked-only)."""
        from core.models import AuditLog
        from notifications.models import NotificationLog
        from prescriptions.models import MedicinePrescriptionItem

        self.client.force_login(self.developer)

        # 1. Patient Delete: empty UHID (even with blank PatientMedicalProfile + NotificationLog) deletes cleanly
        empty_pat = Patient.objects.create(full_name="Duplicate Empty Patient", phone="7776824564", age_years=25)
        NotificationLog.objects.create(
            patient=empty_pat,
            recipient_name=empty_pat.full_name,
            recipient_mobile="7776824564",
            message_type="PATIENT_REGISTER",
            message_text="Welcome",
            status="SIMULATED",
        )
        del_empty_url = reverse("patients:patient_delete", args=[empty_pat.pk])
        self.assertContains(self.client.get(del_empty_url, HTTP_X_MODAL_FORM="1"), "Confirm Delete Patient UHID")
        empty_del_res = self.client.post(del_empty_url, HTTP_X_MODAL_FORM="1")
        self.assertEqual(empty_del_res.status_code, 200)
        self.assertFalse(Patient.objects.filter(pk=empty_pat.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="PATIENT_DELETED").exists())

        # Patient with Allergy / Clinical / Billing link cannot be deleted (422)
        active_pat = Patient.objects.create(full_name="Clinical Guard Patient", phone="9373453785", age_years=48)
        allergy = PatientAllergy.objects.create(
            patient=active_pat,
            allergen_name="Sulfa Drugs",
            category=PatientAllergy.Category.DRUG,
            severity=PatientAllergy.Severity.MODERATE,
            reaction_notes="Hives",
            recorded_by=self.dentist,
        )
        blocked_pat_res = self.client.post(
            reverse("patients:patient_delete", args=[active_pat.pk]),
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(blocked_pat_res.status_code, 422)
        self.assertTrue(Patient.objects.filter(pk=active_pat.pk).exists())

        # 2. Allergy Edit & Delete + PatientMedicalHistoryLog audit trail
        self.client.force_login(self.dentist)
        al_edit_url = reverse("patients:allergy_edit", args=[active_pat.pk, allergy.pk])
        al_del_url = reverse("patients:allergy_delete", args=[active_pat.pk, allergy.pk])
        p360 = self.client.get(reverse("patients:patient_detail", args=[active_pat.pk]))
        self.assertContains(p360, al_edit_url)
        self.assertContains(p360, al_del_url)

        al_edit_res = self.client.post(
            al_edit_url,
            {
                "allergen_name": "Sulfamethoxazole",
                "category": PatientAllergy.Category.DRUG,
                "severity": PatientAllergy.Severity.ANAPHYLAXIS,
                "reaction_notes": "Anaphylaxis risk",
                "is_active": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(al_edit_res.status_code, 200)
        allergy.refresh_from_db()
        self.assertEqual(allergy.allergen_name, "Sulfamethoxazole")
        self.assertEqual(allergy.severity, PatientAllergy.Severity.ANAPHYLAXIS)
        self.assertTrue(PatientMedicalHistoryLog.objects.filter(patient=active_pat, section="ALLERGY_UPDATED").exists())

        al_del_res = self.client.post(al_del_url, HTTP_X_MODAL_FORM="1")
        self.assertEqual(al_del_res.status_code, 200)
        self.assertFalse(PatientAllergy.objects.filter(pk=allergy.pk).exists())
        self.assertTrue(PatientMedicalHistoryLog.objects.filter(patient=active_pat, section="ALLERGY_DELETED").exists())

        # 3. Medicine Prescription Edit & Delete (PENDING only + unit isolation)
        den_rx = MedicinePrescription.objects.create(
            patient=active_pat,
            source_unit=self.dental_unit,
            prescribed_by=self.dentist,
            notes="Original note",
        )
        MedicinePrescriptionItem.objects.create(
            prescription=den_rx,
            medicine_name="Amoxicillin",
            dosage="500 mg",
            frequency="1-0-1",
            duration="5 Days",
        )
        disp_rx = MedicinePrescription.objects.create(
            patient=active_pat,
            source_unit=self.dental_unit,
            prescribed_by=self.dentist,
            dispense_status=MedicinePrescription.DispenseStatus.DISPENSED,
            dispensed_by=self.medical,
            dispensed_at=timezone.now(),
        )
        MedicinePrescriptionItem.objects.create(
            prescription=disp_rx,
            medicine_name="Ibuprofen",
            dosage="400 mg",
            frequency="SOS",
            duration="3 Days",
        )

        # Ophthalmologist (Eye unit, no sharing.medical_rx) cannot edit/delete Dental Rx -> 403
        self.client.force_login(self.ophthalmologist)
        self.assertEqual(self.client.get(reverse("prescriptions:med_rx_edit", args=[den_rx.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("prescriptions:med_rx_delete", args=[den_rx.pk])).status_code, 403)

        self.client.force_login(self.dentist)
        rx_edit_url = reverse("prescriptions:med_rx_edit", args=[den_rx.pk])
        # Empty med_name rejected with 422
        bad_rx = self.client.post(
            rx_edit_url,
            {"rx_notes": "Empty test", "med_name": [""], "med_dosage": [""], "med_site": [""], "med_frequency": [""], "med_duration": [""], "med_instructions": [""]},
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(bad_rx.status_code, 422)

        ok_rx = self.client.post(
            rx_edit_url,
            {
                "rx_notes": "Take warm saline rinses",
                "med_name": ["Augmentin Duo", "Ketorol-DT"],
                "med_dosage": ["625 mg", "10 mg"],
                "med_site": ["Oral / Dental", "Oral / Dental"],
                "med_frequency": ["1-0-1", "1-0-1"],
                "med_duration": ["5 Days", "3 Days"],
                "med_instructions": ["After meal", "SOS pain"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(ok_rx.status_code, 200)
        den_rx.refresh_from_db()
        self.assertEqual(den_rx.notes, "Take warm saline rinses")
        self.assertEqual(den_rx.items.count(), 2)
        self.assertTrue(den_rx.items.filter(medicine_name="Augmentin Duo").exists())

        # Dispensed Rx cannot be edited or deleted (422)
        self.assertEqual(
            self.client.post(
                reverse("prescriptions:med_rx_edit", args=[disp_rx.pk]),
                {"rx_notes": "Tamper", "med_name": ["Paracetamol"], "med_dosage": ["500 mg"], "med_site": ["Oral"], "med_frequency": ["SOS"], "med_duration": ["2 Days"], "med_instructions": [""]},
                HTTP_X_MODAL_FORM="1",
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(reverse("prescriptions:med_rx_delete", args=[disp_rx.pk]), HTTP_X_MODAL_FORM="1").status_code,
            422,
        )

        # Pending Rx deletes cleanly
        self.assertEqual(
            self.client.post(reverse("prescriptions:med_rx_delete", args=[den_rx.pk]), HTTP_X_MODAL_FORM="1").status_code,
            200,
        )
        self.assertFalse(MedicinePrescription.objects.filter(pk=den_rx.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="MEDICINE_RX_DELETED").exists())

        # 4. Cross-Referral Edit & Delete (PENDING unbooked only)
        ref_pending = CrossReferral.objects.create(
            patient=active_pat,
            from_unit=self.dental_unit,
            to_unit=self.eye_unit,
            referred_by=self.dentist,
            priority=CrossReferral.Priority.ROUTINE,
            reason="Initial blurred vision note",
        )
        booked_apt = Appointment.objects.create(
            patient=active_pat,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=timezone.localdate(),
            status=Appointment.Status.BOOKED,
            created_by=self.reception,
        )
        ref_booked = CrossReferral.objects.create(
            patient=active_pat,
            from_unit=self.dental_unit,
            to_unit=self.eye_unit,
            referred_by=self.dentist,
            status=CrossReferral.Status.BOOKED,
            booked_appointment=booked_apt,
            reason="Booked eval",
        )

        # Medical staff (non-Dental, non-Eye) cannot touch Dental->Eye referrals -> 403
        self.client.force_login(self.medical)
        self.assertEqual(self.client.get(reverse("prescriptions:referral_edit", args=[ref_pending.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("prescriptions:referral_delete", args=[ref_pending.pk])).status_code, 403)

        self.client.force_login(self.dentist)
        ref_edit_res = self.client.post(
            reverse("prescriptions:referral_edit", args=[ref_pending.pk]),
            {
                "to_unit": str(self.eye_unit.pk),
                "priority": CrossReferral.Priority.URGENT,
                "reason": "Sudden diplopia rule-out",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(ref_edit_res.status_code, 200)
        ref_pending.refresh_from_db()
        self.assertEqual(ref_pending.priority, CrossReferral.Priority.URGENT)
        self.assertEqual(ref_pending.reason, "Sudden diplopia rule-out")

        # Booked referral blocked (422) from edit & delete
        self.assertEqual(
            self.client.post(
                reverse("prescriptions:referral_edit", args=[ref_booked.pk]),
                {"to_unit": str(self.eye_unit.pk), "priority": CrossReferral.Priority.ROUTINE, "reason": "Tamper"},
                HTTP_X_MODAL_FORM="1",
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(reverse("prescriptions:referral_delete", args=[ref_booked.pk]), HTTP_X_MODAL_FORM="1").status_code,
            422,
        )

        # Pending unbooked referral deletes cleanly
        self.assertEqual(
            self.client.post(reverse("prescriptions:referral_delete", args=[ref_pending.pk]), HTTP_X_MODAL_FORM="1").status_code,
            200,
        )
        self.assertFalse(CrossReferral.objects.filter(pk=ref_pending.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="CROSS_REFERRAL_DELETED").exists())

    def test_opd_customizable_charges_invoice_autoload_and_doctor_bill_adjustments(self):
        """OPD fees work without CONSULTATION catalog items, prefill/autoload into invoices, and doctors can adjust bills."""
        import tempfile
        from django.test import override_settings

        # 1. Remove CONSULTATION catalog items to simulate a fresh manual clinic setup with zero consultation tariffs
        ServiceItem.objects.filter(category=ServiceItem.Category.CONSULTATION).delete()

        # Walk-In with custom OPD charge (₹350) works even without CONSULTATION ServiceItem
        self.client.force_login(self.reception)
        walkin_get = self.client.get(reverse("appointments:quick_walkin"), HTTP_X_MODAL_FORM="1")
        self.assertContains(walkin_get, "opdFeeDefaultsData")
        self.assertContains(walkin_get, "Also Create OPD Invoice Right Away")

        w1_res = self.client.post(
            reverse("appointments:quick_walkin"),
            {
                "full_name": "Kavita Deshmukh",
                "phone": "7776824564",
                "gender": "F",
                "age_years": "34",
                "billing_unit": str(self.dental_unit.pk),
                "doctor": str(self.dentist.pk),
                "push_consult_fee": "on",
                "consult_fee": "350.00",
                "consult_description": "Custom Dental OPD Review",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(w1_res.status_code, 200)
        p1 = Patient.objects.get(full_name="Kavita Deshmukh")
        apt1 = Appointment.objects.get(patient=p1)
        opd_ord = BillableOrder.objects.get(appointment=apt1)
        self.assertIsNone(opd_ord.service_item)
        self.assertEqual(opd_ord.unit_price, Decimal("350.00"))
        self.assertEqual(opd_ord.description, "Custom Dental OPD Review")

        # 2. Walk-In with "Also Create OPD Invoice Right Away" creates invoice directly & opens invoice_detail
        w2_res = self.client.post(
            reverse("appointments:quick_walkin"),
            {
                "existing_patient": str(p1.pk),
                "billing_unit": str(self.eye_unit.pk),
                "doctor": str(self.ophthalmologist.pk),
                "push_consult_fee": "on",
                "create_consult_invoice": "1",
                "consult_fee": "450.00",
                "consult_description": "Custom Eye OPD Visit",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(w2_res.status_code, 200)
        eye_inv = Invoice.objects.get(patient=p1, billing_unit=self.eye_unit)
        self.assertEqual(eye_inv.net_total, Decimal("450.00"))
        self.assertIn(f"/billing/{eye_inv.pk}/", w2_res.json()["redirect"])
        self.assertEqual(
            BillableOrder.objects.get(appointment__patient=p1, billing_unit=self.eye_unit).status,
            BillableOrder.Status.BILLED,
        )

        # 3. Dental EMR shows Visit Billing card & Doctor can price custom treatment without catalog service
        doc_no_inv_perm = User.objects.create_user(
            username="karan_emr_doc",
            password="DocPassword@123",
            first_name="Dr. Karan",
            last_name="Joshi",
            override_role_features=True,
            granted_features=[
                "patients.view",
                "appointments.view",
                "appointments.is_doctor",
                "dental.queue",
                "dental.clinical",
                "billing.orders",
                "billing.invoices",
            ],
            consultation_fee=Decimal("0.00"),
            max_discount_percent=Decimal("0.00"),
        )
        doc_no_inv_perm.assigned_units.add(self.dental_unit)

        self.client.force_login(doc_no_inv_perm)
        consult_res = self.client.get(reverse("dental:consult", args=[apt1.pk]))
        self.assertEqual(consult_res.status_code, 200)
        self.assertContains(consult_res, "Custom Dental OPD Review")
        self.assertContains(consult_res, "Add / Customize Visit Charges")

        # Treatment plan WITHOUT catalog service_item still pushes custom estimated_cost when checked
        plan_res = self.client.post(
            reverse("dental:consult", args=[apt1.pk]),
            {
                "action": "add_plan",
                "procedure_name": "Custom Gum Curettage",
                "tooth_numbers": "16, 17",
                "estimated_cost": "750.00",
                "total_sittings": "1",
                "push_to_billing": "on",
            },
        )
        self.assertEqual(plan_res.status_code, 302)
        plan_ord = BillableOrder.objects.get(patient=p1, description__startswith="Custom Gum Curettage")
        self.assertEqual(plan_ord.unit_price, Decimal("750.00"))

        # 4. Opening + New Invoice with ?patient= or ?apt= auto-loads pending OPD & plan charges + API returns them
        api_res = self.client.get(
            reverse("billing:pending_orders_json") + f"?patient={p1.pk}&unit={self.dental_unit.pk}"
        )
        self.assertEqual(api_res.status_code, 200)
        self.assertEqual(len(api_res.json()["orders"]), 2)

        inv_modal_get = self.client.get(
            reverse("billing:invoice_create") + f"?apt={apt1.pk}&patient={p1.pk}&unit={self.dental_unit.pk}",
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(inv_modal_get.status_code, 200)
        self.assertContains(inv_modal_get, "Auto-loaded")
        self.assertContains(inv_modal_get, "Custom Dental OPD Review")
        self.assertContains(inv_modal_get, "Custom Gum Curettage")
        self.assertContains(inv_modal_get, "Send to Billing Counter")

        # Doctor adjusts OPD charge (350 -> 500) & adds emergency dressing via Send to Billing Counter (no duplicate!)
        send_upd = self.client.post(
            reverse("billing:invoice_create"),
            {
                "billing_unit": str(self.dental_unit.pk),
                "patient": str(p1.pk),
                "appointment": str(apt1.pk),
                "submit_action": "send_to_billing",
                "row_order_id": [str(opd_ord.pk), str(plan_ord.pk), ""],
                "item_service_id": ["", "", ""],
                "item_description": ["Custom Dental OPD Review (Revised)", "Custom Gum Curettage", "Emergency Dressing"],
                "item_quantity": ["1", "1", "1"],
                "item_price": ["500.00", "750.00", "200.00"],
                "item_tax": ["0.00", "0.00", "0.00"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(send_upd.status_code, 200)
        opd_ord.refresh_from_db()
        self.assertEqual(opd_ord.unit_price, Decimal("500.00"))
        self.assertEqual(
            BillableOrder.objects.filter(patient=p1, billing_unit=self.dental_unit, status=BillableOrder.Status.PENDING).count(),
            3,
        )

        # 5. Eye Exam allows custom fee on Diagnostics & Surgeries without catalog tariff lookup
        eye_apt = Appointment.objects.get(patient=p1, billing_unit=self.eye_unit)
        self.client.force_login(self.ophthalmologist)
        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                diag_res = self.client.post(
                    reverse("ophthalmology:exam", args=[eye_apt.pk]),
                    {
                        "action": "add_diagnostic",
                        "test_type": "OCT",
                        "eye_side": "OU",
                        "summary": "Custom fee OCT",
                        "billing_fee": "950.00",
                        "push_to_billing": "on",
                    },
                )
                self.assertEqual(diag_res.status_code, 302)
                surg_res = self.client.post(
                    reverse("ophthalmology:exam", args=[eye_apt.pk]),
                    {
                        "action": "add_surgery",
                        "procedure_type": "PHACO",
                        "procedure_name": "Custom Micro-Phaco Package",
                        "eye_side": "OD",
                        "status": EyeSurgeryRecord.Status.PLANNED,
                        "billing_fee": "12500.00",
                        "push_to_billing": "on",
                    },
                )
                self.assertEqual(surg_res.status_code, 302)
        self.assertEqual(
            BillableOrder.objects.get(appointment=eye_apt, description__startswith="OCT Scan").unit_price,
            Decimal("950.00"),
        )
        self.assertEqual(
            BillableOrder.objects.get(appointment=eye_apt, description__startswith="Custom Micro-Phaco").unit_price,
            Decimal("12500.00"),
        )

        # 6. Paid invoice: Cashier stays locked (422), while Consulting Doctor can INCREASE or DECREASE bill cleanly
        self.client.force_login(self.reception)
        paid_inv_res = self.client.post(
            reverse("billing:invoice_create"),
            {
                "billing_unit": str(self.dental_unit.pk),
                "patient": str(p1.pk),
                "appointment": str(apt1.pk),
                "submit_action": "create_invoice",
                "row_order_id": [str(opd_ord.pk)],
                "item_service_id": [""],
                "item_description": ["Dental OPD Fee"],
                "item_quantity": ["1"],
                "item_price": ["500.00"],
                "item_tax": ["0.00"],
                "initial_payment_type": "PAYMENT",
                "initial_payment_mode": "CASH",
                "initial_payment_amount": "500.00",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(paid_inv_res.status_code, 200)
        den_paid_inv = Invoice.objects.get(patient=p1, billing_unit=self.dental_unit)
        self.assertEqual(den_paid_inv.status, Invoice.Status.PAID)
        # Unchecked pending orders (plan_ord & Emergency Dressing) stayed PENDING
        plan_ord.refresh_from_db()
        self.assertEqual(plan_ord.status, BillableOrder.Status.PENDING)

        # Cashier still blocked from editing PAID invoice
        self.client.force_login(self.cashier)
        self.assertEqual(
            self.client.post(
                reverse("billing:invoice_edit", args=[den_paid_inv.pk]),
                {
                    "doctor": str(doc_no_inv_perm.pk),
                    "discount_amount": "0.00",
                    "item_service_id": [""],
                    "item_description": ["Cashier Edit"],
                    "item_quantity": ["1"],
                    "item_price": ["600.00"],
                    "item_tax": ["0.00"],
                },
                HTTP_X_MODAL_FORM="1",
            ).status_code,
            422,
        )

        # Consulting Doctor (even without billing.create_invoice!) can INCREASE paid invoice -> reopens Due Balance
        self.client.force_login(doc_no_inv_perm)
        inc_res = self.client.post(
            reverse("billing:invoice_edit", args=[den_paid_inv.pk]),
            {
                "doctor": str(doc_no_inv_perm.pk),
                "discount_amount": "0.00",
                "item_service_id": ["", ""],
                "item_description": ["Dental OPD Fee", "Doctor Added Scaler Charge"],
                "item_quantity": ["1", "1"],
                "item_price": ["500.00", "400.00"],
                "item_tax": ["0.00", "0.00"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(inc_res.status_code, 200)
        den_paid_inv.refresh_from_db()
        self.assertEqual(den_paid_inv.net_total, Decimal("900.00"))
        self.assertEqual(den_paid_inv.paid_amount, Decimal("500.00"))
        self.assertEqual(den_paid_inv.due_amount, Decimal("400.00"))
        self.assertEqual(den_paid_inv.status, Invoice.Status.PARTIAL)

        # Doctor DECREASES bill below paid amount (500 -> 300) -> calculates overpaid_amount (₹200 Refund Credit Due)
        dec_res = self.client.post(
            reverse("billing:invoice_edit", args=[den_paid_inv.pk]),
            {
                "doctor": str(doc_no_inv_perm.pk),
                "discount_amount": "0.00",
                "item_service_id": [""],
                "item_description": ["Reduced OPD Consultation"],
                "item_quantity": ["1"],
                "item_price": ["300.00"],
                "item_tax": ["0.00"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(dec_res.status_code, 200)
        den_paid_inv.refresh_from_db()
        self.assertEqual(den_paid_inv.net_total, Decimal("300.00"))
        self.assertEqual(den_paid_inv.due_amount, Decimal("0.00"))
        self.assertEqual(den_paid_inv.overpaid_amount, Decimal("200.00"))
        inv_detail = self.client.get(reverse("billing:invoice_detail", args=[den_paid_inv.pk]))
        self.assertContains(inv_detail, "Excess Paid / Refund Credit Due: ₹200.00")

        # Inline Doctor preset pre-checks billing features & 100% discount capacity
        self.client.force_login(self.developer)
        doc_preset_get = self.client.get(
            f"{reverse('accounts:staff_create')}?inline=1&doctor=1&unit={self.dental_unit.pk}",
            HTTP_X_MODAL_FORM="1",
        )
        self.assertContains(doc_preset_get, "100.00")
        self.assertRegex(
            doc_preset_get.content.decode("utf-8"),
            r'value="billing\.create_invoice"\s+checked',
        )

    def test_extra_treatment_operation_multi_invoice_and_cancel_release(self):
        """Patients can have multiple separate extra-treatment/operation invoices, advances, pull-pending edits, and cancel order release."""
        patient = Patient.objects.create(full_name="Suresh Extra Op", phone="9373453785", age_years=45)
        den_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=date.today(),
            status=Appointment.Status.IN_CONSULT,
        )
        den_consult = DentalConsultation.objects.create(
            appointment=den_apt,
            patient=patient,
            dentist=self.dentist,
            diagnosis="Pulpitis #36",
        )
        plan = DentalTreatmentPlan.objects.create(
            patient=patient,
            consultation=den_consult,
            procedure_name="Zirconia Crown Package",
            tooth_numbers="36",
            estimated_cost=Decimal("6500.00"),
            total_sittings=2,
        )
        other_pending = BillableOrder.objects.create(
            patient=patient,
            appointment=den_apt,
            billing_unit=self.dental_unit,
            description="Unrelated X-Ray RVG",
            quantity=1,
            unit_price=Decimal("300.00"),
            ordered_by=self.dentist,
        )

        # 1. Invoice #1: Initial OPD consultation paid in full
        self.client.force_login(self.reception)
        inv1_res = self.client.post(
            reverse("billing:invoice_create"),
            {
                "billing_unit": str(self.dental_unit.pk),
                "patient": str(patient.pk),
                "appointment": str(den_apt.pk),
                "doctor": str(self.dentist.pk),
                "notes": "OPD First Visit",
                "submit_action": "create_invoice",
                "item_service_id": [""],
                "item_description": ["Dental OPD Consultation"],
                "item_quantity": ["1"],
                "item_price": ["200.00"],
                "item_tax": ["0.00"],
                "initial_payment_type": "PAYMENT",
                "initial_payment_mode": "CASH",
                "initial_payment_amount": "200.00",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(inv1_res.status_code, 200)
        inv1 = Invoice.objects.get(patient=patient, billing_unit=self.dental_unit)
        self.assertEqual(inv1.status, Invoice.Status.PAID)

        # Invoice detail exposes + Extra Treatment / New Invoice + notes; print exposes notes
        inv1_detail = self.client.get(reverse("billing:invoice_detail", args=[inv1.pk]))
        self.assertContains(inv1_detail, "+ Extra Treatment / New Invoice")
        self.assertContains(inv1_detail, "OPD First Visit")
        self.assertContains(self.client.get(reverse("billing:invoice_print", args=[inv1.pk])), "OPD First Visit")

        # 2. Opening New Invoice with ?plan=<pk> warns about Invoice #1, pre-fills plan item cleanly, & keeps other pending isolated
        plan_get = self.client.get(
            f"{reverse('billing:invoice_create')}?plan={plan.pk}",
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(plan_get.status_code, 200)
        self.assertContains(plan_get, inv1.invoice_number)
        self.assertContains(plan_get, "Zirconia Crown Package (Teeth: 36)")
        self.assertContains(plan_get, "6500.00")
        self.assertContains(plan_get, "Include Other Pending (1)")

        # Pending orders API returns recent_invoices & recent_appointments too
        api_snap = self.client.get(
            f"{reverse('billing:pending_orders_json')}?patient={patient.pk}&unit={self.dental_unit.pk}"
        ).json()
        self.assertEqual(len(api_snap["recent_invoices"]), 1)
        self.assertEqual(api_snap["recent_invoices"][0]["invoice_number"], inv1.invoice_number)
        self.assertTrue(any(a["id"] == str(den_apt.pk) for a in api_snap["recent_appointments"]))

        # 3. Create 2nd Separate Invoice (Advance installment ₹3000 on ₹6500 Extra Treatment Plan)
        inv2_res = self.client.post(
            reverse("billing:invoice_create"),
            {
                "billing_unit": str(self.dental_unit.pk),
                "patient": str(patient.pk),
                "appointment": str(den_apt.pk),
                "doctor": str(self.dentist.pk),
                "notes": f"Dental Treatment Plan: {plan.procedure_name}",
                "submit_action": "create_invoice",
                "item_service_id": [""],
                "item_description": ["Zirconia Crown Package (Teeth: 36)"],
                "item_quantity": ["1"],
                "item_price": ["6500.00"],
                "item_tax": ["0.00"],
                "initial_payment_type": "ADVANCE",
                "initial_payment_mode": "UPI",
                "initial_payment_amount": "3000.00",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(inv2_res.status_code, 200)
        inv2 = Invoice.objects.filter(patient=patient, billing_unit=self.dental_unit).exclude(pk=inv1.pk).get()
        self.assertEqual(inv2.status, Invoice.Status.PARTIAL)
        self.assertEqual(inv2.paid_amount, Decimal("3000.00"))
        self.assertEqual(inv2.due_amount, Decimal("3500.00"))
        self.assertEqual(den_apt.invoices.count(), 2)

        # Appointment detail shows BOTH invoices directly linked to the appointment
        apt_det = self.client.get(reverse("appointments:appointment_detail", args=[den_apt.pk]), HTTP_X_MODAL_FORM="1")
        self.assertContains(apt_det, inv1.invoice_number)
        self.assertContains(apt_det, inv2.invoice_number)
        self.assertContains(apt_det, "+ Add / New Extra Invoice")

        # 4. Dentist / Reception can pull pending order into editable invoice (or bill separately)
        self.client.force_login(self.dentist)
        edit_pull_res = self.client.post(
            reverse("billing:invoice_edit", args=[inv2.pk]),
            {
                "doctor": str(self.dentist.pk),
                "discount_amount": "0.00",
                "notes": "Crown + Pulled RVG X-Ray",
                "row_order_id": ["", str(other_pending.pk)],
                "item_service_id": ["", ""],
                "item_description": ["Zirconia Crown Package (Teeth: 36)", "Unrelated X-Ray RVG"],
                "item_quantity": ["1", "1"],
                "item_price": ["6500.00", "300.00"],
                "item_tax": ["0.00", "0.00"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(edit_pull_res.status_code, 200)
        other_pending.refresh_from_db()
        inv2.refresh_from_db()
        self.assertEqual(other_pending.status, BillableOrder.Status.BILLED)
        self.assertEqual(other_pending.invoice_id, inv2.pk)
        self.assertEqual(inv2.net_total, Decimal("6800.00"))

        # Cancelling inv2 releases other_pending back to PENDING so nothing gets stranded
        self.client.force_login(self.dental_admin)
        cancel_res = self.client.post(reverse("billing:invoice_cancel", args=[inv2.pk]))
        self.assertEqual(cancel_res.status_code, 302)
        inv2.refresh_from_db()
        other_pending.refresh_from_db()
        self.assertEqual(inv2.status, Invoice.Status.CANCELLED)
        self.assertEqual(other_pending.status, BillableOrder.Status.PENDING)
        self.assertIsNone(other_pending.invoice)

        # 5. Eye Surgery & OT Register supports 1-click + Operation Bill -> ?surgery=<pk>
        eye_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=date.today(),
            status=Appointment.Status.IN_CONSULT,
        )
        eye_exam = EyeClinicalExam.objects.create(
            appointment=eye_apt,
            patient=patient,
            ophthalmologist=self.ophthalmologist,
            diagnosis="Immature Cataract OD",
        )
        eye_srv = ServiceItem.objects.filter(billing_unit=self.eye_unit, category=ServiceItem.Category.SURGERY, is_active=True).first()
        sr = EyeSurgeryRecord.objects.create(
            patient=patient,
            eye_exam=eye_exam,
            surgeon=self.ophthalmologist,
            service_item=eye_srv,
            procedure_type=EyeSurgeryRecord.ProcedureType.PHACO,
            procedure_name="Phaco + Foldable Hydrophobic IOL",
            eye_side=EyeDiagnosticReport.EyeSide.OD,
        )
        self.client.force_login(self.ophthalmologist)
        ot_page = self.client.get(reverse("ophthalmology:surgeries"))
        self.assertContains(ot_page, f"?surgery={sr.pk}")

        self.client.force_login(self.reception)
        surg_inv_get = self.client.get(f"{reverse('billing:invoice_create')}?surgery={sr.pk}", HTTP_X_MODAL_FORM="1")
        self.assertEqual(surg_inv_get.status_code, 200)
        self.assertContains(surg_inv_get, "Phaco + Foldable Hydrophobic IOL (OD)")
        self.assertContains(surg_inv_get, f"Eye Surgery / OT: {sr.procedure_name} ({sr.eye_side})")

        # Patient 360 billing tab shows bulk Bill All link when 2+ orders exist in same unit
        BillableOrder.objects.create(
            patient=patient,
            appointment=den_apt,
            billing_unit=self.dental_unit,
            description="Second Extra Dental Charge",
            quantity=1,
            unit_price=Decimal("400.00"),
            ordered_by=self.dentist,
        )
        p360_billing = self.client.get(f"{reverse('patients:patient_detail', args=[patient.pk])}?tab=tab-billing")
        self.assertContains(p360_billing, "Bill All Dental Hospital (2")

    def test_medicine_catalog_groups_unit_isolation_rbac_and_freetext_rx(self):
        """Unit-scoped Medicine Catalog & Groups, Receptionist/Doctor RBAC permissions, and free-text + group Rx issuing."""
        from django.utils.html import escape
        from prescriptions.models import MedicineGroup, MedicineItem

        # Seeded Dental & Eye medicines/groups exist cleanly
        dental_med = MedicineItem.objects.filter(billing_unit=self.dental_unit, is_active=True).first()
        eye_med = MedicineItem.objects.filter(billing_unit=self.eye_unit, is_active=True).first()
        dental_grp = MedicineGroup.objects.filter(billing_unit=self.dental_unit, is_active=True).first()
        eye_grp = MedicineGroup.objects.filter(billing_unit=self.eye_unit, is_active=True).first()
        self.assertIsNotNone(dental_med)
        self.assertIsNotNone(eye_med)
        self.assertIsNotNone(dental_grp)
        self.assertIsNotNone(eye_grp)

        # 1. Roles & Users UI expose new permissions; Receptionist starts blocked (403) until granted
        self.client.force_login(self.developer)
        role_form_res = self.client.get(reverse("accounts:role_create"), HTTP_X_MODAL_FORM="1")
        self.assertContains(role_form_res, 'value="prescriptions.medicines"')
        self.assertContains(role_form_res, 'value="prescriptions.medicine_groups"')

        self.client.force_login(self.reception)
        self.assertEqual(self.client.get(reverse("prescriptions:medicine_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("prescriptions:medicine_group_list")).status_code, 403)

        # Grant medicine catalog & group permissions specifically to this Receptionist user
        recp_user = User.objects.get(pk=self.reception.pk)
        recp_user.override_role_features = True
        recp_user.granted_features = list(recp_user.active_feature_set()) + [
            "prescriptions.medicines",
            "prescriptions.medicine_groups",
        ]
        recp_user.save(update_fields=["override_role_features", "granted_features"])
        self.client.force_login(recp_user)

        recp_meds = self.client.get(reverse("prescriptions:medicine_list"))
        self.assertEqual(recp_meds.status_code, 200)
        self.assertContains(recp_meds, dental_med.name)
        self.assertContains(recp_meds, eye_med.name)
        self.assertContains(recp_meds, "Medicines Catalog")

        # Receptionist creates a new Eye Medicine & Eye Group (master management works end-to-end)
        create_eye_med = self.client.post(
            f"{reverse('prescriptions:medicine_create')}?inline=1&unit={self.eye_unit.pk}",
            {
                "inline": "1",
                "preset_unit": str(self.eye_unit.pk),
                "billing_unit": str(self.eye_unit.pk),
                "medicine_type": MedicineItem.MedicineType.EYE_DROP,
                "name": "Timolol 0.5% Eye Drops",
                "generic_name": "Timolol Maleate",
                "default_dosage": "1 drop",
                "default_site_or_eye": "Both Eyes (OU)",
                "default_frequency": "BD",
                "default_duration": "1 Month",
                "default_instructions": "Morning and night",
                "is_active": "on",
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(create_eye_med.status_code, 200)
        self.assertEqual(create_eye_med.json()["record"]["name"], "Timolol 0.5% Eye Drops")

        create_eye_grp = self.client.post(
            reverse("prescriptions:medicine_group_create"),
            {
                "billing_unit": str(self.eye_unit.pk),
                "title": "Glaucoma Control Kit",
                "purpose": "IOP Lowering",
                "default_notes": "Monitor IOP after 2 weeks.",
                "is_active": "on",
                "med_item_id": ["", ""],
                "med_name": ["Timolol 0.5% Eye Drops", "Custom Eye Gel Unlisted"],
                "med_dosage": ["1 drop", "Apply thin layer"],
                "med_site": ["Both Eyes (OU)", "Both Eyes (OU)"],
                "med_frequency": ["BD", "HS"],
                "med_duration": ["1 Month", "2 Weeks"],
                "med_instructions": ["Morning and night", "Bedtime"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(create_eye_grp.status_code, 200)
        new_eye_grp = MedicineGroup.objects.get(title="Glaucoma Control Kit", billing_unit=self.eye_unit)
        self.assertEqual(new_eye_grp.items.count(), 2)

        # Toggle & Edit Eye Medicine
        new_eye_med = MedicineItem.objects.get(name="Timolol 0.5% Eye Drops", billing_unit=self.eye_unit)
        self.client.post(reverse("prescriptions:medicine_toggle", args=[new_eye_med.pk]))
        new_eye_med.refresh_from_db()
        self.assertFalse(new_eye_med.is_active)
        self.client.post(reverse("prescriptions:medicine_toggle", args=[new_eye_med.pk]))
        new_eye_med.refresh_from_db()
        self.assertTrue(new_eye_med.is_active)

        # 2. Strict Dental vs Eye Unit Isolation for Doctors
        self.client.force_login(self.dentist)
        den_med_list = self.client.get(reverse("prescriptions:medicine_list"))
        self.assertContains(den_med_list, dental_med.name)
        self.assertNotContains(den_med_list, eye_med.name)
        den_grp_list = self.client.get(reverse("prescriptions:medicine_group_list"))
        self.assertContains(den_grp_list, escape(dental_grp.title))
        self.assertNotContains(den_grp_list, escape(eye_grp.title))
        self.assertEqual(self.client.get(f"{reverse('prescriptions:medicine_list')}?unit=EYE").status_code, 403)
        self.assertEqual(self.client.get(reverse("prescriptions:medicine_edit", args=[eye_med.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("prescriptions:medicine_group_edit", args=[new_eye_grp.pk])).status_code, 403)

        self.client.force_login(self.ophthalmologist)
        eye_med_list = self.client.get(reverse("prescriptions:medicine_list"))
        self.assertContains(eye_med_list, eye_med.name)
        self.assertContains(eye_med_list, "Timolol 0.5% Eye Drops")
        self.assertNotContains(eye_med_list, dental_med.name)

        # 3. Dental EMR Rx Modal has ONLY Dental medicines/groups & allows free-text unlisted medicine submit
        patient = Patient.objects.create(full_name="Meera Rx Combo", phone="7776824564", age_years=33)
        den_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=date.today(),
            status=Appointment.Status.IN_CONSULT,
        )
        self.client.force_login(self.dentist)
        den_consult_get = self.client.get(reverse("dental:consult", args=[den_apt.pk]))
        self.assertContains(den_consult_get, escape(dental_grp.title))
        self.assertNotContains(den_consult_get, escape(eye_grp.title))
        self.assertContains(den_consult_get, "dentalRxMedicinesData")
        self.assertContains(den_consult_get, "dentalMedGroupSelect")

        # Submit Dental Rx combining modified group row + completely unlisted free-text medicine
        den_rx_post = self.client.post(
            reverse("dental:consult", args=[den_apt.pk]),
            {
                "action": "add_med_rx",
                "rx_notes": "Warm saline rinse",
                "med_name": [dental_med.name, "Ketorol DT 10mg Custom Unlisted"],
                "med_dosage": ["500 mg Modified", "1 Tab"],
                "med_frequency": ["1-0-1", "SOS"],
                "med_duration": ["7 Days", "3 Days"],
                "med_instructions": ["After lunch & dinner", "Dissolve in water"],
            },
        )
        self.assertEqual(den_rx_post.status_code, 302)
        den_rx = MedicinePrescription.objects.get(appointment=den_apt)
        den_items = list(den_rx.items.order_by("id"))
        self.assertEqual(len(den_items), 2)
        self.assertEqual(den_items[1].medicine_name, "Ketorol DT 10mg Custom Unlisted")
        self.assertEqual(den_items[1].instructions, "Dissolve in water")

        # Edit Rx modal exposes Dental group selector & saves modifications
        edit_rx_get = self.client.get(reverse("prescriptions:med_rx_edit", args=[den_rx.pk]), HTTP_X_MODAL_FORM="1")
        self.assertEqual(edit_rx_get.status_code, 200)
        self.assertContains(edit_rx_get, "editMedGroupSelect")
        self.assertContains(edit_rx_get, escape(dental_grp.title))
        self.assertNotContains(edit_rx_get, escape(eye_grp.title))

        # 4. Eye Exam Rx Modal has ONLY Eye medicines/groups & preserves custom instructions cleanly
        eye_apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=date.today(),
            status=Appointment.Status.IN_CONSULT,
        )
        self.client.force_login(self.ophthalmologist)
        eye_exam_get = self.client.get(reverse("ophthalmology:exam", args=[eye_apt.pk]))
        self.assertContains(eye_exam_get, "Glaucoma Control Kit")
        self.assertNotContains(eye_exam_get, escape(dental_grp.title))
        self.assertContains(eye_exam_get, "eyeMedGroupSelect")

        eye_rx_post = self.client.post(
            reverse("ophthalmology:exam", args=[eye_apt.pk]),
            {
                "action": "add_med_rx",
                "rx_notes": "Follow glaucoma check",
                "med_name": ["Timolol 0.5% Eye Drops", "Unlisted Eye Balm"],
                "med_dosage": ["1 drop", "Apply thin layer"],
                "med_side": ["Both Eyes (OU)", "Right Eye (OD)"],
                "med_frequency": ["BD", "HS"],
                "med_duration": ["1 Month", "5 Days"],
                "med_instructions": ["Morning and night", "At bedtime"],
            },
        )
        self.assertEqual(eye_rx_post.status_code, 302)
        eye_rx = MedicinePrescription.objects.get(appointment=eye_apt)
        eye_items = list(eye_rx.items.order_by("id"))
        self.assertEqual(len(eye_items), 2)
        self.assertEqual(eye_items[1].medicine_name, "Unlisted Eye Balm")
        self.assertEqual(eye_items[1].instructions, "At bedtime")

        # 4b. Duplicate medicine guard across Group Create/Edit, Rx Edit, and Dental/Eye add_med_rx
        dup_rx_edit = self.client.post(
            reverse("prescriptions:med_rx_edit", args=[eye_rx.pk]),
            {
                "med_name": ["Timolol 0.5% Eye Drops", "timolol 0.5% eye drops"],
                "med_dosage": ["1 drop", "1 drop"],
                "med_site": ["Both Eyes (OU)", "Both Eyes (OU)"],
                "med_frequency": ["BD", "BD"],
                "med_duration": ["1 Month", "1 Month"],
                "med_instructions": ["Morning and night", "Again"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(dup_rx_edit.status_code, 422)
        self.assertContains(dup_rx_edit, "already listed in this prescription", status_code=422)

        dup_eye_rx = self.client.post(
            reverse("ophthalmology:exam", args=[eye_apt.pk]),
            {
                "action": "add_med_rx",
                "rx_notes": "Dedup test",
                "med_name": ["Ofloxacin Eye Drops", "ofloxacin eye drops"],
                "med_dosage": ["1 drop", "1 drop"],
                "med_side": ["Both Eyes (OU)", "Both Eyes (OU)"],
                "med_frequency": ["QID", "QID"],
                "med_duration": ["7 Days", "7 Days"],
                "med_instructions": ["Keep first", "Duplicate ignored"],
            },
        )
        self.assertEqual(dup_eye_rx.status_code, 302)
        dedup_rx = MedicinePrescription.objects.filter(appointment=eye_apt, notes="Dedup test").first()
        self.assertIsNotNone(dedup_rx)
        self.assertEqual(dedup_rx.items.count(), 1)
        self.assertEqual(dedup_rx.items.first().instructions, "Keep first")

        # 5. Catalog JSON API & Duplicate Group Row Guard & Safe Delete checks
        self.assertEqual(
            self.client.get(f"{reverse('prescriptions:medicine_catalog_json')}?unit={self.eye_unit.pk}").status_code,
            200,
        )
        self.client.force_login(recp_user)
        dup_grp_res = self.client.post(
            reverse("prescriptions:medicine_group_create"),
            {
                "billing_unit": str(self.eye_unit.pk),
                "title": "Duplicate Check Kit",
                "purpose": "Validation Test",
                "is_active": "on",
                "med_item_id": ["", ""],
                "med_name": ["Timolol 0.5% Eye Drops", "timolol 0.5% eye drops"],
                "med_dosage": ["1 drop", "1 drop"],
                "med_site": ["Both Eyes (OU)", "Both Eyes (OU)"],
                "med_frequency": ["BD", "BD"],
                "med_duration": ["1 Month", "1 Month"],
                "med_instructions": ["Morning", "Duplicate"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(dup_grp_res.status_code, 422)
        self.assertContains(dup_grp_res, "already added in this group", status_code=422)
        self.assertFalse(MedicineGroup.objects.filter(title="Duplicate Check Kit").exists())

        del_med_res = self.client.post(
            reverse("prescriptions:medicine_delete", args=[new_eye_med.pk]),
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(del_med_res.status_code, 200)
        # Group item preserved its text name cleanly even though catalog MedicineItem was deleted
        new_eye_grp.refresh_from_db()
        self.assertEqual(new_eye_grp.items.count(), 2)
        del_grp_res = self.client.post(
            reverse("prescriptions:medicine_group_delete", args=[new_eye_grp.pk]),
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(del_grp_res.status_code, 200)
        self.assertFalse(MedicineGroup.objects.filter(pk=new_eye_grp.pk).exists())

    def test_global_top_right_toast_notifications_consistent_across_levels(self):
        """All Django messages render consistently inside the fixed top-right toast container across pages and levels."""
        patient = Patient.objects.create(full_name="Toast Rx Patient", phone="7776824564", age_years=29)
        apt = Appointment.objects.create(
            patient=patient,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=date.today(),
            status=Appointment.Status.IN_CONSULT,
        )
        rx = MedicinePrescription.objects.create(
            patient=patient,
            source_unit=self.dental_unit,
            appointment=apt,
            prescribed_by=self.dentist,
        )

        # 1. Success message on medical dispense renders in top-right #appToastContainer (not inline <main>)
        self.client.force_login(self.developer)
        dispense_res = self.client.post(
            reverse("prescriptions:medical_dispense", args=[rx.pk]),
            {"dispense_status": MedicinePrescription.DispenseStatus.DISPENSED},
            follow=True,
        )
        self.assertEqual(dispense_res.status_code, 200)
        self.assertContains(dispense_res, 'id="appToastContainer"')
        self.assertContains(dispense_res, "fixed top-4 right-4")
        self.assertContains(dispense_res, 'data-toast-level="success"')
        self.assertContains(dispense_res, "border-l-emerald-500")
        self.assertContains(dispense_res, f"Prescription {rx.rx_number} marked Dispensed.")
        self.assertContains(dispense_res, "/static/js/toast.js")

        # 2. Error message on blank Dental Rx submit uses the exact same top-right toast container
        err_res = self.client.post(
            reverse("dental:consult", args=[apt.pk]),
            {"action": "add_med_rx", "med_name": [""]},
            follow=True,
        )
        self.assertEqual(err_res.status_code, 200)
        self.assertContains(err_res, 'data-toast-level="error"')
        self.assertContains(err_res, "border-l-rose-500")
        self.assertContains(err_res, "Add at least one medicine name.")

        # 3. Info message on Logout -> Login page renders with the same top-right toast UI
        logout_res = self.client.post(reverse("accounts:logout"), follow=True)
        self.assertEqual(logout_res.status_code, 200)
        self.assertContains(logout_res, 'id="appToastContainer"')
        self.assertContains(logout_res, 'data-toast-level="info"')
        self.assertContains(logout_res, "border-l-sky-500")
        self.assertContains(logout_res, "You have been logged out safely.")

    def test_token_and_booking_opd_catalog_service_selector_and_invoice_sync(self):
        """Walk-in Token & Booking expose dynamic unit-scoped Catalog Service dropdown, apply its fee, and preselect it on Invoice."""
        demo_proc = ServiceItem.objects.create(
            billing_unit=self.dental_unit,
            category=ServiceItem.Category.PROCEDURE,
            code="DEN-DEMO",
            name="Demo Dental Check",
            default_price=Decimal("500.00"),
            tax_percent=Decimal("5.00"),
            is_active=True,
        )
        eye_srv = ServiceItem.objects.filter(billing_unit=self.eye_unit, is_active=True).first()
        self.assertIsNotNone(eye_srv)

        self.client.force_login(self.developer)
        # 1. Both quick_walkin and appointment_book include consult_service dropdown, unit_services map, and quick-add URL
        walkin_get = self.client.get(reverse("appointments:quick_walkin"), HTTP_X_MODAL_FORM="1")
        self.assertEqual(walkin_get.status_code, 200)
        self.assertContains(walkin_get, 'name="consult_service"')
        self.assertContains(walkin_get, "Demo Dental Check")
        self.assertContains(walkin_get, "category=CONSULTATION")

        book_get = self.client.get(reverse("appointments:appointment_book"), HTTP_X_MODAL_FORM="1")
        self.assertEqual(book_get.status_code, 200)
        self.assertContains(book_get, 'name="consult_service"')
        self.assertContains(book_get, "unit_services")

        # Inline quick-add respects ?category=CONSULTATION preset and returns category in JSON
        inline_srv_get = self.client.get(
            f"{reverse('billing:service_create')}?inline=1&unit={self.dental_unit.pk}&category=CONSULTATION",
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(inline_srv_get.status_code, 200)
        self.assertEqual(inline_srv_get.context["form"].initial.get("category"), ServiceItem.Category.CONSULTATION)

        # 2. Cross-unit service selection is rejected cleanly (422)
        cross_res = self.client.post(
            reverse("appointments:quick_walkin"),
            {
                "full_name": "Cross Unit Test",
                "phone": "9373453785",
                "billing_unit": str(self.dental_unit.pk),
                "doctor": str(self.dentist.pk),
                "push_consult_fee": "on",
                "consult_service": str(eye_srv.pk),
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(cross_res.status_code, 422)

        # 3. Issuing walk-in token with selected Catalog Service applies price/service onto BillableOrder & preselects in Invoice
        token_res = self.client.post(
            reverse("appointments:quick_walkin"),
            {
                "full_name": "Token Catalog Patient",
                "phone": "9373453785",
                "gender": "M",
                "age_years": "31",
                "billing_unit": str(self.dental_unit.pk),
                "doctor": str(self.dentist.pk),
                "push_consult_fee": "on",
                "consult_service": str(demo_proc.pk),
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(token_res.status_code, 200)
        self.assertTrue(token_res.json()["ok"])
        pat = Patient.objects.get(full_name="Token Catalog Patient")
        apt = Appointment.objects.get(patient=pat)
        ord_obj = BillableOrder.objects.get(appointment=apt)
        self.assertEqual(ord_obj.service_item, demo_proc)
        self.assertEqual(ord_obj.unit_price, Decimal("500.00"))
        self.assertEqual(ord_obj.tax_percent, Decimal("5.00"))

        inv_get = self.client.get(
            reverse("billing:invoice_create") + f"?apt={apt.pk}&patient={pat.pk}&unit={self.dental_unit.pk}",
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(inv_get.status_code, 200)
        self.assertContains(inv_get, f'<option value="{demo_proc.pk}" selected>{demo_proc.name}</option>')

        # 4. Receptionist (without billing.services, with appointments.book) can still access unit service search JSON
        self.client.force_login(self.reception)
        srv_json = self.client.get(f"{reverse('billing:service_search_json')}?unit={self.dental_unit.pk}")
        self.assertEqual(srv_json.status_code, 200)
        self.assertTrue(any(s["id"] == demo_proc.pk for s in srv_json.json()["services"]))

    def test_consultation_list_cross_date_visibility_and_patients_opd_nav(self):
        """Dedicated Consultation List inside Patients & OPD surfaces all IN_CONSULT & completed visits across all dates without opening 360 profiles."""
        today = timezone.localdate()
        yesterday = today - timedelta(days=1)

        pat_old = Patient.objects.create(full_name="Old Consult Patient", phone="7776824564", age_years=35)
        pat_today = Patient.objects.create(full_name="Today Consult Patient", phone="9373453785", age_years=28)

        apt_prev_open = Appointment.objects.create(
            patient=pat_old,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=yesterday,
            token_number="D-04",
            status=Appointment.Status.IN_CONSULT,
            chief_reason="Severe molar pain",
        )
        DentalConsultation.objects.create(
            appointment=apt_prev_open,
            patient=pat_old,
            dentist=self.dentist,
            chief_complaint="Molar sensitivity",
            diagnosis="Deep Dental Caries #36",
            treatment_notes="RCT Access Opening Started",
        )

        apt_today_open = Appointment.objects.create(
            patient=pat_today,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=today,
            token_number="E-01",
            status=Appointment.Status.IN_CONSULT,
            chief_reason="Blurred vision",
        )

        apt_done = Appointment.objects.create(
            patient=pat_old,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=yesterday,
            token_number="D-01",
            status=Appointment.Status.COMPLETED,
            chief_reason="Routine scaling",
        )

        # 1. Admin / Reception sees BOTH yesterday's and today's IN_CONSULT visits immediately + single sidebar group expanded
        self.client.force_login(self.developer)
        res = self.client.get(reverse("appointments:consultation_list"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Consultation List")
        self.assertContains(res, pat_old.full_name)
        self.assertContains(res, pat_today.full_name)
        self.assertContains(res, "Deep Dental Caries #36")
        self.assertContains(res, "RCT Access Opening Started")
        self.assertContains(res, "Open from Previous Day")
        self.assertNotContains(res, "D-01")  # Completed is excluded on default IN_CONSULT tab
        open_groups = [g["key"] for g in res.context["sidebar_nav"]["groups"] if g["is_active"]]
        self.assertEqual(open_groups, ["patients_opd"])

        # 2. Switching to COMPLETED tab shows completed visits; Unit isolation restricts Dentist to Dental only
        comp_res = self.client.get(f"{reverse('appointments:consultation_list')}?stage=COMPLETED")
        self.assertEqual(comp_res.status_code, 200)
        self.assertContains(comp_res, "D-01")
        self.assertNotContains(comp_res, "D-04")

        self.client.force_login(self.dentist)
        dent_res = self.client.get(reverse("appointments:consultation_list"))
        self.assertEqual(dent_res.status_code, 200)
        self.assertContains(dent_res, pat_old.full_name)
        self.assertNotContains(dent_res, pat_today.full_name)

        # 3. Completing a consultation from the Consultation List redirects cleanly back
        done_res = self.client.post(
            reverse("appointments:appointment_status", args=[apt_prev_open.pk]),
            {"action": "COMPLETE", "next": reverse("appointments:consultation_list")},
        )
        self.assertEqual(done_res.status_code, 302)
        apt_prev_open.refresh_from_db()
        self.assertEqual(apt_prev_open.status, Appointment.Status.COMPLETED)

    def test_seed_demo_data_uses_only_approved_customer_numbers_and_is_idempotent(self):
        """seed_demo_data feeds multi-customer hospital records cleanly using strictly 7776824564 & 9373453785."""
        from django.core.management import call_command
        from dental.models import DentalLabOrder
        from ophthalmology.models import EyeSurgeryRecord
        from prescriptions.models import CrossReferral, MedicinePrescription, OpticalPrescription

        allowed = {"7776824564", "9373453785"}
        call_command("seed_demo_data")

        patients = list(Patient.objects.all())
        self.assertGreaterEqual(len(patients), 14)
        used_phones = set()
        for pat in patients:
            digits = "".join(ch for ch in (pat.phone or "") if ch.isdigit())[-10:]
            self.assertIn(digits, allowed)
            used_phones.add(digits)
            if pat.alt_phone:
                alt_digits = "".join(ch for ch in pat.alt_phone if ch.isdigit())[-10:]
                self.assertIn(alt_digits, allowed)
            if pat.emergency_contact_phone:
                emg_digits = "".join(ch for ch in pat.emergency_contact_phone if ch.isdigit())[-10:]
                self.assertIn(emg_digits, allowed)
        self.assertEqual(used_phones, allowed)

        self.assertGreaterEqual(DentalLabOrder.objects.count(), 4)
        self.assertGreaterEqual(EyeSurgeryRecord.objects.count(), 4)
        self.assertGreaterEqual(MedicinePrescription.objects.count(), 5)
        self.assertGreaterEqual(OpticalPrescription.objects.count(), 4)
        self.assertGreaterEqual(CrossReferral.objects.count(), 2)
        self.assertGreaterEqual(BillableOrder.objects.filter(status=BillableOrder.Status.PENDING).count(), 4)
        self.assertGreaterEqual(Invoice.objects.count(), 9)

        # Idempotent re-run does not duplicate demo patients
        count_before = Patient.objects.count()
        call_command("seed_demo_data")
        self.assertEqual(Patient.objects.count(), count_before)

    def test_phase1_reliability_emr_tokens_billing_and_reports(self):
        """Phase 1 regression: read-only EMR GETs, token sequences, ₹0 paid status, refund delete guard, 422 preservation, reports & Rx notes."""
        from io import BytesIO
        from openpyxl import load_workbook
        from django.test import RequestFactory
        from prescriptions.models import MedicinePrescriptionItem
        from reports.exporters import export_report_excel
        from reports.services import build_hospital_report_data

        today = timezone.localdate()
        tomorrow = today + timedelta(days=1)
        p1 = Patient.objects.create(full_name="Phase1 Audit Patient", phone="7776824564", age_years=30)

        # 1. EMR GET views never auto-create empty records; CALLED -> OPTOMETRY preserves wait timing
        den_apt = Appointment.objects.create(
            patient=p1,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=today,
            status=Appointment.Status.CHECKED_IN,
            token_number="D-901",
        )
        self.client.force_login(self.dentist)
        dc_get = self.client.get(reverse("dental:consult", args=[den_apt.pk]))
        self.assertEqual(dc_get.status_code, 200)
        self.assertEqual(DentalConsultation.objects.filter(appointment=den_apt).count(), 0)

        eye_apt = Appointment.objects.create(
            patient=p1,
            billing_unit=self.eye_unit,
            doctor=self.ophthalmologist,
            appointment_date=today,
            status=Appointment.Status.CALLED,
            token_number="E-901",
            checked_in_at=timezone.now() - timedelta(minutes=12),
        )
        self.client.force_login(self.optometrist)
        opt_get = self.client.get(reverse("ophthalmology:optometry", args=[eye_apt.pk]))
        self.assertEqual(opt_get.status_code, 200)
        eye_apt.refresh_from_db()
        self.assertEqual(eye_apt.status, Appointment.Status.OPTOMETRY)
        self.assertIsNone(eye_apt.wait_minutes)
        self.assertGreaterEqual(eye_apt.live_wait_minutes, 12)
        self.assertEqual(OptometryWorkup.objects.filter(appointment=eye_apt).count(), 0)

        self.client.force_login(self.ophthalmologist)
        eye_get = self.client.get(reverse("ophthalmology:exam", args=[eye_apt.pk]))
        self.assertEqual(eye_get.status_code, 200)
        self.assertEqual(EyeClinicalExam.objects.filter(appointment=eye_apt).count(), 0)

        # Simulate consult start 12m after check-in for report wait-time format check
        Appointment.objects.filter(pk=eye_apt.pk).update(
            consult_started_at=eye_apt.checked_in_at + timedelta(minutes=12)
        )

        # 2. Allocating token for non-today date never overwrites today's unit counter
        BillingUnit.allocate_token_number(self.dental_unit.pk, target_date=today)
        self.dental_unit.refresh_from_db()
        today_seq = self.dental_unit.last_token_seq
        t_tok1 = BillingUnit.allocate_token_number(self.dental_unit.pk, target_date=tomorrow)
        Appointment.objects.create(
            patient=p1,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            appointment_date=tomorrow,
            token_number=t_tok1,
        )
        t_tok2 = BillingUnit.allocate_token_number(self.dental_unit.pk, target_date=tomorrow)
        self.assertNotEqual(t_tok1, t_tok2)
        self.dental_unit.refresh_from_db()
        self.assertEqual(self.dental_unit.last_token_date, today)
        self.assertEqual(self.dental_unit.last_token_seq, today_seq)

        # 3. ₹0.00 invoice computes PAID status and ₹0 due
        zero_inv = Invoice.objects.create(
            patient=p1,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            created_by=self.cashier,
        )
        InvoiceItem.objects.create(
            invoice=zero_inv,
            description="Complimentary Follow-Up",
            quantity=1,
            unit_price=Decimal("0.00"),
            tax_percent=Decimal("0.00"),
        )
        zero_inv.recalculate_totals()
        zero_inv.refresh_from_db()
        self.assertEqual(zero_inv.status, Invoice.Status.PAID)
        self.assertEqual(zero_inv.due_amount, Decimal("0.00"))

        # 4. Transaction delete refund guard + same-day refund net daily_series math
        paid_inv = Invoice.objects.create(
            patient=p1,
            billing_unit=self.dental_unit,
            doctor=self.dentist,
            created_by=self.cashier,
        )
        InvoiceItem.objects.create(
            invoice=paid_inv,
            description="Scaling Procedure",
            quantity=1,
            unit_price=Decimal("1000.00"),
            tax_percent=Decimal("0.00"),
        )
        paid_inv.recalculate_totals()
        tx_pay = PaymentTransaction.objects.create(
            invoice=paid_inv,
            transaction_type=PaymentTransaction.TransactionType.PAYMENT,
            payment_mode=PaymentTransaction.PaymentMode.CASH,
            amount=Decimal("1000.00"),
            received_by=self.cashier,
        )
        tx_ref = PaymentTransaction.objects.create(
            invoice=paid_inv,
            transaction_type=PaymentTransaction.TransactionType.REFUND,
            payment_mode=PaymentTransaction.PaymentMode.CASH,
            amount=Decimal("300.00"),
            received_by=self.cashier,
        )
        PaymentTransaction.objects.filter(pk=tx_pay.pk).update(paid_at=timezone.now() - timedelta(hours=2))
        PaymentTransaction.objects.filter(pk=tx_ref.pk).update(paid_at=timezone.now() - timedelta(hours=1))

        self.client.force_login(self.dental_admin)
        del_pay_res = self.client.post(reverse("billing:transaction_delete", args=[paid_inv.pk, tx_pay.pk]))
        self.assertEqual(del_pay_res.status_code, 302)
        self.assertTrue(PaymentTransaction.objects.filter(pk=tx_pay.pk).exists())
        paid_inv.refresh_from_db()
        self.assertEqual(paid_inv.paid_amount, Decimal("700.00"))

        # 5. Concurrent already-billed order returns 422 and preserves custom row + notes
        already_billed_ord = BillableOrder.objects.create(
            patient=p1,
            billing_unit=self.dental_unit,
            description="Crown Impression",
            quantity=1,
            unit_price=Decimal("1500.00"),
            ordered_by=self.dentist,
            status=BillableOrder.Status.BILLED,
            invoice=paid_inv,
        )
        self.client.force_login(self.cashier)
        err_422 = self.client.post(
            reverse("billing:invoice_create"),
            {
                "billing_unit": str(self.dental_unit.pk),
                "patient": str(p1.pk),
                "doctor": str(self.dentist.pk),
                "notes": "Preserve This Custom Note",
                "submit_action": "create_invoice",
                "row_order_id": [str(already_billed_ord.pk)],
                "item_service_id": [""],
                "item_description": ["Preserve Item Desc"],
                "item_quantity": ["1"],
                "item_price": ["777.00"],
                "item_tax": ["0.00"],
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(err_422.status_code, 422)
        self.assertContains(err_422, "Preserve This Custom Note", status_code=422)
        self.assertContains(err_422, "Preserve Item Desc", status_code=422)
        self.assertContains(err_422, "777.00", status_code=422)

        # 6. Reports daily_series same-day refund net math & Excel Wait Time format
        rf = RequestFactory()
        req = rf.get("/reports/", {"preset": "today"})
        req.user = self.developer
        report_data = build_hospital_report_data(req)
        today_slot = [slot for slot in report_data["daily_series"] if slot["date"] == today]
        self.assertEqual(len(today_slot), 1)
        self.assertEqual(today_slot[0]["collected"], Decimal("700.00"))

        xlsx_res = export_report_excel(req, report_data)
        wb = load_workbook(BytesIO(xlsx_res.content))
        ws_exec = wb["Executive Summary"]
        wait_cell = None
        for row_cells in ws_exec.iter_rows(min_row=5, max_col=2):
            if row_cells[0].value == "Average OPD Wait Time (mins)":
                wait_cell = row_cells[1]
                break
        self.assertIsNotNone(wait_cell)
        self.assertEqual(wait_cell.value, 12.0)
        self.assertEqual(wait_cell.number_format, "0.0")
        self.assertNotIn("₹", wait_cell.number_format)

        # 7. Rx print & Medical queue display item instructions & Rx notes
        rx = MedicinePrescription.objects.create(
            patient=p1,
            source_unit=self.dental_unit,
            prescribed_by=self.dentist,
            notes="Avoid cold water for 24h",
        )
        MedicinePrescriptionItem.objects.create(
            prescription=rx,
            medicine_name="Amoxicillin",
            dosage="500 mg",
            site_or_eye="Oral",
            frequency="1-0-1",
            duration="5 Days",
            instructions="After breakfast",
        )
        self.client.force_login(self.medical)
        mq = self.client.get(reverse("prescriptions:medical_queue"))
        self.assertContains(mq, "After breakfast")
        self.assertContains(mq, "Avoid cold water for 24h")
        rxp = self.client.get(reverse("prescriptions:rx_print", args=[rx.pk]))
        self.assertContains(rxp, "After breakfast")
        self.assertContains(rxp, "Avoid cold water for 24h")

