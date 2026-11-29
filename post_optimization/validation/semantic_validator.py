"""Two representative semantic sanity checks on successful CBS groups.

These are not comprehensive semantic or shared-contract validation."""
from __future__ import annotations

from post_optimization.validation import CBSResponseConversionError

def validate_resource_consistency(group, topology_ports, streams_by_id):
    """The result must reference an existing port and known streams."""
    label = f"{group['node']}/{group['port']}/{group['srClass']}"
    if (group["node"], group["port"]) not in topology_ports:
        raise CBSResponseConversionError(f"CBS result references nonexistent port {label}")
    if not group.get("streams"):
        raise CBSResponseConversionError(f"Empty CBS port/class group {label}")
    for stream_id in group["streams"]:
        if stream_id not in streams_by_id:
            raise CBSResponseConversionError(f"Unknown stream {stream_id} in {label}")


def validate_scope_consistency(request, group, streams_by_id):
    """The result must target requested classes with matching stream membership."""
    traffic_class = group["srClass"]
    label = f"{group['node']}/{group['port']}/{traffic_class}"
    scope = (request.get("optimizationTask") or {}).get("scope") or {}
    target_classes = scope.get("trafficClasses")
    # Omitted trafficClasses uses the existing adapter's implicit all-class scope.
    if target_classes is not None and traffic_class not in target_classes:
        raise CBSResponseConversionError(
            f"CBS result targets traffic class outside requested scope: {traffic_class!r}"
        )
    for stream_id in group["streams"]:
        if streams_by_id[stream_id]["definition"].get("trafficClassId") != traffic_class:
            raise CBSResponseConversionError(f"Traffic class mismatch for {stream_id} in {label}")
