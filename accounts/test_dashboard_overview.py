from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Department, StaffProfile


class DashboardOverviewTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="overview-user",
            email="overview-user@holansl.com",
            password="TestPassword123!",
            is_staff=True,
        )
        self.url = reverse("dashboard-overview")

    def grant(self, *codenames):
        self.user.user_permissions.add(
            *Permission.objects.filter(codename__in=codenames)
        )
        self.user = get_user_model().objects.get(pk=self.user.pk)

    def create_active_profile(self):
        department = Department.objects.create(name="Operations", code="OPS")
        StaffProfile.objects.create(
            user=self.user,
            department=department,
            job_title="Operations Officer",
            employment_type=StaffProfile.EmploymentType.FULL_TIME,
            start_date=timezone.localdate() - timedelta(days=30),
            phone_number="+2348000000900",
        )

    def test_authentication_is_required(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 403)

    @patch("accounts.dashboard.analytics.get_cached_analytics")
    def test_unauthorized_sections_are_omitted(self, get_analytics):
        self.client.force_authenticate(self.user)

        response = self.client.get(self.url, {"range": "month"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"cards": {"notifications": 0}})
        get_analytics.assert_not_called()

    @patch("accounts.dashboard.InvoiceRequest.objects.filter")
    @patch("accounts.dashboard.visible_tasks_for")
    @patch("accounts.dashboard.analytics.get_cached_analytics")
    def test_authorized_sections_are_returned(
        self,
        get_analytics,
        visible_tasks,
        invoice_requests,
    ):
        self.create_active_profile()
        self.grant("view_itemtracker", "approve_invoicerequest")
        get_analytics.return_value = {"range": "quarter"}
        visible_tasks.return_value.filter.return_value.count.return_value = 3
        invoice_requests.return_value.count.return_value = 2
        self.client.force_authenticate(self.user)

        response = self.client.get(self.url, {"range": "quarter"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["analytics"], {"range": "quarter"})
        self.assertEqual(
            response.data["cards"],
            {"notifications": 0, "tasks": 3, "approvals": 2},
        )
        get_analytics.assert_called_once_with("quarter")

    def test_invalid_range_is_rejected(self):
        self.client.force_authenticate(self.user)

        response = self.client.get(self.url, {"range": "decade"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["code"], "invalid_analytics_range")
