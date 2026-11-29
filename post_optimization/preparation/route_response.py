"""Serialize validated CBS-generated paths as sparse response changes.

Validation does not authorize CNC application.
"""
from __future__ import annotations
from copy import deepcopy

from post_optimization.validation.response_validator import (
    validate_existing_routes, validate_route_change_scope, validate_added_routes,
)


def generated_route_changes(request: dict, generated_routes: dict[str, list[dict]]):
    """Serialize validated existing-stream updates."""
    return [
        {"streamId": deepcopy(definition["streamId"]),
         "configuration": {"path": deepcopy(hops)}}
        for definition, hops in validate_existing_routes(request, generated_routes)
    ]


def generated_route_change_sets(request: dict, generated_routes: dict[str, list[dict]]) -> dict:
    """Serialize existing updates and complete ADD_STREAM models separately."""
    existing_models, existing_routes, added_models, added_names = validate_route_change_scope(
        request, generated_routes
    )
    existing_updates = generated_route_changes(
        {"forwardingPlane": {"streams": existing_models}}, existing_routes
    )
    additions = []
    for definition, cfg, hops in validate_added_routes(
        request, generated_routes, added_models, added_names
    ):
        # Serialize only native-shaped StreamModel fields, not request directives.
        addition_cfg = deepcopy(cfg)
        addition_cfg["path"] = deepcopy(hops)
        additions.append({
            "definition": deepcopy(definition),
            "configuration": addition_cfg,
        })
    changes = {}
    if existing_updates:
        changes["streams"] = existing_updates
    if additions:
        changes["streamAdditions"] = additions
    return changes
