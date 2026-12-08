"""Physical lower-bound tests independent of the numerical CBS solver."""
import unittest

from pre_optimization.validation.deadline_feasibility import check_deadline
from post_optimization.preparation.infeasibility_response import (
    build_deadline_infeasible_response, add_incomplete_deadline_diagnostics,
)


class TestCBSDeadlineFeasibility(unittest.TestCase):
    def setUp(self):
        self.stream = {"name": "f1", "srClass": "M1", "maxFrameSize": 1024,
                       "maxLatency": 1_000_000_000}
        self.links = [
            {"sourceNode": "ES1", "sourcePort": "P1", "linkBw": 100_000_000,
             "propDelay": 100},
            {"sourceNode": "SW1", "sourcePort": "P2", "linkBw": 100_000_000,
             "propDelay": 100},
        ]
        self.nodes = {"SW1": {"name": "SW1", "type": "BRIDGE",
                              "properties": {"processing_delay_ns": 400}}}
        self.devices = {}
        self.traffic = {"serializationOverheadBytes": 0, "interFrameGapBytes": 0}

    def check(self, deadline=None):
        if deadline is not None:
            self.stream["maxLatency"] = deadline
        return check_deadline(self.stream, self.links, nodes=self.nodes,
                              devices=self.devices, traffic=self.traffic)

    def test_original_deadline(self):
        self.assertEqual(self.check(), (None, None))

    def test_boundary(self):
        violation, incomplete = self.check(164439)
        self.assertIsNone(incomplete)
        self.assertEqual(violation["minimumLatencyBoundNs"], 164440)
        self.assertEqual(violation["transmissionDelayNs"], 163840)
        self.assertEqual(violation["propagationDelayNs"], 200)
        self.assertEqual(violation["processingDelayNs"], 400)
        self.assertEqual(self.check(164440), (None, None))
        self.assertEqual(self.check(164441), (None, None))

    def test_heterogeneous_capacities(self):
        self.links[1]["linkBw"] = 10_000_000
        violation, _ = self.check(100_000)
        self.assertEqual(violation["minimumLatencyBoundNs"], 901720)

    def test_declared_overhead_but_not_ifg(self):
        self.traffic.update(serializationOverheadBytes=8, interFrameGapBytes=12)
        violation, _ = self.check(1)
        self.assertEqual(violation["minimumLatencyBoundNs"], 165720)

    def test_missing_information(self):
        del self.nodes["SW1"]["properties"]
        del self.links[1]["propDelay"]
        del self.traffic["serializationOverheadBytes"]
        violation, incomplete = self.check(1_000_000)
        self.assertIsNone(violation)
        self.assertFalse(incomplete["boundComplete"])
        self.assertEqual(incomplete["minimumLatencyBoundNs"], 163940)
        self.assertEqual(len(incomplete["missingInformation"]), 3)
        violation, _ = self.check(1000)
        self.assertEqual(violation["reason"], "DEADLINE_INFEASIBLE")

    def test_minimum_transit_port_override(self):
        del self.nodes["SW1"]["properties"]
        self.devices["SW1"] = {
            "forwarding": {"transitTime": {"fixedNs": 900}},
            "ports": {"P2": {"forwarding": {"transitTime": {
                "minNs": 200, "maxNs": 800}}}},
        }
        violation, incomplete = self.check(1)
        self.assertIsNone(incomplete)
        self.assertEqual(violation["processingDelayNs"], 200)

    def test_overlapping_processing_information(self):
        self.devices["SW1"] = {"forwarding": {"transitTime": {"fixedNs": 500}}}
        violation, incomplete = self.check(1)
        self.assertEqual(violation["processingDelayNs"], 400)
        self.assertFalse(incomplete["boundComplete"])

    def test_exact_fraction_boundary(self):
        self.links = [{"sourceNode": "ES1", "sourcePort": "P1",
                       "linkBw": 3_000_000_000, "propDelay": 0}]
        self.stream["maxFrameSize"] = 1
        self.assertIsNotNone(self.check(2)[0])
        self.assertEqual(self.check(3), (None, None))

    def test_ten_link_example(self):
        self.links = [{"sourceNode": "ES1", "sourcePort": "P1",
                       "linkBw": 100_000_000, "propDelay": 100}]
        self.nodes = {}
        for i in range(9):
            name = f"SW{i}"
            self.links.append({"sourceNode": name, "sourcePort": "P2",
                               "linkBw": 100_000_000, "propDelay": 100})
            self.nodes[name] = {"name": name, "type": "BRIDGE",
                                "properties": {"processing_delay_ns": 400}}
        violation, incomplete = self.check(500000)
        self.assertIsNone(incomplete)
        self.assertEqual(violation["minimumLatencyBoundNs"], 823800)
        self.assertEqual(violation["transmissionDelayNs"], 819200)

    def test_multiple_classes(self):
        for cls in ("M1", "M2", "M3"):
            self.stream["srClass"] = cls
            self.assertEqual(self.check(1000)[0]["trafficClassId"], cls)

    def test_invalid_capacity(self):
        self.links[0]["linkBw"] = 0
        with self.assertRaises(ValueError):
            self.check()

    def test_empty_route(self):
        self.links = []
        with self.assertRaises(ValueError):
            self.check()

    def test_incomplete_diagnostic_preserves_outcome(self):
        del self.nodes["SW1"]["properties"]
        violation, incomplete = self.check(1)
        response = build_deadline_infeasible_response(
            {"forwardingPlane": {}}, [violation])
        response = add_incomplete_deadline_diagnostics(response, [incomplete])
        self.assertEqual(response["schemaVersion"], "1.3")
        self.assertEqual(response["outcome"]["feasibility"], "infeasible")
        self.assertEqual(response["outcome"]["details"]["incompleteDeadlineChecks"],
                         [incomplete])
        self.assertEqual(response["warnings"][-1]["code"], "DEADLINE_CHECK_INCOMPLETE")
