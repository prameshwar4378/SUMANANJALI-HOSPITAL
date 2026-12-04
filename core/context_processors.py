from .models import BillingUnit, HospitalSettings
from .navigation import get_sidebar_navigation


def hospital_context(request):
    """Global template context exposing dynamic SaaS branding, units, and sidebar state."""
    hs = HospitalSettings.get_solo()
    units = list(BillingUnit.objects.filter(is_active=True).order_by("display_order", "name"))
    clinical_units = [u for u in units if u.is_clinical]
    return {
        "hospital_settings": hs,
        "hospital_name": hs.hospital_name,
        "hospital_short_code": hs.short_code,
        "hospital_tagline": hs.tagline,
        "hospital_logo": hs.logo,
        "all_billing_units": units,
        "clinical_units": clinical_units,
        "sidebar_nav": get_sidebar_navigation(request),
    }
