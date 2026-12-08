"""Pre-optimization CBS input and hardware validation.

Validates required Zhao inputs, targeted streams, physical queue
mappings and hardware capabilities before numerical optimization.
"""

from collections import defaultdict

from post_optimization.preparation.configuration_preparation import (
    CBSResponseConversionError,
    _get_device_cbs_capabilities,
    _mapped_egress_queue,
    _port_index,
)

from optimization.cbs_nclass_candidate import _cbs_egress_context

from pre_optimization.validation.deadline_feasibility import (
    CBSDeadlineInfeasibleError,
    check_deadline,
)
from pre_optimization.validation.capacity_feasibility import (
    validate_physical_capacity, CBSPhysicalCapacityError,
)
def validate_cbs_constraints(request: dict) -> None:
    """Validate required CBS algorithm-specific constraints."""

    cbs_mechanism = next(
        (
            mechanism
            for mechanism in request.get("mechanisms", [])
            if isinstance(mechanism, dict)
            and mechanism.get("name") == "CBS"
        ),
        None,
    )

    constraints = (
        cbs_mechanism.get("constraints")
        if cbs_mechanism else None
    )

    be_size = (
        constraints.get("maxBestEffortFrameSizeBytes")
        if isinstance(constraints, dict) else None
    )

    # Zero explicitly declares no Best Effort blocking.
    # An omitted value is not equivalent to zero.
    if type(be_size) is not int or be_size < 0:
        raise CBSResponseConversionError(
            "Zhao CBS requires an explicit nonnegative integer "
            "mechanisms[CBS].constraints.maxBestEffortFrameSizeBytes"
        )


def index_port_configurations(request: dict) -> dict:
    """Index existing port configurations and reject duplicates."""

    plane = request["forwardingPlane"]

    config_ports = {}
    seen_nodes = set()

    for node in (plane.get("configuration") or {}).get(
        "nodeConfigs", []
    ):
        node_id = node["nodeId"]

        if node_id in seen_nodes:
            raise CBSResponseConversionError(
                f"Duplicate input config node: {node_id}"
            )

        seen_nodes.add(node_id)

        for port in node.get("portConfigs", []):
            key = (node_id, port["portId"])

            if key in config_ports:
                raise CBSResponseConversionError(
                    f"Duplicate input port config: {key}"
                )

            config_ports[key] = port

    return config_ports


def collect_target_egress_groups(
    usecase, optimizer, *, fixed_models, nodes, devices
) -> tuple:
    """Validate targeted streams and collect their egress groups.

    Groups are identified by:
        (node_id, port_id, traffic_class)

    Background-only streams are excluded from CBS queue configuration.
    """

    targets = set(
        getattr(usecase, "target_traffic_classes", []) or []
    )

    if not targets:
        raise CBSResponseConversionError(
            "No target CBS traffic classes supplied"
        )

    group_pcps = defaultdict(set)
    deadline_violations = []
    incomplete_checks = []
    for stream in usecase.streams:
        traffic_class = stream["srClass"]
        #Check only streams within the requested optimization scope.
        if traffic_class not in targets:
            continue

        pcp = stream.get("pcp")

        if (
            isinstance(pcp, bool)
            or not isinstance(pcp, int)
            or not 0 <= pcp <= 7
        ):
            raise CBSResponseConversionError(
                f"Targeted CBS stream {stream['name']} has no valid PCP"
            )

        try:
            context = _cbs_egress_context(
                optimizer, stream, usecase
            )

        except (ValueError, KeyError, TypeError, IndexError) as exc:
            raise CBSResponseConversionError(
                f"Cannot resolve CBS egress ports for "
                f"stream {stream['name']}: {exc}"
            ) from exc

        if not context["egressPorts"]:
            raise CBSResponseConversionError(
                f"No CBS egress ports for targeted stream "
                f"{stream['name']}"
            )

        if (
            stream["name"] in fixed_models
            and getattr(usecase, "cbs_benchmark_output_port", None) is None
        ):
            # Reuse the same route resolver as the solver. Egress groups
            # alone do not retain propagation delays or physical link IDs.
            _, path_links = optimizer.resolve_stream_path(
                stream, usecase.links, usecase.fixed_routes
            )
            violation, incomplete = check_deadline(
                stream, path_links, nodes=nodes, devices=devices,
                traffic=fixed_models[stream["name"]]["definition"].get("trafficSpec") or {},
            )
            if incomplete is not None:
                incomplete_checks.append(incomplete)
            if violation is not None:
                deadline_violations.append(violation)

        for egress in context["egressPorts"]:
            group_key = (
                egress["node"],
                egress["port"],
                traffic_class,
            )

            group_pcps[group_key].add(pcp)

    if deadline_violations:
        raise CBSDeadlineInfeasibleError(deadline_violations, incomplete_checks)

    if not group_pcps:
        raise CBSResponseConversionError(
            "No output ports for targeted CBS traffic"
        )

    return group_pcps, incomplete_checks


def validate_egress_queues(
    request: dict,
    group_pcps: dict,
    topology_ports: dict,
    config_ports: dict,
) -> dict:
    """Validate physical queue mappings and CBS hardware support.

    Returns the targeted physical CBS queues for each port.
    """

    used_queues = set()
    queues_per_port = defaultdict(set)

    for (
        node_id,
        port_id,
        traffic_class,
    ), pcps in sorted(group_pcps.items()):

        label = f"{node_id}/{port_id}/{traffic_class}"
        port_key = (node_id, port_id)

        # Validate that the physical port exists.
        if port_key not in topology_ports:
            raise CBSResponseConversionError(
                f"CBS requires nonexistent output port {label}"
            )

        # Port capabilities override device-level capabilities.
        caps = _get_device_cbs_capabilities(
            request, node_id, port_id
        )

        if caps.get("supported") is False:
            raise CBSResponseConversionError(
                f"CBS explicitly unsupported at {label}"
            )

        if caps.get("supported") is not True:
            raise CBSResponseConversionError(
                f"Missing explicit CBS support capability at {label}"
            )

        # Validate PCP consistency within the CBS group.
        if len(pcps) != 1:
            raise CBSResponseConversionError(
                f"Multiple PCPs on shared CBS group "
                f"{label}: {sorted(pcps)}"
            )

        if port_key not in config_ports:
            raise CBSResponseConversionError(
                f"Missing input port config {label}"
            )

        # Resolve PCP to its configured physical queue.
        queue_id = _mapped_egress_queue(
            config_ports[port_key],
            next(iter(pcps)),
            label,
        )

        queue_count = topology_ports[port_key]["number_of_queues"]

        # Validate physical queue range.
        if (
            isinstance(queue_count, bool)
            or not isinstance(queue_count, int)
            or queue_count <= 0
            or isinstance(queue_id, bool)
            or not isinstance(queue_id, int)
            or not 0 <= queue_id < queue_count
        ):
            raise CBSResponseConversionError(
                f"Invalid physical queue {queue_id} "
                f"(port queue count {queue_count}) at {label}"
            )

        # Prevent multiple CBS classes targeting the same queue.
        queue_key = (node_id, port_id, queue_id)

        if queue_key in used_queues:
            raise CBSResponseConversionError(
                f"More than one CBS class targets physical queue "
                f"{node_id}/{port_id}/{queue_id}"
            )

        used_queues.add(queue_key)
        queues_per_port[port_key].add(queue_id)

        # Validate CBS support on the selected queue.
        supported_queues = caps.get("supportedQueues")

        if (
            supported_queues is not None
            and queue_id not in supported_queues
            and str(queue_id) not in supported_queues
        ):
            raise CBSResponseConversionError(
                f"Physical queue {queue_id} "
                f"does not support CBS at {label}"
            )

    return queues_per_port


def validate_queue_capacity(
    request: dict,
    queues_per_port: dict,
) -> None:
    """Validate the number of targeted CBS queues per physical port.

    Computed bandwidth reservations and unchanged CBS queues
    remain subject to post-optimization checks.
    """

    for (node_id, port_id), queue_ids in sorted(
        queues_per_port.items()
    ):
        caps = _get_device_cbs_capabilities(
            request, node_id, port_id
        )

        limit = caps.get("maxCbsQueues")

        if limit is not None and len(queue_ids) > limit:
            raise CBSResponseConversionError(
                f"CBS requires {len(queue_ids)} queues "
                f"at {node_id}/{port_id}, "
                f"but maxCbsQueues is {limit}"
            )


def validate_cbs_request(request: dict, usecase, optimizer) -> list:
    """Orchestrate CBS-specific pre-optimization validation."""

    # 1: Validate algorithm-specific constraints.
    validate_cbs_constraints(request)

    # 2: Index topology ports and existing configurations.
    topology_ports = _port_index(
        request["forwardingPlane"]["topology"]
    )

    config_ports = index_port_configurations(request)

    # 3: Validate streams and collect targeted egress groups.
    plane = request["forwardingPlane"]
    fixed_models = {
        stream["definition"]["id"]: stream
        for stream in plane["streams"]
        if stream.get("change") != "remove"
        and (stream.get("decisionVariables") or {}).get("routing")
        in ("fixed", "preserve")
        and (stream.get("decisionVariables") or {}).get("placement") != "optimize"
        and stream["definition"].get("talkerNodeId")
        and stream["definition"].get("listenerNodeIds")
    }
    nodes = {node["name"]: node for node in plane["topology"]["nodes"]}
    devices = {
        device["nodeId"]: device
        for device in (request.get("capabilities") or {}).get("devices", [])
    }

    group_pcps, incomplete_checks = collect_target_egress_groups(
        usecase, optimizer, fixed_models=fixed_models, nodes=nodes, devices=devices,
    )

    # 4: Validate physical queues and hardware capabilities.
    queues_per_port = validate_egress_queues(
        request,
        group_pcps,
        topology_ports,
        config_ports,
    )

    # 5: Validate the number of targeted CBS queues.
    validate_queue_capacity(request, queues_per_port)

    # Check physical link capacity before numerical optimization.
    try:
        validate_physical_capacity(request, usecase, optimizer)
    except CBSPhysicalCapacityError as exc:
        exc.incomplete_checks = incomplete_checks
        raise
    return incomplete_checks

