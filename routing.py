"""Shared directed minimum-hop routing using NetworkX.

Callers supply eligible links in their required tie-break order. The first
physical link for each directed node pair is retained.
"""
import networkx as nx


def shortest_route(links, start, end):
    """Return (node path, physical links), or None if no route exists."""
    graph = nx.DiGraph()
    graph.add_node(start)
    for link in links:
        source, target = link["sourceNode"], link["destNode"]
        if not graph.has_edge(source, target):
            graph.add_edge(source, target, link=link)

    path = nx.single_source_shortest_path(graph, start).get(end)
    if path is None:
        return None

    return path, [
        graph[source][target]["link"]
        for source, target in zip(path, path[1:])
    ]
