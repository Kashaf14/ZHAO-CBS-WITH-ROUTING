"""CBS-specific response checks, called during response preparation.

Checks preserve the existing validation order and error semantics. They do not
perform independent schedulability analysis or shared response-contract validation.
The shared lookup helpers are also used by request validation.
"""
from __future__ import annotations

import math
from typing import Any
from pre_optimization.preparation.class_translation import CBSClassTranslationError


class CBSResponseConversionError(ValueError):
    """CBS calculations exist but cannot be converted to a valid configuration."""


def validate_idle_slope_inputs(raw_slope, caps, label):
    """Validate raw slope, hardware support and rounding granularity."""
    if (isinstance(raw_slope, bool) or not isinstance(raw_slope, (int, float))
            or not math.isfinite(raw_slope) or raw_slope < 0):
        raise CBSResponseConversionError(f"Invalid CBS idleSlope at {label}: {raw_slope!r}")
    if caps.get("supported") is False:
        raise CBSResponseConversionError(f"CBS is marked unsupported at {label}")
    step = caps.get("idleSlopeGranularityBps", 1)
    if (isinstance(step, bool) or not isinstance(step, (int, float))
            or not math.isfinite(step) or step <= 0):
        raise CBSResponseConversionError(f"Invalid CBS slope granularity at {label}")
    return step


def validate_rounded_idle_slope(rounded, speed_bps, caps, label):
    """Reject configured slopes outside link or hardware limits."""
    if rounded >= speed_bps:
        raise CBSResponseConversionError(f"CBS idleSlope {rounded} >= link speed at {label}")
    limit = caps.get("maxIdleSlopeBps")
    if limit is not None and rounded > limit:
        raise CBSResponseConversionError(f"CBS idleSlope {rounded} exceeds hardware limit at {label}")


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


def all_deadlines_reported_satisfied(rows, legacy):
    """Interpret the solver's flags without asserting independent feasibility."""
    return bool(rows) and all(row.get("deadlineSatisfied") is True for row in rows) and legacy.get("allDeadlinesSatisfied") is True


def index_response_baseline(original):
    """Index the baseline ports and streams; reject ambiguous identities."""
    original_node_cfgs = (original.get("configuration") or {}).get("nodeConfigs", [])

    # Index all existing configurations, explicitly rejecting ambiguous keys.
    baseline_ports: dict[tuple[str, str], dict[str, Any]] = {}
    known_nodes: set[str] = set()
    for node in original_node_cfgs:
        node_id = node["nodeId"]
        if node_id in known_nodes:
            raise CBSResponseConversionError(f"Duplicate input config node: {node_id}")
        known_nodes.add(node_id)
        for port in node.get("portConfigs", []):
            key = (node_id, port["portId"])
            if key in baseline_ports:
                raise CBSResponseConversionError(f"Duplicate input port config: {key}")
            baseline_ports[key] = port

    streams_by_id = {}
    for stream in original["streams"]:
        stream_id = stream["definition"]["id"]
        if stream_id in streams_by_id:
            raise CBSResponseConversionError(f"Duplicate input stream: {stream_id}")
        streams_by_id[stream_id] = stream
    return baseline_ports, streams_by_id


def validate_cbs_group(request, group, topology_ports, baseline_ports,
                       streams_by_id, seen_groups, seen_queue_targets):
    """Validate group identity, membership, physical queue and hardware support."""
    node_id, port_id, traffic_class = group["node"], group["port"], group["srClass"]
    label = f"{node_id}/{port_id}/{traffic_class}"
    group_key = (node_id, port_id, traffic_class)
    if group_key in seen_groups:
        raise CBSResponseConversionError(f"Duplicate CBS group {label}")
    seen_groups.add(group_key)
    if (node_id, port_id) not in topology_ports:
        raise CBSResponseConversionError(f"CBS result references nonexistent port {label}")
    if not group.get("streams"):
        raise CBSResponseConversionError(f"Empty CBS port/class group {label}")

    pcps: set[int] = set()
    for stream_id in group["streams"]:
        stream = streams_by_id.get(stream_id)
        if stream is None:
            raise CBSResponseConversionError(f"Unknown stream {stream_id} in {label}")
        if stream["definition"].get("trafficClassId") != traffic_class:
            raise CBSResponseConversionError(f"Traffic class mismatch for {stream_id} in {label}")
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


def validate_existing_queue_config(port_cfg, queue_id, label):
    """Reject duplicate queue or CBS configuration in the baseline."""
    baseline_queues = [q for q in port_cfg.get("queueConfigs", []) if q["queueId"] == queue_id]
    if len(baseline_queues) > 1:
        raise CBSResponseConversionError(f"Duplicate input queue config for {label} queue {queue_id}")
    existing_queue = baseline_queues[0] if baseline_queues else {}
    baseline_cbs = [c for c in existing_queue.get("cbs", []) if c["egressQueueId"] == queue_id]
    if len(baseline_cbs) > 1:
        raise CBSResponseConversionError(f"Duplicate input CBS config for {label} queue {queue_id}")
    return existing_queue, baseline_cbs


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


def validate_nonempty_groups(seen_groups):
    """A successful configuration must contain at least one port/class group."""
    if not seen_groups:
        raise CBSResponseConversionError("CBS optimizer returned no port-class groups")


def validate_unique_config_match(matches, message):
    """Reject ambiguous node, port or queue matches during response mapping."""
    if len(matches) > 1:
        raise CBSResponseConversionError(message)


def validate_prepared_groups(legacy: dict[str, Any], prepared: list) -> None:
    """Reject incomplete or mismatched configuration results without calculating."""
    expected = [(g["node"], g["port"], g["srClass"]) for g in legacy["portClassGroups"]]
    actual = [(q.node_id, q.port_id, q.traffic_class) for q in prepared]
    if not expected or len(expected) != len(set(expected)) or sorted(expected) != sorted(actual):
        raise CBSResponseConversionError("Missing or mismatched prepared CBS configuration")


def validate_result_identity(request, legacy):
    """Check the expected request version, mechanism and solver identity."""
    if request.get("schemaVersion") != "1.4":
        raise CBSResponseConversionError("Expected standardized CBS Request Contract v1.4")
    if not any(x.get("name") == "CBS" for x in request.get("mechanisms", [])):
        raise CBSResponseConversionError("CBS response adapter requires mechanism CBS")
    if legacy.get("optimizer") != "CBS":
        raise CBSResponseConversionError("Legacy result does not identify CBS optimizer")


def validate_class_mapping(mapping):
    """Require a bijective client-to-solver class mapping."""
    inverse = {solver: client for client, solver in mapping.items()}
    if len(inverse) != len(mapping):
        raise CBSClassTranslationError("Non-bijective client/Zhao class mapping")
    return inverse


def validate_restored_class(member, inverse):
    """Reject unknown solver class labels before restoration."""
    if member not in inverse:
        raise CBSClassTranslationError(
            f"Unexpected Zhao class in optimizer result: {member!r}"
        )


def validate_existing_routes(request, generated_routes):
    """Validate route coverage and return existing stream/path pairs."""
    if not isinstance(generated_routes, dict):
        raise ValueError("CBS generated routes must be a stream-id map")
    output = []
    covered = set()
    ids = set()
    for model in request["forwardingPlane"]["streams"]:
        definition = model["definition"]
        name = definition["id"]
        if name in ids:
            raise ValueError(f"Duplicate CBS stream {name!r}")
        ids.add(name)
        if model.get("change") == "remove":
            continue
        cfg = model.get("configuration") or {}
        route_policy = (model.get("decisionVariables") or {}).get("routing")
        needs_route = (route_policy == "optimize" and
                       not cfg.get("path") and not cfg.get("listenerPaths"))
        if not needs_route:
            if name in generated_routes:
                raise ValueError(f"Unexpected generated route for {name!r}")
            continue
        if name not in generated_routes:
            raise ValueError(f"Missing generated CBS route for {name!r}")
        if model.get("change") == "add":
            raise ValueError(f"Stream addition route mapping is not implemented: {name!r}")
        hops = generated_routes[name]
        if not isinstance(hops, list) or not hops:
            raise ValueError(f"Generated CBS path missing or empty: {name!r}")
        if not isinstance(definition.get("streamId"), dict):
            raise ValueError(f"Missing OpenCNC composite streamId: {name!r}")
        output.append((definition, hops))
        covered.add(name)
    if covered != set(generated_routes):
        raise ValueError(f"Unknown/removed generated routes: {sorted(set(generated_routes)-covered)!r}")
    return output


def validate_route_change_scope(request, generated_routes):
    """Validate stream identities and separate existing and added streams."""
    if not isinstance(generated_routes, dict):
        raise ValueError("CBS generated routes must be a stream-id map")

    models = request["forwardingPlane"]["streams"]
    names = [m["definition"]["id"] for m in models]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate CBS stream identity")
    composite_ids = []
    for model in models:
        stream_id = model["definition"].get("streamId")
        if (not isinstance(stream_id, dict) or
                not isinstance(stream_id.get("macAddress"), str) or
                not isinstance(stream_id.get("uniqueId"), int) or
                isinstance(stream_id.get("uniqueId"), bool)):
            raise ValueError("CBS stream requires a complete composite streamId")
        composite_ids.append((stream_id["macAddress"], stream_id["uniqueId"]))
    if len(composite_ids) != len(set(composite_ids)):
        raise ValueError("Duplicate CBS composite streamId")

    # The original helper remains unchanged for existing-stream route deltas.
    # Do not relabel 'add' as an existing stream merely because CNC stages its
    # definition in the input model.
    existing_models = [m for m in models if m.get("change") != "add"]
    added_models = [m for m in models if m.get("change") == "add"]
    added_names = {m["definition"]["id"] for m in added_models}
    existing_routes = {k: v for k, v in generated_routes.items() if k not in added_names}
    return existing_models, existing_routes, added_models, added_names


def validate_added_routes(request, generated_routes, added_models, added_names):
    """Validate ADD_STREAM scope and return new stream/path tuples."""
    additions = []
    if added_models:
        task = request.get("optimizationTask") or {}
        scope_ids = set((task.get("scope") or {}).get("streamIds") or [])
        if task.get("intent") != "ADD_STREAM" or not scope_ids:
            raise ValueError("Stream additions require ADD_STREAM intent and explicit stream scope")
        if added_names != scope_ids:
            raise ValueError("ADD_STREAM scope must match the new streams exactly")
        for model in added_models:
            definition = model["definition"]
            name = definition["id"]
            if name not in scope_ids:
                raise ValueError(f"Stream addition outside ADD_STREAM scope: {name!r}")
            cfg = model.get("configuration") or {}
            if ((model.get("decisionVariables") or {}).get("routing") != "optimize" or
                    cfg.get("path") or cfg.get("listenerPaths")):
                raise ValueError(f"Stream addition must have a missing optimize-route: {name!r}")
            if name not in generated_routes:
                raise ValueError(f"Missing generated CBS route for stream addition {name!r}")
            hops = generated_routes[name]
            if not isinstance(hops, list) or not hops:
                raise ValueError(f"Generated CBS path missing or empty: {name!r}")
            if not isinstance(definition.get("streamId"), dict):
                raise ValueError(f"Missing OpenCNC composite streamId: {name!r}")
            additions.append((definition, cfg, hops))
    return additions
