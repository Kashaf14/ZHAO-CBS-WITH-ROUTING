"""Focused CBS pre-optimization hardware tests (synthetic, not real CNC proof).

Place in tests/test_pre_optimization.validation.request_validator.py and run from the framework repository root:
    python -m unittest discover -s tests -p 'test_pre_optimization.validation.request_validator.py' -v

The paper numerical regressions remain in the existing CBS test files.
"""
from __future__ import annotations

from copy import deepcopy
import importlib.util
import os
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pre_optimization.validation.request_validator import validate_cbs_request
from post_optimization.preparation.response_adapter import CBSResponseConversionError
from optimization.cbs import CBSOptimizer
from pre_optimization.validation.deadline_feasibility import (
    CBSDeadlineInfeasibleError,
)

def scenario(*, target_classes=("M1",), include_m2=False, benchmark=None):
    links = [
        {"sourceNode": "ES1", "sourcePort": "Port1", "destNode": "SW1",
         "destPort": "P1", "linkBw": 100_000_000},
        {"sourceNode": "SW1", "sourcePort": "P2", "destNode": "ES2",
         "destPort": "Port1", "linkBw": 100_000_000},
    ]
    streams = [{
        "name": "f1", "srClass": "M1", "pcp": 5, "maxFrameSize": 100,
        "tlkrPssblPlcmnt": ["ES1"], "lstnsrPssblPlcmnt": [["ES2"]],"maxLatency": 1_000_000_000
    }]
    if include_m2:
        streams.append({
            "name": "f2", "srClass": "M2", "pcp": 3, "maxFrameSize": 100,
            "tlkrPssblPlcmnt": ["ES1"], "lstnsrPssblPlcmnt": [["ES2"]],"maxLatency": 1_000_000_000
        })
    usecase = SimpleNamespace(
        streams=streams,
        links=links,
        fixed_routes={s["name"]: {"path": [{
            "hopNumber": 0, "bridgeId": "SW1", "ingressPortId": "P1",
            "egressPortId": "P2",
        }]} for s in streams},
        target_traffic_classes=list(target_classes),
    )
    if benchmark:
        usecase.cbs_benchmark_output_port = benchmark

    def port(port_id):
        return {"id": port_id, "number_of_queues": 8}

    def port_config(port_id):
        return {"portId": port_id, "pcpMappingEnabled": True, "pcpConfig": {
            "trafficClassTable": [
                {"priority": 5, "egressQueueId": 4},
                {"priority": 3, "egressQueueId": 3},
            ]
        }}

    # Synthetic blocking-frame bound, not a measured hardware limit.
    request = {"schemaVersion": "1.4","mechanisms": [
        {"name": "CBS", "constraints": {"maxBestEffortFrameSizeBytes": 1500}},
    ], "forwardingPlane": {
        
            "topology": {"nodes": [
                {"name": "ES1", "type": "END_STATION", "ports": [port("Port1")]},
                {"name": "SW1", "type": "BRIDGE", "ports": [port("P1"), port("P2"), port("P99")]},
                {"name": "ES2", "type": "END_STATION", "ports": [port("Port1")]},
            ]},
            "streams": [
                {
                    "definition": {
                        "id": s["name"],
                        "talkerNodeId": "ES1",
                        "listenerNodeIds": ["ES2"],
                    },
                    "decisionVariables": {"routing": "fixed"},
                    "configuration": {
                        "path": deepcopy(usecase.fixed_routes[s["name"]]["path"])
                    },
                }
                for s in streams
            ],

        "configuration": {"nodeConfigs": [
            {"nodeId": "ES1", "portConfigs": [port_config("Port1")]},
            {"nodeId": "SW1", "portConfigs": [port_config("P2")]},
        ]},
    }, "capabilities": {"devices": [
        {"nodeId": "ES1", "mechanisms": {"CBS": {"supported": True}}},
        {"nodeId": "SW1", "mechanisms": {"CBS": {"supported": True}}},
    ]}}
    return request, usecase


def capability(request, node):
    return next(d for d in request["capabilities"]["devices"] if d["nodeId"] == node)


def port_config(request, node, port):
    return next(p for n in request["forwardingPlane"]["configuration"]["nodeConfigs"]
                if n["nodeId"] == node for p in n["portConfigs"] if p["portId"] == port)


class CBSPrecheckTests(unittest.TestCase):
    def setUp(self):
        self.optimizer = CBSOptimizer()

    def check(self, request, usecase):
        return validate_cbs_request(request, usecase, self.optimizer)

    def test_supported_targeted_ports_pass(self):
        self.check(*scenario())

    def test_missing_best_effort_bound_rejected(self):
        req, uc = scenario()
        del req["mechanisms"][0]["constraints"]
        with self.assertRaisesRegex(CBSResponseConversionError, "maxBestEffortFrameSizeBytes"):
            self.check(req, uc)

    def test_zero_best_effort_bound_accepted(self):
        req, uc = scenario()
        req["mechanisms"][0]["constraints"]["maxBestEffortFrameSizeBytes"] = 0
        self.check(req, uc)

    def test_missing_best_effort_field_rejected(self):
        req, uc = scenario()
        del req["mechanisms"][0]["constraints"]["maxBestEffortFrameSizeBytes"]
        with self.assertRaisesRegex(CBSResponseConversionError, "maxBestEffortFrameSizeBytes"):
            self.check(req, uc)

    def test_invalid_best_effort_bound_rejected(self):
        for bad in (-1, True, False, 1.5, "1500", None):
            with self.subTest(value=bad):
                req, uc = scenario()
                req["mechanisms"][0]["constraints"]["maxBestEffortFrameSizeBytes"] = bad
                with self.assertRaisesRegex(CBSResponseConversionError, "maxBestEffortFrameSizeBytes"):
                    self.check(req, uc)

    def test_service_missing_best_effort_bound_rejects_before_optimizer(self):
        req, uc = scenario()
        del req["mechanisms"][0]["constraints"]
        adapter = ModuleType("pre_optimization.preparation.usecase_adapter")
        adapter.build_usecase_from_payload = Mock(return_value=uc)
        path = ROOT / "cbs_service.py"
        spec = importlib.util.spec_from_file_location("cbs_be_bound_service_test", path)
        service = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"pre_optimization.preparation.usecase_adapter": adapter}):
            sys.modules.pop("oaas", None)
            assert spec.loader is not None
            spec.loader.exec_module(service)
            workflow = sys.modules["oaas"]
        workflow.optimizer.optimize = Mock(side_effect=AssertionError("solver was called"))
        with patch.dict(os.environ, {"CBS_BENCHMARK_EGRESS_PORT": ""}):
            try:
                service.optimize(deepcopy(req))
            except Exception as exc:
                self.assertEqual(getattr(exc, "status_code", None), 422)
                self.assertEqual(exc.detail["code"], "CBS_PRECHECK_FAILED")
                self.assertIn("maxBestEffortFrameSizeBytes", exc.detail["message"])
            else:
                self.fail("Expected early HTTP 422 rejection")
        workflow.optimizer.optimize.assert_not_called()

    def test_explicit_false_rejects(self):
        req, uc = scenario()
        capability(req, "ES1")["mechanisms"]["CBS"]["supported"] = False
        with self.assertRaisesRegex(CBSResponseConversionError, "explicitly unsupported"):
            self.check(req, uc)

    def test_missing_support_rejects(self):
        req, uc = scenario()
        del capability(req, "ES1")["mechanisms"]["CBS"]["supported"]
        with self.assertRaisesRegex(CBSResponseConversionError, "Missing explicit CBS support"):
            self.check(req, uc)

    def test_port_override_takes_precedence(self):
        req, uc = scenario()
        capability(req, "SW1")["ports"] = {"P2": {
            "mechanisms": {"CBS": {"supported": False}}
        }}
        with self.assertRaisesRegex(CBSResponseConversionError, "explicitly unsupported.*SW1/P2"):
            self.check(req, uc)
        capability(req, "SW1")["mechanisms"]["CBS"]["supported"] = False
        capability(req, "SW1")["ports"]["P2"]["mechanisms"]["CBS"]["supported"] = True
        self.check(req, uc)

    def test_missing_disabled_and_ambiguous_pcp_mappings_reject(self):
        for defect in ("missing", "disabled", "ambiguous"):
            with self.subTest(defect=defect):
                req, uc = scenario()
                pc = port_config(req, "ES1", "Port1")
                if defect == "missing":
                    pc["pcpConfig"]["trafficClassTable"] = []
                elif defect == "disabled":
                    pc["pcpMappingEnabled"] = False
                else:
                    pc["pcpConfig"]["trafficClassTable"].append({
                        "priority": 5, "egressQueueId": 6
                    })
                with self.assertRaises(CBSResponseConversionError):
                    self.check(req, uc)

    def test_invalid_physical_queue_rejects(self):
        req, uc = scenario()
        port_config(req, "ES1", "Port1")["pcpConfig"]["trafficClassTable"][0]["egressQueueId"] = 9
        with self.assertRaisesRegex(CBSResponseConversionError, "Invalid physical queue"):
            self.check(req, uc)

    def test_unsupported_queue_rejects(self):
        req, uc = scenario()
        capability(req, "ES1")["mechanisms"]["CBS"]["supportedQueues"] = [3]
        with self.assertRaisesRegex(CBSResponseConversionError, "does not support CBS"):
            self.check(req, uc)

    def test_unrelated_port_without_cbs_does_not_reject(self):
        req, uc = scenario()
        # P99 exists on SW1 but is not traversed by a targeted CBS stream.
        capability(req, "SW1")["ports"] = {"P99": {
            "mechanisms": {"CBS": {"supported": False}}
        }}
        self.check(req, uc)

    def test_lower_priority_background_does_not_require_own_cbs_queue(self):
        req, uc = scenario(include_m2=True, target_classes=("M1",))
        for node in ("ES1", "SW1"):
            capability(req, node)["mechanisms"]["CBS"]["supportedQueues"] = [4]
        self.check(req, uc)

    def test_two_targeted_classes_use_distinct_physical_queues(self):
        req, uc = scenario(include_m2=True, target_classes=("M1", "M2"))
        self.check(req, uc)  # Both classes at BOTH output stages.
        port_config(req, "SW1", "P2")["pcpConfig"]["trafficClassTable"][1]["egressQueueId"] = 4
        with self.assertRaisesRegex(CBSResponseConversionError, "More than one CBS class"):
            self.check(req, uc)

    def test_multihop_includes_both_egress_stages(self):
        req, uc = scenario()
        capability(req, "SW1")["mechanisms"]["CBS"]["supported"] = False
        with self.assertRaisesRegex(CBSResponseConversionError, "SW1/P2"):
            self.check(req, uc)

    def test_benchmark_mode_checks_selected_egress_only(self):
        req, uc = scenario(benchmark=("SW1", "P2"))
        capability(req, "ES1")["mechanisms"]["CBS"]["supported"] = False
        self.check(req, uc)  # Solver's opt-in benchmark excludes ES1/Port1.
        capability(req, "SW1")["mechanisms"]["CBS"]["supported"] = False
        with self.assertRaisesRegex(CBSResponseConversionError, "SW1/P2"):
            self.check(req, uc)

    def test_max_cbs_queues_lower_bound(self):
        req, uc = scenario(include_m2=True, target_classes=("M1", "M2"))
        capability(req, "SW1")["mechanisms"]["CBS"]["maxCbsQueues"] = 1
        with self.assertRaisesRegex(CBSResponseConversionError, "maxCbsQueues"):
            self.check(req, uc)

    def test_service_rejection_does_not_call_optimizer(self):
        # Load the actual HTTP handler with only the Usecase constructor stubbed.
        # No Manager, live CNC, external TSN library, or mathematical solver runs.
        req, uc = scenario()
        capability(req, "ES1")["mechanisms"]["CBS"]["supported"] = False
        adapter = ModuleType("pre_optimization.preparation.usecase_adapter")
        adapter.build_usecase_from_payload = Mock(return_value=uc)
        path = ROOT / "cbs_service.py"
        spec = importlib.util.spec_from_file_location("cbs_precheck_service_test", path)
        service = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"pre_optimization.preparation.usecase_adapter": adapter}):
            sys.modules.pop("oaas", None)
            assert spec.loader is not None
            spec.loader.exec_module(service)
            workflow = sys.modules["oaas"]
        workflow.optimizer.optimize = Mock(side_effect=AssertionError("solver was called"))
        with patch.dict(os.environ, {"CBS_BENCHMARK_EGRESS_PORT": ""}):
            try:
                service.optimize(deepcopy(req))
            except Exception as exc:
                self.assertEqual(getattr(exc, "status_code", None), 422)
                self.assertEqual(exc.detail["code"], "CBS_PRECHECK_FAILED")
            else:
                self.fail("Expected early HTTP 422 rejection")
        workflow.optimizer.optimize.assert_not_called()

    def test_impossible_deadline_rejected(self):
        req, uc = scenario()
        uc.streams[0]["maxLatency"] = 1000

        with self.assertRaises(CBSDeadlineInfeasibleError) as exc:
            self.check(req, uc)

        self.assertEqual(
            exc.exception.violations[0]["minimumLatencyBoundNs"],
            16000,
        )

    def test_multiple_class_deadline_violations(self):
        req, uc = scenario(
            include_m2=True,
            target_classes=("M1", "M2"),
        )

        for stream in uc.streams:
            stream["maxLatency"] = 1000

        with self.assertRaises(CBSDeadlineInfeasibleError) as exc:
            self.check(req, uc)

        self.assertEqual(len(exc.exception.violations), 2)

        self.assertEqual(
            {
                v["trafficClassId"]
                for v in exc.exception.violations
            },
            {"M1", "M2"},
        )



    def test_deadline_infeasibility_response(self):
        req, uc = scenario()
        uc.streams[0]["maxLatency"] = 1000

        original_request = deepcopy(req)

        # Stub only the Usecase construction.
        adapter = ModuleType(
            "pre_optimization.preparation.usecase_adapter"
        )
        adapter.build_usecase_from_payload = Mock(return_value=uc)

        path = ROOT / "cbs_service.py"
        spec = importlib.util.spec_from_file_location(
            "cbs_deadline_service_test", path
        )
        service = importlib.util.module_from_spec(spec)

        with patch.dict(sys.modules, {
            "pre_optimization.preparation.usecase_adapter": adapter
        }):
            sys.modules.pop("oaas", None)
            spec.loader.exec_module(service)
            workflow = sys.modules["oaas"]

        # The numerical solver must not run.
        workflow.optimizer.optimize = Mock(
            side_effect=AssertionError("Solver was called")
        )

        resources = {"cpuTimeMs": 1.0, "memoryBeforeBytes": 1024,
                     "memoryAfterBytes": 1024, "memoryDeltaBytes": 0}
        measurement = Mock()
        measurement.finish.return_value = resources
        with patch.dict(os.environ, {
            "CBS_BENCHMARK_EGRESS_PORT": ""
        }), patch.object(workflow, "ResourceMeasurement", return_value=measurement):
            result = service.optimize(req)
        measurement.finish.assert_called_once_with()
        for key, value in resources.items():
            self.assertEqual(result["kpis"][key], value)

        # Verify the standardized response.
        self.assertEqual(result["schemaVersion"], "1.3")
        self.assertEqual(result["status"], "noSolutionFound")
        self.assertIsNone(result["solution"])
        self.assertEqual(result["errors"], [])
        kpis = result["kpis"]
        self.assertNotIn("algorithmExecutionTimeMs", kpis)
        for key in ("preOptimizationTimeMs", "postOptimizationTimeMs", "executionTimeMs"):
            self.assertGreaterEqual(kpis[key], 0)
        self.assertAlmostEqual(kpis["executionTimeMs"],
                               kpis["preOptimizationTimeMs"] + kpis["postOptimizationTimeMs"])

        outcome = result["outcome"]

        self.assertEqual(outcome["feasibility"], "infeasible")
        self.assertEqual(
            outcome["terminationReason"], "infeasibilityProven"
        )
        self.assertEqual(outcome["deadlineStatus"], "violated")
        self.assertFalse(outcome["configurationChanged"])

        self.assertEqual(
            result["warnings"][0]["code"],
            "DEADLINE_INFEASIBLE",
        )

        # Verify the affected stream and deadline.
        violations = outcome["details"]["deadlineViolations"]

        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0]["streamId"], "f1")
        self.assertEqual(violations[0]["trafficClassId"], "M1")
        self.assertEqual(violations[0]["requestedDeadlineNs"], 1000)
        self.assertEqual(violations[0]["minimumLatencyBoundNs"], 16000)

        # Verify that the solver and request remain untouched.
        workflow.optimizer.optimize.assert_not_called()
        self.assertEqual(req, original_request)

if __name__ == "__main__":
    unittest.main()
