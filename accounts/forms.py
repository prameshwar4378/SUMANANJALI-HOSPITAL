from django import forms
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm

from core.forms import StyledModelForm, TailwindStyledFormMixin
from core.models import BillingUnit
from .models import DynamicRole, User
from .permissions import ALL_FEATURE_KEYS


class HospitalLoginForm(TailwindStyledFormMixin, AuthenticationForm):
    """Styled login form for Hospital HMS staff."""


class HospitalPasswordChangeForm(TailwindStyledFormMixin, PasswordChangeForm):
    """Styled password change form."""


class DynamicRoleForm(StyledModelForm):
    """Admin form to create/edit custom reusable role templates."""

    default_units = forms.ModelMultipleChoiceField(
        queryset=BillingUnit.objects.filter(is_active=True),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Default Hospital Units",
    )

    class Meta:
        model = DynamicRole
        fields = ["name", "description", "default_units", "is_active"]

    def __init__(self, *args, **kwargs):
        initial_features = kwargs.pop("initial_features", None)
        super().__init__(*args, **kwargs)
        if self.is_bound:
            self.selected_features = set(self.data.getlist("features"))
        elif self.instance and self.instance.pk:
            self.selected_features = set(self.instance.features or [])
        elif initial_features:
            self.selected_features = set(initial_features)
        else:
            self.selected_features = set()

    def save(self, commit=True):
        role_obj = super().save(commit=False)
        valid_keys = set(ALL_FEATURE_KEYS)
        role_obj.features = [f for f in self.data.getlist("features") if f in valid_keys]
        if commit:
            role_obj.save()
            self.save_m2m()
        return role_obj


class _BaseUserAccessForm(StyledModelForm):
    assigned_units = forms.ModelMultipleChoiceField(
        queryset=BillingUnit.objects.filter(is_active=True),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Assigned Hospital Units (Dental, Eye, Medical, Opticals)",
    )

    def _get_posted_features(self):
        if hasattr(self.data, "getlist"):
            return self.data.getlist("features")
        val = self.data.get("features") or []
        return list(val) if isinstance(val, (list, tuple, set)) else [val]

    def __init__(self, *args, **kwargs):
        self.acting_user = kwargs.pop("acting_user", None)
        initial_features = kwargs.pop("initial_features", None)
        super().__init__(*args, **kwargs)
        self.fields["custom_role"].queryset = DynamicRole.objects.filter(is_active=True)
        self.fields["custom_role"].required = False

        # Non-master admin user managers can only assign units & roles within their own unit scope
        if self.acting_user and not self.acting_user.is_full_admin:
            self.fields["assigned_units"].queryset = self.acting_user.accessible_billing_units()
            if "is_developer" in self.fields:
                self.fields.pop("is_developer")
        elif "is_developer" in self.fields:
            self.fields["is_developer"].label = "Master Admin Access"

        if self.is_bound:
            self.selected_features = set(self._get_posted_features())
        elif self.instance and self.instance.pk:
            self.selected_features = self.instance.active_feature_set()
        elif initial_features:
            self.selected_features = set(initial_features)
        else:
            self.selected_features = set()

    def clean(self):
        cleaned = super().clean()
        if self.acting_user and not self.acting_user.is_full_developer:
            valid_keys = set(ALL_FEATURE_KEYS)
            posted = [f for f in self._get_posted_features() if f in valid_keys]
            allowed_by_actor = self.acting_user.active_feature_set()
            if any(f not in allowed_by_actor for f in posted):
                raise forms.ValidationError(
                    "You cannot assign feature permissions outside your own access scope."
                )
        return cleaned

    def _apply_feature_selection(self, user_obj):
        valid_keys = set(ALL_FEATURE_KEYS)
        posted_features = [f for f in self._get_posted_features() if f in valid_keys]

        # Prevent privilege escalation by non-master admins
        if self.acting_user and not self.acting_user.is_full_admin:
            allowed_by_actor = self.acting_user.active_feature_set()
            posted_features = [f for f in posted_features if f in allowed_by_actor]

        user_obj.granted_features = posted_features
        # If no custom role selected, always mark override True so granted_features takes effect
        if not user_obj.custom_role_id:
            user_obj.override_role_features = True
        elif not user_obj.override_role_features and user_obj.custom_role:
            # Auto-detect if user checked a different set of features than the template
            if set(posted_features) != set(user_obj.custom_role.features or []):
                user_obj.override_role_features = True


class StaffCreateForm(_BaseUserAccessForm):
    """Create a user with custom unit scopes and feature permissions."""

    password = forms.CharField(widget=forms.PasswordInput, label="Initial Password")

    class Meta:
        model = User
        fields = [
            "username",
            "first_name",
            "last_name",
            "email",
            "phone",
            "job_title",
            "custom_role",
            "override_role_features",
            "assigned_units",
            "qualification",
            "registration_number",
            "consultation_fee",
            "max_discount_percent",
            "is_developer",
            "is_active",
        ]

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password"])
        self._apply_feature_selection(user)
        if commit:
            user.save()
            self.save_m2m()
        return user


class StaffUpdateForm(_BaseUserAccessForm):
    """Update existing user's units, role template, and custom feature matrix."""

    new_password = forms.CharField(
        widget=forms.PasswordInput,
        required=False,
        label="Reset Password (Optional)",
    )

    class Meta:
        model = User
        fields = [
            "username",
            "first_name",
            "last_name",
            "email",
            "phone",
            "job_title",
            "custom_role",
            "override_role_features",
            "assigned_units",
            "qualification",
            "registration_number",
            "consultation_fee",
            "max_discount_percent",
            "is_developer",
            "is_active",
        ]

    def save(self, commit=True):
        user = super().save(commit=False)
        new_pw = self.cleaned_data.get("new_password")
        if new_pw:
            user.set_password(new_pw)
        self._apply_feature_selection(user)
        if commit:
            user.save()
            self.save_m2m()
        return user
