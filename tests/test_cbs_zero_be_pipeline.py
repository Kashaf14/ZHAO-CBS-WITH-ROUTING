"""Offline TC2 sensitivity regression with the real Usecase adapter.

No HTTP/Manager/CNC/hardware verification or Figure 6 reproduction is implied.
The original 1542-byte fixture is kept unchanged.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from optimization.cbs import CBSOptimizer
from post_optimization.preparation.configuration_preparation import prepare_cbs_configuration
from pre_optimization.validation.request_validator import validate_cbs_request
from post_optimization.preparation.response_adapter import build_cbs_response_v13
from pre_optimization.preparation.route_preparation import prepare_cbs_routes
from pre_optimization.preparation.solver_usecase import prepare_cbs_solver_usecase
from post_optimization.preparation.class_restoration import restore_client_classes_in_cbs_result
from tsn_contract_validator.request import validate_cnc_request, validate_manager_request
from tsn_contract_validator.validation.common.schema import response_structural_validation
from pre_optimization.preparation.usecase_adapter import build_usecase_from_payload

TC2 = ROOT / "paper-comparison" / "zhao_tc2_tc3_tc4_requests" / "TC2" / "zhao-tc2-period-1000us.json"


class TestZeroBEPipeline(unittest.TestCase):
    def run_case(self, be_bytes):
        request = json.loads(TC2.read_text(encoding="utf-8"))
        request["mechanisms"][0]["constraints"]["maxBestEffortFrameSizeBytes"] = be_bytes
        original = deepcopy(request)
        validate_manager_request(request)
        validate_cnc_request(request)
        optimizer = CBSOptimizer()
        uc = build_usecase_from_payload(request)
        self.assertTrue(uc.streams)
        self.assertTrue(all(s["beMaxFrameSize"] == be_bytes for s in uc.streams))
        uc.cbs_benchmark_output_port = ("SW1", "P5")
        routes = prepare_cbs_routes(request, uc, optimizer)
        validate_cbs_request(request, uc, optimizer)
        mapping = prepare_cbs_solver_usecase(request, uc, optimizer)
        raw = optimizer.optimize(uc)
        self.assertTrue(raw["allDeadlinesSatisfied"])
        result = restore_client_classes_in_cbs_result(raw, mapping)
        self.assertTrue(all(s["beMaxFrameBits"] == be_bytes * 8 for s in result["streams"]))
        prepared = prepare_cbs_configuration(request, result)
        response = build_cbs_response_v13(request, result, prepared=prepared, generated_routes=routes)
        response_structural_validation(response)
        self.assertEqual(response["status"], "success")
        self.assertEqual(request, original)
        groups = {g["srClass"]: g for g in result["portClassGroups"]}
        self.assertEqual(set(groups), {"M1", "M2"})
        self.assertEqual(len(result["portClassGroups"]), 2)
        return groups, prepared

    def test_zero_be_retains_lower_sr_blocking_and_higher_sr_interference(self):
        groups, prepared = self.run_case(0)
        frame_bits = 542 * 8
        expected_slope = 2 * frame_bits / (0.001 - frame_bits / 100_000_000)
        self.assertEqual(groups["M1"]["blockingFrameBits"], frame_bits)
        self.assertEqual(groups["M2"]["blockingFrameBits"], 0)
        for cls in ("M1", "M2"):
            self.assertAlmostEqual(groups[cls]["sharedCBS"]["idleSlopeBps"], expected_slope, places=5)
            self.assertGreater(groups[cls]["sharedCBS"]["creditMaxBits"], 0)
        self.assertEqual({q.queue_id for q in prepared}, {4, 5})
        self.assertTrue(all(q.hi_credit_bytes > 0 for q in prepared))

    def test_existing_positive_be_baseline_is_preserved(self):
        groups, prepared = self.run_case(1542)
        for cls, expected in (("M1", 9892316.116079576), ("M2", 10579001.023720473)):
            self.assertEqual(groups[cls]["blockingFrameBits"], 1542 * 8)
            self.assertAlmostEqual(groups[cls]["sharedCBS"]["idleSlopeBps"], expected, places=5)
        self.assertEqual({q.traffic_class: q.hi_credit_bytes for q in prepared}, {"M1": 153, "M2": 239})


if __name__ == "__main__":
    unittest.main()
