import hashlib
import hmac
import secrets
import base64
import json
import io
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.html import escape
import qrcode
from cryptography.fernet import Fernet, InvalidToken
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
)
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)
from rest_framework_simplejwt.tokens import RefreshToken

from notifications.services import send_sensitive_email

from .client_context import distance_km, get_trusted_client_context
from .models import (
    AuthenticationSession,
    LoginThrottle,
    MFAChallenge,
    MFASettings,
    RememberedBrowser,
)
from .utils import get_client_ip


def login_email_is_allowed(user):
    email = (user.email or "").strip().casefold()
    if email.endswith("@holansl.com") and email.count("@") == 1:
        return True
    return user.is_superuser and email == "aderemijoseph@live.com"


def trusted_context(request):
    return get_trusted_client_context(
        request, required=settings.APP_ENV == "production"
    )


def client_ip_for_request(request):
    context = trusted_context(request)
    return context.ip_address or get_client_ip(request)


def company_email_is_allowed(email):
    normalized = (email or "").strip().casefold()
    return normalized.endswith("@holansl.com") and normalized.count("@") == 1


def _key_hash(scope, value):
    return hashlib.sha256(f"{scope}:{value.casefold()}".encode()).hexdigest()


def throttle_is_blocked(*, email, ip_address):
    now = timezone.now()
    keys = [
        _key_hash("account", email),
        _key_hash("ip", ip_address or "unknown"),
    ]
    return LoginThrottle.objects.filter(
        key_hash__in=keys, blocked_until__gt=now
    ).exists()


@transaction.atomic
def record_login_failure(*, email, ip_address):
    now = timezone.now()
    for scope, value, limit, block_minutes in (
        ("account", email, 5, 15),
        ("ip", ip_address or "unknown", 20, 60),
    ):
        row, _ = LoginThrottle.objects.select_for_update().get_or_create(
            key_hash=_key_hash(scope, value), defaults={"scope": scope}
        )
        was_blocked = row.blocked_until is not None and row.blocked_until > now
        if row.window_started_at <= now - timedelta(minutes=15):
            row.failures = 0
            row.window_started_at = now
            row.blocked_until = None
        row.failures += 1
        if row.failures >= limit:
            row.blocked_until = now + timedelta(minutes=block_minutes)
        row.save()
        if scope == "account" and row.blocked_until and not was_blocked:
            transaction.on_commit(
                lambda address=email: _send_login_attack_alert(address)
            )


def clear_account_throttle(email):
    LoginThrottle.objects.filter(key_hash=_key_hash("account", email)).delete()


def _otp_hash(challenge_id, code):
    return salted_hmac(
        "accounts.email_mfa", f"{challenge_id}:{code}", secret=settings.SECRET_KEY
    ).hexdigest()


def get_mfa_settings(user):
    settings_row, _ = MFASettings.objects.get_or_create(user=user)
    if (
        settings_row.mfa_disabled_until
        and settings_row.mfa_disabled_until <= timezone.now()
    ):
        settings_row.email_enabled = True
        settings_row.mfa_disabled_until = None
        settings_row.save(update_fields=["email_enabled", "mfa_disabled_until", "updated_at"])
    return settings_row


def _totp_fernet():
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode()).digest())
    return Fernet(key)


def encrypt_totp_secret(secret):
    return _totp_fernet().encrypt(secret.encode()).decode()


def decrypt_totp_secret(value):
    if not value:
        return ""
    try:
        return _totp_fernet().decrypt(value.encode()).decode()
    except (InvalidToken, ValueError):
        return ""


def effective_mfa_methods(user):
    settings_row = get_mfa_settings(user)
    if settings_row.mfa_disabled_until and settings_row.mfa_disabled_until > timezone.now():
        return []
    methods = []
    if settings_row.email_enabled:
        methods.append(MFAChallenge.Method.EMAIL)
    if settings_row.totp_enabled and decrypt_totp_secret(settings_row.totp_secret_encrypted):
        methods.append(MFAChallenge.Method.TOTP)
    if user.passkey_credentials.filter(revoked_at__isnull=True).exists():
        methods.append(MFAChallenge.Method.PASSKEY)
    return methods


def _remembered_browser_hash(raw_token):
    return hashlib.sha256(f"holansl-remembered-browser:{raw_token}".encode()).hexdigest()


def consume_remembered_browser(user, raw_token):
    if not raw_token:
        return False
    now = timezone.now()
    browser = RememberedBrowser.objects.filter(
        user=user,
        token_hash=_remembered_browser_hash(raw_token),
        revoked_at__isnull=True,
        expires_at__gt=now,
    ).first()
    if not browser:
        return False
    browser.last_used_at = now
    browser.save(update_fields=["last_used_at"])
    return True


def create_remembered_browser(user, request):
    raw_token = secrets.token_urlsafe(48)
    context = trusted_context(request)
    RememberedBrowser.objects.create(
        user=user,
        token_hash=_remembered_browser_hash(raw_token),
        browser_name=(context.user_agent or "Browser")[:120],
        user_agent=context.user_agent,
        ip_address=context.ip_address,
        expires_at=timezone.now() + timedelta(hours=48),
    )
    return raw_token


def _send_otp(user, code):
    send_sensitive_email(
        destination=user.email,
        subject="Your HolanSL sign-in code",
        body_text=(
            f"Your HolanSL sign-in code is {code}. It expires in 5 minutes. "
            "If you did not attempt to sign in, contact your administrator."
        ),
        body_html=(
            "<p>Your HolanSL sign-in code is:</p>"
            f'<p style="font-size:28px;font-weight:700;letter-spacing:6px">{code}</p>'
            "<p>It expires in 5 minutes. If you did not attempt to sign in, "
            "contact your administrator.</p>"
        ),
    )


def create_email_challenge(user, request, *, remember_browser=False):
    now = timezone.now()
    context = trusted_context(request)
    MFAChallenge.objects.filter(
        user=user, consumed_at__isnull=True, expires_at__gt=now
    ).update(consumed_at=now)
    challenge = MFAChallenge.objects.create(
        user=user,
        method=MFAChallenge.Method.EMAIL,
        code_hash="pending",
        remember_browser=remember_browser,
        expires_at=now + timedelta(minutes=5),
        ip_address=context.ip_address,
        user_agent=context.user_agent,
    )
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge.code_hash = _otp_hash(challenge.id, code)
    try:
        _send_otp(user, code)
    except Exception:
        challenge.delete()
        raise
    challenge.save(update_fields=["code_hash"])
    return challenge


def create_mfa_challenge(user, request, method, *, remember_browser=False):
    if method == MFAChallenge.Method.EMAIL:
        return create_email_challenge(
            user, request, remember_browser=remember_browser
        )
    now = timezone.now()
    context = trusted_context(request)
    MFAChallenge.objects.filter(
        user=user, consumed_at__isnull=True, expires_at__gt=now
    ).update(consumed_at=now)
    return MFAChallenge.objects.create(
        user=user,
        method=method,
        code_hash="pending",
        remember_browser=remember_browser,
        expires_at=now + timedelta(minutes=5),
        ip_address=context.ip_address,
        user_agent=context.user_agent,
    )


def create_managed_session_tokens(user, request):
    now = timezone.now()
    context = trusted_context(request)
    session = AuthenticationSession.objects.create(
        user=user,
        ip_address=context.ip_address,
        user_agent=context.user_agent,
        device_hash=context.device_hash,
        country_code=context.country_code,
        region=context.region,
        city=context.city,
        latitude=context.latitude,
        longitude=context.longitude,
        expires_at=now + timedelta(hours=24),
    )
    refresh = RefreshToken.for_user(user)
    refresh["sid"] = str(session.id)
    clear_account_throttle(user.email)
    return session, {"refresh": str(refresh), "access": str(refresh.access_token)}


@transaction.atomic
def resend_email_challenge(challenge_id):
    now = timezone.now()
    challenge = (
        MFAChallenge.objects.select_for_update()
        .select_related("user")
        .filter(id=challenge_id, consumed_at__isnull=True, expires_at__gt=now)
        .first()
    )
    if (
        challenge is None
        or challenge.resend_count >= 3
        or challenge.last_sent_at > now - timedelta(seconds=30)
    ):
        return False
    code = f"{secrets.randbelow(1_000_000):06d}"
    _send_otp(challenge.user, code)
    challenge.code_hash = _otp_hash(challenge.id, code)
    challenge.last_sent_at = now
    challenge.expires_at = now + timedelta(minutes=5)
    challenge.attempts = 0
    challenge.resend_count += 1
    challenge.save(
        update_fields=[
            "code_hash",
            "last_sent_at",
            "expires_at",
            "attempts",
            "resend_count",
        ]
    )
    return True


@transaction.atomic
def verify_email_challenge(*, challenge_id, code, request):
    now = timezone.now()
    context = trusted_context(request)
    challenge = (
        MFAChallenge.objects.select_for_update()
        .select_related("user")
        .filter(id=challenge_id)
        .first()
    )
    if (
        challenge is None
        or challenge.consumed_at is not None
        or challenge.expires_at <= now
        or challenge.attempts >= 5
    ):
        return None, None
    challenge.attempts += 1
    valid = hmac.compare_digest(challenge.code_hash, _otp_hash(challenge.id, code))
    if not valid:
        challenge.save(update_fields=["attempts"])
        record_login_failure(email=challenge.user.email, ip_address=context.ip_address)
        return None, None
    challenge.consumed_at = now
    challenge.save(update_fields=["attempts", "consumed_at"])
    session, tokens = create_managed_session_tokens(challenge.user, request)
    if challenge.remember_browser:
        tokens["remembered_browser_token"] = create_remembered_browser(
            challenge.user, request
        )
    return session, tokens


def _totp_code(secret, timestamp=None):
    timestamp = int(timestamp or timezone.now().timestamp())
    counter = timestamp // 30
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def verify_totp_code(secret, code):
    now = timezone.now().timestamp()
    return any(
        hmac.compare_digest(_totp_code(secret, now + offset), code)
        for offset in (-30, 0, 30)
    )


def generate_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp_uri(user, secret):
    issuer = "HolanSL"
    label = f"{issuer}:{user.email}"
    return (
        "otpauth://totp/"
        f"{label}?secret={secret}&issuer={issuer}&algorithm=SHA1&digits=6&period=30"
    )


def totp_qr_data_uri(uri):
    image = qrcode.make(uri)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def webauthn_settings():
    from urllib.parse import urlparse

    origin = getattr(settings, "WEBAUTHN_ORIGIN", settings.FRONTEND_URL)
    rp_id = getattr(settings, "WEBAUTHN_RP_ID", urlparse(origin).hostname)
    return rp_id, origin


def create_passkey_registration_challenge(user, request):
    rp_id, _origin = webauthn_settings()
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name="HolanSL Admin",
        user_name=user.email,
        user_id=str(user.id).encode(),
        user_display_name=user.get_full_name() or user.username,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
    )
    challenge = MFAChallenge.objects.create(
        user=user,
        method=MFAChallenge.Method.PASSKEY,
        purpose=MFAChallenge.Purpose.REGISTRATION,
        code_hash="registration",
        webauthn_challenge=bytes_to_base64url(options.challenge),
        expires_at=timezone.now() + timedelta(minutes=5),
        ip_address=trusted_context(request).ip_address,
        user_agent=trusted_context(request).user_agent,
    )
    return challenge, json.loads(options_to_json(options))


def create_passkey_login_challenge(user, request):
    from webauthn.helpers import base64url_to_bytes
    from webauthn.helpers.structs import PublicKeyCredentialDescriptor

    rp_id, _origin = webauthn_settings()
    credentials = [
        PublicKeyCredentialDescriptor(id=base64url_to_bytes(item.credential_id))
        for item in user.passkey_credentials.filter(revoked_at__isnull=True)
    ]
    options = generate_authentication_options(
        rp_id=rp_id,
        allow_credentials=credentials or None,
        user_verification=UserVerificationRequirement.PREFERRED,
    )
    challenge = MFAChallenge.objects.create(
        user=user,
        method=MFAChallenge.Method.PASSKEY,
        purpose=MFAChallenge.Purpose.LOGIN,
        code_hash="pending",
        webauthn_challenge=bytes_to_base64url(options.challenge),
        expires_at=timezone.now() + timedelta(minutes=5),
        ip_address=trusted_context(request).ip_address,
        user_agent=trusted_context(request).user_agent,
    )
    return challenge, json.loads(options_to_json(options))


def _send_security_alert(session, reason):
    location = (
        ", ".join(
            value
            for value in (session.city, session.region, session.country_code)
            if value
        )
        or "an unknown location"
    )
    subject = "HolanSL security alert: session revoked"
    body = (
        f"A HolanSL session was revoked because of {reason}. "
        f"The latest approximate location was {location}. If this was not you, "
        "reset your password and contact your administrator."
    )
    recipients = [session.user.email, *settings.SECURITY_ALERT_EMAILS]
    for destination in dict.fromkeys(recipients):
        try:
            send_sensitive_email(
                destination=destination,
                subject=subject,
                body_text=body,
                body_html=f"<p>{escape(body)}</p>",
            )
        except Exception:
            continue


def _send_login_attack_alert(email):
    from django.contrib.auth import get_user_model

    user = get_user_model().objects.filter(email__iexact=email, is_active=True).first()
    if not user or not login_email_is_allowed(user):
        return
    body = (
        "Repeated unsuccessful sign-in attempts temporarily blocked your HolanSL "
        "account. If these attempts were not yours, reset your password and contact "
        "your administrator."
    )
    for destination in dict.fromkeys([user.email, *settings.SECURITY_ALERT_EMAILS]):
        try:
            send_sensitive_email(
                destination=destination,
                subject="HolanSL security alert: repeated sign-in attempts",
                body_text=body,
                body_html=f"<p>{escape(body)}</p>",
            )
        except Exception:
            continue


def validate_session_context(session, request):
    now = timezone.now()
    activity_cutoff = now - timedelta(minutes=10)

    if settings.APP_ENV == "development":
        AuthenticationSession.objects.filter(
            pk=session.pk,
            revoked_at__isnull=True,
            expires_at__gt=now,
            last_seen_at__lte=activity_cutoff,
        ).update(last_seen_at=now)
        return True

    context = trusted_context(request)
    reason = ""
    if session.device_hash and context.device_hash != session.device_hash:
        reason = "a material device or browser change"
    elif (
        session.country_code
        and context.country_code
        and session.country_code != context.country_code
    ):
        elapsed_hours = max((now - session.last_seen_at).total_seconds() / 3600, 0.01)
        distance = distance_km(
            session.latitude,
            session.longitude,
            context.latitude,
            context.longitude,
        )
        if (distance is None and elapsed_hours < 2) or (
            distance is not None and distance >= 500 and distance / elapsed_hours > 1000
        ):
            reason = "impossible travel"

    if reason:
        revoked = AuthenticationSession.objects.filter(
            pk=session.pk,
            revoked_at__isnull=True,
            expires_at__gt=now,
        ).update(
            revoked_at=now,
            revoke_reason="session_risk",
            risk_status="REVOKED",
            risk_reason=reason,
        )
        if revoked:
            session.revoked_at = now
            session.revoke_reason = "session_risk"
            session.risk_status = "REVOKED"
            session.risk_reason = reason
            transaction.on_commit(lambda: _send_security_alert(session, reason))
        return False

    AuthenticationSession.objects.filter(
        pk=session.pk,
        revoked_at__isnull=True,
        expires_at__gt=now,
        last_seen_at__lte=activity_cutoff,
    ).update(
        ip_address=context.ip_address,
        user_agent=context.user_agent,
        device_hash=context.device_hash,
        country_code=context.country_code or session.country_code,
        region=context.region or session.region,
        city=context.city or session.city,
        latitude=(
            context.latitude if context.latitude is not None else session.latitude
        ),
        longitude=(
            context.longitude if context.longitude is not None else session.longitude
        ),
        last_seen_at=now,
    )
    return True
