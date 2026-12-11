"""Custom Django test runner ensuring external messaging bridges cannot fire live messages."""
from django.conf import settings
from django.test.runner import DiscoverRunner


class SafeHospitalTestRunner(DiscoverRunner):
    """Force test-mode flags before any test module runs."""

    def setup_test_environment(self, **kwargs):
        settings.IS_TESTING = True
        settings.WHATSAPP_ALLOW_LIVE_BRIDGE = False
        settings.WHATSAPP_ASYNC_DISPATCH = False
        super().setup_test_environment(**kwargs)
