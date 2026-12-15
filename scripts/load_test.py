"""Async load-test runner for /api/sync throughput and latency benchmarking."""

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
import uuid

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from core.models import PatchDelta, PatchOperation, SyncPayload
from core.secrets import get_secret
from core.signatures import load_node_key_registry, sign_delta


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int((pct / 100.0) * (len(ordered) - 1))))
    return ordered[index]


async def run_load_test(
    base_url: str,
    requests_count: int,
    concurrency: int,
    node_id: str,
    token: str,
    verify_tls: bool,
) -> int:
    registry = load_node_key_registry()
    node_keys = registry.get(node_id)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    latencies_ms: list[float] = []
    errors = 0
    sem = asyncio.Semaphore(concurrency)

    async with httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=15.0, verify=verify_tls) as client:
        entity_id = f"loadtest-{uuid.uuid4().hex[:8]}"
        init_res = await client.post(
            f"/api/state/{entity_id}",
            json={"state": {"counter": 0}, "version": 1},
            headers=headers,
        )
        if init_res.status_code not in (200, 201):
            print(f"Failed to initialize entity: {init_res.status_code} {init_res.text}")
            return 1

        async def send_one(seq: int) -> None:
            nonlocal errors
            sync_id = str(uuid.uuid4())
            delta = PatchDelta(
                delta_id=sync_id,
                entity_id=entity_id,
                origin_node_id=node_id,
                baseline_version=1,
                operations=[PatchOperation(op="replace", path="counter", value=seq)],
                state_snapshot={"counter": seq},
                intent_summary=f"load-test-{seq}",
            )
            if node_keys is not None:
                delta = sign_delta(
                    delta,
                    node_keys.keys[node_keys.active],
                    node_id,
                    node_keys.active,
                )
            payload = SyncPayload(
                sync_id=sync_id,
                node_id=node_id,
                entity_id=entity_id,
                delta=delta,
            )
            async with sem:
                started = time.perf_counter()
                try:
                    res = await client.post("/api/sync", json=payload.model_dump(mode="json"), headers=headers)
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
                    latencies_ms.append(elapsed_ms)
                    if res.status_code != 200:
                        errors += 1
                except Exception:
                    errors += 1

        started_all = time.perf_counter()
        await asyncio.gather(*(send_one(i) for i in range(1, requests_count + 1)))
        total_sec = time.perf_counter() - started_all

    summary = {
        "requests": requests_count,
        "concurrency": concurrency,
        "errors": errors,
        "total_seconds": round(total_sec, 3),
        "throughput_rps": round(requests_count / max(total_sec, 0.001), 2),
        "p50_ms": round(percentile(latencies_ms, 50), 2),
        "p95_ms": round(percentile(latencies_ms, 95), 2),
        "p99_ms": round(percentile(latencies_ms, 99), 2),
        "mean_ms": round(statistics.mean(latencies_ms), 2) if latencies_ms else 0.0,
    }
    print(json.dumps(summary, indent=2))
    return 0 if errors == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark /api/sync throughput and latency.")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="Target hub or gateway URL")
    parser.add_argument("--requests", type=int, default=100, help="Total sync requests")
    parser.add_argument("--concurrency", type=int, default=10, help="Concurrent workers")
    parser.add_argument("--node-id", default="site-a-device-01", help="Node ID for payloads")
    parser.add_argument("--insecure", action="store_true", help="Skip TLS verification for self-signed tests")
    args = parser.parse_args()

    token = get_secret("SYNC_API_TOKEN")
    return asyncio.run(
        run_load_test(
            base_url=args.url,
            requests_count=args.requests,
            concurrency=args.concurrency,
            node_id=args.node_id,
            token=token,
            verify_tls=not args.insecure,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
