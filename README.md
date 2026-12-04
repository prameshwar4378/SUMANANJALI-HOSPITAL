# Unified Hospital Management System (SaaS — Dental & Eye Hospital)

Pure Django white-label Hospital Management System supporting **Dental Hospital** and **Eye Hospital** under one unified patient master (`UHID`), with **dynamic SaaS branding (`HospitalSettings`)**, **separate Billing Titles**, **role-based cross-department sharing**, and Phase 2-ready **Medical** and **Opticals** prescription portals.

## Key Capabilities

- **SaaS Tenant Branding (`core.HospitalSettings` + `.env`)**: Configure Hospital Name, Short Monogram, Tagline, Logo, UHID Prefix, Contact Details, and Print Footers dynamically from **Management → Hospital Branding** (or via `.env` / `--hospital-name` on seed)—zero hardcoded hospital names.
- **Core & RBAC (`core`, `accounts`)**: `BillingUnit` separate billing titles & atomic sequential numbering (`DEN-`, `EYE-`, `MED-`, `OPT-`), 8 role profiles, audit logging, compact single-open accordion sidebar with icon-only collapse, and persistent manual-close modal forms.
- **Unified Patient History (`patients`)**: Dynamic UHID generation (`<PREFIX>-YYYY-XXXX`), duplicate/family phone guard, structured systemic & medication safety flags, active allergies sticky banner, immutable medical history audit log, and role-filtered 360° timeline.
- **Appointment & Recall Engine (`appointments`)**: Weekly doctor shift rosters, leave/OT blockouts, live slot grid, walk-in/slot booking, reschedule chains, daily department check-in tokens (`D-01`, `E-01`), wait-time tracking, and follow-up recall queue with call/SMS/WhatsApp reminder logs.
- **Separate-Title Billing (`billing`)**: Unit-scoped service tariffs, one-click Doctor Order-to-Invoice conversion, unit-isolated invoices, split/advance/due payments, role-capped discounts, and unit-branded print receipts.
- **Dental & Eye Clinical Modules (`dental`, `ophthalmology`)**: Interactive Adult/Pediatric Odontogram, multi-sitting treatments, dental lab orders, X-Ray/OPG uploads, Optometry (`VA/AR/IOP`), Slit-Lamp/Fundus exam, diagnostics, Optical Rx, and Minor OT/Cataract surgery tracking with auto post-op recalls.
- **Cross-Department Portals & Reports (`prescriptions`, `reports`)**: Role-scoped Medical Rx Queue, Opticals Rx Queue, Dental ↔ Eye cross-referrals, and unit-wise + consolidated revenue/wait-time/dues reports.

## Local Setup & Run

```powershell
python manage.py migrate
python manage.py seed_hospital_data --hospital-name "Your Hospital Name" --short-code "YH" --uhid-prefix "YH"
python manage.py runserver
```

### Seeded Staff Accounts (Default Password: `hospital123`)

| Username | Role |
| :--- | :--- |
| `admin` | Super Admin / Director |
| `reception` | Front Desk / Reception |
| `dr_dental` | Dental Doctor (Dentist) |
| `optometrist` | Optometrist |
| `dr_eye` | Eye Doctor (Ophthalmologist) |
| `cashier` | Billing / Cashier |
| `medical_staff` | Medical / Pharmacy Staff |
| `optical_staff` | Optical Shop Staff |
