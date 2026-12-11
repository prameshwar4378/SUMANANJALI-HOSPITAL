"""
Role-scoped, route-aware navigation registry for Unified Hospital HMS.

Driven 100% by dynamic per-user feature permissions & assigned hospital units
(no hardcoded fixed roles).
"""

DASHBOARD_MATCHES = {"core:dashboard"}


def _route_key(request):
    match = getattr(request, "resolver_match", None)
    if not match:
        return "", ""
    app_name = match.app_name or ""
    url_name = match.url_name or ""
    return app_name, f"{app_name}:{url_name}" if app_name else url_name


def _item(label, url_name, exact_matches=(), prefix_matches=(), is_modal=False, modal_size="lg"):
    return {
        "label": label,
        "url_name": url_name,
        "exact_matches": set(exact_matches) | {url_name},
        "prefix_matches": set(prefix_matches),
        "is_active": False,
        "is_modal": is_modal,
        "modal_size": modal_size,
    }


def get_sidebar_navigation(request):
    """Build dynamic, feature-and-unit-scoped navigation with single active group."""
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {"dashboard_active": False, "groups": []}

    app_name, full_name = _route_key(request)
    dashboard_active = full_name in DASHBOARD_MATCHES

    raw_groups = []

    # 1. Patients & Appointments (list/workspace entries; create actions live on their list pages)
    patient_items = []
    if user.has_feature("patients.view"):
        patient_items.append(
            _item(
                "Patient Master (UHID)",
                "patients:patient_list",
                exact_matches={
                    "patients:patient_list",
                    "patients:patient_create",
                    "patients:patient_detail",
                    "patients:patient_edit",
                },
            )
        )
    if user.has_any_feature("appointments.view", "appointments.book", "dental.queue", "dental.clinical", "eye.queue", "eye.optometry", "eye.exam"):
        patient_items.append(
            _item(
                "Waiting Token Queue",
                "appointments:token_queue",
                exact_matches={
                    "appointments:token_queue",
                    "appointments:quick_walkin",
                },
            )
        )
        patient_items.append(
            _item(
                "Consultation List",
                "appointments:consultation_list",
                exact_matches={
                    "appointments:consultation_list",
                },
            )
        )
    if user.has_any_feature("appointments.view", "appointments.book"):
        patient_items.append(
            _item(
                "Appointments & Queue",
                "appointments:appointment_list",
                exact_matches={
                    "appointments:appointment_list",
                    "appointments:appointment_book",
                    "appointments:appointment_detail",
                    "appointments:appointment_reschedule",
                },
            )
        )
    if user.has_any_feature("appointments.view", "appointments.book"):
        patient_items.append(_item("Follow-Up Recalls", "appointments:followup_list"))
    if user.has_feature("appointments.schedules"):
        patient_items.append(_item("Doctor Schedules & OT", "appointments:schedule_list"))

    if patient_items:
        raw_groups.append(
            {
                "key": "patients_opd",
                "label": "Patients & OPD",
                "icon": "users",
                "items": patient_items,
                "is_active": False,
            }
        )

    # 2. Dental Hospital (requires Dental unit + Dental feature)
    if user.can_access_unit("DENTAL"):
        dental_items = []
        if user.has_any_feature("dental.queue", "dental.clinical"):
            dental_items.append(
                _item(
                    "Dental OPD Queue",
                    "dental:queue",
                    exact_matches={"dental:queue", "dental:consult"},
                )
            )
        if user.has_feature("dental.lab_orders"):
            dental_items.append(_item("Dental Lab Orders", "dental:lab_orders"))
        if dental_items:
            raw_groups.append(
                {
                    "key": "dental",
                    "label": "Dental Hospital",
                    "icon": "tooth",
                    "items": dental_items,
                    "is_active": False,
                }
            )

    # 3. Eye Hospital (requires Eye unit + Eye feature)
    if user.can_access_unit("EYE"):
        eye_items = []
        if user.has_any_feature("eye.queue", "eye.optometry", "eye.exam"):
            eye_items.append(
                _item(
                    "Eye OPD & Optometry",
                    "ophthalmology:queue",
                    exact_matches={
                        "ophthalmology:queue",
                        "ophthalmology:optometry",
                        "ophthalmology:exam",
                    },
                )
            )
        if user.has_any_feature("eye.surgery", "eye.exam", "eye.optometry"):
            eye_items.append(_item("Surgery & OT Register", "ophthalmology:surgeries"))
        if eye_items:
            raw_groups.append(
                {
                    "key": "eye",
                    "label": "Eye Hospital",
                    "icon": "eye",
                    "items": eye_items,
                    "is_active": False,
                }
            )

    # 4. Billing (Separate Titles, scoped by assigned units; + New Invoice lives on list pages)
    billing_items = []
    if user.has_any_feature("billing.orders", "billing.create_invoice"):
        billing_items.append(_item("Pending Orders", "billing:pending_orders"))
    if user.has_any_feature("billing.invoices", "billing.create_invoice"):
        billing_items.append(
            _item(
                "Invoices & Payments",
                "billing:invoice_list",
                exact_matches={
                    "billing:invoice_list",
                    "billing:invoice_create",
                    "billing:invoice_detail",
                    "billing:invoice_print",
                },
            )
        )
    if user.has_any_feature("billing.services", "billing.invoices", "billing.orders"):
        billing_items.append(
            _item(
                "Tariff & Services",
                "billing:service_list",
                exact_matches={
                    "billing:service_list",
                    "billing:service_create",
                    "billing:service_edit",
                },
            )
        )
    if billing_items:
        raw_groups.append(
            {
                "key": "billing",
                "label": "Billing Titles",
                "icon": "receipt",
                "items": billing_items,
                "is_active": False,
            }
        )

    # 5. Interconnected Sharing & Rx Masters
    sharing_items = []
    if user.has_feature("sharing.medical_rx"):
        sharing_items.append(_item("Medical Rx Queue", "prescriptions:medical_queue"))
    if user.has_feature("sharing.optical_rx"):
        sharing_items.append(_item("Opticals Rx Queue", "prescriptions:optical_queue"))
    if user.has_feature("sharing.referrals"):
        sharing_items.append(_item("Cross-Referrals", "prescriptions:referral_list"))
    if user.has_feature("prescriptions.medicines"):
        sharing_items.append(
            _item(
                "Medicines Catalog",
                "prescriptions:medicine_list",
                exact_matches={
                    "prescriptions:medicine_list",
                    "prescriptions:medicine_create",
                    "prescriptions:medicine_edit",
                    "prescriptions:medicine_delete",
                },
            )
        )
    if user.has_feature("prescriptions.medicine_groups"):
        sharing_items.append(
            _item(
                "Medicine Groups",
                "prescriptions:medicine_group_list",
                exact_matches={
                    "prescriptions:medicine_group_list",
                    "prescriptions:medicine_group_create",
                    "prescriptions:medicine_group_edit",
                    "prescriptions:medicine_group_delete",
                },
            )
        )
    if sharing_items:
        raw_groups.append(
            {
                "key": "sharing",
                "label": "Sharing Portals",
                "icon": "share",
                "items": sharing_items,
                "is_active": False,
            }
        )

    # 6. Admin Panel / Management (Consolidated Meaningful Entries + Tabbed Workspaces)
    mgmt_items = []
    if user.has_feature("reports.view"):
        mgmt_items.append(
            _item(
                "Reports",
                "reports:overview",
                prefix_matches={"reports:"},
            )
        )
    if user.has_any_feature("admin.staff", "admin.roles"):
        mgmt_items.append(
            _item(
                "Users & Roles",
                "accounts:staff_list" if user.has_feature("admin.staff") else "accounts:role_list",
                exact_matches={
                    "accounts:staff_list",
                    "accounts:staff_create",
                    "accounts:staff_edit",
                    "accounts:role_list",
                    "accounts:role_create",
                    "accounts:role_edit",
                },
            )
        )
    if user.has_any_feature("admin.hospital_branding", "admin.billing_units", "admin.whatsapp"):
        mgmt_items.append(
            _item(
                "Settings",
                "core:settings",
                exact_matches={
                    "core:settings",
                    "core:hospital_settings",
                    "core:billing_unit_list",
                    "core:billing_unit_create",
                    "core:billing_unit_detail",
                    "core:billing_unit_edit",
                    "core:billing_unit_delete",
                    "notifications:whatsapp_settings",
                },
            )
        )
    if user.has_any_feature("admin.audit_logs", "admin.whatsapp", "admin.hospital_branding"):
        mgmt_items.append(
            _item(
                "Activity Logs",
                "core:audit_log_list" if user.has_feature("admin.audit_logs") else "notifications:logs",
                exact_matches={
                    "core:audit_log_list",
                    "notifications:logs",
                },
            )
        )

    if mgmt_items:
        raw_groups.append(
            {
                "key": "management",
                "label": "Admin Panel" if user.is_full_admin else "Management",
                "icon": "sliders",
                "items": mgmt_items,
                "is_active": False,
            }
        )

    # Activate ONLY ONE group & item matching current route
    matched_group = False
    for group in raw_groups:
        if matched_group:
            break
        for item in group["items"]:
            if full_name in item["exact_matches"] or app_name in item["prefix_matches"]:
                item["is_active"] = True
                group["is_active"] = True
                matched_group = True
                break

    return {
        "dashboard_active": dashboard_active,
        "groups": raw_groups,
    }
