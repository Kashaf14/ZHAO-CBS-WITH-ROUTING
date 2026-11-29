"""Device capability and physical queue checks for the CBS configuration."""
from __future__ import annotations

import math
from typing import Any

from post_optimization.validation import CBSResponseConversionError

def validate_slope_granularity(caps, label):
    """Check CBS support and return the configured rounding granularity."""
    if caps.get("supported") is False:
        raise CBSResponseConversionError(f"CBS is marked unsupported at {label}")
    step = caps.get("idleSlopeGranularityBps", 1)
    if (isinstance(step, bool) or not isinstance(step, (int, float))
            or not math.isfinite(step) or step <= 0):
        raise CBSResponseConversionError(f"Invalid CBS slope granularity at {label}")
    return step


def validate_slope_hardware_limit(rounded, caps, label):
    """Enforce the optional device idle-slope limit."""
    limit = caps.get("maxIdleSlopeBps")
    if limit is not None and rounded > limit:
        raise CBSResponseConversionError(f"CBS idleSlope {rounded} exceeds hardware limit at {label}")


def _port_index(topology: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    index = {}
    for node in topology["nodes"]:
        for port in node["ports"]:
            key = (node["name"], port["id"])
            if key in index:
                raise CBSResponseConversionError(f"Duplicate topology port {key}")
            index[key] = port
    return index


def _mapped_egress_queue(port_cfg: dict[str, Any], pcp: int, port_label: str) -> int:
    if port_cfg.get("pcpMappingEnabled") is not True:
        raise CBSResponseConversionError(
            f"Missing enabled PCP-to-queue mapping for {port_label}. "
            f"Provide forwardingPlane.configuration.nodeConfigs[].portConfigs[] "
            f"with pcpMappingEnabled=true and pcpConfig.trafficClassTable "
            f"(priority={pcp}, egressQueueId=<physical queue>)."
        )
    table = (port_cfg.get("pcpConfig") or {}).get("trafficClassTable", [])
    queues = {entry["egressQueueId"] for entry in table if entry.get("priority") == pcp}
    if len(queues) != 1:
        raise CBSResponseConversionError(
            f"Expected one physical queue mapping for PCP {pcp} at {port_label}; "
            f"found {len(queues)} distinct queues"
        )
    return next(iter(queues))


def _get_device_cbs_capabilities(
    request: dict[str, Any], node_id: str, port_id: str,
) -> dict[str, Any]:
    for device in (request.get("capabilities") or {}).get("devices", []):
        if device.get("nodeId") != node_id:
            continue
        result = dict((device.get("mechanisms") or {}).get("CBS") or {})
        override = ((device.get("ports") or {}).get(port_id) or {})
        result.update((override.get("mechanisms") or {}).get("CBS") or {})
        return result
    return {}


def validate_group_queue(request, group, topology_ports, baseline_ports,
                         streams_by_id, seen_queue_targets, label):
    """Resolve the group's queue and validate physical device constraints."""
    node_id, port_id, traffic_class = group["node"], group["port"], group["srClass"]
    pcps: set[int] = set()
    for stream_id in group["streams"]:
        stream = streams_by_id.get(stream_id)
        pcp = (stream.get("configuration") or {}).get("pcp")
        if isinstance(pcp, bool) or not isinstance(pcp, int) or not 0 <= pcp <= 7:
            raise CBSResponseConversionError(f"Stream {stream_id} has no valid PCP")
        pcps.add(pcp)
    if len(pcps) != 1:
        raise CBSResponseConversionError(
            f"Multiple PCPs on shared CBS group {label}: {sorted(pcps)}"
        )
    port_cfg = baseline_ports.get((node_id, port_id))
    if port_cfg is None:
        raise CBSResponseConversionError(f"Missing input port config {label}")
    queue_id = _mapped_egress_queue(port_cfg, next(iter(pcps)), label)
    max_queues = topology_ports[(node_id, port_id)]["number_of_queues"]
    if isinstance(queue_id, bool) or not isinstance(queue_id, int) or not 0 <= queue_id < max_queues:
        raise CBSResponseConversionError(
            f"Queue {queue_id} outside [0,{max_queues - 1}] at {label}"
        )
    queue_target = (node_id, port_id, queue_id)
    if queue_target in seen_queue_targets:
        raise CBSResponseConversionError(
            f"More than one CBS class targets physical queue {node_id}/{port_id}/{queue_id}; "
            "a combined queue-level CBS solution is required"
        )
    seen_queue_targets.add(queue_target)

    caps = _get_device_cbs_capabilities(request, node_id, port_id)
    supported_queues = caps.get("supportedQueues")
    if (supported_queues is not None and queue_id not in supported_queues
            and str(queue_id) not in supported_queues):
        raise CBSResponseConversionError(f"Queue {queue_id} does not support CBS at {label}")
    speed_mbps = topology_ports[(node_id, port_id)]["capabilities"]["port_speed"]
    if (isinstance(speed_mbps, bool) or not isinstance(speed_mbps, (int, float))
            or not math.isfinite(speed_mbps) or speed_mbps <= 0):
        raise CBSResponseConversionError(f"Invalid link speed at {label}: {speed_mbps!r}")
    speed_bps = int(speed_mbps * 1_000_000)
    return node_id, port_id, traffic_class, label, port_cfg, queue_id, caps, speed_bps


def validate_port_speed(prior_speed, speed_bps, node_id, port_id):
    """Require a consistent link speed for all groups on the same port."""
    if prior_speed is not None and prior_speed != speed_bps:
        raise CBSResponseConversionError(f"Conflicting link speeds at {node_id}/{port_id}")
