"""Diagnose unsupported cyclic dependencies without changing deadline math."""
import networkx as nx


class CBSDeadlineDependencyError(ValueError):
    """A confirmed cycle in same-class egress-port deadline dependencies."""

    def __init__(self, solver_class, details):
        super().__init__("CBS deadline dependencies contain a cycle")
        self.solver_class = solver_class
        self.details = details


def find_deadline_cycle(class_streams, group_map, pending, sr_class):
    """Return one deterministic cycle witness, or None if none can be confirmed.

    Consecutive egress-port dependencies suffice: earlier-hop dependencies
    are their transitive closure. Only unresolved groups can block progress.
    """
    pending = set(pending)
    if not pending <= set(group_map):
        return None

    graph = nx.DiGraph()
    graph.add_nodes_from(sorted(pending))
    edge_streams = {}

    for context in class_streams:
        route = [
            (port["node"], port["port"], sr_class)
            for port in context["egressPorts"]
        ]
        # Invalid/missing route dependencies are not algorithm limitations.
        if not route or len(route) != len(set(route)):
            return None
        if any(key not in group_map for key in route):
            return None
        for previous, current in zip(route, route[1:]):
            if previous in pending and current in pending:
                edge_streams.setdefault((previous, current), set()).add(
                    context["stream"]
                )

    graph.add_edges_from(sorted(edge_streams))
    try:
        cycle = nx.find_cycle(graph)
    except nx.NetworkXNoCycle:
        return None

    def port_identity(key):
        return {"nodeId": key[0], "egressPortId": key[1]}

    return {
        "message": (
            "Zhao's deadline decomposition requires routes without cyclic "
            "dependencies. Overall infeasibility is not proven."
        ),
        "solverTrafficClass": sr_class,
        "unresolvedPortGroups": [port_identity(key) for key in sorted(pending)],
        "cycleEdges": [
            {
                "from": port_identity(previous),
                "to": port_identity(current),
                "streamIds": sorted(edge_streams[(previous, current)]),
            }
            for previous, current in cycle
        ],
    }
