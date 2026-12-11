from datetime import timedelta

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.models import Permission
from django.contrib.auth.password_validation import validate_password
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed, ValidationError
from rest_framework_simplejwt.serializers import (
    TokenObtainPairSerializer,
    TokenRefreshSerializer,
)
from rest_framework_simplejwt.tokens import RefreshToken

from .auth_security import (
    company_email_is_allowed,
    client_ip_for_request,
    create_managed_session_tokens,
    consume_remembered_browser,
    create_mfa_challenge,
    create_passkey_login_challenge,
    decrypt_totp_secret,
    effective_mfa_methods,
    get_mfa_settings,
    login_email_is_allowed,
    record_login_failure,
    resend_email_challenge,
    throttle_is_blocked,
    validate_session_context,
    verify_email_challenge,
    verify_totp_code,
)
from .system_health import can_view_system_health
from .models import (
    AuditLog,
    AuthenticationSession,
    Department,
    DepartmentLeadership,
    PasswordResetCode,
    Role,
    StaffProfile,
    User,
    MFAChallenge,
    MFASettings,
    PasskeyCredential,
)
from .utils import (
    create_audit_log,
    create_password_reset_code,
    get_valid_password_reset_code,
    send_password_reset_email,
)


DJANGO_ACTION_MAP = {
    "add": "create",
    "change": "edit",
    "delete": "delete",
    "view": "view",
}


def format_permission(permission: Permission) -> str:
    """
    Convert Django permission format:
    crm.change_party

    Into frontend format:
    crm.party.edit
    """
    app_label = permission.content_type.app_label
    codename = permission.codename

    try:
        django_action, resource = codename.split("_", 1)
    except ValueError:
        return f"{app_label}.{codename}"

    action = DJANGO_ACTION_MAP.get(django_action, django_action)

    return f"{app_label}.{resource}.{action}"


def get_client_ip(request):
    if not request:
        return None

    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")

    if x_forwarded_for:
        return x_forwarded_for.split(",")[0].strip()

    return request.META.get("REMOTE_ADDR")


def get_user_agent(request):
    if not request:
        return ""

    return request.META.get("HTTP_USER_AGENT", "")


class HolanTokenObtainPairSerializer(TokenObtainPairSerializer):
    remember_browser = serializers.BooleanField(required=False, write_only=True)

    def validate(self, attrs):
        request = self.context.get("request")
        username = attrs.get(self.username_field, "").strip()
        password = attrs.get("password", "")
        ip_address = client_ip_for_request(request)
        generic_error = "No active account found with the given credentials"

        if throttle_is_blocked(email=username, ip_address=ip_address):
            self.log_failed_login(request=request, username=username, error="throttled")
            raise AuthenticationFailed(generic_error)

        self.user = authenticate(request=request, username=username, password=password)
        if (
            self.user is None
            or username.casefold() != self.user.email.casefold()
            or not login_email_is_allowed(self.user)
        ):
            record_login_failure(email=username, ip_address=ip_address)
            self.log_failed_login(request=request, username=username, error="invalid")
            raise AuthenticationFailed(generic_error)

        if self.user.must_change_password:
            self.handle_default_password_login(request=request, username=username)
            raise ValidationError(
                {
                    "detail": "Password change required. A reset link has been sent to your email.",
                    "code": "password_change_required",
                    "reset_required": True,
                }
            )

        if settings.APP_ENV == "development":
            session, tokens = create_managed_session_tokens(self.user, request)
            create_audit_log(
                user=self.user,
                event_category=AuditLog.EventCategory.AUTH,
                event_type=AuditLog.EventType.LOGIN_SUCCESS,
                status=AuditLog.EventStatus.SUCCESS,
                username_attempted=self.user.email,
                request=request,
                metadata={
                    "session_id": str(session.id),
                    "method": "development_password",
                },
            )
            return tokens

        methods = effective_mfa_methods(self.user)
        remembered = request.headers.get("X-Holansl-Remembered-Browser") if request else None
        if not methods or consume_remembered_browser(self.user, remembered):
            _session, tokens = create_managed_session_tokens(self.user, request)
            tokens["remembered_browser_used"] = bool(remembered)
            return tokens

        default_method = MFAChallenge.Method.EMAIL if MFAChallenge.Method.EMAIL in methods else methods[0]
        remember_browser = bool(attrs.get("remember_browser")) and get_mfa_settings(
            self.user
        ).remember_browser_enabled
        try:
            if default_method == MFAChallenge.Method.PASSKEY:
                challenge, options = create_passkey_login_challenge(self.user, request)
                challenge.remember_browser = remember_browser
                challenge.save(update_fields=["remember_browser"])
            else:
                options = None
                challenge = create_mfa_challenge(
                    self.user,
                    request,
                    default_method,
                    remember_browser=remember_browser,
                )
        except Exception:
            raise serializers.ValidationError(
                {"detail": "Sign-in code could not be sent. Please try again."}
            ) from None

        response = {
            "mfa_required": True,
            "challenge_id": str(challenge.id),
            "expires_in": 300,
            "email_hint": self._email_hint(self.user.email),
            "mfa_methods": methods,
            "default_mfa_method": default_method,
            "remembered_browser_expired": bool(remembered),
            "remember_browser_allowed": get_mfa_settings(
                self.user
            ).remember_browser_enabled,
        }
        if options is not None:
            response["passkey_options"] = options
        return response

    @staticmethod
    def _email_hint(email):
        local, domain = email.split("@", 1)
        return f"{local[:2]}{'*' * max(2, len(local) - 2)}@{domain}"

    def log_failed_login(self, request, username, error):
        UserModel = get_user_model()

        user = (
            UserModel.objects.filter(username=username).first()
            or UserModel.objects.filter(email=username).first()
        )

        create_audit_log(
            user=user,
            event_category=AuditLog.EventCategory.AUTH,
            event_type=AuditLog.EventType.LOGIN_FAILED,
            status=AuditLog.EventStatus.FAILED,
            username_attempted=username,
            request=request,
            metadata={
                "error": error,
                "path": request.path if request else "",
                "method": request.method if request else "",
            },
        )

    def handle_default_password_login(self, request, username):
        reset_code, raw_token = create_password_reset_code(
            self.user,
            request=request,
            purpose=PasswordResetCode.Purpose.DEFAULT_PASSWORD_CHANGE,
        )

        try:
            email_result = send_password_reset_email(
                self.user,
                raw_token,
                purpose=PasswordResetCode.Purpose.DEFAULT_PASSWORD_CHANGE,
            )
        except Exception:
            reset_code.delete()

            create_audit_log(
                user=self.user,
                target_user=self.user,
                event_category=AuditLog.EventCategory.SECURITY,
                event_type=AuditLog.EventType.PASSWORD_RESET_EMAIL_FAILED,
                status=AuditLog.EventStatus.FAILED,
                username_attempted=username,
                request=request,
                metadata={
                    "reason": "Resend failed to accept the email.",
                    "purpose": (PasswordResetCode.Purpose.DEFAULT_PASSWORD_CHANGE),
                },
            )

            raise ValidationError(
                {
                    "detail": (
                        "Password change is required, but the reset email "
                        "could not be sent. Please try again."
                    ),
                    "code": "password_reset_email_failed",
                    "reset_required": True,
                }
            )

        create_audit_log(
            user=self.user,
            event_category=AuditLog.EventCategory.SECURITY,
            event_type=AuditLog.EventType.DEFAULT_PASSWORD_LOGIN_BLOCKED,
            status=AuditLog.EventStatus.FAILED,
            username_attempted=username,
            request=request,
            metadata={
                "reason": "User must change default password before login.",
            },
        )

        create_audit_log(
            user=self.user,
            target_user=self.user,
            event_category=AuditLog.EventCategory.SECURITY,
            event_type=AuditLog.EventType.PASSWORD_RESET_LINK_SENT,
            status=AuditLog.EventStatus.SUCCESS,
            username_attempted=username,
            request=request,
            metadata={
                "reset_code_id": str(reset_code.id),
                "expires_at": reset_code.expires_at.isoformat(),
                "email_id": email_result.get("email_id"),
                "purpose": reset_code.purpose,
            },
        )


class EmailMFAVerifySerializer(serializers.Serializer):
    challenge_id = serializers.UUIDField()
    code = serializers.RegexField(r"^\d{6}$", write_only=True)

    def validate(self, attrs):
        challenge = MFAChallenge.objects.select_related("user").filter(
            id=attrs["challenge_id"],
            method=MFAChallenge.Method.TOTP,
            purpose=MFAChallenge.Purpose.LOGIN,
            consumed_at__isnull=True,
            expires_at__gt=timezone.now(),
            attempts__lt=5,
        ).first()
        if challenge:
            settings_row = get_mfa_settings(challenge.user)
            secret = decrypt_totp_secret(settings_row.totp_secret_encrypted)
            valid = bool(secret) and verify_totp_code(secret, attrs["code"])
            if valid:
                challenge.consumed_at = timezone.now()
                challenge.save(update_fields=["consumed_at"])
                session, tokens = create_managed_session_tokens(
                    challenge.user, self.context.get("request")
                )
            else:
                challenge.attempts += 1
                challenge.save(update_fields=["attempts"])
                session, tokens = None, None
        else:
            session, tokens = verify_email_challenge(
                challenge_id=attrs["challenge_id"],
                code=attrs["code"],
                request=self.context.get("request"),
            )
        if not session:
            raise serializers.ValidationError(
                {"detail": "The sign-in code is invalid or expired."}
            )
        attrs["session"] = session
        attrs["tokens"] = tokens
        return attrs


class EmailMFAResendSerializer(serializers.Serializer):
    challenge_id = serializers.UUIDField()

    def validate(self, attrs):
        try:
            challenge = MFAChallenge.objects.filter(
                id=attrs["challenge_id"], method=MFAChallenge.Method.EMAIL
            ).first()
            accepted = bool(challenge) and resend_email_challenge(attrs["challenge_id"])
        except Exception:
            accepted = False
        if not accepted:
            raise serializers.ValidationError(
                {"detail": "A new code cannot be sent yet. Please wait and try again."}
            )
        return attrs


class SelectMFAMethodSerializer(serializers.Serializer):
    challenge_id = serializers.UUIDField()
    method = serializers.ChoiceField(choices=MFAChallenge.Method.choices)
    remember_browser = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        challenge = MFAChallenge.objects.filter(
            id=attrs["challenge_id"],
            purpose=MFAChallenge.Purpose.LOGIN,
            consumed_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).first()
        if not challenge or attrs["method"] not in effective_mfa_methods(challenge.user):
            raise serializers.ValidationError({"detail": "That sign-in method is unavailable."})
        attrs["challenge"] = challenge
        return attrs


class MFASettingsSerializer(serializers.ModelSerializer):
    passkey_enabled = serializers.SerializerMethodField()
    methods = serializers.SerializerMethodField()
    disable_expires_at = serializers.DateTimeField(
        source="mfa_disabled_until", read_only=True
    )

    class Meta:
        model = MFASettings
        fields = (
            "email_enabled",
            "totp_enabled",
            "remember_browser_enabled",
            "passkey_enabled",
            "methods",
            "disable_expires_at",
        )
        read_only_fields = ("passkey_enabled", "methods", "disable_expires_at")

    def get_passkey_enabled(self, obj):
        return obj.user.passkey_credentials.filter(revoked_at__isnull=True).exists()

    def get_methods(self, obj):
        return effective_mfa_methods(obj.user)


class TOTPSetupVerifySerializer(serializers.Serializer):
    code = serializers.RegexField(r"^\d{6}$")

    def validate(self, attrs):
        settings_row = get_mfa_settings(self.context["request"].user)
        secret = decrypt_totp_secret(settings_row.totp_pending_secret_encrypted)
        if (
            not secret
            or not settings_row.totp_pending_created_at
            or settings_row.totp_pending_created_at
            <= timezone.now() - timedelta(minutes=5)
            or not verify_totp_code(secret, attrs["code"])
        ):
            raise serializers.ValidationError({"code": "The authenticator code is invalid."})
        settings_row.totp_secret_encrypted = settings_row.totp_pending_secret_encrypted
        settings_row.totp_pending_secret_encrypted = ""
        settings_row.totp_pending_created_at = None
        settings_row.totp_enabled = True
        settings_row.mfa_disabled_until = None
        settings_row.save(
            update_fields=[
                "totp_secret_encrypted",
                "totp_pending_secret_encrypted",
                "totp_pending_created_at",
                "totp_enabled",
                "mfa_disabled_until",
                "updated_at",
            ]
        )
        return attrs


class SessionTokenRefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        refresh = RefreshToken(attrs["refresh"])
        session_id = refresh.get("sid")
        session = AuthenticationSession.objects.filter(
            id=session_id,
            user_id=refresh.get("user_id"),
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).first()
        if not session:
            raise AuthenticationFailed("Session has expired.", code="session_expired")
        if not validate_session_context(session, self.context.get("request")):
            raise AuthenticationFailed(
                "Session verification required.", code="session_risk_detected"
            )
        return super().validate(attrs)


class AuthenticationSessionSerializer(serializers.ModelSerializer):
    current = serializers.SerializerMethodField()
    active = serializers.BooleanField(source="is_active", read_only=True)

    class Meta:
        model = AuthenticationSession
        fields = (
            "id",
            "ip_address",
            "user_agent",
            "country_code",
            "region",
            "city",
            "risk_status",
            "risk_reason",
            "created_at",
            "last_seen_at",
            "expires_at",
            "revoked_at",
            "active",
            "current",
        )

    def get_current(self, obj):
        return str(obj.id) == self.context.get("current_session_id")


class PasskeyCredentialSerializer(serializers.ModelSerializer):
    class Meta:
        model = PasskeyCredential
        fields = ("id", "name", "created_at", "last_used_at", "revoked_at")
        read_only_fields = fields


class RoleSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Role
        fields = ("id", "name")


class DepartmentSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Department
        fields = ("id", "name", "code")


class UserSummarySerializer(serializers.ModelSerializer):
    roles = RoleSummarySerializer(
        source="groups",
        many=True,
        read_only=True,
    )

    class Meta:
        model = User
        fields = (
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
            "is_active",
            "is_staff",
            "roles",
        )


class ReportingStaffSummarySerializer(serializers.ModelSerializer):
    user = UserSummarySerializer(read_only=True)

    department = DepartmentSummarySerializer(read_only=True)

    class Meta:
        model = StaffProfile

        fields = (
            "id",
            "employee_id",
            "job_title",
            "department",
            "user",
        )


class StaffProfileReadSerializer(serializers.ModelSerializer):
    user = UserSummarySerializer(read_only=True)

    department = DepartmentSummarySerializer(read_only=True)

    reports_to = ReportingStaffSummarySerializer(read_only=True)

    class Meta:
        model = StaffProfile

        fields = (
            "id",
            "employee_id",
            "job_title",
            "employment_type",
            "start_date",
            "end_date",
            "phone_number",
            "address",
            "middle_name",
            "sex",
            "date_of_birth",
            "nationality",
            "department",
            "reports_to",
            "user",
        )


class UserWriteSerializer(serializers.ModelSerializer):
    roles = serializers.PrimaryKeyRelatedField(
        source="groups",
        queryset=Role.objects.all(),
        many=True,
        required=False,
    )

    class Meta:
        model = User
        fields = (
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
            "is_active",
            "is_staff",
            "roles",
        )
        read_only_fields = ("id",)

    def to_internal_value(self, data):
        mutable_data = data.copy()

        # Silently discard password from this endpoint.
        mutable_data.pop("password", None)

        return super().to_internal_value(mutable_data)

    def validate_email(self, value):
        normalized = value.strip().casefold()
        if not company_email_is_allowed(normalized):
            if not (
                self.instance
                and self.instance.is_superuser
                and normalized == "aderemijoseph@live.com"
            ):
                raise serializers.ValidationError(
                    "Staff email addresses must use the holansl.com domain."
                )
        return normalized

    def update(self, instance, validated_data):
        roles = validated_data.pop("groups", None)

        instance = super().update(instance, validated_data)

        if roles is not None:
            instance.groups.set(roles)

        return instance


class PasswordResetVerifySerializer(serializers.Serializer):
    code = serializers.CharField(write_only=True)

    def validate(self, attrs):
        request = self.context.get("request")
        raw_code = attrs["code"]

        reset_code = get_valid_password_reset_code(raw_code)

        if not reset_code:
            create_audit_log(
                event_category=AuditLog.EventCategory.SECURITY,
                event_type=AuditLog.EventType.PASSWORD_RESET_FAILED,
                status=AuditLog.EventStatus.FAILED,
                request=request,
                metadata={"reason": "Invalid or expired reset code."},
            )
            raise ValidationError(
                {
                    "detail": "Password reset link is invalid or has expired.",
                    "code": "reset_link_invalid_or_expired",
                }
            )

        if not reset_code.opened_at:
            reset_code.opened_at = timezone.now()
            reset_code.save(update_fields=["opened_at"])

        create_audit_log(
            user=reset_code.user,
            target_user=reset_code.user,
            event_category=AuditLog.EventCategory.SECURITY,
            event_type=AuditLog.EventType.PASSWORD_RESET_CODE_VERIFIED,
            status=AuditLog.EventStatus.SUCCESS,
            request=request,
            metadata={"reset_code_id": str(reset_code.id)},
        )

        attrs["reset_code"] = reset_code
        return attrs


class PasswordResetConfirmSerializer(serializers.Serializer):
    code = serializers.CharField(write_only=True)
    password = serializers.CharField(write_only=True)
    password_confirm = serializers.CharField(write_only=True)

    def validate(self, attrs):
        request = self.context.get("request")
        raw_code = attrs["code"]
        password = attrs["password"]
        password_confirm = attrs["password_confirm"]

        reset_code = get_valid_password_reset_code(raw_code)

        if not reset_code:
            create_audit_log(
                event_category=AuditLog.EventCategory.SECURITY,
                event_type=AuditLog.EventType.PASSWORD_RESET_FAILED,
                status=AuditLog.EventStatus.FAILED,
                request=request,
                metadata={"reason": "Invalid or expired reset code."},
            )
            raise ValidationError(
                {
                    "detail": "Password reset link is invalid or has expired.",
                    "code": "reset_link_invalid_or_expired",
                }
            )

        if password != password_confirm:
            raise ValidationError(
                {
                    "password_confirm": "Passwords do not match.",
                    "code": "password_mismatch",
                }
            )

        if password == settings.DEFAULT_STAFF_PASSWORD:
            raise ValidationError(
                {
                    "password": "You cannot use the default password as your new password.",
                    "code": "default_password_not_allowed",
                }
            )

        validate_password(password, user=reset_code.user)

        attrs["reset_code"] = reset_code
        return attrs

    def save(self, **kwargs):
        request = self.context.get("request")
        reset_code = self.validated_data["reset_code"]
        password = self.validated_data["password"]
        user = reset_code.user

        user.set_password(password)
        user.must_change_password = False
        user.save(update_fields=["password", "must_change_password"])

        AuthenticationSession.objects.filter(user=user, revoked_at__isnull=True).update(
            revoked_at=timezone.now(), revoke_reason="password_reset"
        )

        reset_code.used_at = timezone.now()
        reset_code.save(update_fields=["used_at"])

        create_audit_log(
            user=user,
            target_user=user,
            event_category=AuditLog.EventCategory.SECURITY,
            event_type=AuditLog.EventType.PASSWORD_RESET_COMPLETED,
            status=AuditLog.EventStatus.SUCCESS,
            request=request,
            metadata={"reset_code_id": str(reset_code.id)},
        )

        return user


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField(write_only=True)

    def validate_email(self, value):
        return value.strip().lower()

    def save(self, **kwargs):
        request = self.context.get("request")
        email = self.validated_data["email"]

        UserModel = get_user_model()

        user = UserModel.objects.filter(
            email__iexact=email,
            is_active=True,
        ).first()

        # Do not disclose whether the account exists.
        if not user:
            create_audit_log(
                event_category=AuditLog.EventCategory.SECURITY,
                event_type=AuditLog.EventType.PASSWORD_RESET_REQUESTED,
                status=AuditLog.EventStatus.SUCCESS,
                username_attempted=email,
                request=request,
                metadata={
                    "account_found": False,
                    "response_obscured": True,
                },
            )
            return None

        create_audit_log(
            user=user,
            target_user=user,
            event_category=AuditLog.EventCategory.SECURITY,
            event_type=AuditLog.EventType.PASSWORD_RESET_REQUESTED,
            status=AuditLog.EventStatus.SUCCESS,
            username_attempted=email,
            request=request,
            metadata={
                "account_found": True,
                "purpose": PasswordResetCode.Purpose.PASSWORD_RESET,
            },
        )

        reset_code, raw_token = create_password_reset_code(
            user,
            request=request,
            purpose=PasswordResetCode.Purpose.PASSWORD_RESET,
        )

        try:
            email_result = send_password_reset_email(
                user,
                raw_token,
                purpose=PasswordResetCode.Purpose.PASSWORD_RESET,
            )
        except Exception:
            reset_code.delete()

            create_audit_log(
                user=user,
                target_user=user,
                event_category=AuditLog.EventCategory.SECURITY,
                event_type=AuditLog.EventType.PASSWORD_RESET_EMAIL_FAILED,
                status=AuditLog.EventStatus.FAILED,
                username_attempted=email,
                request=request,
                metadata={
                    "reason": "Resend failed to accept the email.",
                    "purpose": PasswordResetCode.Purpose.PASSWORD_RESET,
                },
            )
            raise serializers.ValidationError(
                {
                    "detail": (
                        "The password reset request could not be "
                        "processed. Please try again."
                    ),
                    "code": "password_reset_email_failed",
                }
            )

        create_audit_log(
            user=user,
            target_user=user,
            event_category=AuditLog.EventCategory.SECURITY,
            event_type=AuditLog.EventType.PASSWORD_RESET_LINK_SENT,
            status=AuditLog.EventStatus.SUCCESS,
            username_attempted=email,
            request=request,
            metadata={
                "reset_code_id": str(reset_code.id),
                "expires_at": reset_code.expires_at.isoformat(),
                "email_id": email_result.get("email_id"),
                "purpose": reset_code.purpose,
            },
        )

        return user


class UserSerializer(serializers.ModelSerializer):
    """
    Updated serializer for the User model to allow assigning roles.
    """

    # profile = StaffProfileSerializer(read_only=True)
    roles = serializers.PrimaryKeyRelatedField(
        many=True, queryset=Role.objects.all(), source="groups"
    )

    class Meta:
        model = User
        fields = (
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
            "password",
            "profile",
            "roles",
        )
        extra_kwargs = {
            "password": {"write_only": True, "style": {"input_type": "password"}}
        }

    def create(self, validated_data):
        request = self.context.get("request")
        roles = validated_data.pop("groups", [])

        validated_data.pop("password", None)

        user = User.objects.create_user(
            **validated_data,
            password=settings.DEFAULT_STAFF_PASSWORD,
        )
        user.must_change_password = True
        user.save(update_fields=["must_change_password"])

        user.groups.set(roles)

        create_audit_log(
            user=request.user if request and request.user.is_authenticated else None,
            target_user=user,
            event_category=AuditLog.EventCategory.SECURITY,
            event_type=AuditLog.EventType.ACCOUNT_CREATED,
            status=AuditLog.EventStatus.SUCCESS,
            request=request,
            metadata={
                "created_user_id": str(user.id),
                "created_username": user.username,
                "created_email": user.email,
                "roles": list(user.groups.values_list("name", flat=True)),
            },
        )

        return user

    def validate_email(self, value):
        normalized = value.strip().casefold()
        if not company_email_is_allowed(normalized):
            raise serializers.ValidationError(
                "Staff email addresses must use the holansl.com domain."
            )
        return normalized

    def update(self, instance, validated_data):
        """
        Custom update method to handle password hashing.
        """
        if "password" in validated_data:
            password = validated_data.pop("password")
            instance.set_password(password)

        return super().update(instance, validated_data)


class UserCreateNestedSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ("username", "email", "first_name", "last_name")
        extra_kwargs = {
            "password": {"write_only": True, "style": {"input_type": "password"}}
        }

    def validate_email(self, value):
        normalized = value.strip().casefold()
        if not company_email_is_allowed(normalized):
            raise serializers.ValidationError(
                "Staff email addresses must use the holansl.com domain."
            )
        return normalized


class StaffProfileWriteSerializer(serializers.ModelSerializer):
    user = UserCreateNestedSerializer(write_only=True, required=False)

    roles = serializers.PrimaryKeyRelatedField(
        queryset=Role.objects.all(),
        many=True,
        write_only=True,
        required=False,
    )

    is_active = serializers.BooleanField(
        write_only=True,
        required=False,
    )

    is_staff = serializers.BooleanField(
        write_only=True,
        required=False,
    )

    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(),
        required=False,
        allow_null=True,
    )

    reports_to = serializers.PrimaryKeyRelatedField(
        queryset=StaffProfile.objects.select_related(
            "user",
            "department",
        ),
        required=False,
        allow_null=True,
    )

    class Meta:
        model = StaffProfile
        fields = (
            "id",
            "user",
            "employee_id",
            "job_title",
            "employment_type",
            "start_date",
            "end_date",
            "phone_number",
            "address",
            "middle_name",
            "sex",
            "date_of_birth",
            "nationality",
            "department",
            "reports_to",
            "roles",
            "is_active",
            "is_staff",
        )
        read_only_fields = ("id", "employee_id")

    def to_internal_value(self, data):
        mutable_data = data.copy()

        mutable_data.pop("password", None)

        user_data = mutable_data.get("user")
        if isinstance(user_data, dict):
            user_data = user_data.copy()
            user_data.pop("password", None)
            mutable_data["user"] = user_data

        return super().to_internal_value(mutable_data)

    def validate_reports_to(self, reports_to):
        if reports_to is None:
            return None

        if self.instance and reports_to.pk == self.instance.pk:
            raise serializers.ValidationError(
                "A staff member cannot report to themselves."
            )

        if not reports_to.user.is_active:
            raise serializers.ValidationError(
                "The selected reporting manager is inactive."
            )

        if reports_to.end_date and reports_to.end_date < timezone.localdate():
            raise serializers.ValidationError(
                "The selected reporting manager's employment has ended."
            )

        return reports_to

    def validate(self, attrs):
        attrs = super().validate(attrs)

        reports_to = attrs.get(
            "reports_to",
            (self.instance.reports_to if self.instance else None),
        )

        if reports_to is None:
            return attrs

        visited_profile_ids = set()
        current_profile = reports_to

        while current_profile is not None:
            if self.instance and current_profile.pk == self.instance.pk:
                raise serializers.ValidationError(
                    {
                        "reports_to": (
                            "This reporting relationship would "
                            "create a circular hierarchy."
                        )
                    }
                )

            if current_profile.pk in visited_profile_ids:
                raise serializers.ValidationError(
                    {
                        "reports_to": (
                            "The selected reporting chain already "
                            "contains a circular relationship."
                        )
                    }
                )

            visited_profile_ids.add(current_profile.pk)
            current_profile = current_profile.reports_to

        return attrs

    def to_representation(self, instance):
        return StaffProfileReadSerializer(
            instance,
            context=self.context,
        ).data

    def create(self, validated_data):
        request = self.context.get("request")

        user_data = validated_data.pop("user", None)
        roles = validated_data.pop("roles", [])
        validated_data.pop("is_active", None)
        validated_data.pop("is_staff", None)

        if not user_data:
            raise serializers.ValidationError({"user": "User details are required."})

        user = User.objects.create_user(
            **user_data,
            password=settings.DEFAULT_STAFF_PASSWORD,
            is_staff=True,
            is_active=True,
        )

        user.must_change_password = True
        user.save(update_fields=["must_change_password"])

        if roles:
            user.groups.set(roles)

        profile = StaffProfile.objects.create(
            user=user,
            **validated_data,
        )

        create_audit_log(
            user=(request.user if request and request.user.is_authenticated else None),
            target_user=user,
            event_category=AuditLog.EventCategory.SECURITY,
            event_type=AuditLog.EventType.ACCOUNT_CREATED,
            status=AuditLog.EventStatus.SUCCESS,
            request=request,
            metadata={
                "created_user_id": str(user.id),
                "created_username": user.username,
                "created_email": user.email,
                "profile_id": str(profile.id),
                "department_id": (
                    str(profile.department_id) if profile.department_id else None
                ),
                "roles": list(user.groups.values_list("name", flat=True)),
            },
        )

        return profile

    def update(self, instance, validated_data):
        roles = validated_data.pop("roles", None)
        is_active = validated_data.pop("is_active", None)
        is_staff = validated_data.pop("is_staff", None)

        # User creation data is not used during profile update.
        validated_data.pop("user", None)

        instance = super().update(instance, validated_data)

        user_changed = False

        if is_active is not None:
            instance.user.is_active = is_active
            user_changed = True

        if is_staff is not None:
            instance.user.is_staff = is_staff
            user_changed = True

        if user_changed:
            instance.user.save(update_fields=["is_active", "is_staff"])

        if roles is not None:
            instance.user.groups.set(roles)

        return instance


UserSerializer.profile = StaffProfileWriteSerializer(read_only=True, source="profile")


class DepartmentLeadershipReadSerializer(serializers.ModelSerializer):
    department = DepartmentSummarySerializer(read_only=True)

    manager = ReportingStaffSummarySerializer(read_only=True)

    created_by = UserSummarySerializer(read_only=True)

    is_active = serializers.BooleanField(read_only=True)

    class Meta:
        model = DepartmentLeadership

        fields = (
            "id",
            "department",
            "manager",
            "leadership_type",
            "is_primary",
            "active_from",
            "active_until",
            "is_active",
            "created_by",
            "created_at",
            "updated_at",
        )


class DepartmentLeadershipWriteSerializer(serializers.ModelSerializer):
    department = serializers.PrimaryKeyRelatedField(queryset=Department.objects.all())

    manager = serializers.PrimaryKeyRelatedField(
        queryset=StaffProfile.objects.select_related(
            "user",
            "department",
        )
    )

    class Meta:
        model = DepartmentLeadership

        fields = (
            "id",
            "department",
            "manager",
            "leadership_type",
            "is_primary",
            "active_from",
            "active_until",
        )

        read_only_fields = ("id",)

    def validate_manager(self, manager):
        if not manager.user.is_active:
            raise serializers.ValidationError(
                "An inactive staff member cannot be assigned as a department leader."
            )

        return manager

    def validate(self, attrs):
        attrs = super().validate(attrs)

        department = attrs.get(
            "department",
            (self.instance.department if self.instance else None),
        )

        manager = attrs.get(
            "manager",
            (self.instance.manager if self.instance else None),
        )

        leadership_type = attrs.get(
            "leadership_type",
            (
                self.instance.leadership_type
                if self.instance
                else DepartmentLeadership.LeadershipType.MANAGER
            ),
        )

        is_primary = attrs.get(
            "is_primary",
            (self.instance.is_primary if self.instance else False),
        )

        active_from = attrs.get(
            "active_from",
            (self.instance.active_from if self.instance else timezone.localdate()),
        )

        active_until = attrs.get(
            "active_until",
            (self.instance.active_until if self.instance else None),
        )

        if active_until and active_until < active_from:
            raise serializers.ValidationError(
                {"active_until": ("The end date cannot be before the start date.")}
            )

        if manager:
            if active_from < manager.start_date:
                raise serializers.ValidationError(
                    {
                        "active_from": (
                            "Leadership cannot begin before "
                            "the manager's employment start date."
                        )
                    }
                )

            if manager.end_date and active_from > manager.end_date:
                raise serializers.ValidationError(
                    {
                        "active_from": (
                            "Leadership cannot begin after "
                            "the manager's employment end date."
                        )
                    }
                )

        if is_primary and department:
            overlapping_primary = DepartmentLeadership.objects.filter(
                department=department,
                is_primary=True,
            )

            if self.instance:
                overlapping_primary = overlapping_primary.exclude(pk=self.instance.pk)

            if active_until:
                overlapping_primary = overlapping_primary.filter(
                    active_from__lte=active_until
                )

            overlapping_primary = overlapping_primary.filter(
                Q(active_until__isnull=True) | Q(active_until__gte=active_from)
            )

            if overlapping_primary.exists():
                raise serializers.ValidationError(
                    {
                        "is_primary": (
                            "This department already has a "
                            "primary leader during that period."
                        )
                    }
                )

        duplicate_term = DepartmentLeadership.objects.filter(
            department=department,
            manager=manager,
            leadership_type=leadership_type,
            active_from=active_from,
        )

        if self.instance:
            duplicate_term = duplicate_term.exclude(pk=self.instance.pk)

        if duplicate_term.exists():
            raise serializers.ValidationError(
                "This department leadership assignment already exists."
            )

        return attrs

    def to_representation(self, instance):
        return DepartmentLeadershipReadSerializer(
            instance,
            context=self.context,
        ).data


class DepartmentSerializer(serializers.ModelSerializer):
    leaders = serializers.SerializerMethodField()

    class Meta:
        model = Department

        fields = (
            "id",
            "name",
            "code",
            "description",
            "leaders",
        )

        read_only_fields = ("leaders",)

    def get_leaders(self, department):
        prefetched_leaders = getattr(
            department,
            "active_leaderships",
            None,
        )

        if prefetched_leaders is None:
            today = timezone.localdate()

            prefetched_leaders = (
                department.leadership_assignments.select_related(
                    "manager__user",
                    "manager__department",
                    "created_by",
                )
                .filter(active_from__lte=today)
                .filter(Q(active_until__isnull=True) | Q(active_until__gte=today))
            )

        return DepartmentLeadershipReadSerializer(
            prefetched_leaders,
            many=True,
            context=self.context,
        ).data


class PermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Permission
        fields = ("id", "name", "codename")


class RoleSerializer(serializers.ModelSerializer):
    """
    Updated serializer for the Role model to allow assigning permissions.
    """

    permissions = serializers.PrimaryKeyRelatedField(
        many=True, queryset=Permission.objects.all()
    )

    class Meta:
        model = Role
        fields = ("id", "name", "permissions")

    def validate(self, attrs):
        attrs = super().validate(attrs)
        request = self.context.get("request")
        if request is None or request.user.is_superuser:
            return attrs
        permissions = attrs.get("permissions", [])
        name = attrs.get("name", self.instance.name if self.instance else "")
        if name.upper() in {"CEO", "CTO"} and (
            self.instance is None or self.instance.name.upper() != name.upper()
        ):
            permissions = Permission.objects.select_related("content_type").all()
        required = [f"{p.content_type.app_label}.{p.codename}" for p in permissions]
        if not request.user.has_perms(required):
            raise serializers.ValidationError(
                "You cannot grant permissions you do not hold."
            )
        return attrs

    def create(self, validated_data):
        role = super().create(validated_data)
        if role.name.upper() in {"CEO", "CTO"}:
            # DRF's many-to-many write follows the creation signal.
            role.permissions.add(*Permission.objects.values_list("pk", flat=True))
        return role


class CurrentUserStaffProfileSerializer(serializers.ModelSerializer):
    department = DepartmentSummarySerializer(read_only=True)

    reports_to = ReportingStaffSummarySerializer(read_only=True)

    class Meta:
        model = StaffProfile

        fields = (
            "id",
            "employee_id",
            "job_title",
            "employment_type",
            "start_date",
            "end_date",
            "phone_number",
            "address",
            "middle_name",
            "sex",
            "date_of_birth",
            "nationality",
            "department",
            "reports_to",
        )


class SelfProfileUpdateSerializer(serializers.Serializer):
    """Allow a user to update only their approved personal profile fields."""

    first_name = serializers.CharField(required=False, max_length=150, allow_blank=True)
    last_name = serializers.CharField(required=False, max_length=150, allow_blank=True)
    middle_name = serializers.CharField(required=False, max_length=100, allow_blank=True)
    phone_number = serializers.CharField(required=False, max_length=20)
    address = serializers.CharField(required=False, max_length=255, allow_blank=True)
    sex = serializers.ChoiceField(
        required=False,
        choices=StaffProfile.Sex.choices,
        allow_blank=True,
        allow_null=True,
    )
    date_of_birth = serializers.DateField(required=False, allow_null=True)
    nationality = serializers.CharField(required=False, max_length=100, allow_blank=True)


class CurrentUserSerializer(serializers.ModelSerializer):
    roles = serializers.SerializerMethodField()
    permissions = serializers.SerializerMethodField()
    profile = serializers.SerializerMethodField()
    can_view_system_health = serializers.SerializerMethodField()
    profile_picture_url = serializers.SerializerMethodField()
    profile_picture_updated_at = serializers.DateTimeField(read_only=True)

    class Meta:
        model = User
        fields = (
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
            "is_active",
            "is_staff",
            "is_superuser",
            "profile_picture_url",
            "profile_picture_updated_at",
            "roles",
            "permissions",
            "profile",
            "can_view_system_health",
        )

    def get_can_view_system_health(self, obj):
        return can_view_system_health(obj)

    def get_profile(self, obj):
        try:
            profile = obj.profile
        except StaffProfile.DoesNotExist:
            return None
        return CurrentUserStaffProfileSerializer(profile).data

    def get_profile_picture_url(self, obj):
        if not obj.profile_picture_storage_path:
            return None
        return "/account/me/profile-picture/"

    def get_roles(self, obj):
        return list(obj.groups.values_list("name", flat=True))

    def get_permissions(self, obj):
        """
        Return user permissions in frontend format:
        app.resource.action

        Includes both direct user permissions and group/role permissions.
        """
        if not obj.is_active:
            return []

        if obj.is_superuser:
            permissions = Permission.objects.select_related("content_type").all()
        else:
            permission_strings = obj.get_all_permissions()
            codenames_by_app = {}

            for perm in permission_strings:
                app_label, codename = perm.split(".", 1)
                codenames_by_app.setdefault(app_label, set()).add(codename)

            permissions = Permission.objects.select_related("content_type").filter(
                content_type__app_label__in=codenames_by_app.keys()
            )

            permissions = [
                permission
                for permission in permissions
                if permission.codename
                in codenames_by_app.get(permission.content_type.app_label, set())
            ]

        return sorted(format_permission(permission) for permission in permissions)


class AuditUserSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = (
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
        )


class AuditLogSerializer(serializers.ModelSerializer):
    user = AuditUserSummarySerializer(read_only=True)
    target_user = AuditUserSummarySerializer(read_only=True)

    class Meta:
        model = AuditLog
        fields = (
            "id",
            "user",
            "target_user",
            "event_category",
            "event_type",
            "status",
            "username_attempted",
            "app_label",
            "resource",
            "action",
            "object_id",
            "ip_address",
            "user_agent",
            "metadata",
            "created_at",
        )
        read_only_fields = fields
