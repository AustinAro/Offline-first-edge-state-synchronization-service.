"""Prometheus metrics and optional OpenTelemetry tracing."""

import os

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import Counter, Histogram

HTTP_REQUESTS = Counter(
    "edge_sync_http_requests_total",
    "HTTP requests served by the hub.",
    ("method", "route", "status"),
)
HTTP_DURATION = Histogram(
    "edge_sync_http_request_duration_seconds",
    "HTTP request duration in seconds.",
    ("method", "route"),
)


def configure_tracing(app) -> None:
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if not endpoint:
        return
    try:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    except ImportError as exc:
        raise RuntimeError(
            "OpenTelemetry runtime packages are required when OTLP tracing is enabled."
        ) from exc

    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": os.environ.get("OTEL_SERVICE_NAME", "edge-sync-hub")}
        )
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app)
