"""Reconciling a PostgreSQL restore interrupted by a crash.

The atomic stage/publish flow keeps new restores consistent, but a target
created by an older build -- or any database left present without a registry
row -- still blocks its name. Inspect reports the exact state; adopt and
drop act only on names they just verified, and never on another project's
or a system database.
"""

import json
import unittest
from unittest.mock import patch

import engine
from orchestrator.postgres_runtime_parts import backup_operations as _backup_operations
from tests.postgres_workflow_test import _FakeOutput, _FakeSession


def _settings(**overrides):
    settings = {
        "project_slug": "shop",
        "superuser_password": "test-superuser-password",
        "database_name": "orders",
    }
    settings.update(overrides)
    return settings


def _payload(settings, *, dry_run=False):
    return json.dumps(
        {
            "action": "run_workflow",
            "workflow_id": "postgres",
            "operation_id": "restore_reconcile",
            "connection": {
                "ip": "198.51.100.8",
                "port": 22,
                "username": "ubuntu",
                "password": "secret",
            },
            "params": {"dry_run": dry_run, "settings": settings},
        }
    )


class _QueryRouter:
    """Routes psql text at canned outputs and records every statement."""

    def __init__(self, routes):
        self.routes = list(routes)
        self.statements = []

    def __call__(self, _ctx, _session, _config, sql, **_kwargs):
        sql_text = str(sql)
        self.statements.append(sql_text)
        for marker, output in self.routes:
            if marker in sql_text:
                if isinstance(output, tuple):
                    return output
                return True, output
        raise AssertionError(f"unexpected SQL: {sql_text[:120]}")


def _exists_output(present):
    return _FakeOutput(stdout_lines=["1"] if present else [])


def _registry_output(slugs):
    return _FakeOutput(stdout_lines=list(slugs))


class TestRestoreReconcile(unittest.TestCase):
    def _run(
        self,
        router,
        settings,
        *,
        dry_run=False,
        drop_calls=None,
        drop_fails=False,
        ensure_error=None,
    ):
        session = _FakeSession(object())
        routes = [
            ("CREATE SCHEMA", _FakeOutput(stdout_lines=[])),
            ("left(datname, 3)", _FakeOutput(stdout_lines=[])),
            ("FROM pg_roles", _FakeOutput(stdout_lines=[])),
            *router.routes,
        ]
        router.routes[:] = routes
        real_ensure = _backup_operations._ensure_postgres_project_registry
        with (
            patch("engine._open_runtime_session") as mock_open,
            patch(
                "orchestrator.postgres_runtime_parts.backup_operations"
                "._run_postgres_psql_query_impl"
            ) as mock_query,
            patch(
                "orchestrator.postgres_runtime_parts.project_registry._run_postgres_psql_query_impl"
            ) as mock_registry_query,
            patch(
                "orchestrator.postgres_runtime_parts.backup_operations"
                "._postgres_force_drop_database"
            ) as mock_drop,
            patch(
                "orchestrator.postgres_runtime_parts.backup_operations"
                "._ensure_postgres_project_registry"
            ) as mock_ensure,
        ):
            mock_open.return_value = {"ok": True, "session": session}
            mock_query.side_effect = router
            mock_registry_query.side_effect = router
            if ensure_error is not None:
                mock_ensure.return_value = ensure_error
            else:
                mock_ensure.side_effect = real_ensure
            if drop_calls is not None:

                def _drop(*args, **kwargs):
                    drop_calls.append((args, kwargs))
                    if drop_fails:
                        return False, _FakeOutput(stderr_lines=["drop failed"])
                    return True, _FakeOutput(stdout_lines=[])

                mock_drop.side_effect = _drop
            else:
                mock_drop.side_effect = AssertionError("drop must not run")
            return json.loads(engine.handle_request(_payload(settings, dry_run=dry_run)))

    def test_inspect_absent_database_reports_no_residue(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(False)),
                (
                    "FROM deploydash.managed_databases",
                    _registry_output([]),
                ),
            ]
        )

        result = self._run(router, _settings())

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["operation_id"], "restore_reconcile")
        self.assertEqual(result["verdict"], "no_residue")
        self.assertEqual(result["database"], "orders")
        self.assertEqual(result["database_name"], "dd_shop_orders")

    def test_inspect_registered_database_reports_registered(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "FROM deploydash.managed_databases",
                    _registry_output(["shop"]),
                ),
            ]
        )

        result = self._run(router, _settings())

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["verdict"], "registered")

    def test_inspect_unregistered_database_reports_orphaned(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "FROM deploydash.managed_databases",
                    _registry_output([]),
                ),
            ]
        )

        result = self._run(router, _settings())

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["verdict"], "orphaned")

    def test_inspect_other_project_database_is_owned_elsewhere(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "FROM deploydash.managed_databases",
                    _registry_output(["other"]),
                ),
            ]
        )

        result = self._run(router, _settings())

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["verdict"], "owned_elsewhere")

    def test_adopt_registers_an_orphan(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "SELECT project_slug FROM deploydash.managed_databases",
                    _registry_output([]),
                ),
                (
                    "INSERT INTO deploydash.managed_databases",
                    _FakeOutput(stdout_lines=["INSERT 0 1"]),
                ),
            ]
        )

        result = self._run(router, _settings(reconcile_action="adopt"))

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["verdict"], "adopted")
        self.assertTrue(
            any("INSERT INTO deploydash.managed_databases" in s for s in router.statements)
        )

    def test_adopt_is_idempotent_when_already_registered(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "FROM deploydash.managed_databases",
                    _registry_output(["shop"]),
                ),
            ]
        )

        result = self._run(router, _settings(reconcile_action="adopt"))

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["verdict"], "already_adopted")
        self.assertFalse(
            any("INSERT INTO" in s for s in router.statements),
            "no write runs when the database is already registered",
        )

    def test_adopt_absent_database_is_rejected(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(False)),
                (
                    "FROM deploydash.managed_databases",
                    _registry_output([]),
                ),
            ]
        )

        result = self._run(router, _settings(reconcile_action="adopt"))

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_VALIDATION_ERROR")
        self.assertFalse(any("INSERT INTO" in s for s in router.statements))

    def test_adopt_refuses_another_projects_database(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "FROM deploydash.managed_databases",
                    _registry_output(["other"]),
                ),
            ]
        )

        result = self._run(router, _settings(reconcile_action="adopt"))

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_VALIDATION_ERROR")
        self.assertFalse(any("INSERT INTO" in s for s in router.statements))

    def test_drop_removes_an_orphan(self):
        drop_calls = []
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "SELECT project_slug FROM deploydash.managed_databases",
                    _registry_output([]),
                ),
                (
                    "DELETE FROM deploydash.managed_databases",
                    _FakeOutput(stdout_lines=["DELETE 0"]),
                ),
            ]
        )

        result = self._run(router, _settings(reconcile_action="drop"), drop_calls=drop_calls)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["verdict"], "dropped")
        self.assertEqual(len(drop_calls), 1)
        self.assertTrue(
            any("DELETE FROM deploydash.managed_databases" in s for s in router.statements)
        )

    def test_drop_is_idempotent_when_already_gone(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(False)),
                (
                    "FROM deploydash.managed_databases",
                    _registry_output([]),
                ),
            ]
        )

        result = self._run(router, _settings(reconcile_action="drop"))

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["verdict"], "already_gone")

    def test_drop_refuses_a_registered_database(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "FROM deploydash.managed_databases",
                    _registry_output(["shop"]),
                ),
            ]
        )

        result = self._run(router, _settings(reconcile_action="drop"))

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_VALIDATION_ERROR")

    def test_dry_run_inspects_without_acting(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "FROM deploydash.managed_databases",
                    _registry_output([]),
                ),
            ]
        )

        result = self._run(router, _settings(reconcile_action="drop"), dry_run=True)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["verdict"], "orphaned")
        self.assertTrue(result["dry_run"])
        self.assertFalse(any("DELETE FROM" in s or "INSERT INTO" in s for s in router.statements))

    def test_missing_database_name_is_rejected(self):
        settings = _settings()
        del settings["database_name"]
        router = _QueryRouter([])

        result = self._run(router, settings)

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_VALIDATION_ERROR")

    def test_prefixed_database_name_is_rejected(self):
        router = _QueryRouter([])

        result = self._run(router, _settings(database_name="dd_shop_orders"))

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_VALIDATION_ERROR")

    def test_blank_database_name_is_rejected_by_the_handler(self):
        router = _QueryRouter([])

        result = self._run(router, _settings(database_name="   "))

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_VALIDATION_ERROR")
        self.assertEqual(result["msg"], "settings.database_name is required.")

    def test_registry_failure_is_returned_verbatim(self):
        router = _QueryRouter([])
        registry_error = {
            "status": "error",
            "code": "ENGINE_RUNTIME_ERROR",
            "msg": "registry unavailable",
        }

        result = self._run(router, _settings(), ensure_error=registry_error)

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["msg"], "registry unavailable")

    def test_existence_check_failure_reports_runtime_error(self):
        router = _QueryRouter(
            [("FROM pg_database", (False, _FakeOutput(stderr_lines=["boom"])))],
        )

        result = self._run(router, _settings())

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_RUNTIME_ERROR")
        self.assertEqual(
            result["msg"],
            "Could not inspect the restore target database.",
        )

    def test_ownership_check_failure_reports_runtime_error(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "FROM deploydash.managed_databases",
                    (False, _FakeOutput(stderr_lines=["boom"])),
                ),
            ]
        )

        result = self._run(router, _settings())

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_RUNTIME_ERROR")
        self.assertEqual(
            result["msg"],
            "Could not inspect restore target ownership.",
        )

    def test_adopt_failure_reports_runtime_error(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "SELECT project_slug FROM deploydash.managed_databases",
                    _registry_output([]),
                ),
                (
                    "INSERT INTO deploydash.managed_databases",
                    (False, _FakeOutput(stderr_lines=["boom"])),
                ),
            ]
        )

        result = self._run(router, _settings(reconcile_action="adopt"))

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_RUNTIME_ERROR")
        self.assertEqual(
            result["msg"],
            "Could not register the orphaned database.",
        )

    def test_drop_failure_reports_runtime_error(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "SELECT project_slug FROM deploydash.managed_databases",
                    _registry_output([]),
                ),
            ]
        )

        result = self._run(
            router,
            _settings(reconcile_action="drop"),
            drop_calls=[],
            drop_fails=True,
        )

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_RUNTIME_ERROR")
        self.assertEqual(
            result["msg"],
            "Could not drop the orphaned database.",
        )

    def test_unregister_failure_reports_runtime_error(self):
        router = _QueryRouter(
            [
                ("FROM pg_database", _exists_output(True)),
                (
                    "SELECT project_slug FROM deploydash.managed_databases",
                    _registry_output([]),
                ),
                (
                    "DELETE FROM deploydash.managed_databases",
                    (False, _FakeOutput(stderr_lines=["boom"])),
                ),
            ]
        )

        result = self._run(
            router,
            _settings(reconcile_action="drop"),
            drop_calls=[],
        )

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_RUNTIME_ERROR")
        self.assertEqual(
            result["msg"],
            "Could not unregister the dropped database.",
        )


if __name__ == "__main__":
    unittest.main()
