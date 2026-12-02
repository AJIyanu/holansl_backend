"""Configure Sentry with request and exception data removed before export."""

import hashlib
import os

import sentry_sdk
from sentry_sdk.integrations.celery import CeleryIntegration
from sentry_sdk.integrations.django import DjangoIntegration


def scrub_event(event, hint):
    for key in (
        "request",
        "user",
        "extra",
        "breadcrumbs",
        "logentry",
        "message",
        "server_name",
        "modules",
        "tags",
    ):
        event.pop(key, None)
    trace = event.get("contexts", {}).get("trace", {})
    trace.pop("data", None)
    event["contexts"] = {"trace": trace} if trace else {}
    if event.get("transaction_info", {}).get("source") == "url":
        event["transaction"] = "Unmatched route"
    for exception in event.get("exception", {}).get("values", []):
        exception.pop("value", None)
        for frame in exception.get("stacktrace", {}).get("frames", []):
            for key in (
                "vars",
                "pre_context",
                "context_line",
                "post_context",
                "abs_path",
            ):
                frame.pop(key, None)
    for span in event.get("spans", []):
        name = span.get("description", "")
        operation = span.get("op", "")
        if operation.startswith("db") and name:
            fingerprint = hashlib.sha256(name.encode()).hexdigest()[:12]
            span["description"] = f"SQL {fingerprint}"
        else:
            span["description"] = operation
        span.pop("data", None)
        span.pop("tags", None)
    return event


def configure_sentry(environment):
    dsn = os.getenv("SENTRY_DSN")
    if not dsn or environment == "test":
        return

    sentry_sdk.init(
        dsn=dsn,
        environment=os.getenv("SENTRY_ENVIRONMENT", environment),
        traces_sample_rate=0.2,
        trace_lifecycle="static",
        trace_propagation_targets=[],
        send_default_pii=False,
        max_request_body_size="never",
        include_local_variables=False,
        include_source_context=False,
        before_send=scrub_event,
        before_send_transaction=scrub_event,
        integrations=[DjangoIntegration(transaction_style="url"), CeleryIntegration()],
    )
