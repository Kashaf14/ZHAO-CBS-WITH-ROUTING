"""Deadline-dependency diagnostics against the actual local-deadline solver."""
import unittest

from optimization.cbs import CBSOptimizer
from optimization.deadline_dependencies import (
    CBSDeadlineDependencyError, find_deadline_cycle,
)


def context(stream, route):
    return {
        "stream": stream,
        "srClass": "M1",
        "rhoBps": 1_000_000,
        "burstBits": 1024,
        "beMaxFrameBits": 0,
        "deadline": 20_000_000,
        "localDeadlinesNs": [1_000_000] * len(route),
        "portBurstsBits": [1024] * len(route),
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

    def test_cycle_witness_excludes_blocked_downstream_port(self):
        groups = self.optimizer.group_streams_by_port_class(self.contexts)
        with self.assertRaises(CBSDeadlineDependencyError) as caught:
            self.optimizer.calculate_class_local_deadlines(
                self.contexts, groups, "M1"
            )
        details = caught.exception.details
        self.assertEqual(caught.exception.solver_class, "M1")
        self.assertEqual(
            {p["nodeId"] for p in details["unresolvedPortGroups"]},
            {"A", "B", "C", "D"},
        )
        edges = details["cycleEdges"]
        self.assertEqual(
            {(e["from"]["nodeId"], e["to"]["nodeId"], tuple(e["streamIds"])) for e in edges},
            {("A", "B", ("f1",)), ("B", "C", ("f2",)), ("C", "A", ("f3",))},
        )
        for first, second in zip(edges, edges[1:] + edges[:1]):
            self.assertEqual(first["to"], second["from"])

    def test_acyclic_routes_still_compute_deadlines(self):
        streams = self.contexts[:2]
        groups = self.optimizer.group_streams_by_port_class(streams)
        deadlines = self.optimizer.calculate_class_local_deadlines(streams, groups, "M1")
        self.assertEqual(len(deadlines), len(groups))
        self.assertTrue(all(value > 0 for value in deadlines.values()))

    def test_missing_group_is_not_classified_as_cycle(self):
        groups = self.optimizer.group_streams_by_port_class(self.contexts)
        group_map = {(g["node"], g["port"], g["srClass"]): g for g in groups}
        del group_map[("D", "P1", "M1")]
        self.assertIsNone(find_deadline_cycle(self.contexts, group_map, group_map, "M1"))

    def test_individual_route_loop_is_not_classified_as_supported_input_cycle(self):
        streams = [context("f1", ["ES1", "A", "B", "A"])]
        groups = self.optimizer.group_streams_by_port_class(streams)
        group_map = {(g["node"], g["port"], g["srClass"]): g for g in groups}
        self.assertIsNone(find_deadline_cycle(streams, group_map, group_map, "M1"))


if __name__ == "__main__":
    unittest.main()
