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
        cls.dental_unit = BillingUnit.objects.get(code=BillingUnit.Code.DENTAL)
        cls.eye_unit = BillingUnit.objects.get(code=BillingUnit.Code.EYE)
        cls.medical_unit = BillingUnit.objects.get(code=BillingUnit.Code.MEDICAL)
        cls.optical_unit = BillingUnit.objects.get(code=BillingUnit.Code.OPTICAL)

        cls.developer = User.objects.get(username="developer")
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
        patient = Patient.objects.create(full_name="Aarav Sharma", phone="9876543210", age_years=34)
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
        patient = Patient.objects.create(full_name="Riya Kulkarni", phone="9777666555", age_years=26)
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
            {"full_name": "Meera Joshi", "gender": "F", "age_years": 45, "phone": "9998887770"},
            follow=True,
        )
        self.assertEqual(res.status_code, 200)
        p1 = Patient.objects.get(phone="9998887770")

        # Registering another family member with the same mobile succeeds directly in 1 step
        res_family = self.client.post(
            reverse("patients:patient_create"),
            {"full_name": "Meera Child", "gender": "F", "age_years": 12, "phone": "9998887770"},
            follow=True,
        )
        self.assertEqual(res_family.status_code, 200)
        self.assertEqual(Patient.objects.filter(phone="9998887770").count(), 2)
        p2 = Patient.objects.get(phone="9998887770", full_name="Meera Child")
        self.assertNotEqual(p1.uhid, p2.uhid)

        # Searching by shared phone returns all family members; searching phone + name narrows cleanly
        search_phone = self.client.get(reverse("patients:patient_search_json") + "?q=9998887770").json()
        self.assertEqual(len(search_phone["results"]), 2)
        search_combo = self.client.get(reverse("patients:patient_search_json") + "?q=9998887770+Child").json()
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

        directory = self.client.get(reverse("patients:patient_list") + "?q=9998887770")
        self.assertContains(directory, f'data-row-href="{detail_url}"')
        self.assertContains(directory, "2 on same mobile")

    def test_appointments_slots_blockouts_reschedule_and_followups(self):
        """Doctor blockouts hide slots, reschedule preserves chain, and followups convert cleanly."""
        patient = Patient.objects.create(full_name="Kabir Rao", phone="9111222333", age_years=29)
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
        patient = Patient.objects.create(full_name="Sunita Verma", phone="9000111222", age_years=58)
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
            {"full_name": "Modal Test Patient", "gender": "M", "age_years": 30, "phone": "9888777666"},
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
                "phone": "+91 90000 55555",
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
        new_patient = Patient.objects.create(full_name="Tenant Test Patient", phone="9666555444", age_years=22)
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
        patient = Patient.objects.create(full_name="Unit Scope Patient", phone="9123456780", age_years=40)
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
        self.assertNotContains(staff_list, self.developer.username)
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
        patient = Patient.objects.create(full_name="Clarity Test Patient", phone="9555444333", age_years=35)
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
                "phone": "9444333222",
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

        pat = Patient.objects.get(phone="9444333222")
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
        self.assertEqual(Patient.objects.filter(phone="9444333222").count(), 1)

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
            phone="9333444555",
            age_years=48,
            city="Nashik",
            emergency_contact_name="Rohan Joshi",
            emergency_contact_phone="9333444000",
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
        patient = Patient.objects.create(full_name="Ananya Deshmukh", phone="9222111000", age_years=32)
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
        self.assertTrue(modal_res.context["form"].fields["age_years"].widget.attrs.get("readonly"))
        self.assertTrue(modal_res.context["form"].fields["age_months"].widget.attrs.get("readonly"))

        today = timezone.localdate()
        future_res = self.client.post(
            reverse("patients:patient_create"),
            {
                "full_name": "Future Test",
                "gender": "M",
                "phone": "9000001111",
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
                "phone": "9000002222",
                "date_of_birth": sample_dob.isoformat(),
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(ok_res.status_code, 200)
        self.assertTrue(ok_res.json()["ok"])
        created = Patient.objects.get(phone="9000002222")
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
                "phone": "9000003333",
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
                "phone": "9000003333",
                "age_years": 31,
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(shared_inline.status_code, 200)
        shared_payload = shared_inline.json()
        self.assertTrue(shared_payload["ok"])
        self.assertEqual(shared_payload["patient"]["name"], "Sunita Verma")
        self.assertEqual(Patient.objects.filter(phone="9000003333").count(), 2)
        self.assertIn("9000003333", shared_payload["patient"]["option_label"])

    def test_tooth_chart_entry_persists_prefills_and_renders_summary(self):
        """Tagging adult/pediatric teeth persists records, updates cleanly in-visit, and prefills modal data."""
        patient = Patient.objects.create(full_name="Kabir Dental", phone="9000004444", age_years=10)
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
        patient = Patient.objects.create(full_name="Suresh Billing", phone="9000005555", age_years=30)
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
        patient = Patient.objects.create(full_name="Dashboard Billing Patient", phone="9000006666", age_years=40)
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
        patient = Patient.objects.create(full_name="Tariff Guard Patient", phone="9000007777", age_years=28)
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
        patient = Patient.objects.create(full_name="Sandip Billing Flow", phone="9000008888", age_years=25)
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
        patient = Patient.objects.create(full_name="Kabir Opticals", phone="9000009999", age_years=29)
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
        p_in = Patient.objects.create(full_name="Queue Consult Patient", phone="9000011101", age_years=30)
        p_wait = Patient.objects.create(full_name="Queue Waiting Patient", phone="9000011102", age_years=31)
        p_done = Patient.objects.create(full_name="Queue Done Patient", phone="9000011103", age_years=32)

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
        patient = Patient.objects.create(full_name="Plan Details Patient", phone="9000012222", age_years=35)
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
            phone="9000099999",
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
            phone="9822001122",
            alt_phone="9822001133",
            email="anita.verma@example.com",
            blood_group="B+",
            address="Flat 402, Lotus Residency, MG Road",
            city="Pune",
            emergency_contact_name="Rajesh Verma",
            emergency_contact_phone="9822001199",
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
            "9822001122",
            "9822001133",
            "anita.verma@example.com",
            "Flat 402, Lotus Residency, MG Road",
            "Pune",
            "14 May 1992",
            "B+",
            "Rajesh Verma",
            "9822001199",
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
                "phone": "9822009900",
                "alt_phone": "9822009911",
                "email": "anita.updated@example.com",
                "blood_group": "O+",
                "address": "Suite 901, Phoenix Tower, Camp",
                "city": "Nashik",
                "emergency_contact_name": "Sunita Verma",
                "emergency_contact_phone": "9822009922",
                "family_relation": "Self",
                "next": dir_url,
            },
            HTTP_X_MODAL_FORM="1",
        )
        self.assertEqual(edit_post.status_code, 200)
        self.assertEqual(edit_post.json(), {"ok": True, "redirect": dir_url})

        patient.refresh_from_db()
        self.assertEqual(patient.full_name, "Anita R. Verma")
        self.assertEqual(patient.phone, "9822009900")
        self.assertEqual(patient.alt_phone, "9822009911")
        self.assertEqual(patient.email, "anita.updated@example.com")
        self.assertEqual(patient.blood_group, "O+")
        self.assertEqual(patient.address, "Suite 901, Phoenix Tower, Camp")
        self.assertEqual(patient.city, "Nashik")
        self.assertEqual(patient.emergency_contact_name, "Sunita Verma")
        self.assertEqual(patient.emergency_contact_phone, "9822009922")
        self.assertEqual(patient.family_relation, "Self")

    def test_branding_logos_favicon_billing_prints_and_reports(self):
        """Developer-panel hospital/unit logos propagate to favicon, software header, login, billing, Rx prints, and reports."""
        import tempfile
        from io import BytesIO
        from django.core.files.uploadedfile import SimpleUploadedFile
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
                patient = Patient.objects.create(full_name="Logo Test Patient", phone="9000112233", age_years=30)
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


