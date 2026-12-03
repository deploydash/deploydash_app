# ruff: noqa: F403, F405

import secrets

from ..engine_context import SupportsAppCommandExecution
from ._shared import *


def _normalize_exec_command(command):
    if not isinstance(command, str):
        raise AppConfigValidationError("params.command must be a non-empty string.")

    normalized = command.strip()
    if not normalized:
        raise AppConfigValidationError("params.command must be a non-empty string.")
    if len(normalized) > _APP_EXEC_MAX_COMMAND_LENGTH:
        raise AppConfigValidationError("params.command must be 2000 characters or fewer.")
    return normalized


def _normalize_exec_timeout_seconds(value):
    if value is None:
        return _APP_EXEC_DEFAULT_TIMEOUT_SECONDS
    if isinstance(value, bool):
        raise AppConfigValidationError(
            "params.timeout_seconds must be an integer between 1 and 3600."
        )
    if isinstance(value, str):
        value = value.strip()
        if not value:
            raise AppConfigValidationError(
                "params.timeout_seconds must be an integer between 1 and 3600."
            )
    try:
        normalized = int(value)
    except (TypeError, ValueError):
        raise AppConfigValidationError(
            "params.timeout_seconds must be an integer between 1 and 3600."
        ) from None
    if normalized < 1 or normalized > _APP_EXEC_MAX_TIMEOUT_SECONDS:
        raise AppConfigValidationError(
            "params.timeout_seconds must be an integer between 1 and 3600."
        )
    return normalized


def _app_exec_kill_tree_command(*, container_name, pidfile):
    """Kill the container-side command tree rooted at the recorded pid.

    Killing the host-side `docker exec` client leaves the container-side
    processes alive, so the deadline killer collects the tree from /proc
    inside the container and signals parents before children: killing a
    child first would let its parent run the next sequenced command. TERM,
    a grace period, then KILL for anything still standing. Pure /bin/sh
    plus /proc, kill, and sleep -- no image-side tooling beyond what the
    launcher already needs.
    """
    quoted_container_name = shlex.quote(container_name)
    quoted_pidfile = shlex.quote(pidfile)
    killer_inner = (
        # Collect the whole tree before signaling anything: killing a child
        # first lets its parent run the next sequenced command.
        "collect_tree() { "
        "local _root _stat _line _rest _ppid _pid; "
        "_root=$1; "
        'KILL_PIDS="$KILL_PIDS $_root"; '
        "for _stat in /proc/[0-9]*/stat; do "
        '_line=$(cat "$_stat" 2>/dev/null) || continue; '
        "_rest=${_line##*)}; "
        "_rest=${_rest# }; "
        "_rest=${_rest#* }; "
        "_ppid=${_rest%% *}; "
        'if [ "$_ppid" = "$_root" ]; then '
        "_pid=${_stat#/proc/}; _pid=${_pid%/stat}; "
        'collect_tree "$_pid"; '
        "fi; "
        "done; "
        "}; "
        f"APP_EXEC_PID=$(cat {quoted_pidfile} 2>/dev/null); "
        'if [ -n "$APP_EXEC_PID" ]; then '
        'KILL_PIDS=""; collect_tree "$APP_EXEC_PID"; '
        'for _p in $KILL_PIDS; do kill -TERM "$_p" 2>/dev/null; done; '
        f"sleep {_APP_EXEC_TREE_KILL_GRACE_SECONDS}; "
        "for _p in $KILL_PIDS; do "
        'if kill -0 "$_p" 2>/dev/null; then kill -KILL "$_p" 2>/dev/null; fi; '
        "done; "
        "fi; "
        f"rm -f {quoted_pidfile}"
    )
    return f"docker exec {quoted_container_name} /bin/sh -c {shlex.quote(killer_inner)}"


def _app_exec_shell_command(app_config, command, *, container_name=None, timeout_seconds):
    resolved_container_name = (
        container_name
        if isinstance(container_name, str) and container_name.strip()
        else app_config.container_name
    )
    quoted_container_name = shlex.quote(resolved_container_name)
    normalized_command = command if isinstance(command, str) else ""
    runtime_path_bootstrap = (
        "APP_EXEC_RUNTIME_PATH=\"$(tr '\\0' '\\n' </proc/1/environ | "
        "sed -n 's/^PATH=//p')\"; "
        'if [ -n "${APP_EXEC_RUNTIME_PATH}" ]; then '
        'export PATH="${APP_EXEC_RUNTIME_PATH}"; '
        "fi; "
    )
    quoted_command = shlex.quote(runtime_path_bootstrap + normalized_command)
    pidfile = f"/tmp/deploydash-app-exec-{secrets.token_hex(4)}.pid"
    quoted_pidfile = shlex.quote(pidfile)
    launcher_inner = (
        f"echo $$ > {quoted_pidfile}; "
        f"/bin/sh -lc {quoted_command}; "
        f"APP_EXEC_RC=$?; rm -f {quoted_pidfile}; exit $APP_EXEC_RC"
    )
    kill_command = _app_exec_kill_tree_command(
        container_name=resolved_container_name,
        pidfile=pidfile,
    )
    return (
        "APP_EXEC_STATUS=0; "
        f"if {container_process_running_check_shell(quoted_container_name)}; then "
        f"timeout --signal=TERM --kill-after={_APP_EXEC_CLIENT_KILL_AFTER_SECONDS}s "
        f"{int(timeout_seconds)}s "
        f"docker exec {quoted_container_name} /bin/sh -c {shlex.quote(launcher_inner)}; "
        "APP_EXEC_STATUS=$?; "
        "if [ $APP_EXEC_STATUS -eq 124 ]; then "
        f"echo {_APP_EXEC_TIMEOUT_MARKER}; "
        f"{kill_command}; "
        "fi; "
        "else "
        "echo 'App container is not running on server.' >&2; "
        "APP_EXEC_STATUS=126; "
        "fi; "
        f"echo {_APP_EXEC_EXIT_MARKER}${{APP_EXEC_STATUS}}; "
        "exit 0"
    )


def _parse_app_exec_output(output):
    stdout_lines = list(getattr(output, "stdout_lines", None) or [])
    stderr_lines = [str(line) for line in (getattr(output, "stderr_lines", None) or [])]
    filtered_stdout_lines = []
    exit_code = None
    timed_out = False

    for raw_line in stdout_lines:
        line = str(raw_line)
        stripped = line.strip()
        if stripped == _APP_EXEC_TIMEOUT_MARKER:
            timed_out = True
            continue
        if stripped.startswith(_APP_EXEC_EXIT_MARKER):
            try:
                exit_code = int(stripped[len(_APP_EXEC_EXIT_MARKER) :])
            except ValueError:
                exit_code = None
            continue
        filtered_stdout_lines.append(line)

    return exit_code, filtered_stdout_lines, stderr_lines, timed_out


def _emit_app_exec_output_lines(ctx: SupportsAppCommandExecution, emit, stdout_lines, stderr_lines):
    if emit is None:
        return

    for line in stdout_lines:
        normalized = ctx.sanitize_message(line)
        if normalized:
            ctx.emit_event(
                emit,
                "pyinfra_operation_stdout",
                normalized,
                level="info",
            )

    for line in stderr_lines:
        normalized = ctx.sanitize_message(line)
        if normalized:
            ctx.emit_event(
                emit,
                "pyinfra_operation_stderr",
                normalized,
                level="warning",
            )


def _emit_app_exec_result_event(
    ctx: SupportsAppCommandExecution,
    emit,
    *,
    command,
    terminal_status,
    exit_code=None,
    message=None,
    started_at=None,
    completed_at=None,
    duration_ms=None,
):
    if emit is None:
        return

    status_message = message or "Run one-off app command finished."
    ctx.emit_event(
        emit,
        "app_exec_result",
        status_message,
        level="info" if terminal_status == "success" else "warning",
        data={
            "command": command,
            "terminal_status": terminal_status,
            "exit_code": exit_code,
            "started_at": started_at.isoformat() if started_at else None,
            "completed_at": completed_at.isoformat() if completed_at else None,
            "duration_ms": duration_ms,
        },
    )


__all__ = tuple(name for name in globals() if not name.startswith("__"))
