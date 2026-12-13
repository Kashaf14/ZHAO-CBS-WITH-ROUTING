"""Regression tests for structured CBS solver rejection reporting."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from optimization.cbs_multiclass_math import (
    CBSCapacityError, CBSSolverLimitationError, calculate_class_cbs,
)
from optimization import cbs_nclass_candidate as nclass
import oaas


def latency_rejection(deadline=100):
    return calculate_class_cbs(
        x_ns=0, y_bits=800, local_deadline_ns=deadline,
        own_max_frame_bits=800, lower_priority_max_frame_bits=800,
        link_speed_bps=100_000_000, port_class=("SW1", "P5", "M1"),
    )


class TestSolverLimitationReporting(unittest.TestCase):
    def test_latency_rejection_includes_numeric_and_port_context(self):
        for deadline in (100, 8000):
            with self.subTest(deadline=deadline):
                with self.assertRaises(CBSSolverLimitationError) as caught:
                    latency_rejection(deadline)
                exc = caught.exception
                self.assertEqual(exc.code, "CBS_SERVICE_LATENCY_LIMIT")
                self.assertEqual(exc.solver_class, "M1")
                self.assertEqual(exc.details["nodeId"], "SW1")
                self.assertEqual(exc.details["egressPortId"], "P5")
                self.assertEqual(exc.details["requiredLocalDeadlineNs"], deadline)
                self.assertAlmostEqual(exc.details["serviceLatencyNs"], 8000)
                self.assertAlmostEqual(exc.details["availableTimeNs"], deadline - 8000)

    def test_valid_math_still_returns_parameters(self):
        self.assertGreater(latency_rejection(100_000).idle_slope_bps, 0)

    def test_nonfinite_input_is_not_solver_limitation(self):
        with self.assertRaises(ValueError) as caught:
            latency_rejection(float("inf"))
        self.assertNotIsInstance(caught.exception, CBSSolverLimitationError)

    def test_workflow_returns_no_solution_and_preserves_kpis(self):
        req = {"forwardingPlane": {"metadata": {"modelId": "model", "revision": 1}}}
        with patch.object(oaas, "build_usecase_from_payload"), \
             patch.object(oaas, "prepare_cbs_routes"), \
             patch.object(oaas, "validate_cbs_request", return_value=[]), \
             patch.object(oaas, "prepare_cbs_solver_usecase", return_value={"TC7": "M1"}), \
             patch.object(oaas.optimizer, "optimize", side_effect=lambda _: latency_rejection()), \
             patch.object(oaas, "validate_generated_result") as validator, \
             patch.dict("os.environ", {"CBS_BENCHMARK_EGRESS_PORT": ""}):
            result = oaas.optimize(req)
        validator.assert_not_called()
        self.assertEqual(result["status"], "noSolutionFound")
        self.assertIsNone(result["solution"])
        self.assertEqual(result["outcome"]["feasibility"], "unknown")
        self.assertEqual(result["outcome"]["terminationReason"], "other")
        self.assertFalse(result["outcome"]["configurationChanged"])
        self.assertEqual(result["warnings"][0]["code"], "CBS_SERVICE_LATENCY_LIMIT")
        self.assertEqual(result["errors"], [])
        details = result["outcome"]["details"]["solverLimitation"]
        self.assertEqual(details["clientTrafficClass"], "TC7")
        self.assertEqual(details["solverTrafficClass"], "M1")
        self.assertGreaterEqual(result["kpis"]["algorithmExecutionTimeMs"], 0)

    def solve_groups(self, groups):
        optimizer = Mock()
        optimizer.group_streams_by_port_class.return_value = groups
        with patch.object(nclass, "higher_priority_for_port", return_value=()):
            return nclass._solve_class(
                optimizer, "M1", SimpleNamespace(streams=[]), [], [],
            )

    @staticmethod
    def group(node, positions, *, deadline=100_000, rho=1_000_000):
        return {"node": node, "port": "P1", "srClass": "M1",
                "theorem1DeadlineNs": deadline, "maxFrameBits": 800,
                "blockingFrameBits": 800, "linkSpeedBps": 100_000_000,
                "aggregatePortBurstBits": 800, "aggregateRhoBps": rho,
                "streamPositions": positions}

    def test_active_solver_enriches_latency_with_contributing_streams(self):
        group = self.group("A", [{"stream": "s1", "predecessor": None}], deadline=100)
        with self.assertRaises(CBSSolverLimitationError) as caught:
            self.solve_groups([group])
        self.assertEqual(caught.exception.code, "CBS_SERVICE_LATENCY_LIMIT")
        self.assertEqual(caught.exception.details["contributingStreamIds"], ["s1"])

    def test_rate_floor_rejection_remains_capacity_category(self):
        group = self.group("A", [{"stream": "s1", "predecessor": None}], rho=100_000_000)
        with self.assertRaises(CBSCapacityError) as caught:
            self.solve_groups([group])
        self.assertEqual(caught.exception.details["aggregateTrafficRateMbps"], 100)
        self.assertEqual(caught.exception.details["contributingStreamIds"], ["s1"])
        self.assertGreaterEqual(caught.exception.details["calculatedIdleSlopeMbps"], 100)

    def test_mixed_group_reports_both_stream_sets(self):
        group = self.group("A", [
            {"stream": "s1", "predecessor": None},
            {"stream": "s2", "predecessor": {"node": "B", "port": "P1"}},
        ])
        predecessor = self.group("B", [{"stream": "s2", "predecessor": None}])
        with self.assertRaises(CBSSolverLimitationError) as caught:
            self.solve_groups([group, predecessor])
        self.assertEqual(caught.exception.code, "CBS_MIXED_SOURCE_TRANSIT_LIMIT")
        self.assertEqual(caught.exception.details["sourceStreamIds"], ["s1"])
        self.assertEqual(caught.exception.details["transitStreamIds"], ["s2"])

    def test_stalled_port_dependencies_report_observed_blockers(self):
        a = self.group("A", [{"stream": "s1", "predecessor": {"node": "B", "port": "P1"}}])
        b = self.group("B", [{"stream": "s2", "predecessor": {"node": "A", "port": "P1"}}])
        with self.assertRaises(CBSSolverLimitationError) as caught:
            self.solve_groups([a, b])
        self.assertEqual(caught.exception.code, "CBS_UNRESOLVED_PORT_DEPENDENCIES")
        self.assertEqual(caught.exception.details["contributingStreamIds"], ["s1", "s2"])
        self.assertEqual(len(caught.exception.details["blockingDependencies"]), 2)

    def test_missing_predecessor_is_not_solver_limitation(self):
        group = self.group("A", [{"stream": "s1", "predecessor": {"node": "B", "port": "P1"}}])
        with self.assertRaises(ValueError) as caught:
            self.solve_groups([group])
        self.assertNotIsInstance(caught.exception, CBSSolverLimitationError)
        self.assertIn("Missing same-class predecessors", str(caught.exception))

    def test_other_recognized_codes_keep_identity(self):
        for code in ("CBS_MIXED_SOURCE_TRANSIT_LIMIT", "CBS_UNRESOLVED_PORT_DEPENDENCIES"):
            with self.subTest(code=code), patch.object(
                oaas.optimizer, "optimize",
                side_effect=CBSSolverLimitationError(code, "synthetic rejection", "M1"),
            ):
                result = oaas.execute_optimization(object(), {"TC7": "M1"})
                self.assertEqual(result["limitationCode"], code)
                self.assertEqual(result["solverLimitation"]["clientTrafficClass"], "TC7")

    def test_generic_value_error_remains_execution_error(self):
        with patch.object(oaas.optimizer, "optimize", side_effect=ValueError("invalid input")):
            with self.assertRaises(oaas.CBSWorkflowError) as caught:
                oaas.execute_optimization(object())
        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(caught.exception.detail["code"], "OPTIMIZATION_FAILED")


if __name__ == "__main__":
    unittest.main()
