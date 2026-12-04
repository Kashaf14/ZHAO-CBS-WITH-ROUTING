from routing import shortest_route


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
    """Compatibility helper for callers that only need the node path."""
    result = shortest_route(links, start, end)
    return result[0] if result is not None else None
