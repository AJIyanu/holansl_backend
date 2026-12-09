from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import StaffProfile
from notifications.services.inbox import visible_inbox_for
from procurement import analytics
from procurement.models import InvoiceRequest
from tasks.models import ACTIVE_TASK_STATUSES
from tasks.services.access import visible_tasks_for


def _is_active_staff(user):
    if not user.is_active or not user.is_staff:
        return False

    today = timezone.localdate()
    return (
        StaffProfile.objects.filter(user=user, start_date__lte=today)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
        .exists()
    )


class DashboardOverviewView(APIView):
    """Return only overview sections the authenticated user may access."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        range_name = request.query_params.get("range", "month")
        try:
            analytics.analytics_period(range_name)
        except ValueError as exc:
            return Response(
                {"detail": str(exc), "code": "invalid_analytics_range"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        cards = {
            "notifications": visible_inbox_for(request.user)
            .filter(read_at__isnull=True, archived_at__isnull=True)
            .count()
        }
        result = {"cards": cards}

        if _is_active_staff(request.user):
            cards["tasks"] = (
                visible_tasks_for(
                    request.user,
                    scope="my",
                    include_archived=False,
                )
                .filter(status__in=ACTIVE_TASK_STATUSES)
                .count()
            )

        if request.user.has_perm("procurement.approve_invoicerequest"):
            cards["approvals"] = InvoiceRequest.objects.filter(
                status=InvoiceRequest.Status.QUEUED
            ).count()

        if request.user.has_perm("procurement.view_itemtracker"):
            result["analytics"] = analytics.get_cached_analytics(range_name)

        return Response(result)
