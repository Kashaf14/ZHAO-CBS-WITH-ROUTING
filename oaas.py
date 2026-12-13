"""Orchestrate the CBS optimization workflow, independent of HTTP transport."""
import os
import time
from threading import Lock

from resource_measurement import ResourceMeasurement

from pre_optimization.preparation.usecase_adapter import build_usecase_from_payload
from optimization.cbs import CBSOptimizer, CBSDeadlineDependencyError
from optimization.cbs_multiclass_math import CBSCapacityError, CBSSolverLimitationError
from optimizer_metadata import NAME, REQUIRES_ROUTES, ROUTING_ENABLED
from post_optimization.preparation.response_adapter import build_cbs_response_v13
from post_optimization.validation.response_validator import (
    validate_generated_result, CBSResponseConversionError,
)
from pre_optimization.validation.request_validator import validate_cbs_request
from pre_optimization.preparation.route_preparation import prepare_cbs_routes, CBSRoutePreparationError
from pre_optimization.preparation.solver_usecase import prepare_cbs_solver_usecase
from post_optimization.preparation.class_restoration import restore_client_classes_in_cbs_result

from pre_optimization.validation.deadline_feasibility import (
    CBSDeadlineInfeasibleError,
)

from post_optimization.preparation.infeasibility_response import (
    build_deadline_infeasible_response, add_incomplete_deadline_diagnostics,
)

from pre_optimization.validation.capacity_feasibility import (
    CBSPhysicalCapacityError,
)

from post_optimization.preparation.infeasibility_response import (
    build_capacity_no_solution_response, build_dependency_no_solution_response,
    build_solver_limitation_response,
)
class CBSWorkflowError(Exception):
    """A workflow rejection translated into the existing HTTP error at the boundary."""

    def __init__(self, status_code: int, detail: dict):
        super().__init__(detail["message"])
        self.status_code = status_code
        self.detail = detail


optimizer = CBSOptimizer()

# Process measurements should not overlap between optimization requests.
optimization_lock = Lock()


def health_status():
    return {
        "status": "ready",
        "optimizer": optimizer.name
    }


def get_capabilities():
    return {
        "name": NAME,
        "tasks": ["configuration", "reconfiguration"],
        "mechanisms": ["CBS"],
        "objectives": ["latency", "bandwidth"],
        "supportsIncremental": False,
        "supportsReconfiguration": True,

        "inputRequirements": {
            "requiresPcp": True,
            "requiresRoutes": REQUIRES_ROUTES,
            "acceptsClientTrafficClassIds": True,
        },

        "routing": {
            "supportsRouteGeneration": ROUTING_ENABLED,
            "supportsRouteOptimization": False,
        },
    }


def execute_optimization(usecase, class_mapping=None, *, timings=None):
    """Measure the numerical solver; resource sampling belongs to the workflow."""
    start_time = time.perf_counter()
    if timings is not None:
        timings["algorithm_started_at"] = start_time

    try:
        try:
            result = optimizer.optimize(usecase)
        finally:
            algorithm_finished_at = time.perf_counter()
            if timings is not None:
                timings["post_started_at"] = algorithm_finished_at
    except ValueError as exc:
        message = str(exc)

        if isinstance(exc, (CBSCapacityError, CBSDeadlineDependencyError,
                            CBSSolverLimitationError)):
            diagnostics = dict(exc.details)

            # Preserve the original client traffic class.
            if exc.solver_class is not None:
                client_class = next(
                    (
                        client
                        for client, solver in (class_mapping or {}).items()
                        if solver == exc.solver_class
                    ),
                    None,
                )

                if client_class is not None:
                    diagnostics["clientTrafficClass"] = client_class

            # Preserve the solver rejection and continue KPI collection.
            if isinstance(exc, CBSSolverLimitationError):
                result = {"solverLimitation": diagnostics, "limitationCode": exc.code}
            else:
                rejection_key = (
                    "capacityRejection" if isinstance(exc, CBSCapacityError)
                    else "dependencyRejection"
                )
                result = {rejection_key: diagnostics}

        else:
            # Keep other optimization failures unchanged.
            raise CBSWorkflowError(
                status_code=400,
                detail={
                    "code": "OPTIMIZATION_FAILED",
                    "message": message,
                },
            ) from exc
    
    execution_time = algorithm_finished_at - start_time
    result.setdefault("kpis", {})["executionTimeMs"] = execution_time * 1000
    return result


def attach_workflow_timings(response, timings, resource_measurement):
    """Attach measured timing and resource KPIs, excluding lock wait."""
    measured_resources = resource_measurement.finish()
    finished_at = time.perf_counter()
    started_at = timings["started_at"]
    algorithm_started_at = timings.get("algorithm_started_at")
    post_started_at = timings["post_started_at"]
    pre_finished_at = (algorithm_started_at if algorithm_started_at is not None
                       else post_started_at)
    kpis = response.setdefault("kpis", {})
    kpis.update(measured_resources)
    kpis.update({
        "preOptimizationTimeMs": (pre_finished_at - started_at) * 1000,
        "postOptimizationTimeMs": (finished_at - post_started_at) * 1000,
        "executionTimeMs": (finished_at - started_at) * 1000,
    })
    if algorithm_started_at is not None:
        kpis["algorithmExecutionTimeMs"] = (post_started_at - algorithm_started_at) * 1000
    return response


def optimize(payload: dict):
    with optimization_lock:
        timings = {"started_at": time.perf_counter()}
        resource_measurement = ResourceMeasurement()
        try:
            usecase = build_usecase_from_payload(payload)
            # Experimental single-output-port analysis, OFF by default.
            # Set only for isolated TC2-TC4 runs, e.g. SW1/P5.
            benchmark_port = os.environ.get("CBS_BENCHMARK_EGRESS_PORT", "").strip()
            if benchmark_port:
                parts = benchmark_port.split("/")
                if len(parts) != 2 or not all(parts):
                    raise ValueError(
                        "CBS_BENCHMARK_EGRESS_PORT must be NODE/PORT"
                    )
                usecase.cbs_benchmark_output_port = tuple(parts)
        except (KeyError, ValueError, TypeError, IndexError) as exc:
            raise CBSWorkflowError(
                status_code=422,
                detail={
                    "code": "INVALID_SCENARIO",
                    "message": str(exc)
                }
            ) from exc

        # Resolve routing only inside the CBS adapter;
        # Fixed/preserve paths remain unchanged. For optimize with no path,
        # populate the internal Usecase with one directed bridge route.
        try:
            generated_routes = prepare_cbs_routes(payload, usecase, optimizer)
        except CBSRoutePreparationError as exc:
            raise CBSWorkflowError(
                status_code=422,
                detail={"code": "CBS_ROUTE_PREPARATION_FAILED", "message": str(exc)},
            ) from exc

        # Reject hardware-inapplicable or infeasible CBS requests before numerical work.
        try:
            incomplete_checks = validate_cbs_request(payload, usecase, optimizer)
        except CBSDeadlineInfeasibleError as exc:
            # Return proven infeasibility without running the solver.
            timings["post_started_at"] = time.perf_counter()
            response = add_incomplete_deadline_diagnostics(
                build_deadline_infeasible_response(payload, exc.violations),
                exc.incomplete_checks,
            )
            return attach_workflow_timings(response, timings, resource_measurement)

        except CBSPhysicalCapacityError as exc:
            # Return proven physical overload without running the solver.
            timings["post_started_at"] = time.perf_counter()
            response = add_incomplete_deadline_diagnostics(
                build_capacity_no_solution_response(
                    payload, proven=True,
                    details={"capacityViolations": exc.violations},
                ),
                getattr(exc, "incomplete_checks", []),
            )
            return attach_workflow_timings(response, timings, resource_measurement)

        except (CBSResponseConversionError, ValueError, KeyError, TypeError, IndexError) as exc:
            raise CBSWorkflowError(
                status_code=422,
                detail={
                    "code": "CBS_PRECHECK_FAILED",
                    "message": str(exc),
                },
            ) from exc

        # Keep standardized request/client IDs intact. Only the internal
        # Usecase receives Zhao's M1..M7 labels; ambiguous mappings fail closed.
        try:
            mapping = prepare_cbs_solver_usecase(payload, usecase, optimizer)
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            raise CBSWorkflowError(
                status_code=422,
                detail={"code": "CBS_CLASS_TRANSLATION_FAILED", "message": str(exc)},
            ) from exc

        # Numerical optimization only; preparation and validation are excluded.
        result = execute_optimization(usecase, mapping, timings=timings)

        # Report reservation failure without claiming proven infeasibility.
        if "capacityRejection" in result:
            response = add_incomplete_deadline_diagnostics(
                build_capacity_no_solution_response(
                    payload, proven=False,
                    details={"reservationFailure": result["capacityRejection"]},
                    kpis=result["kpis"],
                ),
                incomplete_checks,
            )
            return attach_workflow_timings(response, timings, resource_measurement)

        # Report a recognized solver limitation without claiming infeasibility.
        if "solverLimitation" in result:
            response = add_incomplete_deadline_diagnostics(
                build_solver_limitation_response(
                    payload, code=result["limitationCode"],
                    details=result["solverLimitation"], kpis=result["kpis"],
                ),
                incomplete_checks,
            )
            return attach_workflow_timings(response, timings, resource_measurement)

        # Report unresolved deadline dependencies without claiming infeasibility.
        if "dependencyRejection" in result:
            response = add_incomplete_deadline_diagnostics(
                build_dependency_no_solution_response(
                    payload,
                    details=result["dependencyRejection"],
                    kpis=result["kpis"],
                ),
                incomplete_checks,
            )
            return attach_workflow_timings(response, timings, resource_measurement)

        # generated routes are included in changes field of the optimization response.
        # using these changes is the responsibility of the consumer.
        try:
            # Restore client class IDs before the existing response adapter
            # validates each portClassGroups.srClass against the input request.
            result = restore_client_classes_in_cbs_result(result, mapping)
            prepared = validate_generated_result(payload, result)
            response = add_incomplete_deadline_diagnostics(
                build_cbs_response_v13(
                    payload, result, prepared=prepared, generated_routes=generated_routes,
                ),
                incomplete_checks,
            )
            return attach_workflow_timings(response, timings, resource_measurement)
        except (CBSResponseConversionError, ValueError) as exc:
            raise CBSWorkflowError(
                status_code=422,
                detail={"code": "CBS_RESPONSE_MAPPING_FAILED", "message": str(exc)},
            ) from exc
