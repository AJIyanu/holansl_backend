from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .system_health import SystemHealthView
from .dashboard import DashboardOverviewView
from .views import (
    AuditLogViewSet,
    AuthenticationSessionViewSet,
    PasskeyCredentialViewSet,
    CurrentUserView,
    SelfProfilePictureView,
    SelfProfileUpdateView,
    DepartmentLeadershipViewSet,
    DepartmentViewSet,
    EmailMFAVerifyView,
    EmailMFAResendView,
    MFASettingsView,
    TOTPSetupView,
    TOTPSetupVerifyView,
    PasskeyRegistrationOptionsView,
    PasskeyRegistrationVerifyView,
    PasskeyLoginVerifyView,
    SelectMFAMethodView,
    ForgotPasswordView,
    LoginActivityViewSet,
    LogoutView,
    PasswordResetConfirmView,
    PasswordResetVerifyView,
    PermissionViewSet,
    RoleViewSet,
    StaffProfileViewSet,
    UserViewSet,
    health_check,
)

# Create a router and register our viewsets with it.
router = DefaultRouter()
router.register(r"users", UserViewSet)
router.register(r"profiles", StaffProfileViewSet)
router.register(r"departments", DepartmentViewSet)
router.register(
    r"department-leadership",
    DepartmentLeadershipViewSet,
    basename="department-leadership",
)
router.register(
    r"sessions", AuthenticationSessionViewSet, basename="authentication-session"
)
router.register(
    r"mfa/passkeys", PasskeyCredentialViewSet, basename="mfa-passkey"
)
router.register(r"roles", RoleViewSet)
router.register(r"permissions", PermissionViewSet)
router.register(
    r"audit-logs",
    AuditLogViewSet,
    basename="audit-log",
)

router.register(
    r"login-activity",
    LoginActivityViewSet,
    basename="login-activity",
)


# The API URLs are now determined automatically by the router.
urlpatterns = [
    path(
        "dashboard-overview/",
        DashboardOverviewView.as_view(),
        name="dashboard-overview",
    ),
    path("system-health/", SystemHealthView.as_view(), name="system-health"),
    path("", include(router.urls)),
    path("me/", CurrentUserView.as_view(), name="current-user"),
    path("me/profile/", SelfProfileUpdateView.as_view(), name="self-profile"),
    path(
        "me/profile-picture/",
        SelfProfilePictureView.as_view(),
        name="self-profile-picture",
    ),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("mfa/verify/", EmailMFAVerifyView.as_view(), name="email-mfa-verify"),
    path("mfa/resend/", EmailMFAResendView.as_view(), name="email-mfa-resend"),
    path("mfa/select/", SelectMFAMethodView.as_view(), name="mfa-select"),
    path("mfa/settings/", MFASettingsView.as_view(), name="mfa-settings"),
    path("mfa/totp/setup/", TOTPSetupView.as_view(), name="mfa-totp-setup"),
    path(
        "mfa/totp/setup/verify/",
        TOTPSetupVerifyView.as_view(),
        name="mfa-totp-setup-verify",
    ),
    path(
        "mfa/passkey/register/options/",
        PasskeyRegistrationOptionsView.as_view(),
        name="mfa-passkey-register-options",
    ),
    path(
        "mfa/passkey/register/verify/",
        PasskeyRegistrationVerifyView.as_view(),
        name="mfa-passkey-register-verify",
    ),
    path(
        "mfa/passkey/login/verify/",
        PasskeyLoginVerifyView.as_view(),
        name="mfa-passkey-login-verify",
    ),
    path(
        "password-reset/verify/",
        PasswordResetVerifyView.as_view(),
        name="password-reset-verify",
    ),
    path(
        "password-reset/confirm/",
        PasswordResetConfirmView.as_view(),
        name="password-reset-confirm",
    ),
    path("health/", health_check, name="health_check"),
    path(
        "password-reset/request/",
        ForgotPasswordView.as_view(),
        name="password-reset-request",
    ),
]
