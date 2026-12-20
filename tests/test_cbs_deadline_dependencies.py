"""Deadline-dependency diagnostics against the actual local-deadline solver."""
import unittest

from optimization.cbs import CBSOptimizer, CBSDeadlineDependencyError


def context(stream, route):
    return {
        "stream": stream,
        "srClass": "M1",
        "rhoBps": 1_000_000,
        "burstBits": 1024,
        "beMaxFrameBits": 0,
        "deadline": 20_000_000,
        "frameSize": 128,
        "egressPorts": [
            {"node": node, "port": "P1", "h": h, "linkSpeedBps": 100_000_000}
            for h, node in enumerate(route)
        ],
    }


class TestDeadlineDependencies(unittest.TestCase):
    def setUp(self):
        self.optimizer = CBSOptimizer()
        self.contexts = [
            context("f1", ["ES1", "A", "B", "D"]),
            context("f2", ["ES2", "B", "C"]),
            context("f3", ["ES3", "C", "A"]),
        ]

    def test_stalled_pass_reports_blockers_including_downstream_port(self):
        groups = self.optimizer.group_streams_by_port_class(self.contexts)
        with self.assertRaises(CBSDeadlineDependencyError) as caught:
            self.optimizer.calculate_class_local_deadlines(
                self.contexts, groups, "M1"
            )
        details = caught.exception.details
        self.assertEqual(caught.exception.solver_class, "M1")
        self.assertEqual(details["classification"], "algorithmLimitation")
        self.assertEqual(
            details["message"],
            "Zhao's analytical deadline-decomposition approach could "
            "not resolve the deadline dependencies for this problem "
            "instance. This represents an algorithm-specific limitation "
            "and does not establish overall network infeasibility.",
        )
        self.assertEqual(
            {p["nodeId"] for p in details["unresolvedPortGroups"]},
            {"A", "B", "C", "D"},
        )
        self.assertEqual(
            {(e["nodeId"], e["waitingFor"]["nodeId"], e["streamId"])
             for e in details["blockingDependencies"]},
            {("A", "C", "f3"), ("B", "A", "f1"),
             ("C", "B", "f2"), ("D", "A", "f1")},
        )
        self.assertEqual(details["contributingStreamIds"], ["f1", "f2", "f3"])
        self.assertNotIn("cycleEdges", details)

    def test_acyclic_routes_still_compute_deadlines(self):
        streams = self.contexts[:2]
        groups = self.optimizer.group_streams_by_port_class(streams)
        deadlines = self.optimizer.calculate_class_local_deadlines(streams, groups, "M1")
        self.assertEqual(len(deadlines), len(groups))
        self.assertTrue(all(value > 0 for value in deadlines.values()))


        def test_shared_deadline_diagnostics(self):
            streams = self.contexts[:2]

            groups = self.optimizer.group_streams_by_port_class(
                streams
            )

            deadlines = self.optimizer.calculate_class_local_deadlines(
                streams, groups, "M1"
            )

            self.optimizer.update_group_bursts_from_theorem1(
                streams, groups
            )

            shared = deadlines[("B", "P1", "M1")]

            self.assertEqual(
                streams[0]["localDeadlinesNs"][2], shared
            )

            self.assertEqual(
                streams[1]["localDeadlinesNs"][1], shared
            )

            for stream in streams:
                self.assertEqual(
                    stream["portBurstsBits"][0],
                    stream["burstBits"]
                )

                self.assertLessEqual(
                    sum(stream["localDeadlinesNs"]),
                    stream["deadline"]
                )

    def test_missing_predecessor_group_remains_generic_error(self):
        groups = self.optimizer.group_streams_by_port_class(self.contexts)
        groups = [g for g in groups if g["node"] != "A"]
        with self.assertRaises(ValueError) as caught:
            self.optimizer.calculate_class_local_deadlines(
                self.contexts, groups, "M1"
            )
        self.assertNotIsInstance(caught.exception, CBSDeadlineDependencyError)
        self.assertIn("missing port group", str(caught.exception))

    def test_reports_only_observed_blockers_not_every_stream(self):
        streams = self.contexts + [context("f4", ["ES4", "A", "B"])]
        groups = self.optimizer.group_streams_by_port_class(streams)
        with self.assertRaises(CBSDeadlineDependencyError) as caught:
            self.optimizer.calculate_class_local_deadlines(streams, groups, "M1")
        self.assertEqual(
            caught.exception.details["contributingStreamIds"], ["f1", "f2", "f3"]
        )


if __name__ == "__main__":
    unittest.main()
