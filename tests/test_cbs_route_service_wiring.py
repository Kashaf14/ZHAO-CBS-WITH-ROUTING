"""Isolated HTTP/service sequencing tests with mocked dependencies.

No actual optimizer, shared contract, Manager or OpenCNC is invoked here.
"""
from __future__ import annotations

from copy import deepcopy
import importlib.util
from pathlib import Path
from types import ModuleType, SimpleNamespace
import sys
import psutil  # keep platform backend available across mocked imports
import unittest
from unittest.mock import Mock, patch

from test_cbs_route_preparation import HOPS, StrictCBSResolver, payload, usecase
from optimization import cbs_multiclass_math
from optimization.cbs import CBSDeadlineDependencyError

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "cbs_service.py"


class FakeCBSOptimizer(StrictCBSResolver):
    name = "CBS"
    def __init__(self, calls):
        self.calls = calls
    def optimize(self, uc):
        self.calls.append(("solve", deepcopy(uc.fixed_routes)))
        return {"optimizer": "CBS", "portClassGroups": []}


def make_module(name, **kwargs):
    module = ModuleType(name)
    module.__dict__.update(kwargs)
    return module


def load_service(calls, *, reject_result=False):
    """Import real service.py with isolated fake boundaries, no external I/O."""
    def new_usecase(request):
        return usecase(request)
    def precheck(request, uc, optimizer):
        calls.append(("precheck", deepcopy(uc.fixed_routes)))
    def translation(request, uc, optimizer):
        calls.append(("translate", deepcopy(uc.fixed_routes)))
        return {"critical": "M1"}
    def restore(result, mapping):
        calls.append(("restore", mapping))
        return result
    prepared_sentinel = object()
    conversion_error = type("CBSResponseConversionError", (ValueError,), {})
    def validate_result(request, result):
        calls.append(("validate_result", deepcopy(request)))
        if reject_result:
            raise conversion_error("Rejected generated result")
        return prepared_sentinel
    def response(request, result, *, prepared, generated_routes=None):
        if prepared is not prepared_sentinel:
            raise AssertionError("Response did not receive prepared configuration")
        calls.append(("response", deepcopy(request), deepcopy(generated_routes)))
        return {"status": "ok", "result": result}

    fake_pkg = make_module("optimization")
    fake_pkg.__path__ = []
    fakes = {
        "pre_optimization.preparation.usecase_adapter": make_module("pre_optimization.preparation.usecase_adapter", build_usecase_from_payload=new_usecase),
        "optimization": fake_pkg,
        "optimization.cbs_multiclass_math": cbs_multiclass_math,
        "optimization.cbs": make_module("optimization.cbs", CBSOptimizer=lambda: FakeCBSOptimizer(calls), CBSDeadlineDependencyError=CBSDeadlineDependencyError),
        "post_optimization.validation.response_validator": make_module(
            "post_optimization.validation.response_validator", validate_generated_result=validate_result,
            CBSResponseConversionError=conversion_error),
        "post_optimization.preparation.response_adapter": make_module(
            "post_optimization.preparation.response_adapter", build_cbs_response_v13=response),
        "pre_optimization.validation.request_validator": make_module("pre_optimization.validation.request_validator", validate_cbs_request=precheck),
        "pre_optimization.preparation.solver_usecase": make_module(
            "pre_optimization.preparation.solver_usecase", prepare_cbs_solver_usecase=translation),
        "post_optimization.preparation.class_restoration": make_module(
            "post_optimization.preparation.class_restoration", restore_client_classes_in_cbs_result=restore),
    }
    sys.path.insert(0, str(ROOT))
    try:
        with patch.dict(sys.modules, fakes):
            # Force a fresh orchestrator for each isolated service import.
            sys.modules.pop("oaas", None)
            spec = importlib.util.spec_from_file_location("_route_service_local_test", SERVICE)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(ROOT))
    return mod


class TestCBSServiceRouteWiring(unittest.TestCase):
    def test_health_and_capabilities_delegate_to_orchestrator(self):
        svc = load_service([])
        self.assertEqual(svc.health(), {"status": "ready", "optimizer": "CBS"})
        from optimizer_metadata import NAME, REQUIRES_ROUTES, ROUTING_ENABLED

        self.assertEqual(svc.capabilities(), {
            "name": NAME,
            "tasks": ["configuration", "reconfiguration"],
            "mechanisms": ["CBS"],
            "objectives": ["latency", "bandwidth"],
            "supportsIncremental": False,
            "supportsReconfiguration": True,
            "inputRequirements": {
                "requiresPcp": True,
                "requiresRoutes": REQUIRES_ROUTES,
                "acceptsClientTrafficClassIds": True,
            },
            "routing": {
                "supportsRouteGeneration": ROUTING_ENABLED,
                "supportsRouteOptimization": False,
            },
        })

    def test_existing_fixed_route_uses_normal_response_path(self):
        calls=[]
        svc=load_service(calls)
        request=payload(routing="fixed", hops=HOPS)
        original=deepcopy(request)
        result=svc.optimize(request)
        self.assertEqual(result["status"], "ok")
        self.assertEqual([x[0] for x in calls],
                         ["precheck", "translate", "solve", "restore", "validate_result", "response"])
        self.assertEqual(request, original)

    def test_success_phase_timing_boundaries(self):
        calls = []
        svc = load_service(calls)
        request = payload(routing="fixed", hops=HOPS)
        # Synthetic clock: workflow start, solver start, solver exit, response ready.
        clock = Mock(side_effect=[0.0, 0.001, 0.004, 0.006])
        with patch.dict(svc.run_optimization.__globals__, {
            "time": SimpleNamespace(perf_counter=clock),
        }):
            result = svc.optimize(request)
        kpis = result["kpis"]
        for key, expected in (
            ("preOptimizationTimeMs", 1.0),
            ("algorithmExecutionTimeMs", 3.0),
            ("postOptimizationTimeMs", 2.0),
            ("executionTimeMs", 6.0),
        ):
            self.assertAlmostEqual(kpis[key], expected)
        self.assertEqual(clock.call_count, 4)
        self.assertEqual([x[0] for x in calls],
                         ["precheck", "translate", "solve", "restore", "validate_result", "response"])

    def test_resource_measurement_wraps_complete_workflow(self):
        calls = []
        svc = load_service(calls)
        resources = {"cpuTimeMs": 3.0, "memoryBeforeBytes": 1024,
                     "memoryAfterBytes": 2048, "memoryDeltaBytes": 1024}
        measurement = Mock()
        def finish():
            calls.append(("resource_finish",))
            return resources
        measurement.finish.side_effect = finish
        def start():
            calls.append(("resource_start",))
            return measurement
        with patch.dict(svc.run_optimization.__globals__, {"ResourceMeasurement": start}):
            result = svc.optimize(payload(routing="fixed", hops=HOPS))
        self.assertEqual([x[0] for x in calls], [
            "resource_start", "precheck", "translate", "solve", "restore",
            "validate_result", "response", "resource_finish",
        ])
        for key, value in resources.items():
            self.assertEqual(result["kpis"][key], value)
        measurement.finish.assert_called_once_with()

    def test_unavailable_resources_do_not_change_success(self):
        svc = load_service([])
        measurement = Mock()
        measurement.finish.return_value = {}
        with patch.dict(svc.run_optimization.__globals__, {
            "ResourceMeasurement": Mock(return_value=measurement),
        }):
            result = svc.optimize(payload(routing="fixed", hops=HOPS))
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("cpuTimeMs", result["kpis"])
        self.assertNotIn("memoryDeltaBytes", result["kpis"])
        self.assertIn("algorithmExecutionTimeMs", result["kpis"])

    def test_missing_optimize_route_is_returned_for_cnc_application_later(self):
        from fastapi import HTTPException
        calls=[]
        svc=load_service(calls)
        request=payload()
        before=deepcopy(request)
        result = svc.optimize(request)
        self.assertEqual(result["status"], "ok")
        self.assertEqual([x[0] for x in calls],
                         ["precheck", "translate", "solve", "restore", "validate_result", "response"])
        self.assertEqual(calls[2][1]["f1"]["path"], HOPS)
        self.assertEqual(calls[-1][2], {"f1": HOPS})
        self.assertEqual(request, before)

    def test_invalid_generated_result_prevents_response_mapping(self):
        from fastapi import HTTPException
        calls = []
        svc = load_service(calls, reject_result=True)
        with self.assertRaises(HTTPException) as failure:
            svc.optimize(payload(routing="fixed", hops=HOPS))
        self.assertEqual(failure.exception.detail["code"], "CBS_RESPONSE_MAPPING_FAILED")
        self.assertEqual([x[0] for x in calls],
                         ["precheck", "translate", "solve", "restore", "validate_result"])


    def test_capacity_failure_returns_no_solution(self):
        calls = []
        svc = load_service(calls)

        def reject_capacity(self, uc):
            cbs_multiclass_math.calculate_class_cbs(
                x_ns=0,
                y_bits=100_000_000,
                local_deadline_ns=1_000_000_000,
                own_max_frame_bits=800,
                lower_priority_max_frame_bits=0,
                link_speed_bps=100_000_000,
                port_class=("SW1", "P5", "M1"),
            )

        with patch.object(
            FakeCBSOptimizer, "optimize", reject_capacity
        ):
            result = svc.optimize(
                payload(routing="fixed", hops=HOPS)
            )

        # Verify standardized response.
        self.assertEqual(result["schemaVersion"], "1.3")
        self.assertEqual(result["status"], "noSolutionFound")
        self.assertIsNone(result["solution"])
        self.assertEqual(result["errors"], [])

        outcome = result["outcome"]

        # Reservation failure does not prove infeasibility.
        self.assertEqual(outcome["feasibility"], "unknown")
        self.assertEqual(outcome["terminationReason"], "completed")
        self.assertFalse(outcome["configurationChanged"])

        self.assertEqual(
            result["warnings"][0]["code"],
            "CBS_RESERVATION_LIMIT",
        )

        # Preserve structured diagnostics and restore the actual client class.
        details = outcome["details"]["reservationFailure"]
        self.assertEqual(details, {
            "message": "CBS idleSlope plus higher-priority reservations reaches link capacity",
            "nodeId": "SW1",
            "egressPortId": "P5",
            "solverTrafficClass": "M1",
            "clientTrafficClass": "critical",
            "calculatedIdleSlopeMbps": 100,
            "availableLinkCapacityMbps": 100,
            "physicalLinkCapacityMbps": 100,
            "higherPriorityReservationsMbps": 0,
            "requiredLocalDeadlineNs": 1_000_000_000,
        })
        for key in ("calculatedIdleSlopeMbps", "availableLinkCapacityMbps",
                    "physicalLinkCapacityMbps", "higherPriorityReservationsMbps",
                    "requiredLocalDeadlineNs"):
            self.assertIsInstance(details[key], (int, float))

        # Preserve measured solver execution time.
        kpis = result["kpis"]
        for key in ("preOptimizationTimeMs", "algorithmExecutionTimeMs",
                    "postOptimizationTimeMs", "executionTimeMs"):
            self.assertGreaterEqual(kpis[key], 0)
        self.assertAlmostEqual(kpis["executionTimeMs"],
                               kpis["preOptimizationTimeMs"] +
                               kpis["algorithmExecutionTimeMs"] +
                               kpis["postOptimizationTimeMs"])

        # Do not process a rejected configuration.
        self.assertEqual(
            [x[0] for x in calls],
            ["precheck", "translate"],
        )

    def test_unresolved_dependencies_return_no_solution(self):
        calls = []
        svc = load_service(calls)
        request = payload(routing="fixed", hops=HOPS)
        original = deepcopy(request)
        details = {
            "message": (
                "Zhao's analytical deadline-decomposition approach could "
                "not resolve the deadline dependencies for this problem "
                "instance. This represents an algorithm-specific limitation "
                "and does not establish overall network infeasibility."
            ),
            "classification": "algorithmLimitation",
            "solverTrafficClass": "M1",
            "blockingDependencies": [
                {"nodeId": "B", "egressPortId": "P1", "streamId": "f1",
                 "waitingFor": {"nodeId": "A", "egressPortId": "P1"}},
                {"nodeId": "A", "egressPortId": "P1", "streamId": "f2",
                 "waitingFor": {"nodeId": "B", "egressPortId": "P1"}},
            ],
            "contributingStreamIds": ["f1", "f2"],
            "unresolvedPortGroups": [
                {"nodeId": "A", "egressPortId": "P1"},
                {"nodeId": "B", "egressPortId": "P1"},
            ],
        }
        with patch.object(
            FakeCBSOptimizer, "optimize",
            side_effect=CBSDeadlineDependencyError("M1", details)
        ):
            result = svc.optimize(request)

        self.assertEqual(result["status"], "noSolutionFound")
        self.assertIsNone(result["solution"])
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["outcome"]["feasibility"], "unknown")
        self.assertEqual(result["outcome"]["terminationReason"], "other")
        self.assertEqual(result["outcome"]["deadlineStatus"], "unknown")
        self.assertFalse(result["outcome"]["configurationChanged"])
        self.assertEqual(result["warnings"][0]["code"], "CBS_UNRESOLVED_DEADLINE_DEPENDENCIES")
        self.assertEqual(result["warnings"][0]["message"], details["message"])
        self.assertEqual(
            result["outcome"]["details"]["unresolvedDeadlineDependencies"]["classification"],
            "algorithmLimitation",
        )
        self.assertEqual(
            result["outcome"]["details"]["unresolvedDeadlineDependencies"],
            {**details, "clientTrafficClass": "critical"},
        )
        kpis = result["kpis"]
        for key in ("preOptimizationTimeMs", "algorithmExecutionTimeMs",
                    "postOptimizationTimeMs", "executionTimeMs"):
            self.assertGreaterEqual(kpis[key], 0)
        self.assertAlmostEqual(kpis["executionTimeMs"],
                               kpis["preOptimizationTimeMs"] +
                               kpis["algorithmExecutionTimeMs"] +
                               kpis["postOptimizationTimeMs"])
        self.assertEqual([x[0] for x in calls], ["precheck", "translate"])
        self.assertEqual(request, original)

    def test_other_solver_value_error_remains_execution_failure(self):
        from fastapi import HTTPException
        svc = load_service([])
        with patch.object(FakeCBSOptimizer, "optimize", side_effect=ValueError("invalid input")):
            with self.assertRaises(HTTPException) as failure:
                svc.optimize(payload(routing="fixed", hops=HOPS))
        self.assertEqual(failure.exception.status_code, 400)
        self.assertEqual(failure.exception.detail["code"], "OPTIMIZATION_FAILED")

    def test_missing_fixed_route_fails_before_solver(self):
        from fastapi import HTTPException
        calls=[]
        svc=load_service(calls)
        with self.assertRaises(HTTPException) as failure:
            svc.optimize(payload(routing="fixed"))
        self.assertEqual(failure.exception.detail["code"], "CBS_ROUTE_PREPARATION_FAILED")
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
