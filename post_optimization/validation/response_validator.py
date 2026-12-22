"""Orchestrate CBS solution validation and retain conversion safeguards.

The three category modules own solution validation. Existing conversion and
identity safeguards remain here for compatibility; shared-contract validation
and independent verification are outside this service."""
from __future__ import annotations

from typing import Any
from pre_optimization.preparation.class_translation import CBSClassTranslationError
from post_optimization.validation import CBSResponseConversionError
from post_optimization.validation import algorithm_validator, device_validator, semantic_validator

# Compatibility exports for existing request/preparation callers.
from post_optimization.validation.algorithm_validator import (
    validate_register_inputs, validate_zhao_priority, validate_priority_order,
    all_deadlines_reported_satisfied,
)
from post_optimization.validation.device_validator import (
    _port_index, _mapped_egress_queue, _get_device_cbs_capabilities,
    validate_port_speed,
)


def validate_idle_slope_inputs(raw_slope, caps, label):
    """Check the raw slope before returning the device rounding granularity."""
    algorithm_validator.validate_raw_idle_slope(raw_slope, label)
    return device_validator.validate_slope_granularity(caps, label)


def validate_rounded_idle_slope(rounded, speed_bps, caps, label):
    """Check link capacity and device limits after rounding."""
    algorithm_validator.validate_slope_capacity(rounded, speed_bps, label)
    device_validator.validate_slope_hardware_limit(rounded, caps, label)


def validate_generated_result(request: dict[str, Any], legacy: dict[str, Any]) -> list:
    """Validate the generated CBS result and return prepared physical queues."""
    from post_optimization.preparation.configuration_preparation import (
        PreparedCBSQueue, PortConfiguration, admin_idle_slope,
    )

    rows = legacy.get("sharedStreamResults") or []
    # Algorithm: respect the solver's analytical feasibility flags.
    if not algorithm_validator.all_deadlines_reported_satisfied(rows, legacy):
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
        # Semantic and device checks precede physical register preparation.
        (node_id, port_id, traffic_class, label, port_cfg, queue_id,
         caps, speed_bps) = validate_cbs_group(
            request, group, topology_ports, baseline_ports, streams_by_id,
            seen_groups, seen_queue_targets,
        )
        # Preparation uses the existing guarded rounding and credit calculations.
        slope = admin_idle_slope(group["sharedCBS"]["idleSlopeBps"], speed_bps, caps, label)
        port_key = (node_id, port_id)
        prior_speed = configured_port_speeds.get(port_key)
        validate_port_speed(prior_speed, speed_bps, node_id, port_id)
        configured_port_speeds[port_key] = speed_bps
        # seen_queue_targets above already prevents two optimized classes sharing a queue.
        configured_slopes_by_port.setdefault(port_key, {})[queue_id] = slope

        registers = configured.registers(group, slope, speed_bps, label)

        existing_queue, baseline_cbs = validate_existing_queue_config(
            port_cfg, queue_id, label
        )

        prepared.append(PreparedCBSQueue(
            node_id, port_id, traffic_class, queue_id, slope,
            registers["sendSlopeBps"], registers["hiCreditBytes"],
            registers["loCreditBytes"],
            existing_scheduling=existing_queue.get("scheduling"),
            previous_cbs=dict(baseline_cbs[0]) if baseline_cbs else {}, # empty dictionary {} means the queue was checked and has no existing CBS entry. None means baseline information was never supplied.
        ))

    # Algorithm: check the aggregate reservation after hardware rounding.
    algorithm_validator.validate_link_capacity(
        configured_slopes_by_port, configured_port_speeds, baseline_ports
    )
    validate_nonempty_groups(seen_groups)
    return prepared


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
    semantic_validator.validate_resource_consistency(group, topology_ports, streams_by_id)
    semantic_validator.validate_scope_consistency(request, group, streams_by_id)
    return device_validator.validate_group_queue(
        request, group, topology_ports, baseline_ports, streams_by_id,
        seen_queue_targets, label,
    )


# Existing mapping safeguards (not additional representative semantic checks).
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
            routing = (model.get("decisionVariables") or {}).get("routing")
            
            if routing in ("fixed", "preserve"):
                if name in generated_routes:
                    raise ValueError(f"Unexpected generated route for {name!r}")

                if cfg.get("listenerPaths"):
                    raise ValueError(f"Stream addition requires a single path: {name!r}")

                hops = cfg.get("path")

            elif routing == "optimize" and not cfg.get("path") and not cfg.get("listenerPaths"):
                if name not in generated_routes:
                    raise ValueError(f"Missing generated CBS route for stream addition {name!r}")

                hops = generated_routes[name]

            else:
                raise ValueError(f"Unsupported routing configuration for {name!r}")
            if not isinstance(hops, list) or not hops:
                raise ValueError(f"Generated CBS path missing or empty: {name!r}")
            if not isinstance(definition.get("streamId"), dict):
                raise ValueError(f"Missing OpenCNC composite streamId: {name!r}")
            additions.append((definition, cfg, hops))
    return additions
