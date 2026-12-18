# Zhao CBS Optimizer — Standalone Service

Standalone Credit-Based Shaper (CBS) optimizer service for TSN experiments. The repository contains the Zhao-based analytical solver, CBS-specific request/response adapters, an HTTP interface, and regression tests. It does **not** contain or run the OaaS Manager or OpenCNC.

## Execution stages

- `pre_optimization/preparation/`: request adaptation, route preparation and client-to-solver traffic-class translation.
- `pre_optimization/validation/`: CBS-specific request checks.
- `optimization/`: numerical CBS solver and supporting modules.
- `post_optimization/preparation/`: restore client classes, prepare device-compatible queue values and serialize configuration/route changes.
- `post_optimization/validation/`: `response_validator.py` exposes `validate_generated_result()`, the single service entry point for algorithm, device and two representative semantic checks (resource references and traffic-class scope). It coordinates the guarded configuration preparation and checks rounded aggregate reservations before returning the prepared queues for response mapping. Existing mapping safeguards remain available for response preparation. The algorithm checks use solver-reported analytical deadlines; shared response-contract validation and independent schedulability validation are not performed by this service. Comprehensive semantic verification, including possible AI-assisted approaches, remains future work.

`cbs_service.py` exposes the HTTP endpoints and translates workflow errors into the existing HTTP responses. Root-level `oaas.py` orchestrates the stages, owns the optimizer instance and lock, and measures resource use across the full workflow and elapsed time for each optimization phase. The service still uses `cbs_service:app` as its deployment entry point.

## Interfaces

The service in `cbs_service.py` exposes:

- `GET /health` — basic service readiness response.
- `GET /capabilities` — CBS optimizer capabilities.
- `POST /optimize` — submit an **OptimizerRequest v1.4** JSON object and receive an **OptimizerResponse v1.3** with sparse CBS configuration changes.

The response adapter also retains a v1.2 conversion helper for historical compatibility; the current HTTP service uses v1.3. The service does not itself prove shared-contract validity or live CNC integration.

## Scope and limitations

- The CBS backend assumes store-and-forward forwarding for its physical deadline precheck. For fixed/preserved routes and fixed physical endpoints it sums maximum-frame transmission, link propagation and known minimum/fixed bridge forwarding delays. Declared serialization overhead is included, but IFG and frame-preemption overhead are not charged to a single isolated frame. Missing timing information yields a partial lower bound and an explicit diagnostic; a passed lower bound is not a schedulability proof. Zhao's numerical equations and reported analytical path bounds remain unchanged (the solver does not separately add propagation/processing delays). Generated/replaceable routes and single-port benchmarks are excluded from the proof.

- The N-class solver models prioritized CBS traffic classes M1–M7 under its documented analytical assumptions.
- It handles directed, bridge-based unicast scenarios with one physical listener per stream; general multicast and arbitrary routing policies are not verified.
- Missing paths can be prepared using a deterministic shortest-hop directed route when the request explicitly asks for routing optimization. This is **not** joint routing/CBS mathematical optimization.
- Generated route changes require compatible response validation and application by the caller. The existing Phase-1 CNC path does not establish their live applicability.
- Numerical regression, same-model network-calculus cross-checks, and synthetic tests do not establish hardware correctness or end-to-end CNC integration.

See `optimization/cbs_nclass_candidate.py`, `pre_optimization/preparation/route_preparation.py`, and the tests for further boundaries.

## Dependencies

- Docker for the provided deployment script (its image uses Python 3.14.2).
- Hamza's external TSN library, including `usecase_generator.py`. This library is **not included** in this repository.
- Python packages from `requirements.txt`.
- Historical TC1 Step 17 tests read `tests/fixtures/cbs-paper-tc1-step17-original.json` (PCP 5 only), an unchanged local copy from `OaaS-contracts-and-validation` at commit `9664a6a09f8a38a65362d90dae95c20eb42d094e`. The frozen regression verifies its SHA-256 against the recorded reference.
- `tests/fixtures/cbs-paper-tc1-full-8flow-contract.json` is a separate extended fixture with explicit PCP 4-to-queue 4 mappings and experimental eight-queue priority tables (`schedulingPriority = 8 - queueId`, lower rank means higher priority) at five TC1 ports. This ordering matches OpenCNC's `ApplyCNCQueuePriorities` policy; it is not a hardware measurement. Do not substitute it for the historical Step 17 input.
- Both fixtures are local. Normal tests require no sibling contract checkout or `CBS_TC1_REQUEST` variable.

The standardized JSON contracts are maintained separately in [OaaS-contracts-and-validation](https://github.com/Kashaf14/OaaS-contracts-and-validation). The JSON files under `examples/` are legacy internal-format scenarios, **not** current v1.4 HTTP request examples.

## Deploy the standalone service

From this repository's root:

```bash
export TSN_LIBRARY_HOST_PATH="/absolute/path/to/TSN_optimizer_platform-Hamza"
chmod +x deploy-zhao-cbs-standalone.sh
./deploy-zhao-cbs-standalone.sh
```

The script builds `zhao-cbs-routing:local`, tests an isolated staging container on `127.0.0.1:18001`, and then starts `zhao-cbs-routing` on `127.0.0.1:8001` after successful checks. It preserves the previous container for rollback and mounts the external Hamza library read-only. It does not deploy or change the OaaS Manager.

Once deployed, you can inspect:

```bash
curl -fsS http://127.0.0.1:8001/health
curl -fsS http://127.0.0.1:8001/capabilities
```

## Run tests

For local Python tests, install `requirements.txt`, install the pinned test-only dependencies in `requirements-test.txt`, and make Hamza's library importable. Response compatibility tests use only the shared response schema; Manager job correlation, contextual validation and native CNC application belong to their respective components.

```bash
export TSN_LIBRARY_PATH="/absolute/path/to/TSN_optimizer_platform-Hamza"
# TC1 fixtures are read directly from tests/fixtures/
python3 -m unittest discover -s tests -p 'test_cbs_nclass_regression.py' -v
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

Run these tests outside time-sensitive measurement windows if CPU/memory use would interfere with experiments. These commands are instructions; passing results have **not** been established by this documentation update.

## Historical regression evidence

- `tests/regression/evidence/cbs_step17_pre_dispatch_baseline.json` is the **immutable** numerical reference captured before generic N-class dispatch. Do not modify or regenerate it.
- `tests/test_cbs_nclass_regression.py` compares current CBS results against that reference and checks its checksum.
- `scripts/cbs_legacy_baseline_capture.py` is retained to explain the historical capture procedure. **Do not execute it with the current solver to recreate the baseline.**
- `tests/regression/` also holds earlier contract-v1.2 and Manager-era evidence. These are **historical artifacts**, not claims that the current standalone service uses v1.2 or that the present Manager/CNC integration was retested.

### Optimizer-side timing measurements

The thesis evaluation uses optional `kpis` entries (milliseconds, monotonic
`perf_counter` wall clock): `preOptimizationTimeMs` (input adaptation,
routing, validation and class translation), `algorithmExecutionTimeMs`
(the actual `optimizer.optimize()` call, including an unsuccessful call),
`postOptimizationTimeMs` (result or rejection preparation and output
validation), and `executionTimeMs` (total workflow after acquiring the
optimization lock and before attaching the measured timings). The three
phases partition the elapsed interval; lock wait, HTTP handling, Manager
and CNC time are excluded. Instrumentation overhead around the solver is
included in the adjacent phases. A precheck rejection includes pre/post and
total time but omits the unentered algorithm phase. Existing HTTP error
paths still return HTTP errors, not fabricated optimizer responses or KPIs.
Earlier CBS `executionTimeMs` measurements used the solver boundary and
are not comparable to the new total; use `algorithmExecutionTimeMs` for
that boundary. Process CPU/RSS sampling now covers the complete workflow.
Additional KPI fields require a compatible extensible response validator.

### Optimizer-side resource measurements

The mechanism-independent `resource_measurement.py` module uses `psutil` to
sample the current process at the workflow boundaries. `cpuTimeMs` is the
change in cumulative user + system CPU seconds, converted to milliseconds.
`memoryBeforeBytes` and `memoryAfterBytes` are resident set size (RSS)
snapshots; `memoryDeltaBytes` is their signed difference (after minus before).
These snapshots do not measure peak memory or allocation volume. Sampling is
not atomic with the wall-clock timer; the instrumentation is included in the
workflow elapsed time. Unavailable samples and dependent KPIs are omitted
rather than fabricated, without changing optimization outcomes. All returned
standardized outcomes, including precheck rejections, can carry resource KPIs;
existing HTTP error paths are unchanged.

For formal evaluation, run isolated requests sequentially without overlapping
optimization or unrelated workload in the measured process. Process-wide
measurements may include background activity and cannot attribute resource use
to a request when requests overlap. The existing concurrency policy is unchanged.
Historical CBS CPU/RSS values were solver-scoped and must not be pooled with
these workflow-scoped measurements.
