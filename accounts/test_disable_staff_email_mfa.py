from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from .models import MFASettings, PasskeyCredential, User


class DisableStaffEmailMFATests(TestCase):
    def create_staff(self, username, *, is_active=True):
        return User.objects.create_user(
            username=username,
            email=f"{username}@holansl.com",
            password="TestPassword123!",
            is_active=is_active,
            is_staff=True,
        )

    def run_command(self, *args):
        output = StringIO()
        call_command("disable_staff_email_mfa", *args, stdout=output)
        return output.getvalue()

    def test_requires_confirmation_for_writes(self):
        self.create_staff("staff")

        with self.assertRaises(CommandError):
            self.run_command()

        self.assertFalse(MFASettings.objects.exists())

    def test_dry_run_does_not_write_settings(self):
        self.create_staff("staff")

        output = self.run_command("--dry-run")

        self.assertIn("would update 1 staff MFA settings", output)
        self.assertFalse(MFASettings.objects.exists())

    def test_email_only_staff_receive_grace_window(self):
        user = self.create_staff("email-only")
        before = timezone.now()

        self.run_command("--confirm")

        settings_row = MFASettings.objects.get(user=user)
        self.assertFalse(settings_row.email_enabled)
        self.assertGreaterEqual(
            settings_row.mfa_disabled_until,
            before + timedelta(hours=47, minutes=59),
        )

    def test_totp_staff_keep_additional_mfa_without_grace_window(self):
        user = self.create_staff("totp")
        settings_row = MFASettings.objects.create(
            user=user,
            email_enabled=True,
            totp_enabled=True,
            mfa_disabled_until=None,
        )

        output = self.run_command("--confirm")

        settings_row.refresh_from_db()
        self.assertFalse(settings_row.email_enabled)
        self.assertTrue(settings_row.totp_enabled)
        self.assertIsNone(settings_row.mfa_disabled_until)
        self.assertIn("1 retain TOTP/passkey protection", output)

    def test_active_passkey_staff_keep_passkey_without_grace_window(self):
        user = self.create_staff("passkey")
        PasskeyCredential.objects.create(
            user=user,
            credential_id="credential-id",
            public_key="public-key",
        )

        self.run_command("--confirm")

        settings_row = MFASettings.objects.get(user=user)
        self.assertFalse(settings_row.email_enabled)
        self.assertIsNone(settings_row.mfa_disabled_until)

    def test_non_staff_users_are_not_changed(self):
        user = User.objects.create_user(
            username="ordinary",
            email="ordinary@holansl.com",
            password="TestPassword123!",
        )

        self.run_command("--confirm")

        self.assertFalse(MFASettings.objects.filter(user=user).exists())
