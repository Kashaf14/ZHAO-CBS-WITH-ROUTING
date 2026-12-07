
"""Conservative physical deadline check for resolved CBS stream routes."""

from fractions import Fraction
from math import ceil

class CBSDeadlineInfeasibleError(ValueError):
    """One or more streams have physically impossible deadlines."""

    def __init__(self, violations):
        self.violations = violations
        super().__init__(
            f"{len(violations)} stream(s) have deadlines "
            "below their physical latency lower bounds."
        )


# Code element	            Purpose
# maxFrameSize	            Original maximum frame size in bytes
# maxLatency	            Original end-to-end deadline in ns
# linkSpeedBps	            Physical link capacity
# Fraction	                Avoid floating-point rounding errors
# lower_bound_ns	        Conservative physical latency lower bound
# return None	            No proven deadline infeasibility
# return {...}	            Details of the proven deadline violation
#TODO: understand the function logic
def find_deadline_violation(stream, egress_ports):
    frame_bytes = stream["maxFrameSize"]
    deadline_ns = stream["maxLatency"]

    if type(frame_bytes) is not int or frame_bytes <= 0:
        raise ValueError("Invalid maximum frame size")

    if type(deadline_ns) is not int or deadline_ns <= 0:
        raise ValueError("Invalid end-to-end deadline")

    if not egress_ports:
        raise ValueError("No resolved egress ports for deadline check")

    lower_bound_ns = Fraction(0)

    for port in egress_ports:
        speed_bps = Fraction(str(port["linkSpeedBps"]))

        if speed_bps <= 0:
            raise ValueError("Invalid link capacity")

        serialization_ns = (
            Fraction(frame_bytes * 8 * 10**9) / speed_bps
        )

        lower_bound_ns = max(lower_bound_ns, serialization_ns)

    if deadline_ns >= lower_bound_ns:
        return None

    return {
        "streamId": stream["name"],
        "trafficClassId": stream["srClass"],
        "requestedDeadlineNs": deadline_ns,
        "minimumLatencyBoundNs": ceil(lower_bound_ns),
    }
