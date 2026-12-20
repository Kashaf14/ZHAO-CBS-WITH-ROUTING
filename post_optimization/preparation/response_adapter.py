"""Convert CBS optimization results into standardized OaaS responses.

The v1.3 response contains only the required configuration changes.

Maps already-prepared physical queue configurations to response fields.
Does not initiate or modify CBS calculations.
"""

from __future__ import annotations

from copy import deepcopy

from post_optimization.preparation.route_response import generated_route_change_sets
from typing import Any
from optimizer_metadata import OPTIMIZER_ID, NAME, VERSION

from post_optimization.preparation.configuration_preparation import PreparedCBSQueue
from post_optimization.validation import (
    CBSResponseConversionError as CBSResponseConversionError,
)

from post_optimization.validation.response_validator import (
    validate_unique_config_match,
    validate_prepared_groups,
    validate_result_identity,
    all_deadlines_reported_satisfied,
    validate_existing_queue_config,
    index_response_baseline,
)

def _config_port(config: dict[str, Any], node_id: str, port_id: str) -> dict[str, Any]:
    """Return or create the output port configuration without replacing others."""
    nodes = [n for n in config["nodeConfigs"] if n["nodeId"] == node_id]
    validate_unique_config_match(nodes, f"Duplicate config node: {node_id}")
    if not nodes:
        nodes = [{"nodeId": node_id, "portConfigs": []}]
        config["nodeConfigs"].append(nodes[0])
    node = nodes[0]
    ports = [p for p in node.setdefault("portConfigs", []) if p["portId"] == port_id]
    validate_unique_config_match(ports, f"Duplicate config port: {node_id}/{port_id}")
    if not ports:
        ports = [{"portId": port_id}]
        node["portConfigs"].append(ports[0])
    return ports[0]


def _desired_cbs(queue: PreparedCBSQueue) -> dict[str, Any]:
    """Map finished device-compatible values to contract field names."""
    return {
        "adminState": "ENABLED",
        "adminIdleSlopeBps": queue.idle_slope_bps,
        "sendSlopeBps": queue.send_slope_magnitude_bps,
        "hiCreditBytes": queue.hi_credit_bytes,
        "loCreditBytes": queue.lo_credit_magnitude_bytes,
    }


def _partial_changes_from_result(
    request: dict[str, Any],
    legacy: dict[str, Any],
    prepared: list[PreparedCBSQueue],
) -> dict[str, Any]:
    """Return only configuration fields that differ from the baseline."""

    validate_prepared_groups(legacy, prepared)

    delta_config = {"nodeConfigs": []}
    baseline_ports = None

    for queue in prepared:
        node_id = queue.node_id
        port_id = queue.port_id
        queue_id = queue.queue_id

        previous_cbs = queue.previous_cbs
        existing_scheduling = queue.existing_scheduling

        # Support direct callers without prepared baseline information.
        if previous_cbs is None:
            if baseline_ports is None:
                baseline_ports, _ = index_response_baseline(
                    request["forwardingPlane"]
                )

            label = f"{node_id}/{port_id}/{queue.traffic_class}"
            port_cfg = baseline_ports[(node_id, port_id)]

            existing_queue, baseline_cbs = validate_existing_queue_config(
                port_cfg, queue_id, label
            )

            previous_cbs = baseline_cbs[0] if baseline_cbs else {}
            existing_scheduling = existing_queue.get("scheduling")

        desired_cbs = _desired_cbs(queue)

        changed_fields = {
            key: value
            for key, value in desired_cbs.items()
            if previous_cbs.get(key) != value
        }

        queue_change = {"queueId": queue_id}

        if changed_fields:
            queue_change["cbs"] = [
                {"egressQueueId": queue_id, **changed_fields}
            ]

        if existing_scheduling != "CREDIT_BASED_SHAPER":
            queue_change["scheduling"] = "CREDIT_BASED_SHAPER"

        if len(queue_change) == 1:
            continue

        port_change = _config_port(delta_config, node_id, port_id)
        port_change.setdefault("queueConfigs", []).append(queue_change)

    return {"configuration": delta_config} if delta_config["nodeConfigs"] else {}


def build_cbs_response_v13(
    request: dict[str, Any], legacy: dict[str, Any],
    *, prepared: list[PreparedCBSQueue],
    generated_routes: dict[str, list[dict]] | None = None,
) -> dict[str, Any]:
    """Convert the CBS optimizer's legacy result to sparse Response Contract v1.3."""
    validate_result_identity(request, legacy)

    meta = request["forwardingPlane"].get("metadata") or {}
    baseline = ({"modelId": meta["modelId"], "revision": meta["revision"]}
                if "modelId" in meta and "revision" in meta else None)
    rows = legacy.get("sharedStreamResults") or []
    status = "success" if all_deadlines_reported_satisfied(rows, legacy) else "noSolutionFound"
    details = {"cbsDiagnostics": deepcopy(legacy)}
    constraints = [{
        "name": f"deadline:{row['stream']}",
        "status": "satisfied" if row["deadlineSatisfied"] else "violated",
        "affectedResourceIds": [row["stream"]],
        "message": f"CBS analytical path delay {row['sharedPathDelayNs']:.9f} ns; deadline {row['deadlineNs']} ns",
    } for row in rows]
    outcome: dict[str, Any] = {
        "feasibility": "feasible" if status == "success" else "unknown",
        "optimality": "notProven",
        "terminationReason": "completed",
        "deadlineStatus": "satisfied" if status == "success" else "violated",
        "configurationChanged": False,
        "constraints": constraints,
        "details": details,
    }
    warnings = [{
        "code": "NOT_INDEPENDENTLY_VALIDATED",
        "message": "Deadlines and feasibility are CBS optimizer-reported; no independent CNC/hardware validation has run.",
    }]
    if status == "success":
        changes = _partial_changes_from_result(request, legacy, prepared)
        if generated_routes is not None:
            route_changes = generated_route_change_sets(request, generated_routes)
            if route_changes:
                changes.update(route_changes)
                warnings.append({
                    "code": "CNC_PATH_APPLICATION_NOT_VERIFIED",
                    "message": "Generated routes are included in the optimizer result. Application by the CNC consumer is not verified by the CBS service.",
                })
        outcome["configurationChanged"] = bool(changes)
        solution = {"type": "configuration", "representation": "partial", "changes": changes}
    else:
        solution = None
        warnings.append({
            "code": "NO_FEASIBLE_CBS_CANDIDATE",
            "message": "Optimizer did not report all deadlines met; infeasibility is not proven.",
        })

    return {
        "schemaVersion": "1.3",
        "optimizer": {
            "id": OPTIMIZER_ID,
            "name": NAME,
            "version": VERSION,
            "type": "analytical",
        },
        "optimizedAgainst": baseline,
        "status": status,
        "solution": solution,
        "outcome": outcome,
        "kpis": deepcopy(legacy.get("kpis") or {}),
        "warnings": warnings,
        "errors": []
    }
