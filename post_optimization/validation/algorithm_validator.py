"""Representative CBS algorithm-specific solution checks.

The solver computes the analytical delays. This module interprets those flags
and checks numerical values and configured reservations; it is not an
independent schedulability analysis."""
from __future__ import annotations

import math

from post_optimization.validation import CBSResponseConversionError

def validate_raw_idle_slope(raw_slope, label):
    """Require a finite, nonnegative mathematical idle slope."""
    if (isinstance(raw_slope, bool) or not isinstance(raw_slope, (int, float))
            or not math.isfinite(raw_slope) or raw_slope < 0):
        raise CBSResponseConversionError(f"Invalid CBS idleSlope at {label}: {raw_slope!r}")


def validate_slope_capacity(rounded, speed_bps, label):
    """Reject slopes reaching or exceeding link capacity."""
    if rounded >= speed_bps:
        raise CBSResponseConversionError(f"CBS idleSlope {rounded} >= link speed at {label}")


def validate_register_inputs(group, idle_slope_bps, speed_bps, label, higher):
    """Validate signed raw values, frame sizes and residual link capacity."""
    raw = group["sharedCBS"]
    for name in ("sendSlopeBps", "creditMinBits", "creditMaxBits"):
        value = raw[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise CBSResponseConversionError(f"Invalid CBS {name} at {label}: {value!r}")
    if raw["sendSlopeBps"] > 0 or raw["creditMinBits"] > 0 or raw["creditMaxBits"] < 0:
        raise CBSResponseConversionError(f"Inconsistent CBS credit/slope signs at {label}")
    frame_bits = {}
    for key in ("maxFrameBits", "blockingFrameBits"):
        value = group[key]
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value < 0 or int(value) != value):
            raise CBSResponseConversionError(f"Invalid CBS {key} at {label}: {value!r}")
        frame_bits[key] = int(value)

    residual = speed_bps - sum(slope for slope, _ in higher)
    if not 0 <= idle_slope_bps < residual:
        raise CBSResponseConversionError(f"Aggregate CBS reservations exhaust link capacity at {label}")
    return frame_bits, residual


def validate_zhao_priority(group, label):
    """Resolve and validate the solver's rank, including legacy labels."""
    rank = group.get("zhaoPriorityRank")
    if rank is None:
        # Historical direct solver outputs still use Zhao labels.
        cls = group["srClass"]
        rank = int(cls[1:]) if cls in {f"M{i}" for i in range(1, 8)} else None
    if type(rank) is not int or not 1 <= rank <= 7:
        raise CBSResponseConversionError(f"Missing or invalid Zhao class priority at {label}")
    return rank


def validate_priority_order(prior, rank, speed_bps, label):
    """Require consistent rank ordering and port speed."""
    if prior and (rank <= prior[-1][0] or speed_bps != prior[-1][3]):
        raise CBSResponseConversionError(f"Inconsistent CBS class order or link speed at {label}")


def all_deadlines_reported_satisfied(rows, legacy):
    """Interpret the solver's flags without asserting independent feasibility."""
    return bool(rows) and all(row.get("deadlineSatisfied") is True for row in rows) and legacy.get("allDeadlinesSatisfied") is True


def validate_link_capacity(configured_slopes_by_port, configured_port_speeds, baseline_ports):
    """Check total configured CBS reservations, including untouched queues."""
    # The physical link carries all enabled CBS queues, including unchanged
    # non-target queues retained by this *partial* response. Checking one
    # idleSlope at a time is insufficient after hardware-granularity rounding.
    for (node_id, port_id), proposed in configured_slopes_by_port.items():
        effective = dict(proposed)
        configured_queues = baseline_ports[(node_id, port_id)].get("queueConfigs", [])
        seen_existing_queues: set[int] = set()
        for queue in configured_queues:
            existing_queue_id = queue.get("queueId")
            if (isinstance(existing_queue_id, bool) or not isinstance(existing_queue_id, int)
                    or existing_queue_id in seen_existing_queues):
                raise CBSResponseConversionError(
                    f"Invalid/duplicate existing queue at {node_id}/{port_id}"
                )
            seen_existing_queues.add(existing_queue_id)
            if existing_queue_id in proposed:
                continue  # Replaced by this solution; never double-count old slope.

            matching = [entry for entry in queue.get("cbs", [])
                        if entry.get("egressQueueId") == existing_queue_id]
            enabled = [entry for entry in matching
                       if entry.get("adminState") == "ENABLED"]
            if not enabled and queue.get("scheduling") != "CREDIT_BASED_SHAPER":
                continue
            if not enabled and matching and all(
                entry.get("adminState") == "DISABLED" for entry in matching
            ):
                continue  # Explicitly disabled CBS has no active reservation.
            if len(enabled) != 1:
                raise CBSResponseConversionError(
                    f"Cannot verify existing CBS reservation at "
                    f"{node_id}/{port_id}/queue {existing_queue_id}"
                )
            existing_slope = enabled[0].get("adminIdleSlopeBps")
            if (isinstance(existing_slope, bool) or not isinstance(existing_slope, int)
                    or existing_slope < 0):
                raise CBSResponseConversionError(
                    f"Invalid existing CBS idleSlope at "
                    f"{node_id}/{port_id}/queue {existing_queue_id}"
                )
            effective[existing_queue_id] = existing_slope

        total_slope = sum(effective.values())
        link_speed = configured_port_speeds[(node_id, port_id)]
        # Strictly below link speed preserves capacity for lower-priority BE.
        if total_slope >= link_speed:
            raise CBSResponseConversionError(
                f"Aggregate configured CBS idleSlope {total_slope} bps at "
                f"{node_id}/{port_id} meets/exceeds link speed {link_speed} bps "
                f"after hardware rounding (queues: {sorted(effective)})"
            )
