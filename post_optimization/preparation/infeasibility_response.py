"""Build standardized responses for proven infeasibility."""

from optimizer_metadata import OPTIMIZER_ID, NAME, VERSION


def build_deadline_infeasible_response(request, violations):

    # Preserve the original model identity when available.
    meta = request["forwardingPlane"].get("metadata") or {}

    baseline = (
        {
            "modelId": meta["modelId"],
            "revision": meta["revision"],
        }
        if "modelId" in meta and "revision" in meta
        else None
    )

    # Report each physically impossible stream deadline.
    constraints = [
        {
            "name": f"deadline:{v['streamId']}",
            "status": "violated",
            "affectedResourceIds": [v["streamId"]],
            "message": (
                f"Requested deadline {v['requestedDeadlineNs']} ns "
                f"is below the physical latency lower bound "
                f"{v['minimumLatencyBoundNs']} ns."
            ),
        }
        for v in violations
    ]

    return {
        "schemaVersion": "1.3",
        "optimizer": {
            "id": OPTIMIZER_ID,
            "name": NAME,
            "version": VERSION,
            "type": "analytical",
        },
        "optimizedAgainst": baseline,
        "status": "noSolutionFound",
        "solution": None,
        "outcome": {
            "feasibility": "infeasible",
            "optimality": "notApplicable",
            "terminationReason": "infeasibilityProven",
            "deadlineStatus": "violated",
            "configurationChanged": False,
            "constraints": constraints,
            "details": {
                "deadlineViolations": violations,
            },
        },
        # Numerical optimization was not executed.
        "kpis": {},
        "warnings": [
            {
                "code": "DEADLINE_INFEASIBLE",
                "message": (
                    "One or more stream deadlines are below "
                    "their physical latency lower bounds."
                ),
            }
        ],
        "errors": [],
    }