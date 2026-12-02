"""Reconciling an app release interrupted by a desktop crash.

A deploy that dies mid-flight leaves server-side residue: a `candidate`
manifest entry, a running candidate container, and -- past cutover -- a
Caddy route the manifest never promoted. Reconcile converges each shape to
a terminal state, or reports uncertainty without acting.
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from engine import handle_request
from orchestrator.app_release_runtime import release_entry_from_config
from orchestrator.app_runtime_parts import release_lifecycle as engine_app_ops
from tests.app_release_support import (
    AppReleaseFlowTestCase,
    append_or_replace_release,
    copy,
    empty_release_manifest,
)


def _ok_output(stdout_lines=None):
    return {
        "ok": True,
        "details": None,
        "output": SimpleNamespace(stdout_lines=list(stdout_lines or [])),
    }


class TestReleaseReconcile(AppReleaseFlowTestCase):
    def _manifest_with_candidate(self):
        manifest, previous_live = self._live_manifest()
        candidate = self._candidate_entry()
        manifest = append_or_replace_release(manifest, candidate)
        return manifest, previous_live, candidate

    def _candidate_entry(self):
        release_id = "20260531t130000z-112233445566"
        entry = release_entry_from_config(
            self.app_config,
            release_id=release_id,
            commit_sha="1122334455667788",
            status="candidate",
            deployment_kind="deploy",
            image_name=self.app_config.release_image_name(release_id),
        )
        entry["created_at"] = "2026-05-31T13:00:00Z"
        return entry

    def _run_reconcile(
        self,
        *,
        manifest,
        route_target="__unset__",
        route_error=None,
        dry_run=False,
        probe_ok=True,
    ):
        manifest_writes = []
        removed = []
        restored_routes = []
        probes = []

        def fake_write_manifest(host, app_config, payload):
            manifest_writes.append(copy.deepcopy(payload))

        def fake_remove(ctx, session, **kwargs):
            removed.append(kwargs)
            return {"ok": True}

        def fake_restore(ctx, session, app_config, **kwargs):
            restored_routes.append(kwargs)
            if route_error is not None:
                return {
                    "ok": False,
                    "action": "failed",
                    "details": route_error,
                }
            return {"ok": True, "action": "restored"}

        def fake_probe(ctx, session, app_config, **kwargs):
            probes.append(kwargs)
            return {"ok": probe_ok, "path": "/up"}

        def fake_read_route(ctx, session, app_config, **kwargs):
            if route_target == "__unset__":
                raise AssertionError("route must not be read on this path")
            return route_target, None, False

        patches = [
            patch.object(
                engine_app_ops,
                "_load_release_manifest",
                return_value=manifest,
            ),
            patch.object(
                engine_app_ops,
                "_read_caddy_route_target",
                side_effect=fake_read_route,
            ),
            patch.object(
                engine_app_ops,
                "_write_release_manifest",
                side_effect=fake_write_manifest,
            ),
            patch.object(
                engine_app_ops,
                "_remove_release_runtime",
                side_effect=fake_remove,
            ),
            patch.object(
                engine_app_ops,
                "_restore_or_remove_caddy_route",
                side_effect=fake_restore,
            ),
            patch.object(
                engine_app_ops,
                "_probe_routed_release",
                side_effect=fake_probe,
            ),
        ]
        for entered in patches:
            entered.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(patches)])
        result = engine_app_ops._execute_release_reconcile(
            self.ctx,
            session=self.session,
            app_config=self.app_config,
            dry_run=dry_run,
        )
        return result, {
            "manifest_writes": manifest_writes,
            "removed": removed,
            "restored_routes": restored_routes,
            "probes": probes,
        }

    def test_clean_manifest_reconciles_to_nothing(self):
        manifest, _previous_live = self._live_manifest()

        result, observed = self._run_reconcile(manifest=manifest)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["operation_id"], "reconcile")
        self.assertEqual(result["disposition"], "clean")
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["actions_taken"], [])
        self.assertEqual(observed["manifest_writes"], [])
        self.assertEqual(observed["removed"], [])
        self.assertEqual(observed["restored_routes"], [])

    def test_pre_cutover_candidate_fails_and_is_removed(self):
        manifest, previous_live, candidate = self._manifest_with_candidate()
        previous_upstream = self.app_config.release_upstream_name(previous_live["release_id"])

        result, observed = self._run_reconcile(
            manifest=manifest,
            route_target=previous_upstream,
        )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["disposition"], "recovered_pre_cutover")
        self.assertEqual(result["candidates"], [candidate["release_id"]])
        self.assertEqual(observed["restored_routes"], [])
        self.assertEqual(len(observed["removed"]), 1)
        self.assertEqual(
            observed["removed"][0]["web_container_name"],
            self.app_config.release_container_name(candidate["release_id"]),
        )
        (written,) = observed["manifest_writes"]
        failed = next(
            entry for entry in written["releases"] if entry["release_id"] == candidate["release_id"]
        )
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["rollback_reason"], "interrupted_before_cutover")
        live = next(
            entry
            for entry in written["releases"]
            if entry["release_id"] == previous_live["release_id"]
        )
        self.assertEqual(live["status"], "live")

    def test_post_cutover_candidate_restores_previous_route(self):
        manifest, previous_live, candidate = self._manifest_with_candidate()
        candidate_upstream = self.app_config.release_upstream_name(candidate["release_id"])
        previous_upstream = self.app_config.release_upstream_name(previous_live["release_id"])

        result, observed = self._run_reconcile(
            manifest=manifest,
            route_target=candidate_upstream,
        )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["disposition"], "recovered_post_cutover")
        self.assertEqual(len(observed["restored_routes"]), 1)
        self.assertEqual(
            observed["restored_routes"][0]["previous_route_target"],
            previous_upstream,
        )
        self.assertEqual(len(observed["probes"]), 1)
        self.assertTrue(result["route_verified"])
        self.assertEqual(len(observed["removed"]), 1)
        (written,) = observed["manifest_writes"]
        failed = next(
            entry for entry in written["releases"] if entry["release_id"] == candidate["release_id"]
        )
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["rollback_reason"], "interrupted_after_cutover")

    def test_post_cutover_route_restore_failure_keeps_candidate_serving(self):
        manifest, _previous_live, candidate = self._manifest_with_candidate()
        candidate_upstream = self.app_config.release_upstream_name(candidate["release_id"])

        result, observed = self._run_reconcile(
            manifest=manifest,
            route_target=candidate_upstream,
            route_error="caddy reload refused",
        )

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_RUNTIME_ERROR")
        self.assertEqual(observed["removed"], [])
        self.assertEqual(observed["manifest_writes"], [])

    def test_sole_candidate_without_route_fails_and_is_removed(self):
        candidate = self._candidate_entry()
        manifest = append_or_replace_release(empty_release_manifest(), candidate)

        result, observed = self._run_reconcile(
            manifest=manifest,
            route_target=None,
        )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["disposition"], "recovered_pre_cutover")
        self.assertEqual(len(observed["removed"]), 1)
        (written,) = observed["manifest_writes"]
        failed = next(
            entry for entry in written["releases"] if entry["release_id"] == candidate["release_id"]
        )
        self.assertEqual(failed["status"], "failed")

    def test_sole_serving_candidate_is_promoted_to_live(self):
        candidate = self._candidate_entry()
        manifest = append_or_replace_release(empty_release_manifest(), candidate)
        candidate_upstream = self.app_config.release_upstream_name(candidate["release_id"])

        result, observed = self._run_reconcile(
            manifest=manifest,
            route_target=candidate_upstream,
            probe_ok=True,
        )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["disposition"], "promoted_sole_candidate")
        self.assertTrue(result["route_verified"])
        self.assertEqual(observed["removed"], [])
        (written,) = observed["manifest_writes"]
        live = next(
            entry for entry in written["releases"] if entry["release_id"] == candidate["release_id"]
        )
        self.assertEqual(live["status"], "live")

    def test_sole_candidate_serving_nothing_is_uncertain(self):
        candidate = self._candidate_entry()
        manifest = append_or_replace_release(empty_release_manifest(), candidate)
        candidate_upstream = self.app_config.release_upstream_name(candidate["release_id"])

        result, observed = self._run_reconcile(
            manifest=manifest,
            route_target=candidate_upstream,
            probe_ok=False,
        )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["disposition"], "uncertain")
        self.assertIn("uncertain_reason", result)
        self.assertEqual(observed["removed"], [])
        self.assertEqual(observed["manifest_writes"], [])
        self.assertEqual(observed["restored_routes"], [])

    def test_unknown_route_target_is_uncertain(self):
        manifest, _previous_live, _candidate = self._manifest_with_candidate()

        result, observed = self._run_reconcile(
            manifest=manifest,
            route_target="someone-elses-container",
        )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["disposition"], "uncertain")
        self.assertEqual(observed["removed"], [])
        self.assertEqual(observed["manifest_writes"], [])
        self.assertEqual(observed["restored_routes"], [])

    def test_dry_run_reports_without_acting(self):
        manifest, _previous_live, candidate = self._manifest_with_candidate()
        candidate_upstream = self.app_config.release_upstream_name(candidate["release_id"])

        result, observed = self._run_reconcile(
            manifest=manifest,
            route_target=candidate_upstream,
            dry_run=True,
        )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["disposition"], "recovered_post_cutover")
        self.assertTrue(result["dry_run"])
        self.assertNotEqual(result["planned_actions"], [])
        self.assertEqual(result["actions_taken"], [])
        self.assertEqual(observed["removed"], [])
        self.assertEqual(observed["manifest_writes"], [])
        self.assertEqual(observed["restored_routes"], [])

    def test_transient_route_read_failure_is_an_error(self):
        manifest, _previous_live, _candidate = self._manifest_with_candidate()
        with (
            patch.object(
                engine_app_ops,
                "_load_release_manifest",
                return_value=manifest,
            ),
            patch.object(
                engine_app_ops,
                "_read_caddy_route_target",
                return_value=(None, "ssh flaked", True),
            ),
        ):
            result = engine_app_ops._execute_release_reconcile(
                self.ctx,
                session=self.session,
                app_config=self.app_config,
            )

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_RUNTIME_ERROR")

    def test_unreadable_manifest_is_an_error(self):
        with patch.object(
            engine_app_ops,
            "_load_release_manifest",
            side_effect=RuntimeError("disk exploded"),
        ):
            result = engine_app_ops._execute_release_reconcile(
                self.ctx,
                session=self.session,
                app_config=self.app_config,
            )

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["code"], "ENGINE_RUNTIME_ERROR")

    def test_reconcile_dispatches_through_handle_request(self):
        manifest, previous_live, candidate = self._manifest_with_candidate()
        previous_upstream = self.app_config.release_upstream_name(previous_live["release_id"])
        manifest_path = self.app_config.release_manifest_path
        manifest_json = json.dumps(manifest)
        commands = []

        def fake_run_shell_command(command, _timeout=0, _sudo=False, **kwargs):
            commands.append(command)
            if command.startswith("cat ") and manifest_path in command:
                return True, SimpleNamespace(
                    stdout_lines=manifest_json.splitlines(), stderr_lines=[]
                )
            if "RECONCILE_ROUTE" in command:
                return True, SimpleNamespace(
                    stdout_lines=[f"RECONCILE_ROUTE={previous_upstream}"],
                    stderr_lines=[],
                )
            return True, SimpleNamespace(stdout_lines=[], stderr_lines=[])

        host = SimpleNamespace(run_shell_command=fake_run_shell_command)
        session = SimpleNamespace(host=host, close=lambda: {"disconnect_error": None})
        with patch("engine.create_runtime_session", return_value=session):
            result = json.loads(
                handle_request(
                    json.dumps(
                        {
                            "action": "run_workflow",
                            "workflow_id": "app",
                            "operation_id": "reconcile",
                            "connection": {
                                "ip": "203.0.113.10",
                                "port": 22,
                                "username": "root",
                                "password": "secret",
                            },
                            "params": {
                                "dry_run": False,
                                "settings": {
                                    "project_slug": "remix-blog",
                                    "repository_full_name": "acme/remix-blog",
                                    "primary_domain": None,
                                },
                            },
                        }
                    )
                )
            )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["operation_id"], "reconcile")
        self.assertEqual(result["disposition"], "recovered_pre_cutover")
        self.assertEqual(result["candidates"], [candidate["release_id"]])
        self.assertTrue(
            any("docker rm -f" in command for command in commands),
            "the candidate runtime is removed",
        )


if __name__ == "__main__":
    unittest.main()
