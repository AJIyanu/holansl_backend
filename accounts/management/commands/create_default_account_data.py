from django.contrib.auth.models import Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import Department, Role


PROCUREMENT_OFFICER = "Procurement Officer"
QUOTATION_CODENAMES = ("issue_clientquotation", "communicate_clientquotation")


DEPARTMENTS = [
    {
        "name": "Management",
        "code": "MGT",
        "description": "Executive and general company management.",
    },
    {
        "name": "Procurement",
        "code": "PROC",
        "description": "Procurement, suppliers, quotations and purchase orders.",
    },
    {
        "name": "Account",
        "code": "ACC",
        "description": "Accounting, payments, transactions and reconciliation.",
    },
    {
        "name": "Human Resource",
        "code": "HR",
        "description": "Staff administration and human-resource operations.",
    },
    {
        "name": "Technical",
        "code": "TECH",
        "description": "Software engineering, IT and technical operations.",
    },
]


ROLE_PERMISSION_RULES = {
    "CEO": {
        "apps": ["accounts", "crm", "ledger", "procurement", "tasks"],
        "actions": ["add", "change", "view", "delete"],
        "extra_codenames": [
            "dispatch_notification",
            "view_all_notification",
            "manage_notificationtemplate",
            "retry_notificationdelivery",
            "manage_departmentleadership",
            "assign_task",
            "cancel_task",
            "archive_task",
            "restore_task",
            "view_department_task",
            "assign_department_task",
            "manage_department_task",
            "view_all_task",
            "assign_all_task",
            "manage_all_task",
            "moderate_taskcomment",
        ],
    },
    "CTO": {
        "apps": ["accounts", "crm", "ledger", "procurement", "tasks"],
        "actions": ["add", "change", "view", "delete"],
        "extra_codenames": [
            "dispatch_notification",
            "view_all_notification",
            "manage_notificationtemplate",
            "retry_notificationdelivery",
            "manage_departmentleadership",
            "assign_task",
            "cancel_task",
            "archive_task",
            "restore_task",
            "view_department_task",
            "assign_department_task",
            "manage_department_task",
            "view_all_task",
            "assign_all_task",
            "manage_all_task",
            "moderate_taskcomment",
        ],
    },
    "Super Admin": {
        "apps": ["accounts", "crm", "ledger", "procurement", "tasks"],
        "actions": ["add", "change", "view", "delete"],
        "extra_codenames": [
            "dispatch_notification",
            "view_all_notification",
            "manage_notificationtemplate",
            "retry_notificationdelivery",
            "manage_departmentleadership",
            "assign_task",
            "cancel_task",
            "archive_task",
            "restore_task",
            "view_department_task",
            "assign_department_task",
            "manage_department_task",
            "view_all_task",
            "assign_all_task",
            "manage_all_task",
            "moderate_taskcomment",
        ],
    },
    "Manager": {
        "apps": ["crm", "ledger", "procurement", "tasks"],
        "actions": ["add", "change", "view"],
        "extra_codenames": [
            "assign_task",
            "cancel_task",
            "archive_task",
            "restore_task",
            "view_department_task",
            "assign_department_task",
            "manage_department_task",
            "moderate_taskcomment",
        ],
    },
    PROCUREMENT_OFFICER: {
        "apps": ["crm", "procurement", "tasks"],
        "actions": ["add", "change", "view"],
        "extra_codenames": QUOTATION_CODENAMES,
    },
    "Account Officer": {
        "apps": ["crm", "ledger", "tasks"],
        "actions": ["add", "change", "view"],
    },
    "Human Resource": {
        "apps": ["accounts", "tasks"],
        "actions": ["add", "change", "view"],
    },
    "Software Engineer": {
        "apps": ["accounts", "crm", "ledger", "tasks"],
        "actions": ["view"],
    },
    "IT Technician": {
        "apps": ["accounts", "crm", "ledger", "tasks"],
        "actions": ["view"],
    },
    "Viewer": {
        "apps": ["accounts", "crm", "ledger", "tasks"],
        "actions": ["view"],
    },
}


class Command(BaseCommand):
    help = "Creates default departments, roles and role permissions safely."

    def add_arguments(self, parser):
        parser.add_argument(
            "--grant-procurement-quotation-permissions",
            action="store_true",
            help="Add only the issue and communicate permissions to the existing Procurement Officer role.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        if options["grant_procurement_quotation_permissions"]:
            self.grant_procurement_quotation_permissions()
            return

        for department_data in DEPARTMENTS:
            # Codes are stable identifiers; names may have been edited by staff.
            department = Department.objects.filter(code=department_data["code"]).first()
            if department is not None:
                self.stdout.write(f"Department already exists: {department.name}")
                continue

            # Older installations may use a different code for the default name.
            # Reuse that record rather than changing identifiers or duplicating it.
            department, created = Department.objects.get_or_create(
                name=department_data["name"],
                defaults={
                    "code": department_data["code"],
                    "description": department_data["description"],
                },
            )

            if created:
                self.stdout.write(
                    self.style.SUCCESS(f"Created department: {department.name}")
                )
            else:
                self.stdout.write(f"Department already exists: {department.name}")

        for role_name, rule in ROLE_PERMISSION_RULES.items():
            role, created = Role.objects.get_or_create(name=role_name)

            if role_name in {"CEO", "CTO"}:
                # New executive roles are initialized by the creation hook.
                # Existing roles must not have revoked grants restored by seeding.
                self.stdout.write(f"Preserved executive permissions: {role_name}")
                continue

            permissions = Permission.objects.filter(
                content_type__app_label__in=rule["apps"],
            )

            allowed_prefixes = tuple(f"{action}_" for action in rule["actions"])

            extra_codenames = set(rule.get("extra_codenames", []))

            permissions = [
                permission
                for permission in permissions
                if (
                    permission.codename.startswith(allowed_prefixes)
                    or permission.codename in extra_codenames
                )
            ]

            role.permissions.set(permissions)

            status = "Created" if created else "Updated"
            self.stdout.write(
                self.style.SUCCESS(
                    f"{status} role: {role_name} ({len(permissions)} permissions)"
                )
            )

        self.stdout.write(
            self.style.SUCCESS("Default account data configured successfully.")
        )

    def grant_procurement_quotation_permissions(self):
        try:
            role = Role.objects.get(name=PROCUREMENT_OFFICER)
        except Role.DoesNotExist:
            raise CommandError("The Procurement Officer role does not exist.") from None

        permissions = list(
            Permission.objects.filter(
                content_type__app_label="procurement",
                content_type__model="clientquotation",
                codename__in=QUOTATION_CODENAMES,
            )
        )
        if len(permissions) != len(QUOTATION_CODENAMES):
            raise CommandError(
                "Quotation permissions are missing. Check the procurement migrations."
            )

        role.permissions.add(*permissions)
        self.stdout.write(
            self.style.SUCCESS("Procurement Officer quotation permissions are set.")
        )
