"""Statically check the ordering of CBS service processing steps.

Inspects oaas.py and cbs_service.py using Python's AST; does not start a service,
invoke the Manager, or establish HTTP or numerical integration.
"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TestCBSServiceWiring(unittest.TestCase):
    def test_precheck_translate_solve_restore_response_order(self):
        # Inspect the actual function AST rather than inferring call ordering
        # from a handcrafted mock service implementation.
        src = (ROOT / "oaas.py").read_text(encoding="utf-8")
        cls = ast.parse(src)
        fn = next(f for f in cls.body if isinstance(f, ast.FunctionDef) and f.name == "optimize")
        positions_by_name = {
            n.func.id: n.lineno
            for n in ast.walk(fn)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        }
        expected = ["build_usecase_from_payload", "prepare_cbs_routes", "validate_cbs_request", "prepare_cbs_solver_usecase", "execute_optimization", "restore_client_classes_in_cbs_result", "validate_generated_result", "build_cbs_response_v13"]
        positions = [positions_by_name[name] for name in expected]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('mapping = prepare_cbs_solver_usecase(payload, usecase, optimizer)', src)
        self.assertIn('result = restore_client_classes_in_cbs_result(result, mapping)', src)

    def test_solver_measurement_remains_inside_execution_helper(self):
        src = (ROOT / "oaas.py").read_text(encoding="utf-8")
        module = ast.parse(src)
        fn = next(f for f in module.body if isinstance(f, ast.FunctionDef)
                  and f.name == "execute_optimization")
        calls = sorted(
            (n.lineno, ast.unparse(n.func))
            for n in ast.walk(fn) if isinstance(n, ast.Call)
        )
        timers = [line for line, name in calls if name == "time.perf_counter"]
        solver = [line for line, name in calls if name == "optimizer.optimize"]
        self.assertEqual(len(timers), 2)
        self.assertEqual(len(solver), 1)
        self.assertLess(timers[0], solver[0])
        self.assertLess(solver[0], timers[1])

    def test_http_handler_delegates_to_workflow(self):
        module = ast.parse((ROOT / "cbs_service.py").read_text(encoding="utf-8"))
        fn = next(f for f in module.body if isinstance(f, ast.FunctionDef)
                  and f.name == "optimize")
        calls = {n.func.id for n in ast.walk(fn)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        self.assertEqual(calls, {"run_optimization", "HTTPException"})


if __name__ == "__main__":
    unittest.main()
