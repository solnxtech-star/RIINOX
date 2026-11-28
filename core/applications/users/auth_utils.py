from django.contrib.auth.models import update_last_login
from django.contrib.auth.signals import user_logged_in
from rest_framework_simplejwt.settings import api_settings

from core.applications.users.sessions import start_session


def build_auth_payload(user, serializer_class=None, *, request=None):
    """
    The login response, for every way of signing in (password, activation, Google):
    a new session on this device and its first token pair. `serializer_class` is
    accepted for older callers and no longer used.
    """
    from core.applications.users.api.serializers.user_serializers import UserSerializer

    tokens = start_session(user, request)
    data = {
        "refresh": tokens.refresh,
        "access": tokens.access,
        "setup_info": UserSerializer.Info(instance=user).data,
        "registration_complete": user.is_active,
    }

    if api_settings.UPDATE_LAST_LOGIN:
        update_last_login(None, user)

    if not user.is_superuser:
        user_logged_in.send(sender=user.__class__, token=data["access"], user=user)
    return data
