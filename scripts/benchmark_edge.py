"""Measure the local CPU model and ASGI API without external network access."""

import argparse
import json
import platform
import statistics
import time
from pathlib import Path
from unittest.mock import patch

import psutil
from fastapi.testclient import TestClient

from irrigation_edge_ai.edge_api import create_app
from irrigation_edge_ai.edge_model import load_bundle, predict


def measure(operation, count):
    for _ in range(5):
        operation()
    process = psutil.Process()
    rss_samples = [process.memory_info().rss]
    latencies = []
    cpu_before = process.cpu_times()
    start = time.perf_counter()
    for _ in range(count):
        step = time.perf_counter()
        operation()
        latencies.append((time.perf_counter() - step) * 1000)
        rss_samples.append(process.memory_info().rss)
    elapsed = time.perf_counter() - start
    cpu_after = process.cpu_times()
    cpu = (cpu_after.user - cpu_before.user) + (cpu_after.system - cpu_before.system)
    return {
        "iterations": count,
        "median_ms": round(statistics.median(latencies), 3),
        "p95_ms": round(statistics.quantiles(latencies, n=100, method="inclusive")[94], 3),
        "cpu_ms_per_prediction": round(cpu * 1000 / count, 3),
        "process_cpu_percent_one_core": round(cpu / elapsed * 100, 2),
        "max_sampled_rss_mib": round(max(rss_samples) / (1024 * 1024), 2),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("model", "api"))
    parser.add_argument("bundle", type=Path)
    parser.add_argument("examples", type=Path)
    parser.add_argument("--count", type=int, default=200)
    args = parser.parse_args()
    if args.count < 2:
        parser.error("--count doit être au moins égal à 2.")
    example = json.loads(args.examples.read_text(encoding="utf-8"))[0]
    block_connect = patch(
        "socket.socket.connect", side_effect=AssertionError("Accès réseau interdit")
    )
    if args.mode == "model":
        with block_connect:
            bundle = load_bundle(args.bundle)
            result = measure(lambda: predict(bundle, example), args.count)
    else:
        # On Windows, asyncio uses a loopback socket to start TestClient.
        with TestClient(create_app(args.bundle)) as client, block_connect:
            def forecast():
                return client.post("/predict", json=example).raise_for_status()

            result = measure(forecast, args.count)
    print(json.dumps({"simulation": platform.platform(), "mode": args.mode, **result}, indent=2))


if __name__ == "__main__":
    main()
