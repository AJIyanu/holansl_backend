"""Collect and serve bounded PostgreSQL monitoring snapshots."""

import os
from datetime import timedelta

import psycopg2
from django.conf import settings
from psycopg2.sql import SQL, Identifier
from redis.exceptions import RedisError
from django.core.cache import caches
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.executive_permissions import executive_groups

PERMISSION = "accounts.view_system_health"
LATEST = "database:latest"
COUNTERS = "database:query-counters"
RETENTION = 31 * 24 * 60 * 60


def can_view_system_health(user):
    if not (user.is_authenticated and user.is_active and user.is_staff):
        return False
    if user.is_superuser:
        return str(user.pk) == settings.SYSTEM_HEALTH_BOOTSTRAP_USER_ID
    return (
        user.has_perm(PERMISSION)
        and user.groups.filter(pk__in=executive_groups(user.groups.db)).exists()
    )


def snapshot_key(instant):
    return f"database:day:{instant.date().isoformat()}"


def collect_database(dsn):
    connection = psycopg2.connect(
        dsn, connect_timeout=4, options="-c statement_timeout=4000"
    )
    try:
        connection.set_session(readonly=True, autocommit=True)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT pg_database_size(current_database()),
                       (SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend'),
                       current_setting('max_connections')::integer,
                       (SELECT count(*) FROM pg_locks WHERE NOT granted AND database =
                           (SELECT oid FROM pg_database WHERE datname = current_database()))
            """)
            size, connections, connection_limit, waiting_locks = cursor.fetchone()
            cursor.execute("""
                SELECT schemaname, relname, pg_total_relation_size(relid),
                       pg_indexes_size(relid)
                FROM pg_stat_user_tables
                ORDER BY 3 DESC LIMIT 15
            """)
            tables = [
                {
                    "table": f"{schema}.{name}",
                    "total_bytes": total,
                    "index_bytes": indexes,
                }
                for schema, name, total, indexes in cursor.fetchall()
            ]
            cursor.execute("""
                SELECT n.nspname FROM pg_extension e JOIN pg_namespace n
                ON e.extnamespace = n.oid WHERE e.extname = 'pg_stat_statements'
            """)
            extension = cursor.fetchone()
            counters = None
            if extension:
                try:
                    cursor.execute(
                        SQL("""
                            SELECT queryid::text, sum(calls), sum(total_exec_time)
                            FROM {}.pg_stat_statements
                            WHERE dbid = (SELECT oid FROM pg_database
                                          WHERE datname = current_database())
                              AND userid <> current_user::regrole::oid
                              AND queryid IS NOT NULL
                            GROUP BY queryid
                        """).format(Identifier(extension[0]))
                    )
                    counters = {
                        query_id: (int(calls), elapsed)
                        for query_id, calls, elapsed in cursor.fetchall()
                    }
                except psycopg2.Error:
                    pass
    finally:
        connection.close()

    return {
        "collected_at": timezone.now().isoformat(),
        "size_bytes": size,
        "connections": connections,
        "connection_limit": connection_limit,
        "waiting_locks": waiting_locks,
        "tables": tables,
    }, counters


def query_rankings(previous, current):
    if previous is None or current is None:
        return None
    rows = []
    for query_id, (calls, elapsed) in current.items():
        if query_id not in previous:
            continue
        old_calls, old_elapsed = previous[query_id]
        delta_calls = calls - old_calls
        delta_elapsed = elapsed - old_elapsed
        if delta_calls > 0 and delta_elapsed >= 0:
            rows.append(
                {
                    "id": query_id,
                    "calls": delta_calls,
                    "total_ms": round(delta_elapsed, 2),
                    "average_ms": round(delta_elapsed / delta_calls, 2),
                }
            )
    return {
        "by_total": sorted(rows, key=lambda row: -row["total_ms"])[:10],
        "by_average": sorted(rows, key=lambda row: -row["average_ms"])[:10],
    }


class SystemHealthView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not can_view_system_health(request.user):
            self.permission_denied(request)

        snapshot, history = None, []
        status = "unconfigured"
        if "system_health" in settings.CACHES:
            try:
                cache = caches["system_health"]
                today = timezone.now()
                keys = [
                    snapshot_key(today - timedelta(days=i)) for i in range(30, -1, -1)
                ]
                entries = cache.get_many([LATEST, *keys])
                snapshot = entries.get(LATEST)
                history = [entries[key] for key in keys if key in entries]
                status = "awaiting_collection"
                if snapshot:
                    collected_at = parse_datetime(snapshot["collected_at"])
                    status = (
                        "stale"
                        if today - collected_at > timedelta(minutes=30)
                        else "available"
                    )
            except (OSError, RedisError):
                status = "unavailable"

        response = Response(
            {"status": status, "database": snapshot, "history": history}
        )
        response["Cache-Control"] = "private, no-store"
        return response


def monitoring_dsn():
    return os.getenv("SYSTEM_HEALTH_DATABASE_URL")
