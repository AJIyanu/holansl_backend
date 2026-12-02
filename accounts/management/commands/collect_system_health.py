import psycopg2
from django.conf import settings
from django.core.cache import caches
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from redis.exceptions import RedisError

from accounts.system_health import (
    COUNTERS,
    LATEST,
    RETENTION,
    collect_database,
    monitoring_dsn,
    query_rankings,
    snapshot_key,
)


class Command(BaseCommand):
    help = "Collect a read-only PostgreSQL health snapshot into monitoring Redis."

    def handle(self, *args, **options):
        dsn = monitoring_dsn()
        if not dsn or "system_health" not in settings.CACHES:
            raise CommandError(
                "Configure SYSTEM_HEALTH_DATABASE_URL and SYSTEM_HEALTH_REDIS_URL."
            )

        try:
            snapshot, counters = collect_database(dsn)
            cache = caches["system_health"]
            previous = cache.get(COUNTERS)
            snapshot["queries"] = query_rankings(
                previous["counters"] if previous else None, counters
            )
            snapshot["queries_since"] = (
                previous["collected_at"] if snapshot["queries"] is not None else None
            )
            cache.set_many(
                {
                    COUNTERS: {
                        "collected_at": snapshot["collected_at"],
                        "counters": counters,
                    },
                    LATEST: snapshot,
                    snapshot_key(timezone.now()): {
                        "collected_at": snapshot["collected_at"],
                        "size_bytes": snapshot["size_bytes"],
                        "tables": snapshot["tables"],
                    },
                },
                timeout=RETENTION,
            )
        except (psycopg2.Error, RedisError, OSError):
            raise CommandError("System Health collection failed.") from None
        self.stdout.write(self.style.SUCCESS("System Health snapshot collected."))
