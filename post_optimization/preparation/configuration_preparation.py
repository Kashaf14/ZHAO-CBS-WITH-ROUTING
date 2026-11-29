"""CBS configuration quantization, separate from the analytical solver and JSON mapping.

Zhao Eqs. (4), (5) are evaluated with configured integer idle slopes.
This does not re-optimize or independently validate rounded deadline bounds.
"""
from __future__ import annotations

import math
from fractions import Fraction
from dataclasses import dataclass
from typing import Any


from post_optimization.validation.response_validator import (
    CBSResponseConversionError,
    _get_device_cbs_capabilities, _mapped_egress_queue, _port_index,
    validate_idle_slope_inputs, validate_rounded_idle_slope,
    validate_register_inputs, validate_zhao_priority, validate_priority_order,
    all_deadlines_reported_satisfied, index_response_baseline,
    validate_cbs_group, validate_port_speed, validate_existing_queue_config,
    validate_link_capacity, validate_nonempty_groups,
)


def _ceil(value: Fraction) -> int:
    return -(-value.numerator // value.denominator)


def admin_idle_slope(raw_slope, speed_bps, caps, label):
    step = validate_idle_slope_inputs(raw_slope, caps, label)
    # Retain the established upward hardware quantization policy.
    rounded = int(math.ceil(math.ceil(raw_slope / step - 1e-12) * step))
    validate_rounded_idle_slope(rounded, speed_bps, caps, label)
    return rounded


def configured_registers(group, idle_slope_bps, speed_bps, label, higher):
    """Return unsigned register values using all higher-priority classes on this port.

    `higher` contains (configured idleSlope bps, individual max frame bits).
    Integer/Fraction arithmetic avoids floating-point credit rounding errors.
    """
    frame_bits, residual = validate_register_inputs(
        group, idle_slope_bps, speed_bps, label, higher
    )
    # Zhao Eq. (5) for all higher classes, using their configured slopes.
    higher_credit_min = sum(
        (Fraction((slope - speed_bps) * frame, speed_bps) for slope, frame in higher),
        Fraction(0),
    )
    # Zhao Eq. (4); for M1 the higher-priority sums are empty.
    credit_max_bits = idle_slope_bps * (frame_bits["blockingFrameBits"] - higher_credit_min) / residual
    send_slope_magnitude = speed_bps - idle_slope_bps
    credit_min_magnitude_bits = Fraction(send_slope_magnitude * frame_bits["maxFrameBits"], speed_bps)
    return {
        "sendSlopeBps": send_slope_magnitude,
        "hiCreditBytes": _ceil(credit_max_bits / 8),
        "loCreditBytes": _ceil(credit_min_magnitude_bits / 8),
    }


class PortConfiguration:
    """Accumulate quantized higher-priority groups, independently per port.

    The N-class solver emits groups in increasing Zhao rank; the rank survives
    client-class restoration. Never derive order from PCP or physical queue IDs.
    """
    def __init__(self):
        self._ports = {}

    def registers(self, group, slope, speed_bps, label):
        rank = validate_zhao_priority(group, label)
        key = (group["node"], group["port"])
        prior = self._ports.setdefault(key, [])
        validate_priority_order(prior, rank, speed_bps, label)
        registers = configured_registers(group, slope, speed_bps, label,
                                         [(s, frame) for _, s, frame, _ in prior])
        prior.append((rank, slope, int(group["maxFrameBits"]), speed_bps))
        return registers


@dataclass(frozen=True)
class PreparedCBSQueue:
    """Finished device-compatible values, independent of response serialization."""

    node_id: str
    port_id: str
    traffic_class: str
    queue_id: int
    idle_slope_bps: int
    send_slope_magnitude_bps: int
    hi_credit_bytes: int
    lo_credit_magnitude_bytes: int


def prepare_cbs_configuration(
    request: dict[str, Any], legacy: dict[str, Any],
) -> list[PreparedCBSQueue]:
    """Prepare finished queue values before response mapping; preserve raw results."""
    rows = legacy.get("sharedStreamResults") or []
    if not all_deadlines_reported_satisfied(rows, legacy):
        return []
    original = request["forwardingPlane"]
    topology_ports = _port_index(original["topology"])
    baseline_ports, streams_by_id = index_response_baseline(original)

    prepared: list[PreparedCBSQueue] = []
    seen_groups: set[tuple[str, str, str]] = set()
    seen_queue_targets: set[tuple[str, str, int]] = set()
    # Proposed slope after hardware rounding, indexed by physical queue per port.
    configured_slopes_by_port: dict[tuple[str, str], dict[int, int]] = {}
    configured_port_speeds: dict[tuple[str, str], int] = {}
    configured = PortConfiguration()
    for group in legacy["portClassGroups"]:
        (node_id, port_id, traffic_class, label, port_cfg, queue_id,
         caps, speed_bps) = validate_cbs_group(
            request, group, topology_ports, baseline_ports, streams_by_id,
            seen_groups, seen_queue_targets,
        )
        slope = admin_idle_slope(group["sharedCBS"]["idleSlopeBps"], speed_bps, caps, label)
        port_key = (node_id, port_id)
        prior_speed = configured_port_speeds.get(port_key)
        validate_port_speed(prior_speed, speed_bps, node_id, port_id)
        configured_port_speeds[port_key] = speed_bps
        # seen_queue_targets above already prevents two optimized classes sharing a queue.
        configured_slopes_by_port.setdefault(port_key, {})[queue_id] = slope
        registers = configured.registers(group, slope, speed_bps, label)
        prepared.append(PreparedCBSQueue(
            node_id, port_id, traffic_class, queue_id, slope,
            registers["sendSlopeBps"], registers["hiCreditBytes"],
            registers["loCreditBytes"],
        ))

        validate_existing_queue_config(port_cfg, queue_id, label)

    validate_link_capacity(
        configured_slopes_by_port, configured_port_speeds, baseline_ports
    )
    validate_nonempty_groups(seen_groups)
    return prepared
