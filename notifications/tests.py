import json
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import DynamicRole
from appointments.models import Appointment, AppointmentReminderLog, FollowUpPlan
from billing.models import Invoice, PaymentTransaction
from core.models import BillingUnit, HospitalSettings
from patients.models import Patient
from prescriptions.models import MedicinePrescription, OpticalPrescription
from .bridge_client import format_whatsapp_number
from .models import MessageTemplate, NotificationLog, WhatsAppConfig
from .services import build_event_payload, dispatch_whatsapp_message, trigger_auto_notification

User = get_user_model()


class _FakeUrlopenResponse:
    def __init__(self, status=200, payload=None, raw_bytes=None):
        self.status = status
        if raw_bytes is not None:
            self._data = raw_bytes
        else:
            self._data = json.dumps(payload or {'success': True}).encode('utf-8')

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class WhatsAppBridgeAndMessagingTests(TestCase):
    def setUp(self):
        self.hs = HospitalSettings.get_solo()
        self.hs.hospital_name = 'Sumanajali Hospital'
        self.hs.phone = '7776824564'
        self.hs.save()

        self.dental_unit, _ = BillingUnit.objects.get_or_create(
            code=BillingUnit.Code.DENTAL,
            defaults={
                'name': 'Dental Hospital',
                'billing_title': 'SUMANAJALI DENTAL HOSPITAL',
                'invoice_prefix': 'DEN',
                'token_prefix': 'D',
                'phone': '7776824564',
                'is_clinical': True,
                'is_billing_active': True,
            },
        )
        self.eye_unit, _ = BillingUnit.objects.get_or_create(
            code=BillingUnit.Code.EYE,
            defaults={
                'name': 'Eye Hospital',
                'billing_title': 'SUMANAJALI EYE HOSPITAL',
                'invoice_prefix': 'EYE',
                'token_prefix': 'E',
                'phone': '9373453785',
                'is_clinical': True,
                'is_billing_active': True,
            },
        )
        self.med_unit, _ = BillingUnit.objects.get_or_create(
            code=BillingUnit.Code.MEDICAL,
            defaults={
                'name': 'Medical / Pharmacy',
                'billing_title': 'SUMANAJALI MEDICALS',
                'invoice_prefix': 'MED',
                'token_prefix': 'M',
                'is_clinical': False,
                'is_billing_active': False,
            },
        )
        self.opt_unit, _ = BillingUnit.objects.get_or_create(
            code=BillingUnit.Code.OPTICAL,
            defaults={
                'name': 'Opticals',
                'billing_title': 'SUMANAJALI OPTICALS',
                'invoice_prefix': 'OPT',
                'token_prefix': 'O',
                'is_clinical': False,
                'is_billing_active': False,
            },
        )

        # Roles
        self.admin_role = DynamicRole.objects.create(
            name='WhatsApp Admin Role',
            features=[
                'admin.whatsapp',
                'admin.hospital_branding',
                'patients.view',
                'patients.manage',
                'appointments.view',
                'appointments.book',
                'appointments.is_doctor',
                'dental.queue',
                'dental.clinical',
                'eye.queue',
                'eye.optometry',
                'eye.exam',
                'billing.orders',
                'billing.invoices',
                'billing.create_invoice',
                'sharing.medical_rx',
                'sharing.optical_rx',
            ],
        )
        self.reception_role = DynamicRole.objects.create(
            name='Front Desk Only',
            features=[
                'patients.view',
                'patients.manage',
                'appointments.view',
                'appointments.book',
                'billing.invoices',
                'billing.create_invoice',
                'sharing.medical_rx',
                'sharing.optical_rx',
            ],
        )

        self.admin = User.objects.create_user(
            username='wa_admin',
            password='pass123',
            first_name='Admin',
            last_name='User',
            custom_role=self.admin_role,
        )
        self.admin.assigned_units.set([self.dental_unit, self.eye_unit, self.med_unit, self.opt_unit])

        self.staff = User.objects.create_user(
            username='desk_staff',
            password='pass123',
            first_name='Front',
            last_name='Desk',
            custom_role=self.reception_role,
        )
        self.staff.assigned_units.set([self.dental_unit, self.eye_unit, self.med_unit, self.opt_unit])

        self.doctor = User.objects.create_user(
            username='dr_vikram',
            password='pass123',
            first_name='Dr. Vikram',
            last_name='Patil',
            custom_role=self.admin_role,
            consultation_fee=Decimal('400.00'),
        )
        self.doctor.assigned_units.set([self.dental_unit, self.eye_unit])

        self.patient = Patient.objects.create(
            full_name='Ramesh Kulkarni',
            age_years=42,
            gender='M',
            phone='7776824564',
            alt_phone='9373453785',
            emergency_contact_phone='9373453785',
            created_by=self.staff,
        )

        self.config = WhatsAppConfig.get_settings()
        self.config.is_enabled = True
        self.config.dispatch_mode = 'both'
        self.config.provider = 'LOCAL_WHATSAPP'
        self.config.save()
        MessageTemplate.ensure_defaults()

    def test_phone_normalization(self):
        self.assertEqual(format_whatsapp_number('7776824564'), '917776824564')
        self.assertEqual(format_whatsapp_number('07776824564'), '917776824564')
        self.assertEqual(format_whatsapp_number('+91 77768-24564'), '917776824564')
        self.assertEqual(format_whatsapp_number('12345'), '')

    def test_settings_permissions_and_bridge_proxies(self):
        # Staff without admin.whatsapp cannot open settings console
        self.client.force_login(self.staff)
        resp_denied = self.client.get(reverse('notifications:whatsapp_settings'))
        self.assertEqual(resp_denied.status_code, 403)

        # Staff CAN query lightweight topbar health status
        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': True, 'status': 'READY', 'isReady': True})):
            h_resp = self.client.get(reverse('notifications:bridge_health_api'))
        self.assertEqual(h_resp.status_code, 200)
        self.assertEqual(h_resp.json()['status'], 'READY')

        # Admin can open settings & logs
        self.client.force_login(self.admin)
        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': True, 'status': 'QR_READY', 'qrDataUrl': 'data:image/png;base64,iVBORw0KGgo='})):
            s_resp = self.client.get(reverse('notifications:whatsapp_settings'))
            qr_resp = self.client.get(reverse('notifications:bridge_qr_api'))
            png_resp = self.client.get(reverse('notifications:bridge_qr_image'))
        self.assertEqual(s_resp.status_code, 200)
        self.assertEqual(qr_resp.status_code, 200)
        self.assertEqual(png_resp.status_code, 200)
        self.assertEqual(png_resp['Content-Type'], 'image/png')

        # Bridge action proxy (unlink/restart)
        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': True, 'status': 'INITIALIZING'})) as mock_open:
            act_resp = self.client.post(
                reverse('notifications:bridge_action_api'),
                data=json.dumps({'action': 'unlink'}),
                content_type='application/json',
            )
        self.assertEqual(act_resp.status_code, 200)
        self.assertTrue(mock_open.call_args[0][0].full_url.endswith('/logout'))

        # Test send endpoint
        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': True, 'messageId': 'msg-1'})):
            test_resp = self.client.post(
                reverse('notifications:api_test_send'),
                data=json.dumps({'phone': '7776824564'}),
                content_type='application/json',
            )
        self.assertEqual(test_resp.status_code, 200)
        self.assertTrue(NotificationLog.objects.filter(message_type='SYSTEM_TEST', status='SENT').exists())

    def test_dispatch_modes_and_manual_button_visibility(self):
        self.client.force_login(self.staff)
        # Mode: both -> manual buttons appear on patient_detail
        resp_both = self.client.get(reverse('patients:patient_detail', args=[self.patient.pk]))
        self.assertContains(resp_both, 'onclick="openWhatsAppModal(')

        # Mode: automatic -> manual buttons hidden across UI
        self.config.dispatch_mode = 'automatic'
        self.config.save()
        resp_auto = self.client.get(reverse('patients:patient_detail', args=[self.patient.pk]))
        self.assertNotContains(resp_auto, 'onclick="openWhatsAppModal(')
        self.assertTrue(self.config.is_auto_enabled_for('PATIENT_REGISTER'))
        self.assertFalse(self.config.is_auto_enabled_for('DUE_REMINDER'))
        self.assertFalse(self.config.is_auto_enabled_for('FOLLOWUP_REMINDER'))

        # Mode: manual -> buttons visible, auto suppressed unless template overrides
        self.config.dispatch_mode = 'manual'
        self.config.save()
        resp_man = self.client.get(reverse('patients:patient_detail', args=[self.patient.pk]))
        self.assertContains(resp_man, 'onclick="openWhatsAppModal(')
        self.assertFalse(self.config.is_auto_enabled_for('WALKIN_TOKEN'))

        # Per-event override: WALKIN_TOKEN = automatic even while global = manual
        tpl = MessageTemplate.get_for_event('WALKIN_TOKEN')
        tpl.delivery_mode = 'automatic'
        tpl.save()
        self.assertTrue(self.config.is_auto_enabled_for('WALKIN_TOKEN', template=tpl))
        self.assertFalse(self.config.is_manual_enabled_for('WALKIN_TOKEN', template=tpl))

        # Disabled global
        self.config.is_enabled = False
        self.config.save()
        self.assertFalse(self.config.is_auto_enabled_for('WALKIN_TOKEN', template=tpl))
        self.assertFalse(self.config.is_manual_enabled_for('CUSTOM_MESSAGE'))

    def test_template_edit_reset_and_safe_formatting(self):
        self.client.force_login(self.admin)
        tpl = MessageTemplate.get_for_event('PATIENT_REGISTER')
        edit_resp = self.client.post(
            reverse('notifications:template_edit_api', args=[tpl.pk]),
            data=json.dumps({
                'delivery_mode': 'manual',
                'body_template': 'Hi {patient_name} ({uhid}) literal {unknown_var}',
            }),
            content_type='application/json',
        )
        self.assertEqual(edit_resp.status_code, 200)
        tpl.refresh_from_db()
        self.assertEqual(tpl.delivery_mode, 'manual')

        payload = build_event_payload('PATIENT_REGISTER', obj=self.patient)
        self.assertIn('Ramesh Kulkarni', payload['rendered_message'])
        self.assertIn('{unknown_var}', payload['rendered_message'])

        reset_resp = self.client.post(reverse('notifications:template_reset_api', args=[tpl.pk]))
        self.assertEqual(reset_resp.status_code, 200)
        tpl.refresh_from_db()
        self.assertEqual(tpl.delivery_mode, 'inherit')
        self.assertEqual(tpl.body_template, tpl.default_body)

    def test_auto_triggers_across_hospital_modules(self):
        self.client.force_login(self.admin)
        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': True})):
            # 1. Patient Registration
            p_resp = self.client.post(reverse('patients:patient_create'), {
                'full_name': 'Sita Devi',
                'age_years': 29,
                'age_months': 0,
                'gender': 'F',
                'phone': '9373453785',
            })
            self.assertEqual(p_resp.status_code, 302)
            self.assertTrue(NotificationLog.objects.filter(message_type='PATIENT_REGISTER', status='SENT').exists())

            # 2. Walk-in Token
            w_resp = self.client.post(reverse('appointments:quick_walkin'), {
                'existing_patient': self.patient.pk,
                'billing_unit': self.dental_unit.pk,
                'doctor': self.doctor.pk,
                'chief_reason': 'Toothache',
            })
            self.assertEqual(w_resp.status_code, 302)
            self.assertTrue(NotificationLog.objects.filter(message_type='WALKIN_TOKEN', status='SENT').exists())
            apt = Appointment.objects.filter(patient=self.patient).latest('id')

            # 3. Call Next Token (TOKEN_CALLED template removed — calling token should not dispatch WA alert)
            c_resp = self.client.post(reverse('appointments:call_next_token', args=[self.dental_unit.pk]))
            self.assertEqual(c_resp.status_code, 302)
            apt.refresh_from_db()
            self.assertEqual(apt.status, Appointment.Status.CALLED)
            self.assertFalse(MessageTemplate.objects.filter(event_key='TOKEN_CALLED').exists())
            self.assertFalse(NotificationLog.objects.filter(message_type='TOKEN_CALLED').exists())

            # 4. Dental Medicine Prescription + Complete Visit
            rx_resp = self.client.post(reverse('dental:consult', args=[apt.pk]), {
                'action': 'add_med_rx',
                'med_name': ['Amoxicillin 500mg'],
                'med_dosage': ['1 Cap'],
                'med_frequency': ['1-0-1'],
                'med_duration': ['5 Days'],
                'med_instructions': ['After food'],
                'rx_notes': 'Finish full course',
            })
            self.assertEqual(rx_resp.status_code, 302)
            self.assertTrue(NotificationLog.objects.filter(message_type='MEDICINE_RX', status='SENT').exists())
            rx = MedicinePrescription.objects.latest('id')

            # 5. Pharmacy Dispense
            d_resp = self.client.post(reverse('prescriptions:medical_dispense', args=[rx.pk]), {
                'dispense_status': 'DISPENSED',
                'dispense_notes': 'Issued 10 caps',
            })
            self.assertEqual(d_resp.status_code, 302)
            self.assertTrue(NotificationLog.objects.filter(message_type='MEDICINE_DISPENSED', status='SENT').exists())

            # 6. Complete Dental Visit
            comp_resp = self.client.post(reverse('dental:consult', args=[apt.pk]), {
                'action': 'complete_visit',
            })
            self.assertEqual(comp_resp.status_code, 302)
            self.assertTrue(NotificationLog.objects.filter(message_type='APPOINTMENT_COMPLETED', status='SENT').exists())

            # 7. Eye Booking + Optical Rx + Optical Ready
            eye_apt = Appointment.objects.create(
                patient=self.patient,
                billing_unit=self.eye_unit,
                doctor=self.doctor,
                appointment_date=date.today(),
                status=Appointment.Status.CHECKED_IN,
                token_number='E-001',
                created_by=self.staff,
            )
            opt_resp = self.client.post(reverse('ophthalmology:exam', args=[eye_apt.pk]), {
                'action': 'save_optical_rx',
                'lens_type': 'PROGRESSIVE',
                'od_dist_sph': '-1.25',
                'od_dist_cyl': '-0.50',
                'od_dist_axis': '90',
                'os_dist_sph': '-1.00',
                'ipd_mm': '62.0',
            })
            self.assertEqual(opt_resp.status_code, 302)
            orx = OpticalPrescription.objects.latest('id')
            self.assertTrue(NotificationLog.objects.filter(message_type='OPTICAL_RX', entity_ref=orx.rx_number).exists())

            rdy_resp = self.client.post(reverse('prescriptions:optical_status', args=[orx.pk]), {
                'order_status': 'READY',
                'optical_notes': 'Glasses ready at Counter 2',
            })
            self.assertEqual(rdy_resp.status_code, 302)
            self.assertEqual(NotificationLog.objects.filter(message_type='OPTICAL_RX', entity_ref=orx.rx_number).count(), 2)

            # 8. Invoice Created + Payment Receipt
            inv_resp = self.client.post(reverse('billing:invoice_create'), {
                'billing_unit': self.dental_unit.pk,
                'patient': self.patient.pk,
                'doctor': self.doctor.pk,
                'invoice_date': str(date.today()),
                'discount_amount': '0.00',
                'item_description': ['Dental Scaling'],
                'item_quantity': ['1'],
                'item_price': ['1000.00'],
                'item_tax': ['0.00'],
                'initial_payment_amount': '0.00',
            })
            self.assertEqual(inv_resp.status_code, 302)
            inv = Invoice.objects.latest('id')
            self.assertTrue(NotificationLog.objects.filter(message_type='INVOICE_CREATED', entity_ref=inv.invoice_number).exists())

            pay_resp = self.client.post(reverse('billing:invoice_detail', args=[inv.pk]), {
                'transaction_type': 'PAYMENT',
                'payment_mode': 'UPI',
                'amount': '600.00',
                'reference_no': 'UPI-7788',
            })
            self.assertEqual(pay_resp.status_code, 302)
            tx = PaymentTransaction.objects.latest('id')
            self.assertTrue(NotificationLog.objects.filter(message_type='PAYMENT_RECEIPT', entity_ref=tx.receipt_number).exists())

    def test_manual_followup_modal_syncs_reminder_log_and_logs_resend(self):
        self.client.force_login(self.staff)
        fu = FollowUpPlan.objects.create(
            patient=self.patient,
            billing_unit=self.eye_unit,
            doctor=self.doctor,
            recommended_date=date.today() + timedelta(days=7),
            purpose='Post-op IOP check',
        )
        prev = self.client.get(reverse('notifications:api_preview'), {
            'event_key': 'FOLLOWUP_REMINDER',
            'entity_type': 'FOLLOWUP',
            'entity_id': fu.pk,
        })
        self.assertEqual(prev.status_code, 200)
        prev_data = prev.json()
        self.assertIn('SUMANAJALI EYE HOSPITAL', prev_data['message'])
        self.assertIn('Post-op IOP check', prev_data['message'])

        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': True})):
            s_resp = self.client.post(
                reverse('notifications:api_send'),
                data=json.dumps({
                    'event_key': 'FOLLOWUP_REMINDER',
                    'entity_type': 'FOLLOWUP',
                    'entity_id': fu.pk,
                    'message': prev_data['message'],
                }),
                content_type='application/json',
            )
        self.assertEqual(s_resp.status_code, 200)
        self.assertTrue(
            AppointmentReminderLog.objects.filter(
                follow_up=fu,
                channel=AppointmentReminderLog.Channel.WHATSAPP,
                status=AppointmentReminderLog.Status.SENT,
            ).exists()
        )

        # Logs view & Resend button as admin
        log_obj = NotificationLog.objects.latest('id')
        self.client.force_login(self.admin)
        logs_resp = self.client.get(reverse('notifications:logs'))
        self.assertEqual(logs_resp.status_code, 200)
        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': True})):
            resend_resp = self.client.post(reverse('notifications:resend_log', args=[log_obj.pk]))
        self.assertEqual(resend_resp.status_code, 302)
        self.assertEqual(NotificationLog.objects.count(), 2)

    def test_developer_panel_consolidated_navigation_and_tabbed_settings(self):
        dev = User.objects.create_user(
            username='admin_consolidated',
            password='pass123',
            first_name='System',
            last_name='Admin',
            is_developer=True,
            is_superuser=True,
        )
        self.client.force_login(dev)

        dash = self.client.get(reverse('core:dashboard'))
        self.assertEqual(dash.status_code, 200)
        mgmt_groups = [g for g in dash.context['sidebar_nav']['groups'] if g['key'] == 'management']
        self.assertEqual(len(mgmt_groups), 1)
        self.assertEqual(mgmt_groups[0]['label'], 'Admin Panel')
        labels = [item['label'] for item in mgmt_groups[0]['items']]
        self.assertEqual(labels, ['Reports', 'Users & Roles', 'Settings', 'Activity Logs'])

        # Settings Hub renders all 3 configuration tabs & honors permissions
        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': True, 'status': 'READY'})):
            for tab, marker in [
                ('general', 'General Hospital Identity'),
                ('units', 'Hospital Units &amp; Invoice Billing Titles'),
                ('whatsapp', 'WhatsApp Web QR Login Console'),
            ]:
                resp = self.client.get(f"{reverse('core:settings')}?tab={tab}")
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, marker)
                open_keys = [g['key'] for g in resp.context['sidebar_nav']['groups'] if g['is_active']]
                self.assertEqual(open_keys, ['management'])

            # POST via Settings Hub ?tab=whatsapp updates global dispatch mode
            wa_post = self.client.post(f"{reverse('core:settings')}?tab=whatsapp", {
                'settings_tab': 'whatsapp',
                'is_enabled': 'on',
                'dispatch_mode': 'manual',
                'provider': 'SIMULATOR',
                'bridge_endpoint': 'http://127.0.0.1:3000',
                'default_country_code': '91',
            })
            self.assertEqual(wa_post.status_code, 302)
            self.config.refresh_from_db()
            self.assertEqual(self.config.dispatch_mode, 'manual')
            self.assertEqual(self.config.provider, 'SIMULATOR')

        # Users & Roles unified tabs + Activity Logs unified tabs
        for url_name, expected_tab in [
            ('accounts:staff_list', 'Staff Accounts'),
            ('accounts:role_list', 'Roles &amp; Permissions'),
            ('core:audit_log_list', 'System Audit Trail'),
            ('notifications:logs', 'WhatsApp Messages'),
        ]:
            r = self.client.get(reverse(url_name))
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, expected_tab)
            open_keys = [g['key'] for g in r.context['sidebar_nav']['groups'] if g['is_active']]
            self.assertEqual(open_keys, ['management'])

        # WhatsApp-only role opens /settings/ -> auto-selects WhatsApp tab and blocks ?tab=general
        wa_only_role = DynamicRole.objects.create(name='WA Only', features=['admin.whatsapp'])
        wa_only_user = User.objects.create_user(username='wa_only', password='p', custom_role=wa_only_role)
        self.client.force_login(wa_only_user)
        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': True, 'status': 'OFFLINE'})):
            self.assertEqual(self.client.get(reverse('core:settings')).status_code, 200)
            self.assertEqual(self.client.get(f"{reverse('core:settings')}?tab=general").status_code, 403)

    def test_live_whatsapp_bridge_strictly_blocked_in_tests(self):
        """Even with LOCAL_WHATSAPP active, unmocked test runs never open a live socket to WhatsApp Bridge."""
        import socket
        from .bridge_client import _is_live_bridge_blocked, send_bridge_action, send_bridge_message

        self.config.is_enabled = True
        self.config.provider = 'LOCAL_WHATSAPP'
        self.config.dispatch_mode = 'both'
        self.config.save()

        self.assertTrue(_is_live_bridge_blocked())
        with patch.object(socket, 'create_connection') as sock_mock:
            res = send_bridge_message('7776824564', 'Should never send in tests', config=self.config)
            self.assertFalse(res['success'])
            self.assertEqual(res['status'], 'FAILED')
            self.assertIn('blocked', res['error'].lower())

            auto_results = trigger_auto_notification('PATIENT_REGISTER', obj=self.patient, user=self.staff)
            self.assertEqual(len(auto_results), 1)
            self.assertFalse(auto_results[0]['success'])

            act_status, act_body = send_bridge_action('logout', config=self.config)
            self.assertEqual(act_status, 503)
            self.assertFalse(act_body['success'])
            sock_mock.assert_not_called()

    @override_settings(WHATSAPP_ASYNC_DISPATCH=True)
    def test_background_whatsapp_worker_dispatches_asynchronously(self):
        """Automatic triggers return immediately ('QUEUED') while the daemon worker executes slowly in background."""
        import threading
        import time
        from . import services

        self.config.is_enabled = True
        self.config.provider = 'LOCAL_WHATSAPP'
        self.config.dispatch_mode = 'both'
        self.config.save()

        observed = []

        def _fake_slow_worker_job(job):
            if job.get('recipient_phone') == '9373453785':
                raise RuntimeError('Simulated transient failure on background job')
            time.sleep(0.25)
            observed.append((threading.current_thread().name, dict(job)))
            return {'success': True, 'status': 'SENT'}

        with patch('notifications.services._run_queued_job', side_effect=_fake_slow_worker_job):
            t0 = time.monotonic()
            with self.captureOnCommitCallbacks(execute=True):
                results = trigger_auto_notification('PATIENT_REGISTER', obj=self.patient, user=self.staff)
            call_elapsed = time.monotonic() - t0
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]['status'], 'QUEUED')
            self.assertLess(call_elapsed, 0.2)

            # Enqueue a failing job followed by a normal job to prove worker thread stays alive
            services.enqueue_whatsapp_dispatch({
                'recipient_phone': '9373453785',
                'message_text': 'Fail test',
                'message_type': 'CUSTOM_MESSAGE',
                'recipient_name': 'Resilience Test',
                'entity_ref': 'TEST-ERR',
            })
            services.enqueue_whatsapp_dispatch({
                'recipient_phone': '7776824564',
                'message_text': 'Second job after error',
                'message_type': 'CUSTOM_MESSAGE',
                'recipient_name': 'Recovery Test',
                'entity_ref': 'TEST-OK',
            })
            self.assertTrue(services.flush_whatsapp_queue(timeout=3.0))

        self.assertTrue(services._WA_WORKER_THREAD.is_alive())
        self.assertEqual(len(observed), 2)
        self.assertEqual(observed[0][0], 'whatsapp-dispatch-worker')
        self.assertEqual(observed[0][1]['recipient_phone'], '7776824564')
        self.assertEqual(observed[0][1]['message_type'], 'PATIENT_REGISTER')
        self.assertEqual(observed[1][0], 'whatsapp-dispatch-worker')
        self.assertEqual(observed[1][1]['entity_ref'], 'TEST-OK')

    def test_unlink_switch_button_visible_only_when_device_linked(self):
        """Unlink / Switch Account is hidden in QR_READY/OFFLINE/unlinked states and visible when READY or saved session exists."""
        self.client.force_login(self.admin)
        url = f"{reverse('core:settings')}?tab=whatsapp"

        # 1. QR_READY (no linked device yet) -> button must be hidden
        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': True, 'status': 'QR_READY', 'qrDataUrl': 'data:image/png;base64,iVBORw0KGgo=', 'hasSavedSession': False})):
            r_qr = self.client.get(url)
        self.assertEqual(r_qr.status_code, 200)
        html_qr = r_qr.content.decode('utf-8')
        self.assertRegex(html_qr, r'id="waUnlinkSwitchBtn"[^>]*class="[^"]*\bhidden\b')

        # 2. OFFLINE -> button must be hidden
        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': False, 'status': 'OFFLINE', 'hasSavedSession': False})):
            r_off = self.client.get(url)
        self.assertEqual(r_off.status_code, 200)
        self.assertRegex(r_off.content.decode('utf-8'), r'id="waUnlinkSwitchBtn"[^>]*class="[^"]*\bhidden\b')

        # 3. READY (device linked) -> button must be visible (no hidden class on button)
        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': True, 'status': 'READY', 'connectedPhone': '917776824564', 'hasSavedSession': True})):
            r_ready = self.client.get(url)
        self.assertEqual(r_ready.status_code, 200)
        html_ready = r_ready.content.decode('utf-8')
        self.assertIn('id="waUnlinkSwitchBtn"', html_ready)
        self.assertNotRegex(html_ready, r'id="waUnlinkSwitchBtn"[^>]*class="[^"]*\bhidden\b')

        # 4. DISCONNECTED without saved session -> hidden & offline hint omits Unlink mention; with saved session -> visible
        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': False, 'status': 'DISCONNECTED', 'hasSavedSession': False})):
            r_disc_unlinked = self.client.get(url)
        self.assertEqual(r_disc_unlinked.status_code, 200)
        html_disc_unlinked = r_disc_unlinked.content.decode('utf-8')
        self.assertRegex(html_disc_unlinked, r'id="waUnlinkSwitchBtn"[^>]*class="[^"]*\bhidden\b')
        self.assertNotIn('or <strong>Unlink / Switch Account</strong> to force a fresh QR code', html_disc_unlinked)

        with patch('urllib.request.urlopen', return_value=_FakeUrlopenResponse(payload={'success': False, 'status': 'DISCONNECTED', 'hasSavedSession': True})):
            r_disc_linked = self.client.get(url)
        self.assertEqual(r_disc_linked.status_code, 200)
        html_disc_linked = r_disc_linked.content.decode('utf-8')
        self.assertNotRegex(html_disc_linked, r'id="waUnlinkSwitchBtn"[^>]*class="[^"]*\bhidden\b')
        self.assertIn('or <strong>Unlink / Switch Account</strong> to force a fresh QR code', html_disc_linked)

    def test_phase1_notifications_medical_history_eye_advice_and_refund_alert(self):
        """Phase 1 regression: cardiac/other medical notes, EyeClinicalExam advice_plan, and no PAYMENT_RECEIPT alert on REFUND."""
        from billing.models import InvoiceItem
        from ophthalmology.models import EyeClinicalExam
        from patients.models import PatientMedicalProfile

        profile, _ = PatientMedicalProfile.objects.get_or_create(patient=self.patient)
        profile.has_cardiac_history = True
        profile.other_conditions = 'Gastric ulcer'
        profile.save()
        p_payload = build_event_payload('PATIENT_REGISTER', obj=self.patient)
        self.assertIn('Cardiac', p_payload['context']['medical_notes'])
        self.assertIn('Gastric ulcer', p_payload['context']['medical_notes'])

        eye_apt = Appointment.objects.create(
            patient=self.patient,
            billing_unit=self.eye_unit,
            doctor=self.doctor,
            appointment_date=date.today(),
            status=Appointment.Status.COMPLETED,
        )
        EyeClinicalExam.objects.create(
            appointment=eye_apt,
            patient=self.patient,
            ophthalmologist=self.doctor,
            chief_complaint='Eye dryness',
            diagnosis='Dry Eye Syndrome',
            advice_plan='Use lubricating drops',
        )
        e_payload = build_event_payload('APPOINTMENT_COMPLETED', obj=eye_apt)
        self.assertEqual(e_payload['context']['treatment_summary'], 'Use lubricating drops')

        inv = Invoice.objects.create(
            patient=self.patient,
            billing_unit=self.dental_unit,
            doctor=self.doctor,
            created_by=self.staff,
        )
        InvoiceItem.objects.create(
            invoice=inv,
            description='OPD Consult',
            quantity=1,
            unit_price=Decimal('500.00'),
        )
        inv.recalculate_totals()
        PaymentTransaction.objects.create(
            invoice=inv,
            transaction_type=PaymentTransaction.TransactionType.PAYMENT,
            payment_mode=PaymentTransaction.PaymentMode.CASH,
            amount=Decimal('500.00'),
            received_by=self.staff,
        )

        self.client.force_login(self.staff)
        with patch('notifications.services.trigger_auto_notification') as mock_trigger:
            ref_res = self.client.post(
                reverse('billing:invoice_detail', args=[inv.pk]),
                {
                    'transaction_type': PaymentTransaction.TransactionType.REFUND,
                    'payment_mode': PaymentTransaction.PaymentMode.CASH,
                    'amount': '200.00',
                    'reference_no': 'REF-001',
                },
            )
        self.assertEqual(ref_res.status_code, 302)
        mock_trigger.assert_not_called()
        inv.refresh_from_db()
        self.assertEqual(inv.paid_amount, Decimal('300.00'))


