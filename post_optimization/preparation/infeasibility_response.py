"""Build standardized responses for infeasibility and method limitations."""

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


def build_capacity_no_solution_response(
    request,
    *,
    proven,
    details,
    kpis=None,
):
    meta = request["forwardingPlane"].get("metadata") or {}

    baseline = (
        {
            "modelId": meta["modelId"],
            "revision": meta["revision"],
        }
        if "modelId" in meta and "revision" in meta
        else None
    )

    # Distinguish proven overload from solver limitations.
    if proven:
        code = "PHYSICAL_CAPACITY_INFEASIBLE"
        message = "Declared traffic exceeds physical link capacity."
    else:
        code = "CBS_RESERVATION_LIMIT"
        message = (
            "The calculated CBS reservation exceeds or reaches "
            "available capacity. Overall infeasibility is not proven."
        )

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
            "feasibility": "infeasible" if proven else "unknown",
            "optimality": "notApplicable" if proven else "notProven",
            "terminationReason": (
                "infeasibilityProven" if proven else "completed"
            ),
            "deadlineStatus": "unknown",
            "configurationChanged": False,
            "details": details,
        },
        "kpis": kpis or {},
        "warnings": [
            {
                "code": code,
                "message": message,
            }
        ],
        "errors": [],
    }

def build_dependency_no_solution_response(request, *, details, kpis=None):
    """Report unresolved deadline dependencies, not proven infeasibility."""
    meta = request["forwardingPlane"].get("metadata") or {}
    baseline = (
        {"modelId": meta["modelId"], "revision": meta["revision"]}
        if "modelId" in meta and "revision" in meta
        else None
    )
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
            "feasibility": "unknown",
            "optimality": "notProven",
            "terminationReason": "other",
            "deadlineStatus": "unknown",
            "configurationChanged": False,
            "details": {"unresolvedDeadlineDependencies": details},
        },
        "kpis": kpis or {},
        "warnings": [
            {
                "code": "CBS_UNRESOLVED_DEADLINE_DEPENDENCIES",
                "message": details["message"],
            }
        ],
        "errors": [],
    }


def build_solver_limitation_response(request, *, code, details, kpis=None):
    """Standardized unsuccessful result; no claim of proven infeasibility."""
    response = build_dependency_no_solution_response(request, details=details, kpis=kpis)
    response["outcome"]["details"] = {"solverLimitation": details}
    response["warnings"] = [{"code": code, "message": details["message"]}]
    return response


def add_incomplete_deadline_diagnostics(response, checks):
    """Preserve the existing outcome; report incomplete prechecks separately."""
    if checks:
        response["outcome"].setdefault("details", {})["incompleteDeadlineChecks"] = checks
        response["warnings"].append({
            "code": "DEADLINE_CHECK_INCOMPLETE",
            "message": (
                "Some physical latency lower bounds omit unavailable or "
                "ambiguous timing information. Passing the precheck does "
                "not prove deadline feasibility."
            ),
        })
    return response
