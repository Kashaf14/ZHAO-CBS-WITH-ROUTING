"""Restore client traffic-class IDs after CBS numerical optimization."""
from __future__ import annotations

from copy import deepcopy
from pre_optimization.preparation.class_translation import CBSClassTranslationError

def restore_client_classes_in_cbs_result(result: dict, mapping: dict[str, str]) -> dict:
    """Restore every diagnostic srClass without changing CBS numeric values.

    Use a copy so the internal solver result remains in Zhao notation.
    The standard v1.3 response adapter checks that portClassGroups.srClass
    equals original forwardingPlane.streams[].definition.trafficClassId.
    """
    inverse = {solver: client for client, solver in mapping.items()}
    if len(inverse) != len(mapping):
        raise CBSClassTranslationError("Non-bijective client/Zhao class mapping")

    def convert(value):
        if isinstance(value, dict):
            converted = {}
            for key, member in value.items():
                if key == "srClass":
                    if member not in inverse:
                        raise CBSClassTranslationError(
                            f"Unexpected Zhao class in optimizer result: {member!r}"
                        )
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
