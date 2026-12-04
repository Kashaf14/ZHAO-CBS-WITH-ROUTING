import networkx as nx


def build_egress_ports(path_links):

    egress_ports = []

    for h, link in enumerate(path_links):
        egress_ports.append({
            "h": h,
            "node": link["sourceNode"],
            "port": link["sourcePort"],
            "linkSpeedBps": link["linkBw"]
        })

    return egress_ports


def find_path(links, start, end):
    """Legacy standalone fallback; preserve input-order tie-breaking."""
    graph = nx.DiGraph()
    graph.add_node(start)
    graph.add_edges_from(
        (link["sourceNode"], link["destNode"]) for link in links
    )
    return nx.single_source_shortest_path(graph, start).get(end)


def get_path_links(links, path):

    path_links = []

    for i in range(len(path) - 1):

        source = path[i]
        destination = path[i + 1]

        for link in links:

            if (
                link["sourceNode"] == source
                and link["destNode"] == destination
            ):
                path_links.append(link)
                break

    return path_links