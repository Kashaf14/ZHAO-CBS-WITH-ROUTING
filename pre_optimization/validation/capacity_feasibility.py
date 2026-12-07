"""Check physical link capacity for fixed-route traffic."""

from collections import defaultdict
from fractions import Fraction


class CBSPhysicalCapacityError(ValueError):
    def __init__(self, violations):
        self.violations = violations
        super().__init__(
            "Declared traffic exceeds physical link capacity."
        )

# 3. Difference from deadline feasibility
# Aspect	                     Deadline feasibility	            Physical capacity feasibility
#________________________________________________________________________________________________
# Calculation level	             Individual stream	                Individual stream
# Feasibility check level	     Individual stream	                Directed physical link
# Target traffic classes only?	 Yes	                            No
# Include non-target background  No	                                Yes
# streams with fixed routes?	
# Aggregate across traffic ?	 No	                                Yes
# classes

# Why include non-target traffic classes? Because all streams traversing the same physical link consume its bandwidth, regardless of whether their traffic class is being optimized.

def validate_physical_capacity(request, usecase, optimizer):

    # Limit the check to initial configuration requests.
    if request.get("operation") != "configuration":
        return

    # Skip single-port benchmark experiments.
    if getattr(usecase, "cbs_benchmark_output_port", None) is not None:
        return

    models = {
        model["definition"]["id"]: model
        for model in request["forwardingPlane"]["streams"]
        if model.get("change") != "remove"
    }

    link_rates = defaultdict(Fraction)
    link_capacities = {}
    link_streams = defaultdict(list)

    for stream in usecase.streams:
        stream_id = stream["name"]
        model = models[stream_id]
        decisions = model.get("decisionVariables") or {}

        # Count only streams whose routes cannot be changed.
        if decisions.get("routing") not in ("fixed", "preserve"):
            continue

        # Skip streams whose endpoints may change.
        if decisions.get("placement") == "optimize":
            continue

        traffic = model["definition"]["trafficSpec"]

        frame_bytes = traffic["maxFrameSize"]
        frame_count = traffic["maxIntervalFrames"]
        interval_ns = traffic["intervalNs"]

        if any(
            type(value) is not int or value <= 0
            for value in (frame_bytes, frame_count, interval_ns)
        ):
            raise ValueError("Invalid stream traffic specification")

        # Calculate the declared MAC-frame traffic rate in bits/s.
        rate_bps = Fraction(
            frame_bytes * 8 * frame_count * 10**9,
            interval_ns,
        )

        # Reuse the optimizer's existing route resolver.
        _, path_links = optimizer.resolve_stream_path(
            stream,
            usecase.links,
            usecase.fixed_routes,
        )

        # Aggregate traffic across all classes on each link.
        for link in path_links:
            link_id = link["id"]

            link_rates[link_id] += rate_bps
            link_capacities[link_id] = link["linkBw"]
            link_streams[link_id].append(stream_id)

    violations = []

    # Compare total declared traffic with physical capacity.
    for link_id, rate in link_rates.items():
        capacity = link_capacities[link_id]

        if rate > capacity:
            violations.append({
                "linkId": link_id,
                "offeredRateBps": float(rate),
                "physicalCapacityBps": capacity,
                "utilizationPercent": float(
                    rate / capacity * 100
                ),
                "streamIds": link_streams[link_id],
            })

    # Report all overloaded links before optimization.
    if violations:
        raise CBSPhysicalCapacityError(violations)