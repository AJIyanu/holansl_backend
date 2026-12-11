from django.contrib.auth.models import Permission
from datetime import timedelta
from django.db.models import Prefetch, Q
from django.http import HttpResponse, JsonResponse
from rest_framework.parsers import MultiPartParser, FormParser
from django.utils import timezone
from django.db import transaction
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import PermissionDenied
from rest_framework.generics import RetrieveAPIView
from rest_framework.permissions import (
    AllowAny,
    IsAdminUser,
    IsAuthenticated,
)
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from .audit_services import (
    get_cached_audit_ai_insight,
    get_cached_audit_summary,
    get_cached_login_ai_insight,
    get_cached_login_summary,
)
from .models import (
    AuditLog,
    AuthenticationSession,
    Department,
    DepartmentLeadership,
    Role,
    StaffProfile,
    User,
    MFAChallenge,
    PasskeyCredential,
)
from .auth_security import (
    create_passkey_login_challenge,
    create_passkey_registration_challenge,
    webauthn_settings,
    create_managed_session_tokens,
    encrypt_totp_secret,
    generate_totp_secret,
    get_mfa_settings,
    totp_uri,
    totp_qr_data_uri,
)
from webauthn import verify_authentication_response, verify_registration_response
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from .permissions import (
    CanManageDepartmentLeadership,
    CanViewAuditLogs,
    IsSecurityExecutive,
    can_manage_staff_security,
    StrictDjangoModelPermissions,
)
from .serializers import (
    AuditLogSerializer,
    AuthenticationSessionSerializer,
    CurrentUserSerializer,
    DepartmentLeadershipReadSerializer,
    DepartmentLeadershipWriteSerializer,
    DepartmentSerializer,
    EmailMFAVerifySerializer,
    EmailMFAResendSerializer,
    MFASettingsSerializer,
    TOTPSetupVerifySerializer,
    SelectMFAMethodSerializer,
    ForgotPasswordSerializer,
    HolanTokenObtainPairSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetVerifySerializer,
    PasskeyCredentialSerializer,
    PermissionSerializer,
    RoleSerializer,
    SessionTokenRefreshSerializer,
    StaffProfileReadSerializer,
    StaffProfileWriteSerializer,
    SelfProfileUpdateSerializer,
    UserSummarySerializer,
    UserWriteSerializer,
)
from .token_services import LogoutTokenError, revoke_token_pair
from .utils import create_audit_log
from .profile_picture import (
    delete_profile_picture,
    is_profile_picture_path_owned,
    process_profile_picture,
    read_profile_picture,
    upload_profile_picture,
)


class StaffMutationGuard:
    """Apply privilege guards to creation, PUT and PATCH consistently."""

    def check_staff_mutation(self, serializer):
        actor = self.request.user
        if actor.is_superuser:
            return
        instance = serializer.instance
        target = instance.user if isinstance(instance, StaffProfile) else instance
        if target is not None and target.is_superuser:
            raise PermissionDenied("Only a superuser may modify a superuser account.")
        data = serializer.validated_data
        if {"is_active", "is_staff"} & data.keys() and not can_manage_staff_security(
            actor
        ):
            raise PermissionDenied(
                "Changing account status requires accounts.change_user."
            )
        roles = data.get("groups", data.get("roles"))
        if roles is not None:
            if not actor.has_perm("accounts.change_role"):
                raise PermissionDenied("Assigning roles requires accounts.change_role.")
            for role in roles:
                required = [
                    f"{app}.{code}"
                    for app, code in role.permissions.values_list(
                        "content_type__app_label", "codename"
                    )
                ]
                if not actor.has_perms(required):
                    raise PermissionDenied(
                        "You cannot assign permissions you do not hold."
                    )

    def perform_create(self, serializer):
        self.check_staff_mutation(serializer)
        super().perform_create(serializer)

    def perform_update(self, serializer):
        self.check_staff_mutation(serializer)
        super().perform_update(serializer)


class UserViewSet(StaffMutationGuard, viewsets.ModelViewSet):
    """Staff-only users API with action-specific accounts user permissions.

    PUT/PATCH require change_user. Role assignment also requires change_role and
    possession of the assigned permissions. Only superusers may modify superuser
    accounts or permanently delete users. CEO/CTO role names do not bypass checks.
    """

    queryset = User.objects.prefetch_related("groups").all().order_by("-date_joined")

    permission_classes = [
        IsAdminUser,
        StrictDjangoModelPermissions,
    ]

    filterset_fields = [
        "email",
        "first_name",
        "last_name",
        "is_staff",
        "is_active",
        "groups",
    ]

    search_fields = [
        "username",
        "email",
        "first_name",
        "last_name",
        "groups__name",
    ]

    ordering_fields = [
        "date_joined",
        "username",
        "email",
        "is_active",
        "is_staff",
    ]

    def get_serializer_class(self):
        if self.action in ("list", "retrieve"):
            return UserSummarySerializer

        return UserWriteSerializer

    def destroy(self, request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied(
                "You do not have permission to perform this operation."
            )

        return super().destroy(request, *args, **kwargs)


class HolanTokenObtainPairView(TokenObtainPairView):
    serializer_class = HolanTokenObtainPairSerializer


class EmailMFAVerifyView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = EmailMFAVerifySerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        session = serializer.validated_data["session"]
        create_audit_log(
            user=session.user,
            event_category=AuditLog.EventCategory.AUTH,
            event_type=AuditLog.EventType.LOGIN_SUCCESS,
            status=AuditLog.EventStatus.SUCCESS,
            username_attempted=session.user.email,
            request=request,
            metadata={"session_id": str(session.id), "method": "email_otp"},
        )
        return Response(serializer.validated_data["tokens"], status=status.HTTP_200_OK)


class EmailMFAResendView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = EmailMFAResendSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(
            {"detail": "If the challenge is still valid, a new code was sent."},
            status=status.HTTP_200_OK,
        )


class SelectMFAMethodView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = SelectMFAMethodSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        from .auth_security import create_mfa_challenge, create_passkey_login_challenge

        old = serializer.validated_data["challenge"]
        method = serializer.validated_data["method"]
        if method == MFAChallenge.Method.PASSKEY:
            challenge, options = create_passkey_login_challenge(old.user, request)
            challenge.remember_browser = serializer.validated_data["remember_browser"]
            challenge.save(update_fields=["remember_browser"])
        else:
            challenge = create_mfa_challenge(
                old.user,
                request,
                method,
                remember_browser=serializer.validated_data["remember_browser"],
            )
            options = None
        old.consumed_at = timezone.now()
        old.save(update_fields=["consumed_at"])
        email = old.user.email
        local, domain = email.split("@", 1)
        result = {
            "challenge_id": str(challenge.id),
            "method": method,
            "email_hint": f"{local[:2]}{'*' * max(2, len(local) - 2)}@{domain}"
            if method == MFAChallenge.Method.EMAIL else None,
        }
        if options is not None:
            result["passkey_options"] = options
        return Response(result)


class MFASettingsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        settings_row = get_mfa_settings(request.user)
        return Response(MFASettingsSerializer(settings_row).data)

    def patch(self, request):
        settings_row = get_mfa_settings(request.user)
        serializer = MFASettingsSerializer(
            settings_row, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        updated = serializer.save()
        if not updated.email_enabled and not updated.totp_enabled and not updated.user.passkey_credentials.filter(revoked_at__isnull=True).exists():
            updated.mfa_disabled_until = timezone.now() + timedelta(hours=48)
            updated.save(update_fields=["mfa_disabled_until", "updated_at"])
        elif updated.email_enabled or updated.totp_enabled:
            updated.mfa_disabled_until = None
            updated.save(update_fields=["mfa_disabled_until", "updated_at"])
        return Response(MFASettingsSerializer(updated).data)


class TOTPSetupView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        settings_row = get_mfa_settings(request.user)
        secret = generate_totp_secret()
        settings_row.totp_pending_secret_encrypted = encrypt_totp_secret(secret)
        settings_row.totp_pending_created_at = timezone.now()
        settings_row.save(
            update_fields=[
                "totp_pending_secret_encrypted",
                "totp_pending_created_at",
                "updated_at",
            ]
        )
        uri = totp_uri(request.user, secret)
        return Response(
            {
                "secret": secret,
                "otpauth_uri": uri,
                "qr_code_data_uri": totp_qr_data_uri(uri),
            }
        )


class TOTPSetupVerifyView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = TOTPSetupVerifySerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        return Response(MFASettingsSerializer(get_mfa_settings(request.user)).data)


class PasskeyRegistrationOptionsView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        challenge, options = create_passkey_registration_challenge(request.user, request)
        return Response({"challenge_id": str(challenge.id), "options": options})


class PasskeyRegistrationVerifyView(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request):
        challenge = MFAChallenge.objects.select_for_update().filter(
            id=request.data.get("challenge_id"),
            user=request.user,
            method=MFAChallenge.Method.PASSKEY,
            purpose=MFAChallenge.Purpose.REGISTRATION,
            consumed_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).first()
        credential = request.data.get("credential")
        if not challenge or not isinstance(credential, dict):
            return Response({"detail": "Passkey registration expired."}, status=400)
        rp_id, origin = webauthn_settings()
        try:
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=base64url_to_bytes(challenge.webauthn_challenge),
                expected_rp_id=rp_id,
                expected_origin=origin,
            )
        except Exception:
            return Response({"detail": "Passkey registration could not be verified."}, status=400)
        PasskeyCredential.objects.create(
            user=request.user,
            credential_id=bytes_to_base64url(verified.credential_id),
            public_key=bytes_to_base64url(verified.credential_public_key),
            sign_count=verified.sign_count,
            name=(request.data.get("name") or "Passkey")[:100],
        )
        challenge.consumed_at = timezone.now()
        challenge.save(update_fields=["consumed_at"])
        settings_row = get_mfa_settings(request.user)
        return Response(MFASettingsSerializer(settings_row).data)


class PasskeyLoginOptionsView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        challenge = MFAChallenge.objects.filter(
            id=request.data.get("challenge_id"),
            method=MFAChallenge.Method.PASSKEY,
            purpose=MFAChallenge.Purpose.LOGIN,
            consumed_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).first()
        if not challenge:
            return Response({"detail": "The passkey challenge is invalid or expired."}, status=400)
        replacement, options = create_passkey_login_challenge(challenge.user, request)
        challenge.consumed_at = timezone.now()
        challenge.save(update_fields=["consumed_at"])
        replacement.remember_browser = challenge.remember_browser
        replacement.save(update_fields=["remember_browser"])
        return Response({"challenge_id": str(replacement.id), "options": options})


class PasskeyLoginVerifyView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    @transaction.atomic
    def post(self, request):
        challenge = MFAChallenge.objects.select_for_update().filter(
            id=request.data.get("challenge_id"),
            method=MFAChallenge.Method.PASSKEY,
            purpose=MFAChallenge.Purpose.LOGIN,
            consumed_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).first()
        credential = request.data.get("credential")
        if not challenge or not isinstance(credential, dict):
            return Response({"detail": "The passkey challenge is invalid or expired."}, status=400)
        credential_id = credential.get("id") or credential.get("rawId")
        stored = PasskeyCredential.objects.filter(
            user=challenge.user,
            credential_id=credential_id,
            revoked_at__isnull=True,
        ).first()
        if not stored:
            return Response({"detail": "This passkey is not registered."}, status=400)
        rp_id, origin = webauthn_settings()
        try:
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=base64url_to_bytes(challenge.webauthn_challenge),
                expected_rp_id=rp_id,
                expected_origin=origin,
                credential_public_key=base64url_to_bytes(stored.public_key),
                credential_current_sign_count=stored.sign_count,
            )
        except Exception:
            return Response({"detail": "The passkey could not be verified."}, status=400)
        stored.sign_count = verified.new_sign_count
        stored.last_used_at = timezone.now()
        stored.save(update_fields=["sign_count", "last_used_at"])
        challenge.consumed_at = timezone.now()
        challenge.save(update_fields=["consumed_at"])
        _session, tokens = create_managed_session_tokens(challenge.user, request)
        if challenge.remember_browser:
            from .auth_security import create_remembered_browser

            tokens["remembered_browser_token"] = create_remembered_browser(
                challenge.user, request
            )
        return Response(tokens)


class SessionTokenRefreshView(TokenRefreshView):
    serializer_class = SessionTokenRefreshSerializer


class LogoutView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        access_token = request.data.get("access")
        refresh_token = request.data.get("refresh")

        if not access_token or not refresh_token:
            create_audit_log(
                event_category=AuditLog.EventCategory.AUTH,
                event_type=AuditLog.EventType.LOGOUT,
                status=AuditLog.EventStatus.FAILED,
                request=request,
                metadata={"reason": "Access and refresh tokens are required."},
            )
            return Response(
                {"detail": "Access and refresh tokens are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            user = revoke_token_pair(
                access=access_token,
                refresh=refresh_token,
            )
        except LogoutTokenError as exc:
            create_audit_log(
                event_category=AuditLog.EventCategory.AUTH,
                event_type=AuditLog.EventType.LOGOUT,
                status=AuditLog.EventStatus.FAILED,
                request=request,
                metadata={"reason": str(exc)},
            )
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        create_audit_log(
            user=user,
            target_user=user,
            event_category=AuditLog.EventCategory.AUTH,
            event_type=AuditLog.EventType.LOGOUT,
            status=AuditLog.EventStatus.SUCCESS,
            request=request,
            metadata={
                "path": request.path,
                "method": request.method,
                "revoked": ["access", "refresh"],
            },
        )

        return Response(
            {"detail": "Logout successful."},
            status=status.HTTP_200_OK,
        )


class AuthenticationSessionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = AuthenticationSessionSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return AuthenticationSession.objects.filter(user=self.request.user).order_by(
            "-last_seen_at"
        )

    def get_serializer_context(self):
        context = super().get_serializer_context()
        token = getattr(self.request, "auth", None)
        context["current_session_id"] = token.get("sid") if token else None
        return context

    def destroy(self, request, *args, **kwargs):
        session = self.get_object()
        if session.revoked_at is None:
            session.revoked_at = timezone.now()
            session.revoke_reason = "user_revoked"
            session.save(update_fields=["revoked_at", "revoke_reason"])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["post"], url_path="revoke-others")
    def revoke_others(self, request):
        token = getattr(request, "auth", None)
        current_session_id = token.get("sid") if token else None
        AuthenticationSession.objects.filter(
            user=request.user, revoked_at__isnull=True
        ).exclude(id=current_session_id).update(
            revoked_at=timezone.now(), revoke_reason="user_revoked_others"
        )
        return Response({"detail": "Other sessions were signed out."})


class PasskeyCredentialViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = PasskeyCredentialSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return PasskeyCredential.objects.filter(user=self.request.user).order_by(
            "-created_at"
        )

    def destroy(self, request, *args, **kwargs):
        passkey = self.get_object()
        if passkey.revoked_at is None:
            passkey.revoked_at = timezone.now()
            passkey.save(update_fields=["revoked_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class PasswordResetVerifyView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = PasswordResetVerifySerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)

        reset_code = serializer.validated_data["reset_code"]
        user = reset_code.user

        return Response(
            {
                "valid": True,
                "user": {
                    "id": str(user.id),
                    "username": user.username,
                    "email": user.email,
                    "first_name": user.first_name,
                    "last_name": user.last_name,
                },
            },
            status=status.HTTP_200_OK,
        )


class PasswordResetConfirmView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = PasswordResetConfirmSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()

        return Response(
            {
                "detail": "Password reset successful. You can now login.",
                "code": "password_reset_completed",
            },
            status=status.HTTP_200_OK,
        )


class ForgotPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = ForgotPasswordSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()

        return Response(
            {
                "detail": (
                    "If an active account exists for that email address, "
                    "a password reset link has been sent."
                ),
                "code": "password_reset_requested",
            },
            status=status.HTTP_200_OK,
        )


class StaffProfileViewSet(StaffMutationGuard, viewsets.ModelViewSet):
    """Staff-only profiles API with action-specific staffprofile permissions.

    PUT/PATCH require change_staffprofile. Account-status changes also require
    change_user; role assignment requires change_role and the assigned permissions.
    Superuser accounts and permanent profile deletion remain superuser-protected.
    """

    queryset = (
        StaffProfile.objects.select_related(
            "user",
            "department",
            "reports_to",
            "reports_to__user",
            "reports_to__department",
        )
        .prefetch_related("user__groups")
        .all()
    )

    permission_classes = [
        IsAdminUser,
        StrictDjangoModelPermissions,
    ]

    filterset_fields = [
        "job_title",
        "employment_type",
        "department",
        "reports_to",
        "user__is_active",
        "user__is_staff",
        "user__groups",
    ]

    search_fields = [
        "employee_id",
        "job_title",
        "phone_number",
        "user__username",
        "user__email",
        "user__first_name",
        "user__last_name",
        "department__name",
        "user__groups__name",
        "reports_to__employee_id",
        "reports_to__user__username",
        "reports_to__user__first_name",
        "reports_to__user__last_name",
    ]

    ordering_fields = [
        "start_date",
        "job_title",
        "employee_id",
        "user__first_name",
        "user__last_name",
    ]

    def get_serializer_class(self):
        if self.action in ("list", "retrieve"):
            return StaffProfileReadSerializer

        return StaffProfileWriteSerializer

    def destroy(self, request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied(
                "You do not have permission to perform this operation."
            )

        return super().destroy(request, *args, **kwargs)


class DepartmentViewSet(viewsets.ModelViewSet):
    """API endpoint for departments."""

    today = timezone.localdate()

    active_leadership_queryset = (
        DepartmentLeadership.objects.select_related(
            "manager__user",
            "manager__department",
            "created_by",
        )
        .filter(active_from__lte=today)
        .filter(Q(active_until__isnull=True) | Q(active_until__gte=today))
        .order_by(
            "-is_primary",
            "manager__user__first_name",
            "manager__user__last_name",
        )
    )

    queryset = Department.objects.prefetch_related(
        Prefetch(
            "leadership_assignments",
            queryset=active_leadership_queryset,
            to_attr="active_leaderships",
        )
    )

    serializer_class = DepartmentSerializer

    permission_classes = [
        IsAdminUser,
        StrictDjangoModelPermissions,
    ]

    search_fields = ["name", "code"]
    ordering_fields = ["name"]


class DepartmentLeadershipViewSet(viewsets.ModelViewSet):
    queryset = DepartmentLeadership.objects.select_related(
        "department",
        "manager",
        "manager__user",
        "manager__department",
        "created_by",
    ).all()

    permission_classes = [
        IsAuthenticated,
        CanManageDepartmentLeadership,
    ]

    filterset_fields = [
        "department",
        "manager",
        "leadership_type",
        "is_primary",
        "active_from",
        "active_until",
    ]

    search_fields = [
        "department__name",
        "department__code",
        "manager__employee_id",
        "manager__user__username",
        "manager__user__email",
        "manager__user__first_name",
        "manager__user__last_name",
        "manager__job_title",
    ]

    ordering_fields = [
        "active_from",
        "active_until",
        "created_at",
        "updated_at",
        "department__name",
        "manager__user__first_name",
        "manager__user__last_name",
    ]

    ordering = [
        "department__name",
        "-is_primary",
        "manager__user__first_name",
    ]

    def get_serializer_class(self):
        if self.action in ("list", "retrieve"):
            return DepartmentLeadershipReadSerializer

        return DepartmentLeadershipWriteSerializer

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def destroy(self, request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied(
                "Only a superuser can permanently delete "
                "a department leadership record. Use PATCH "
                "to set active_until instead."
            )

        return super().destroy(
            request,
            *args,
            **kwargs,
        )


class RoleViewSet(viewsets.ModelViewSet):
    """Staff-only roles API requiring action-specific accounts role permissions.

    Actors cannot grant permissions they do not hold. New CEO/CTO roles receive
    all current permissions; later explicit removals are not automatically restored.
    """

    queryset = Role.objects.all()
    serializer_class = RoleSerializer
    permission_classes = [IsAdminUser, StrictDjangoModelPermissions]

    # --- Filtering, Search, and Ordering ---
    search_fields = ["name"]
    ordering_fields = ["name"]


class PermissionViewSet(viewsets.ReadOnlyModelViewSet):
    """
    API endpoint to view available permissions in the system.
    This is a read-only endpoint.
    Requires staff status and auth.view_permission (or superuser permission bypass).
    """

    queryset = Permission.objects.all()
    serializer_class = PermissionSerializer
    permission_classes = [IsAdminUser, StrictDjangoModelPermissions]
    pagination_class = None


class CurrentUserView(RetrieveAPIView):
    """
    API endpoint to retrieve the currently authenticated user's data,
    including their linked staff profile.
    """

    serializer_class = CurrentUserSerializer
    permission_classes = [IsAuthenticated]

    def get_object(self):
        return self.request.user


class SelfProfileUpdateView(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def patch(self, request):
        serializer = SelfProfileUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        user = request.user
        profile = user.profile
        user_fields = {"first_name", "last_name"}
        for field in user_fields & values.keys():
            setattr(user, field, values[field])
        if user_fields & values.keys():
            user.save(update_fields=list(user_fields & values.keys()))
        profile_fields = set(values) - user_fields
        for field in profile_fields:
            setattr(profile, field, values[field])
        if profile_fields:
            profile.save(update_fields=list(profile_fields))
        create_audit_log(
            user=user,
            target_user=user,
            event_category=AuditLog.EventCategory.SECURITY,
            event_type=AuditLog.EventType.UPDATE,
            status=AuditLog.EventStatus.SUCCESS,
            request=request,
            metadata={"source": "self_profile", "fields": sorted(values)},
        )
        return Response(CurrentUserSerializer(user).data)


class SelfProfilePictureView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request):
        path = request.user.profile_picture_storage_path
        if not path:
            return Response(status=status.HTTP_404_NOT_FOUND)
        if not is_profile_picture_path_owned(request.user, path):
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            downloaded = read_profile_picture(path)
        except Exception:
            return Response(
                {"detail": "The profile picture is temporarily unavailable."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        response = HttpResponse(downloaded.file_object, content_type="image/webp")
        response["Cache-Control"] = "private, max-age=300"
        return response

    @transaction.atomic
    def post(self, request):
        processed, size_bytes = process_profile_picture(request.FILES.get("file"))
        user = request.user
        old_path = user.profile_picture_storage_path
        new_path = upload_profile_picture(
            user=user,
            file_object=processed,
            size_bytes=size_bytes,
        )
        user.profile_picture_storage_path = new_path
        user.profile_picture_mime_type = "image/webp"
        user.profile_picture_updated_at = timezone.now()
        user.save(
            update_fields=[
                "profile_picture_storage_path",
                "profile_picture_mime_type",
                "profile_picture_updated_at",
            ]
        )
        if old_path and old_path != new_path and is_profile_picture_path_owned(
            user,
            old_path,
        ):
            delete_profile_picture(old_path)
        create_audit_log(
            user=request.user,
            target_user=request.user,
            event_category=AuditLog.EventCategory.SECURITY,
            event_type=AuditLog.EventType.UPDATE,
            status=AuditLog.EventStatus.SUCCESS,
            request=request,
            metadata={"source": "self_profile_picture", "action": "upload"},
        )
        return Response(CurrentUserSerializer(request.user).data, status=status.HTTP_200_OK)

    @transaction.atomic
    def delete(self, request):
        user = request.user
        old_path = user.profile_picture_storage_path
        if old_path:
            delete_profile_picture(old_path)
            user.profile_picture_storage_path = ""
            user.profile_picture_mime_type = ""
            user.profile_picture_updated_at = None
            user.save(
                update_fields=[
                    "profile_picture_storage_path",
                    "profile_picture_mime_type",
                    "profile_picture_updated_at",
                ]
            )
        create_audit_log(
            user=request.user,
            target_user=request.user,
            event_category=AuditLog.EventCategory.SECURITY,
            event_type=AuditLog.EventType.UPDATE,
            status=AuditLog.EventStatus.SUCCESS,
            request=request,
            metadata={"source": "self_profile_picture", "action": "delete"},
        )
        return Response(CurrentUserSerializer(request.user).data)


class AuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AuditLog.objects.select_related("user", "target_user").all()

    serializer_class = AuditLogSerializer
    permission_classes = [
        IsAuthenticated,
        CanViewAuditLogs,
    ]

    filterset_fields = [
        "user",
        "target_user",
        "event_category",
        "event_type",
        "status",
        "app_label",
        "resource",
        "action",
    ]

    search_fields = [
        "user__username",
        "user__email",
        "target_user__username",
        "target_user__email",
        "username_attempted",
        "object_id",
    ]

    ordering_fields = [
        "created_at",
        "event_type",
        "status",
    ]

    @action(
        detail=False,
        methods=["get"],
        url_path="summary",
        permission_classes=[IsAuthenticated, IsSecurityExecutive],
    )
    def summary(self, request):
        try:
            summary = get_cached_audit_summary(
                request.query_params.get("range", "month")
            )
        except ValueError as exc:
            return Response(
                {
                    "detail": str(exc),
                    "code": "invalid_summary_range",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(summary, status=status.HTTP_200_OK)

    @action(
        detail=False,
        methods=["get"],
        url_path="ai-insight",
        permission_classes=[IsAuthenticated, IsSecurityExecutive],
    )
    def ai_insight(self, request):
        range_name = request.query_params.get("range", "month")

        try:
            result = get_cached_audit_ai_insight(range_name)
        except ValueError as exc:
            return Response(
                {
                    "detail": str(exc),
                    "code": "invalid_summary_range",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        except RuntimeError:
            return Response(
                {
                    "detail": "AI audit insight is temporarily unavailable.",
                    "code": "ai_insight_unavailable",
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except Exception:
            return Response(
                {
                    "detail": "AI audit insight could not be generated.",
                    "code": "ai_insight_failed",
                },
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response(result, status=status.HTTP_200_OK)


class LoginActivityViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = AuditLogSerializer
    permission_classes = [
        IsAuthenticated,
        CanViewAuditLogs,
    ]

    filterset_fields = [
        "user",
        "status",
        "event_type",
    ]

    search_fields = [
        "user__username",
        "user__email",
        "username_attempted",
        "ip_address",
    ]

    ordering_fields = [
        "created_at",
        "event_type",
        "status",
    ]

    def get_queryset(self):
        return AuditLog.objects.select_related("user", "target_user").filter(
            event_type__in=[
                AuditLog.EventType.LOGIN_SUCCESS,
                AuditLog.EventType.LOGIN_FAILED,
                AuditLog.EventType.LOGOUT,
                AuditLog.EventType.DEFAULT_PASSWORD_LOGIN_BLOCKED,
                AuditLog.EventType.PASSWORD_RESET_LINK_SENT,
                AuditLog.EventType.PASSWORD_RESET_COMPLETED,
                AuditLog.EventType.PASSWORD_RESET_FAILED,
            ]
        )

    @action(
        detail=False,
        methods=["get"],
        url_path="summary",
        permission_classes=[IsAuthenticated, IsSecurityExecutive],
    )
    def summary(self, request):
        try:
            summary = get_cached_login_summary(
                request.query_params.get("range", "month")
            )
        except ValueError as exc:
            return Response(
                {
                    "detail": str(exc),
                    "code": "invalid_summary_range",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(summary, status=status.HTTP_200_OK)

    @action(
        detail=False,
        methods=["get"],
        url_path="ai-insight",
        permission_classes=[IsAuthenticated, IsSecurityExecutive],
    )
    def ai_insight(self, request):
        range_name = request.query_params.get("range", "month")

        try:
            result = get_cached_login_ai_insight(range_name)
        except ValueError as exc:
            return Response(
                {
                    "detail": str(exc),
                    "code": "invalid_summary_range",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        except RuntimeError:
            return Response(
                {
                    "detail": ("AI security insight is temporarily unavailable."),
                    "code": "ai_insight_unavailable",
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except Exception:
            # Log the real exception server-side, but do not expose
            # provider/API details to the client.
            return Response(
                {
                    "detail": ("AI security insight could not be generated."),
                    "code": "ai_insight_failed",
                },
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response(result, status=status.HTTP_200_OK)


@api_view(["GET", "HEAD"])
@permission_classes([AllowAny])
def health_check(request):
    if request.method == "HEAD":
        return HttpResponse("OK", status=200)
    return JsonResponse({"status": "ok", "message": "Server is running"})
