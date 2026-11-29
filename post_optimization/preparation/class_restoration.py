"""Restore client traffic-class IDs after CBS numerical optimization."""
from __future__ import annotations

from copy import deepcopy
from post_optimization.validation.response_validator import (
    validate_class_mapping, validate_restored_class,
)

def restore_client_classes_in_cbs_result(result: dict, mapping: dict[str, str]) -> dict:
    """Restore every diagnostic srClass without changing CBS numeric values.

    Use a copy so the internal solver result remains in Zhao notation.
    The standard v1.3 response adapter checks that portClassGroups.srClass
    equals original forwardingPlane.streams[].definition.trafficClassId.
    """
    inverse = validate_class_mapping(mapping)

    def convert(value):
        if isinstance(value, dict):
            converted = {}
            for key, member in value.items():
                if key == "srClass":
                    validate_restored_class(member, inverse)
                    converted[key] = inverse[member]
                else:
                    converted[key] = convert(member)
            return converted
        if isinstance(value, list):
            return [convert(item) for item in value]
        if isinstance(value, tuple):
            return tuple(convert(item) for item in value)
        return deepcopy(value)

    return convert(result)
