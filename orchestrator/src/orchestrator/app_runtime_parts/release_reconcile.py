"""Converge app releases left behind by an interrupted deploy.

A crash between writing the candidate entry and promotion leaves a
`candidate` manifest entry, a running candidate container, and -- past
cutover -- a Caddy route the manifest never promoted. Reconcile converges
each shape to a terminal state, or reports uncertainty without acting.
"""

# ruff: noqa: F403, F405

import shlex

from ._shared import *
from .release_lifecycle import *


def _read_caddy_route_target(ctx, session, app_config, *, emit=None):
    """Current Caddy upstream container for this project.

    Returns (target, error, retryable): target is None when no route file
    exists; error is set when the route cannot be determined, with
    retryable telling a transient read failure (worth retrying) apart
    from a deterministically unknown route (report, do not act).
    """
    quoted_snippet_path = shlex.quote(app_config.caddy_snippet_path)
    command = (
        f"if [ ! -f {quoted_snippet_path} ]; then echo RECONCILE_ROUTE=missing; "
        "else "
        "RECONCILE_LINE=$(grep -o 'reverse_proxy [^ :]*' "
        f"{quoted_snippet_path} 2>/dev/null | head -n1); "
        'if [ -n "$RECONCILE_LINE" ]; then '
        'echo "RECONCILE_ROUTE=${RECONCILE_LINE#reverse_proxy }"; '
        "else echo RECONCILE_ROUTE=unparseable; fi; "
        "fi"
    )
    result = _run_remote_command(
        ctx,
        session,
        "Read Caddy route target",
        command,
        emit=emit,
        allow_failure=True,
    )
    if not result["ok"]:
        return None, result.get("details") or "remote command failed", True
    for raw_line in getattr(result["output"], "stdout_lines", None) or []:
        line = str(raw_line).strip()
        if line == "RECONCILE_ROUTE=missing":
            return None, None, False
        if line == "RECONCILE_ROUTE=unparseable":
            return None, "route snippet has no reverse_proxy upstream", False
        if line.startswith("RECONCILE_ROUTE="):
            target = line[len("RECONCILE_ROUTE=") :].strip()
            if target:
                return target, None, False
            return None, "route target is empty", False
    return None, "route target missing from command output", True


def _execute_release_reconcile(
    ctx,
    *,
    session,
    app_config,
    emit=None,
    dry_run=False,
):
    """Converge releases left behind by an interrupted deploy.

    A crash between writing the candidate entry and promotion leaves a
    `candidate` manifest entry, a running candidate container, and --
    past cutover -- a Caddy route the manifest never promoted. Each
    candidate converges independently: unrouted ones fail and are removed,
    a routed one with a previous live release restores that route first,
    and a lone serving candidate with no previous release is promoted.
    Anything else is reported uncertain and left untouched.
    """
    try:
        manifest = _load_release_manifest(ctx, session.host, app_config)
    except Exception as exc:
        sanitize = ctx.sanitize_message or (lambda value: value)
        return ctx.error_result(
            "ENGINE_RUNTIME_ERROR",
            "Could not read the release manifest for reconciliation.",
            stage="execute_runtime_operation",
            details=sanitize(str(exc)),
        )
    ctx.emit_event(
        emit,
        "app_reconcile_started",
        "Reconciling interrupted release state.",
    )

    candidates = [
        entry
        for entry in manifest.get("releases", [])
        if isinstance(entry, dict) and entry.get("status") == "candidate"
    ]
    live_release = live_release_entry(manifest)
    live_release_id = live_release.get("release_id") if isinstance(live_release, dict) else None

    def _response(disposition, **extra):
        payload = {
            "status": "success",
            "code": "OK",
            "msg": extra.pop("msg", f"Release reconciliation {disposition}."),
            "operation_id": "reconcile",
            "project_slug": app_config.project_slug,
            "dry_run": dry_run,
            "disposition": disposition,
            "candidates": [
                entry.get("release_id")
                for entry in candidates
                if isinstance(entry.get("release_id"), str)
            ],
            **extra,
        }
        inventory = _release_inventory_response(manifest)
        payload["live_release_id"] = inventory["live_release_id"]
        payload["releases"] = inventory["releases"]
        return payload

    if not candidates:
        return _response(
            "clean",
            msg="No interrupted release to reconcile.",
            actions_taken=[],
            planned_actions=[],
            route_target=None,
            route_verified=None,
        )

    route_target, route_error, route_retryable = _read_caddy_route_target(
        ctx, session, app_config, emit=emit
    )
    if route_error is not None and route_retryable:
        return ctx.error_result(
            "ENGINE_RUNTIME_ERROR",
            "Could not read the live route for reconciliation.",
            stage="execute_runtime_operation",
            details=route_error,
        )
    if route_error is not None:
        return _response(
            "uncertain",
            msg="Could not determine the live route; leaving the candidate untouched.",
            uncertain_reason=route_error,
            actions_taken=[],
            planned_actions=[],
            route_target=None,
            route_verified=None,
        )

    severity = {
        "clean": 0,
        "recovered_pre_cutover": 1,
        "recovered_post_cutover": 2,
        "promoted_sole_candidate": 2,
        "uncertain": 3,
    }
    disposition = "clean"
    actions_taken = []
    planned_actions = []
    route_verified = None
    uncertain_reasons = []
    effective_route_target = route_target

    def _record(candidate_disposition, action):
        nonlocal disposition
        if severity[candidate_disposition] > severity[disposition]:
            disposition = candidate_disposition
        if dry_run:
            planned_actions.append(action)
        else:
            actions_taken.append(action)

    # Routed candidates first: restoring the previous route lets later
    # candidates re-evaluate against a known-good target.
    def _candidate_sort_key(entry):
        upstream = app_config.release_upstream_name(entry.get("release_id") or "")
        return 0 if upstream and upstream == effective_route_target else 1

    for candidate in sorted(candidates, key=_candidate_sort_key):
        release_id = candidate.get("release_id")
        if not isinstance(release_id, str) or not release_id.strip():
            uncertain_reasons.append("a candidate entry has no release id")
            _record("uncertain", "leave unnamed candidate untouched")
            continue
        candidate_upstream = app_config.release_upstream_name(release_id)
        candidate_container = app_config.release_container_name(release_id)
        worker_containers = _release_worker_container_names(app_config, release_id)
        routed = (
            isinstance(effective_route_target, str)
            and effective_route_target.strip() != ""
            and effective_route_target == candidate_upstream
        )

        if routed and live_release_id == release_id:
            uncertain_reasons.append(f"release {release_id} is both live and routed as a candidate")
            _record("uncertain", f"leave {release_id} untouched")
            continue

        if routed and live_release_id is None:
            probe = _probe_routed_release(ctx, session, app_config, path="/up", emit=emit)
            serving = bool(probe.get("ok"))
            route_verified = serving if route_verified is None else route_verified
            if not serving:
                uncertain_reasons.append(
                    f"release {release_id} is routed but not serving and has "
                    "no previous release to restore"
                )
                _record("uncertain", f"leave {release_id} untouched")
                continue
            action = f"promote sole serving candidate {release_id} to live"
            if not dry_run:
                manifest = set_live_release(manifest, live_release_id=release_id)
                _set_release_live_labels(
                    ctx,
                    session,
                    web_container_name=candidate_container,
                    worker_container_names=worker_containers,
                    live_value="true",
                    emit=emit,
                )
                _run_remote_command(
                    ctx,
                    session,
                    "Retag live image alias",
                    f"docker tag {shlex.quote(app_config.release_image_name(release_id))} "
                    f"{shlex.quote(app_config.image_name)}",
                    emit=emit,
                    allow_failure=True,
                )
                _write_release_manifest(session.host, app_config, manifest)
                live_release_id = release_id
            _record("promoted_sole_candidate", action)
            continue

        if routed:
            previous_upstream = _release_route_target(
                app_config,
                release_id=live_release_id,
                container_name=(live_release or {}).get("web_container_name"),
            )
            action = (
                f"restore route to {previous_upstream}, verify it, fail "
                f"{release_id} and remove its runtime"
            )
            if dry_run:
                _record("recovered_post_cutover", action)
                effective_route_target = previous_upstream
                continue
            restore = _restore_or_remove_caddy_route(
                ctx,
                session,
                app_config,
                previous_route_target=previous_upstream,
                emit=emit,
            )
            if not restore.get("ok"):
                return ctx.error_result(
                    "ENGINE_RUNTIME_ERROR",
                    "Could not restore the previous live route.",
                    stage="execute_runtime_operation",
                    details=restore.get("details") or "remote command failed",
                    extra={
                        "operation_id": "reconcile",
                        "project_slug": app_config.project_slug,
                        "release_id": release_id,
                        "route_target": effective_route_target,
                        **_route_cleanup_extra(restore),
                    },
                )
            effective_route_target = previous_upstream
            probe = _probe_routed_release(ctx, session, app_config, path="/up", emit=emit)
            route_verified = bool(probe.get("ok"))
            manifest = mark_release_failed(
                manifest,
                release_id=release_id,
                rollback_from_release_id=live_release_id,
                rollback_reason="interrupted_after_cutover",
            )
            _remove_release_runtime(
                ctx,
                session,
                web_container_name=candidate_container,
                worker_container_names=worker_containers,
                image_name=app_config.release_image_name(release_id),
                emit=emit,
                remove_image=False,
            )
            _write_release_manifest(session.host, app_config, manifest)
            _record("recovered_post_cutover", action)
            continue

        if effective_route_target is not None and (
            live_release_id is None
            or effective_route_target
            != _release_route_target(
                app_config,
                release_id=live_release_id,
                container_name=(live_release or {}).get("web_container_name"),
            )
        ):
            uncertain_reasons.append(
                f"release {release_id} is not routed but the live route "
                f"targets {effective_route_target}, which matches no known release"
            )
            _record("uncertain", f"leave {release_id} untouched")
            continue

        action = f"fail {release_id} and remove its runtime"
        if not dry_run:
            manifest = mark_release_failed(
                manifest,
                release_id=release_id,
                rollback_from_release_id=live_release_id,
                rollback_reason="interrupted_before_cutover",
            )
            _remove_release_runtime(
                ctx,
                session,
                web_container_name=candidate_container,
                worker_container_names=worker_containers,
                image_name=app_config.release_image_name(release_id),
                emit=emit,
                remove_image=False,
            )
            _write_release_manifest(session.host, app_config, manifest)
        _record("recovered_pre_cutover", action)

    ctx.emit_event(
        emit,
        "app_reconcile_completed",
        f"Release reconciliation {disposition}.",
    )
    return _response(
        disposition,
        actions_taken=actions_taken,
        planned_actions=planned_actions,
        route_target=route_target,
        route_verified=route_verified,
        **({"uncertain_reason": "; ".join(uncertain_reasons)} if uncertain_reasons else {}),
    )


__all__ = tuple(name for name in globals() if not name.startswith("__"))
