from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import MFASettings, PasskeyCredential, User


class Command(BaseCommand):
    help = (
        "Temporarily disable email MFA for staff while preserving TOTP and passkeys."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--duration-hours",
            type=int,
            default=48,
            help="Grace-period duration for staff without TOTP or an active passkey.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report the changes without writing MFA settings.",
        )
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Confirm that the command may change all staff MFA settings.",
        )

    def handle(self, *args, **options):
        duration_hours = options["duration_hours"]
        if duration_hours <= 0:
            raise CommandError("--duration-hours must be greater than zero.")

        if not options["dry_run"] and not options["confirm"]:
            raise CommandError(
                "This changes MFA for all staff. Re-run with --confirm or --dry-run."
            )

        now = timezone.now()
        disabled_until = now + timedelta(hours=duration_hours)
        counts = self._apply(
            disabled_until=disabled_until,
            dry_run=options["dry_run"],
        )

        mode = "would update" if options["dry_run"] else "updated"
        self.stdout.write(
            self.style.SUCCESS(
                f"{mode} {counts['total']} staff MFA settings: "
                f"email disabled for {counts['email_disabled']}; "
                f"{counts['grace_activated']} received the {duration_hours}-hour "
                "grace window; "
                f"{counts['protected']} retain TOTP/passkey protection."
            )
        )
        if counts["grace_activated"]:
            self.stdout.write(
                f"Grace window expiry: {disabled_until.isoformat()}"
            )

    @transaction.atomic
    def _apply(self, *, disabled_until, dry_run):
        counts = {
            "total": 0,
            "email_disabled": 0,
            "grace_activated": 0,
            "protected": 0,
        }

        for user in User.objects.select_for_update().filter(is_staff=True).order_by(
            "pk"
        ):
            counts["total"] += 1
            if dry_run:
                settings_row = MFASettings.objects.filter(user=user).first()
                if settings_row is None:
                    settings_row = MFASettings(user=user)
            else:
                settings_row, _ = MFASettings.objects.get_or_create(user=user)

            has_active_passkey = PasskeyCredential.objects.filter(
                user=user, revoked_at__isnull=True
            ).exists()
            has_additional_mfa = settings_row.totp_enabled or has_active_passkey

            counts["email_disabled"] += 1
            if has_additional_mfa:
                counts["protected"] += 1
            else:
                counts["grace_activated"] += 1

            if dry_run:
                continue

            settings_row.email_enabled = False
            if not has_additional_mfa:
                if (
                    settings_row.mfa_disabled_until is None
                    or settings_row.mfa_disabled_until < disabled_until
                ):
                    settings_row.mfa_disabled_until = disabled_until

            settings_row.save(
                update_fields=[
                    "email_enabled",
                    "mfa_disabled_until",
                    "updated_at",
                ]
            )

        return counts
