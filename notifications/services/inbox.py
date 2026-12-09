from django.db.models import Q
from django.utils import timezone

from notifications.constants import DeliveryStatus, NotificationChannel
from notifications.models import NotificationRecipient


def visible_inbox_for(user):
    """Return active dashboard notifications scoped to one recipient."""

    now = timezone.now()
    return (
        NotificationRecipient.objects.select_related(
            "notification",
            "notification__actor",
            "notification__source_content_type",
            "recipient",
        )
        .prefetch_related("deliveries")
        .filter(
            recipient=user,
            deliveries__channel=NotificationChannel.DASHBOARD,
            deliveries__status__in=[
                DeliveryStatus.SENT,
                DeliveryStatus.DELIVERED,
                DeliveryStatus.READ,
            ],
        )
        .filter(
            Q(notification__scheduled_at__isnull=True)
            | Q(notification__scheduled_at__lte=now)
        )
        .filter(
            Q(notification__expires_at__isnull=True)
            | Q(notification__expires_at__gt=now)
        )
        .distinct()
    )
