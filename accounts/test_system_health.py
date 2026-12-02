from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.cache import caches
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from psycopg2.extensions import make_dsn
from redis.exceptions import RedisError
from rest_framework.test import APIClient

from accounts.system_health import (
    LATEST,
    collect_database,
    query_rankings,
    snapshot_key,
)
from holansladminservices.telemetry import scrub_event


class SystemHealthMetricsTests(SimpleTestCase):
    def test_rankings_use_interval_deltas_and_ignore_reset_counters(self):
        previous = {"slow": (4, 40.0), "frequent": (5, 50.0), "reset": (20, 100.0)}
        current = {"slow": (5, 60.0), "frequent": (15, 150.0), "reset": (1, 5.0)}
        rankings = query_rankings(previous, current)
        self.assertEqual(
            [row["id"] for row in rankings["by_total"]], ["frequent", "slow"]
        )
        self.assertEqual(
            [row["id"] for row in rankings["by_average"]], ["slow", "frequent"]
        )
        self.assertIsNone(query_rankings(previous, None))

    def test_sentry_strips_secrets_and_preserves_trace_and_sql_fingerprint(self):
        event = scrub_event(
            {
                "request": {"headers": {"Authorization": "secret"}},
                "exception": {"values": [{"type": "ValueError", "value": "secret"}]},
                "contexts": {"trace": {"trace_id": "id", "data": {"token": "secret"}}},
                "spans": [
                    {
                        "op": "db",
                        "description": "SELECT secret",
                        "data": {"token": "secret"},
                    }
                ],
            },
            {},
        )
        self.assertNotIn("secret", str(event))
        self.assertEqual(event["contexts"], {"trace": {"trace_id": "id"}})
        self.assertTrue(event["spans"][0]["description"].startswith("SQL "))


@override_settings(
    CACHES={
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
        "system_health": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "system-health-test",
        },
    }
)
class SystemHealthAccessTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.url = reverse("system-health")
        self.cache = caches["system_health"]
        self.cache.clear()
        self.addCleanup(self.cache.clear)

    def test_access_requires_staff_and_permission_or_superuser(self):
        User = get_user_model()
        permission = Permission.objects.get(
            content_type__app_label="accounts", codename="view_system_health"
        )
        self.assertIn(self.client.get(self.url).status_code, (401, 403))
        staff = User.objects.create_user(
            username="staff", email="staff@example.com", is_staff=True
        )
        self.client.force_authenticate(staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        for name in ("CEO", "CTO"):
            with self.subTest(role=name):
                role, _ = Group.objects.get_or_create(name=name)
                self.assertTrue(role.permissions.filter(pk=permission.pk).exists())
                executive = User.objects.create_user(
                    username=name, email=f"{name.lower()}@example.com", is_staff=True
                )
                executive.groups.add(role)
                self.client.force_authenticate(executive)
                self.assertEqual(self.client.get(self.url).status_code, 200)
        superuser = User.objects.create_superuser(
            username="root", email="root@example.com"
        )
        self.client.force_authenticate(superuser)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        with override_settings(SYSTEM_HEALTH_BOOTSTRAP_USER_ID=str(superuser.pk)):
            self.assertEqual(self.client.get(self.url).status_code, 200)
        staff.user_permissions.add(permission)
        self.client.force_authenticate(User.objects.get(pk=staff.pk))
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def authenticate_bootstrap_user(self):
        user = get_user_model().objects.create_superuser(
            username="root", email="root@example.com"
        )
        self.enterContext(
            override_settings(SYSTEM_HEALTH_BOOTSTRAP_USER_ID=str(user.pk))
        )
        self.client.force_authenticate(user)

    def test_snapshot_and_history_are_private_and_missing_data_is_explicit(self):
        self.authenticate_bootstrap_user()
        self.assertEqual(
            self.client.get(self.url).json()["status"], "awaiting_collection"
        )
        now = timezone.now()
        snapshot = {"collected_at": now.isoformat(), "size_bytes": 1200, "tables": []}
        self.cache.set_many({LATEST: snapshot, snapshot_key(now): snapshot})
        response = self.client.get(self.url)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(
            response.json(),
            {"status": "available", "database": snapshot, "history": [snapshot]},
        )

    def test_old_snapshot_is_reported_as_stale(self):
        self.authenticate_bootstrap_user()
        old = timezone.now() - timedelta(minutes=31)
        self.cache.set(LATEST, {"collected_at": old.isoformat()})
        self.assertEqual(self.client.get(self.url).json()["status"], "stale")

    def test_collector_reads_the_isolated_postgres_database(self):
        params = connection.get_connection_params()
        dsn = make_dsn(
            **{
                key: params[key]
                for key in ("dbname", "user", "password", "host", "port")
                if key in params
            }
        )
        snapshot, counters = collect_database(dsn)
        self.assertGreater(snapshot["size_bytes"], 0)
        self.assertGreater(snapshot["connection_limit"], 0)
        self.assertTrue(snapshot["tables"])
        self.assertTrue(counters is None or isinstance(counters, dict))

    def test_monitoring_store_failure_is_reported(self):
        self.authenticate_bootstrap_user()
        with patch.object(self.cache, "get_many", side_effect=RedisError):
            self.assertEqual(self.client.get(self.url).json()["status"], "unavailable")
