#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

cd "${APP_DIR}"

TARGET_TESTS=(
  tests.addressing_test
  tests.engine_runtime_common_test
  tests.pyinfra_runtime_test
)

INCLUDE_FILES=(
  "src/orchestrator/addressing.py"
  "src/orchestrator/engine_runtime_common.py"
  "src/orchestrator/pyinfra_runtime.py"
)

INCLUDE_CSV="$(IFS=,; echo "${INCLUDE_FILES[*]}")"
COVERAGE_DIR="coverage/ssh_connect_errors"
REPORT_JSON="${COVERAGE_DIR}/coverage.json"
COVERAGE_DATA="${COVERAGE_DIR}/.coverage"

rm -rf "${COVERAGE_DIR}"
mkdir -p "${COVERAGE_DIR}"

COVERAGE_FILE="${COVERAGE_DATA}" uv run --with coverage coverage erase
COVERAGE_FILE="${COVERAGE_DATA}" uv run --with coverage coverage run --branch -m unittest "${TARGET_TESTS[@]}"
uv run --with coverage coverage json \
  --data-file="${COVERAGE_DATA}" \
  --include="${INCLUDE_CSV}" \
  -o "${REPORT_JSON}"

uv run python - <<'PY'
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd().parent / "scripts"))
from coverage_gate_symbols import (
    CoverageGateDefinitionError,
    covered_lines_in_spans,
    resolve_python_symbol_spans,
    uncovered_arcs_touching_spans,
)

report_path = Path("coverage/ssh_connect_errors/coverage.json")
if not report_path.exists():
    print(
        "coverage/ssh_connect_errors/coverage.json was not generated",
        file=sys.stderr,
    )
    sys.exit(1)

symbols_by_path = {
    "src/orchestrator/addressing.py": (
        "known_host_entry_forms",
    ),
    "src/orchestrator/engine_runtime_common.py": (
        "_friendly_connect_error_message",
        "_refresh_known_host_entry",
    ),
    "src/orchestrator/pyinfra_runtime.py": (
        "_StateEventCallback.host_connect_error",
        "_connect_all_with_true_errors",
    ),
}
branch_symbols_by_path = {
    "src/orchestrator/addressing.py": (
        "known_host_entry_forms",
    ),
    "src/orchestrator/engine_runtime_common.py": (
        "_friendly_connect_error_message",
        "_refresh_known_host_entry",
    ),
    "src/orchestrator/pyinfra_runtime.py": (
        "_StateEventCallback.host_connect_error",
        "_connect_all_with_true_errors",
    ),
}

report = json.loads(report_path.read_text())
files = report.get("files", {})
failures = []

for path, symbols in symbols_by_path.items():
    payload = files.get(path)
    if payload is None:
        failures.append(f"{path}: no coverage payload")
        continue

    executed = set(payload.get("executed_lines", []))
    missing = set(payload.get("missing_lines", []))
    executable = executed | missing
    try:
        branch_spans = resolve_python_symbol_spans(
            Path(path),
            branch_symbols_by_path[path],
        )
        lines = covered_lines_in_spans(
            Path(path),
            symbols,
            executable,
            language="python",
        )
    except CoverageGateDefinitionError as error:
        failures.append(str(error))
        continue
    checked = len(lines)
    missed_lines = sorted(lines & missing)
    covered = checked - len(missed_lines)
    covered_branches = uncovered_arcs_touching_spans(
        branch_spans,
        payload.get("executed_branches", []),
    )
    missing_branches = uncovered_arcs_touching_spans(
        branch_spans,
        payload.get("missing_branches", []),
    )

    percent = (covered / checked * 100.0) if checked else 100.0
    branch_total = len(covered_branches) + len(missing_branches)
    branch_percent = (
        len(covered_branches) / branch_total * 100.0 if branch_total else 100.0
    )
    print(
        f"{path}: ssh-connect-errors executable lines "
        f"{covered}/{checked} ({percent:.2f}%), branches "
        f"{len(covered_branches)}/{branch_total} ({branch_percent:.2f}%)"
    )
    if missed_lines:
        failures.append(f"{path}: missing ssh-connect-errors lines {missed_lines}")
    if missing_branches:
        failures.append(
            f"{path}: missing ssh-connect-errors branches {missing_branches}"
        )

if failures:
    print("\nSSH connect errors coverage gate failed:", file=sys.stderr)
    for failure in failures:
        print(f"- {failure}", file=sys.stderr)
    sys.exit(1)

print("\nSSH connect errors coverage gate passed.")
PY
