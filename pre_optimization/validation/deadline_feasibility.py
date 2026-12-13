"""Store-and-forward physical latency lower bound for resolved CBS routes.

One maximum-sized MAC frame, without queuing or CBS waiting. No IFG is
charged to an isolated frame. Unknown optional timing terms are omitted
from the bound, not asserted to have zero physical duration.
"""

from fractions import Fraction
from math import ceil


class CBSDeadlineInfeasibleError(ValueError):
    """One or more streams have deadlines below a proven lower bound."""

    def __init__(self, violations, incomplete_checks=None):
        self.violations = violations
        self.incomplete_checks = incomplete_checks or []
        super().__init__(
            f"{len(violations)} stream(s) have deadlines "
            "below their physical latency lower bounds."
        )


def _nonnegative_int(value, label):
    if type(value) is not int or value < 0:
        raise ValueError(f"Invalid {label}")
    return value


def _bridge_delay(node, device, egress_port, missing):
    """Use fixed/minimum transit delay; never add overlapping descriptions."""
    name = node["name"]
    processing = (node.get("properties") or {}).get("processing_delay_ns")
    if processing is not None:
        processing = _nonnegative_int(processing, f"processing delay at {name}")

    override = (device.get("ports") or {}).get(egress_port) or {}
    transit = (override.get("forwarding") or {}).get("transitTime")
    if transit is None:
        transit = (device.get("forwarding") or {}).get("transitTime")

    minimum = None
    if transit is not None:
        if "fixedNs" in transit:
            minimum = _nonnegative_int(transit["fixedNs"], f"fixed transit time at {name}")
        elif "minNs" in transit:
            minimum = _nonnegative_int(transit["minNs"], f"minimum transit time at {name}")
        else:
            missing.append(f"{name}/{egress_port}: minimum transit time unavailable")

    if processing is not None and minimum is not None:
        # Two descriptions of forwarding delay may overlap. Use the smaller
        # established term and flag disagreement rather than double-counting.
        if processing != minimum:
            missing.append(f"{name}/{egress_port}: processing/transit delay descriptions differ")
        return min(processing, minimum)
    if minimum is not None:
        return minimum
    if processing is not None:
        return processing
    missing.append(f"{name}/{egress_port}: processing/transit delay unavailable")
    return 0


def check_deadline(stream, path_links, *, nodes, devices, traffic):
    """Return (violation or None, incomplete diagnostic or None).

    path_links is the ordered result of the existing CBS route resolver.
    nodes/devices are indexed from the original standardized request.
    Comparison uses exact fractions; ceil is only for integer-ns reporting.
    """
    frame_bytes = stream["maxFrameSize"]
    deadline_ns = stream["maxLatency"]
    if type(frame_bytes) is not int or frame_bytes <= 0:
        raise ValueError("Invalid maximum frame size")
    if type(deadline_ns) is not int or deadline_ns <= 0:
        raise ValueError("Invalid end-to-end deadline")
    if not path_links:
        raise ValueError("No resolved physical links for deadline check")

    missing = []
    overhead = traffic.get("serializationOverheadBytes")
    if overhead is None:
        # The schema's default annotation does not populate absent fields.
        # MAC-only serialization remains a sound partial lower bound.
        missing.append("serializationOverheadBytes unavailable")
        overhead = 0
    else:
        overhead = _nonnegative_int(overhead, "serialization overhead")

    transmission = Fraction(0)
    propagation = 0
    processing = 0
    for index, link in enumerate(path_links):
        speed = Fraction(str(link["linkBw"]))
        if speed <= 0:
            raise ValueError("Invalid link capacity")
        transmission += Fraction((frame_bytes + overhead) * 8 * 10**9) / speed

        label = link.get("id") or f"{link['sourceNode']}/{link['sourcePort']}"
        prop = link.get("propDelay")
        if prop is None:
            missing.append(f"{label}: propagation delay unavailable")
        else:
            propagation += _nonnegative_int(prop, f"propagation delay on {label}")

        # Every outgoing link except the talker's belongs to a transit node.
        # Never charge processing at the talker or final listener.
        if index:
            name = link["sourceNode"]
            node = nodes[name]
            if node["type"] not in ("BRIDGE", "BRIDGED_END_STATION"):
                raise ValueError(f"Unsupported transit node for deadline check: {name}")
            processing += _bridge_delay(
                node, devices.get(name, {}), link["sourcePort"], missing
            )

    lower_bound = transmission + propagation + processing
    diagnostic = {
        "streamId": stream["name"],
        "trafficClassId": stream["srClass"],
        "requestedDeadlineNs": deadline_ns,
        "minimumLatencyBoundNs": ceil(lower_bound),
        "transmissionDelayNs": ceil(transmission),
        "propagationDelayNs": propagation,
        "processingDelayNs": processing,
        "latencyModel": "store-and-forward",
        "boundComplete": not missing,
        "missingInformation": missing,
    }
    violation = (
        {**diagnostic, "reason": "DEADLINE_INFEASIBLE"}
        if deadline_ns < lower_bound else None
    )
    return violation, diagnostic if missing else None


# INITIALIZE deadline_violations = []
# INITIALIZE incomplete_checks = []

# FOR each stream in OptimizerRequest:

#     STEP 1: Check stream eligibility

#         Skip removed streams
#         Skip streams outside CBS optimization scope
#         Skip streams with changeable routes or endpoints
#         Preserve existing single-port benchmark exclusion

#     STEP 2: Extract stream parameters

#         stream_id
#         traffic_class_id
#         max_frame_size
#         assigned_e2e_deadline
#         serialization_overhead

#     STEP 3: Resolve the complete physical route

#         Identify all directed physical links
#         Identify all traversed bridges

#     STEP 4: Calculate total transmission delay

#         transmission_delay = 0

#         FOR each physical link:

#             Extract link capacity in bits/s

#             transmission_delay +=
#                 (frame_size_bits × 10^9) / link_capacity_bps

#     STEP 5: Calculate total propagation delay

#         propagation_delay = 0

#         FOR each physical link:

#             propagation_delay += link_propagation_delay

#     STEP 6: Calculate total processing delay

#         processing_delay = 0

#         FOR each traversed bridge:

#             Extract fixed or minimum processing delay
#             processing_delay += bridge_processing_delay

#         IF required information is missing:

#             Record incomplete check
#             Include only established delay components
#             Never invent missing delay values

#     STEP 7: Calculate minimum E2E latency

#         minimum_latency =
#             transmission_delay +
#             propagation_delay +
#             processing_delay

#     STEP 8: Compare against assigned deadline

#         IF assigned_e2e_deadline < minimum_latency:

#             Record violation containing:
#                 stream_id
#                 traffic_class_id
#                 assigned_e2e_deadline
#                 minimum_latency
#                 transmission_delay
#                 propagation_delay
#                 processing_delay
#                 latency_model = store-and-forward
#                 reason = DEADLINE_INFEASIBLE

# STEP 9: Return result

#     IF deadline_violations is not empty:

#         Return OptimizerResponse v1.3:
#             status = noSolutionFound
#             feasibility = infeasible
#             terminationReason = infeasibilityProven
#             deadlineStatus = violated
#             details = all deadline violations

#     ELSE:

#         Report incomplete checks, if any
#         Continue existing physical capacity precheck
#         Continue Zhao numerical optimization