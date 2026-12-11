from functools import wraps
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied


def user_has_features(user, required_features, require_all=False):
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if getattr(user, "is_full_developer", False):
        return True
    if not required_features:
        return True
    if require_all:
        return all(user.has_feature(f) for f in required_features)
    return user.has_any_feature(*required_features)


class FeatureRequiredMixin(LoginRequiredMixin):
    """CBV mixin enforcing granular feature permissions."""

    required_features = ()
    require_all_features = False

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if self.required_features and not user_has_features(
            request.user, self.required_features, require_all=self.require_all_features
        ):
            raise PermissionDenied("Your account does not have permission for this feature.")
        return super().dispatch(request, *args, **kwargs)


def feature_required(*features, require_all=False):
    """FBV decorator enforcing dynamic feature permissions."""

    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if features and not user_has_features(request.user, features, require_all=require_all):
                raise PermissionDenied("Your account does not have permission for this feature.")
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator


def developer_required(view_func):
    """Decorator restricting access strictly to Master Admin accounts."""

    @login_required
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not getattr(request.user, "is_full_admin", False):
            raise PermissionDenied("Master Admin access is required.")
        return view_func(request, *args, **kwargs)

    return _wrapped


master_admin_required = developer_required
