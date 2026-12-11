"""
Granular feature permission registry for dynamic, developer-controlled access.
No fixed role names are hardcoded anywhere in permission checks.
"""

FEATURE_GROUPS = [
    {
        "key": "patients",
        "label": "Patients & Medical History",
        "features": [
            ("patients.view", "View Patient Directory & 360° Timeline"),
            ("patients.manage", "Register & Edit Patient Demographics"),
            ("patients.medical_history", "Update Medical Profile & Allergies"),
        ],
    },
    {
        "key": "appointments",
        "label": "Appointments, Queue & Roster",
        "features": [
            ("appointments.view", "View Appointments, Queue & Follow-Up Recalls"),
            ("appointments.book", "Book, Check-In, Reschedule & Update Status"),
            ("appointments.schedules", "Manage Doctor Shifts & OT/Leave Blockouts"),
            ("appointments.is_doctor", "Appear as Consulting Doctor / Surgeon in Dropdowns"),
        ],
    },
    {
        "key": "dental",
        "label": "Dental Hospital Clinical",
        "features": [
            ("dental.queue", "Access Dental OPD Queue"),
            ("dental.clinical", "Edit Dental EMR, Odontogram, Treatment Plans & Rx"),
            ("dental.lab_orders", "Manage Dental Lab Orders"),
        ],
    },
    {
        "key": "eye",
        "label": "Eye Hospital Clinical",
        "features": [
            ("eye.queue", "Access Eye OPD Queue"),
            ("eye.optometry", "Perform Optometry Workup & Issue Optical Rx"),
            ("eye.exam", "Perform Ophthalmologist Exam, Diagnostics & Eye Med Rx"),
            ("eye.surgery", "Manage Eye Surgery & OT Register"),
        ],
    },
    {
        "key": "billing",
        "label": "Billing & Tariffs (Unit-Scoped)",
        "features": [
            ("billing.orders", "View Pending Billable Orders"),
            ("billing.invoices", "View & Print Invoices"),
            ("billing.create_invoice", "Create Invoices & Collect Payments / Refunds"),
            ("billing.cancel_invoice", "Cancel Invoices"),
            ("billing.services", "View & Manage Service Tariffs"),
        ],
    },
    {
        "key": "sharing",
        "label": "Interconnected Sharing Portals",
        "features": [
            ("sharing.medical_rx", "Access Medical / Pharmacy Rx Queue & Dispense"),
            ("sharing.optical_rx", "Access Opticals Rx Queue & Update Status"),
            ("sharing.referrals", "View & Send Cross-Department Referrals"),
        ],
    },
    {
        "key": "rx_catalog",
        "label": "Medicine Catalog & Protocol Groups (Unit-Scoped)",
        "features": [
            ("prescriptions.medicines", "Add, Edit & Manage Medicine / Eye Drop Master List"),
            ("prescriptions.medicine_groups", "Create & Manage Medicine Packages / Protocol Groups"),
        ],
    },
    {
        "key": "admin",
        "label": "Reports & Administration",
        "features": [
            ("reports.view", "View Revenue, Wait-Time & Dues Reports (Unit-Scoped)"),
            ("admin.staff", "Manage Users & Role Assignments"),
            ("admin.roles", "Manage Dynamic Role Templates"),
            ("admin.billing_units", "Configure Billing Titles & Prefixes"),
            ("admin.hospital_branding", "Configure Hospital Branding Settings"),
            ("admin.whatsapp", "Manage WhatsApp Bridge, Templates & Dispatch Logs"),
            ("admin.audit_logs", "View System Audit Trail"),
        ],
    },
]

ALL_FEATURE_KEYS = [
    code
    for grp in FEATURE_GROUPS
    for code, _label in grp["features"]
]

FEATURE_LABELS = {
    code: label
    for grp in FEATURE_GROUPS
    for code, label in grp["features"]
}
