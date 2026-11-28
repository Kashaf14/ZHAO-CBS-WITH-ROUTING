#!/usr/bin/env python3
"""Run Zhao TC2/TC3/TC4 zero-BE requests through the local OaaS Manager.
Place this file inside ZHAO-CBS-WITH-ROUTING/paper-comparison/.
Uses only Python's standard library; no additional package required.
"""
import argparse
import csv
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parent
REQUESTS = ROOT / "zhao_tc2_tc3_tc4_requests"
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED"}
EXPECTED_PORT = ["SW1", "P5"]
EXPECTED_OPTIMIZER = "zhao-cbs"

FIELDS = [
    "test_case", "scenario", "period_us", "payload_bytes", "deadline_us",
    "be_bytes", "job_id", "job_status", "optimizer_id", "optimizer_version",
    "optimizer_status", "feasibility", "optimality", "deadline_status",
    "independent_validation", "final_status", "benchmark_port",
    "all_deadlines_satisfied", "streams_satisfied", "stream_count",
    "m1_idle_slope_bps", "m2_idle_slope_bps", "m1_idle_slope_mbps",
    "m2_idle_slope_mbps", "m1_delay_us", "m2_delay_us",
    "m1_hi_credit_bytes", "m2_hi_credit_bytes", "m1_admin_idle_slope_bps",
    "m2_admin_idle_slope_bps", "m1_blocking_bits", "m2_blocking_bits",
    "measurement_status", "error", "result_file",
]


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def api(base, path, payload=None, timeout=30):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = Request(base + path, data=body, headers={"Content-Type": "application/json"},
                  method="GET" if body is None else "POST")
    with urlopen(req, timeout=timeout) as response:
        return json.load(response)


def load_scenarios():
    expected = {
        "TC2": [f"zhao-tc2-period-{v:04d}us.json" for v in range(200, 1501, 100)],
        "TC3": [f"zhao-tc3-payload-{v:04d}B.json" for v in range(100, 1201, 100)],
        "TC4": [f"zhao-tc4-deadline-{v:04d}us.json" for v in range(600, 2801, 200)],
    }
    cases = []
    for tc, names in expected.items():
        directory = REQUESTS / tc
        actual = {p.name for p in directory.glob("*.json")}
        if actual != set(names):
            raise ValueError(f"{tc}: missing={sorted(set(names)-actual)}, extra={sorted(actual-set(names))}")
        for name in names:
            path = directory / name
            payload = json.loads(path.read_text(encoding="utf-8"))
            cbs = [m for m in payload["mechanisms"] if m["name"] == "CBS"]
            if len(cbs) != 1:
                raise ValueError(f"{path}: expected exactly one CBS mechanism")
            be = cbs[0]["constraints"]["maxBestEffortFrameSizeBytes"]
            if type(be) is not int or be != 0:
                raise ValueError(f"{path}: expected explicit integer zero BE size")
            defs = [s["definition"] for s in payload["forwardingPlane"]["streams"]]
            specs = [d["trafficSpec"] for d in defs]
            periods = {s["intervalNs"] for s in specs}
            sizes = {s["maxFrameSize"] for s in specs}
            deadlines = {d["userToNetworkRequirements"]["maxLatencyNs"] for d in defs}
            if len(periods) != 1 or len(sizes) != 1 or len(deadlines) != 1:
                raise ValueError(f"{path}: inconsistent benchmark stream parameters")
            # Reconstructed Zhao requests include 42 B overhead in maxFrameSize.
            period, size, deadline = next(iter(periods)), next(iter(sizes)), next(iter(deadlines))
            value = int(path.stem.rsplit("-", 1)[1].removesuffix("us").removesuffix("B"))
            expected_params = {"TC2": (value * 1000, 542, value * 1000, 4),
                               "TC3": (1000000, value + 42, 1000000, 8),
                               "TC4": (1500000, 342, value * 1000, 8)}[tc]
            if (period, size, deadline, len(defs)) != expected_params or any(s["maxIntervalFrames"] != 1 for s in specs):
                raise ValueError(f"{path}: benchmark parameters do not match the filename/model")
            cases.append((tc, path, payload, {
                "test_case": tc, "scenario": path.stem, "period_us": period / 1000,
                "payload_bytes": size - 42, "deadline_us": deadline / 1000,
                "be_bytes": be, "stream_count": len(defs),
            }))
    return cases


def summarize(result, row):
    optimizer = result["optimizerResult"]
    outcome = optimizer.get("outcome", {})
    diag = outcome.get("details", {}).get("cbsDiagnostics", {})
    info = optimizer.get("optimizer", {})
    row.update(optimizer_id=info.get("id"), optimizer_version=info.get("version"),
               optimizer_status=optimizer.get("status"), feasibility=outcome.get("feasibility"),
               optimality=outcome.get("optimality"), deadline_status=outcome.get("deadlineStatus"),
               independent_validation=result.get("validation", {}).get("status"),
               final_status=result.get("finalStatus"),
               benchmark_port="/".join(diag.get("benchmarkEgressPort") or []),
               all_deadlines_satisfied=diag.get("allDeadlinesSatisfied"))
    streams = diag.get("sharedStreamResults")
    if isinstance(streams, list):
        row["streams_satisfied"] = sum(s.get("deadlineSatisfied") is True for s in streams)
    if row["optimizer_id"] != EXPECTED_OPTIMIZER:
        raise ValueError(f"Unexpected optimizer: {row['optimizer_id']}")
    if row["optimizer_status"] != "success" or row["feasibility"] != "feasible":
        row["measurement_status"] = "OPTIMIZER_NOT_FEASIBLE_OR_UNSUCCESSFUL"
        row["error"] = json.dumps(result.get("errors") or optimizer.get("errors") or [])
        return
    if diag.get("benchmarkEgressPort") != EXPECTED_PORT:
        raise ValueError(f"Expected benchmark SW1/P5, got {diag.get('benchmarkEgressPort')}")
    if any(s.get("beMaxFrameBits") != 0 for s in diag.get("streams", [])):
        raise ValueError("Solver diagnostics contain non-zero BE size")
    groups = diag.get("portClassGroups", [])
    if len(groups) != 2 or {g.get("srClass") for g in groups} != {"M1", "M2"}:
        raise ValueError("Expected exactly two benchmark port-class groups (M1 and M2)")
    for group in groups:
        cls = group["srClass"].lower()
        slope = group["sharedCBS"]["idleSlopeBps"]
        row.update({f"{cls}_idle_slope_bps": slope, f"{cls}_idle_slope_mbps": slope / 1e6,
                    f"{cls}_delay_us": group["sharedDelayNs"] / 1000,
                    f"{cls}_blocking_bits": group["blockingFrameBits"]})
    queues = {}
    for node in optimizer["solution"]["changes"]["configuration"]["nodeConfigs"]:
        for port in node["portConfigs"]:
            if [node["nodeId"], port["portId"]] == EXPECTED_PORT:
                for queue in port["queueConfigs"]:
                    for config in queue.get("cbs", []):
                        queues[config["egressQueueId"]] = config
    for cls, qid in [("m1", 5), ("m2", 4)]:
        config = queues[qid]
        row[f"{cls}_hi_credit_bytes"] = config["hiCreditBytes"]
        row[f"{cls}_admin_idle_slope_bps"] = config["adminIdleSlopeBps"]
    if (row["deadline_status"] == "satisfied" and row["all_deadlines_satisfied"] is True
            and row.get("streams_satisfied") == row["stream_count"]):
        row["measurement_status"] = "ANALYTICAL_DEADLINES_SATISFIED"
    else:
        row["measurement_status"] = "DEADLINE_CHECK_NOT_SATISFIED"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manager-url", default="http://127.0.0.1:8000")
    parser.add_argument("--job-timeout", type=float, default=300)
    parser.add_argument("--check-only", action="store_true", help="Validate all inputs without submitting jobs")
    args = parser.parse_args()
    if args.job_timeout <= 0:
        parser.error("--job-timeout must be positive")
    cases = load_scenarios()
    print(f"Verified {len(cases)} zero-BE requests (TC2=14, TC3=12, TC4=12).", flush=True)
    if args.check_only:
        return 0
    base = args.manager_url.rstrip("/")
    if api(base, "/health").get("status") != "healthy":
        raise RuntimeError("Manager health check failed")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    output = ROOT / "results" / "zero-be" / stamp
    output.mkdir(parents=True, exist_ok=False)
    save_json(output / "run_metadata.json", {"started_utc": stamp, "manager_url": base,
               "expected_optimizer": EXPECTED_OPTIMIZER, "expected_benchmark_port": EXPECTED_PORT,
               "scenario_count": len(cases), "job_timeout_seconds": args.job_timeout,
               "execution": "sequential", "be_bytes": 0})
    print(f"Saving results to {output}", flush=True)
    stop = False
    counts = {}
    with (output / "summary.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        for index, (tc, path, payload, metadata) in enumerate(cases, 1):
            row = dict(metadata)
            folder = output / tc / path.stem
            folder.mkdir(parents=True)
            save_json(folder / "request.json", payload)
            print(f"[{index}/{len(cases)}] {path.stem}", end=" ... ", flush=True)
            try:
                ack = api(base, "/api/v1/jobs", payload, timeout=120)
                save_json(folder / "submission.json", ack)
                job_id = ack["jobId"]
                row["job_id"] = job_id
                started = time.monotonic()
                while True:
                    status = api(base, f"/api/v1/jobs/{job_id}")
                    save_json(folder / "job_status.json", status)
                    row["job_status"] = status["status"]
                    if status["status"] in TERMINAL:
                        break
                    if time.monotonic() - started >= args.job_timeout:
                        raise TimeoutError(f"Job {job_id} still not terminal; stopping to avoid overlapping jobs")
                    time.sleep(0.25)
                if status["status"] != "COMPLETED":
                    row["measurement_status"] = "JOB_" + status["status"]
                    row["error"] = json.dumps(status.get("error"))
                else:
                    result = api(base, f"/api/v1/jobs/{job_id}/result")
                    target = folder / f"optimization-{job_id}.json"
                    save_json(target, result)
                    row["result_file"] = str(target.relative_to(output))
                    summarize(result, row)
            except HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                save_json(folder / "http_error.json", {"status_code": exc.code, "body": detail})
                row.update(measurement_status="HTTP_ERROR", error=f"HTTP {exc.code}: {detail}")
                # A rejected submission has no job; otherwise stop rather than risk overlap.
                stop = bool(row.get("job_id")) or exc.code != 422
            except (URLError, TimeoutError, ValueError, KeyError, TypeError) as exc:
                row.update(measurement_status="RUNNER_ERROR", error=str(exc))
                save_json(folder / "runner_error.json", {"error": str(exc), "job_id": row.get("job_id")})
                stop = True
            writer.writerow(row)
            handle.flush()
            label = row["measurement_status"]
            counts[label] = counts.get(label, 0) + 1
            print(label, flush=True)
            if stop:
                print(f"Stopped: {row['error']}", flush=True)
                break
    print(f"\nSummary: {counts}\nCSV: {output / 'summary.csv'}", flush=True)
    return 1 if stop or counts.get("HTTP_ERROR", 0) else 0


if __name__ == "__main__":
    raise SystemExit(main())
