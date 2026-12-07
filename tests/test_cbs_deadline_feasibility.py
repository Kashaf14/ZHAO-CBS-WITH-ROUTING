
import unittest

from pre_optimization.validation.deadline_feasibility import (
    find_deadline_violation,
)


class TestCBSDeadlineFeasibility(unittest.TestCase):

    def setUp(self):
        self.stream = {
            "name": "f1",
            "srClass": "M1",
            "maxFrameSize": 1024,
            "maxLatency": 1_000_000_000,
        }

        self.ports = [{"linkSpeedBps": 100_000_000}]

    def test_original_deadline(self):
        self.assertIsNone(
            find_deadline_violation(self.stream, self.ports)
        )

    def test_impossible_deadline(self):
        self.stream["maxLatency"] = 1000

        self.assertEqual(
            find_deadline_violation(self.stream, self.ports),
            {
                "streamId": "f1",
                "trafficClassId": "M1",
                "requestedDeadlineNs": 1000,
                "minimumLatencyBoundNs": 81920,
            },
        )

    def test_boundary(self):
        self.stream["maxLatency"] = 81920
        self.assertIsNone(
            find_deadline_violation(self.stream, self.ports)
        )

        self.stream["maxLatency"] = 81919
        self.assertIsNotNone(
            find_deadline_violation(self.stream, self.ports)
        )

    def test_slowest_link(self):
        self.stream["maxLatency"] = 100_000
        ports = self.ports + [{"linkSpeedBps": 10_000_000}]

        result = find_deadline_violation(self.stream, ports)

        self.assertEqual(
            result["minimumLatencyBoundNs"], 819200
        )

    def test_multiple_classes(self):
        for cls in ("M1", "M2", "M3"):
            with self.subTest(traffic_class=cls):
                self.stream.update(
                    srClass=cls,
                    maxLatency=1000,
                )

                result = find_deadline_violation(
                    self.stream, self.ports
                )

                self.assertEqual(result["trafficClassId"], cls)

    def test_invalid_capacity(self):
        with self.assertRaises(ValueError):
            find_deadline_violation(
                self.stream, [{"linkSpeedBps": 0}]
            )

    def test_empty_route(self):
        with self.assertRaises(ValueError):
            find_deadline_violation(self.stream, [])
