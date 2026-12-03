"""Keep the Linux rehearsal build separate from release publication."""

import unittest
from pathlib import Path


class LinuxQaRehearsalContractTest(unittest.TestCase):
    def test_candidate_job_is_branch_only_read_only_and_artifact_only(self):
        root = Path(__file__).resolve().parents[2]
        workflow = (root / ".github/workflows/qa-linux-host-preflight.yml").read_text(
            encoding="utf-8"
        )
        candidate = workflow.split("\n  candidate:\n", 1)[1].split("\n  installed:", 1)[0]
        self.assertIn("  contents: read\n", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertIn('[[ "$GITHUB_REF_TYPE" == branch ]]', candidate)
        self.assertIn('test "$(git rev-parse HEAD)" = "$GITHUB_SHA"', candidate)
        self.assertIn('test "$(git -C qa-private rev-parse HEAD)" = "$QA_COMMIT"', candidate)
        self.assertEqual(candidate.count("persist-credentials: false"), 2)
        self.assertIn("DEB_ARCHITECTURE: amd64", candidate)
        self.assertIn("uv python install 3.13", candidate)
        self.assertIn("uv python find --managed-python 3.13", candidate)
        self.assertIn("ORCHESTRATOR_VENV_PYTHON=", candidate)
        self.assertIn("bash scripts/build_deb.sh", candidate)
        self.assertNotIn("--skip-build", candidate)
        self.assertIn("linux_candidate_handoff.py create", candidate)
        self.assertIn('--run-id "$GITHUB_RUN_ID" --attempt "$GITHUB_RUN_ATTEMPT"', candidate)
        self.assertIn('--source-commit "$GITHUB_SHA"', candidate)
        self.assertIn("path: ${{ runner.temp }}/linux-qa-candidate/", candidate)
        for forbidden in (
            "gh release",
            "qa-completed",
            "dispatches",
            "SNAPCRAFT_STORE_CREDENTIALS",
            "contents: write",
        ):
            self.assertNotIn(forbidden, candidate)

    def test_host_probe_remains_default_and_build_is_opt_in(self):
        root = Path(__file__).resolve().parents[2]
        workflow = (root / ".github/workflows/qa-linux-host-preflight.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("build_candidate:\n", workflow)
        self.assertIn(
            "default: false", workflow.split("build_candidate:\n", 1)[1].split("build_name:", 1)[0]
        )
        self.assertIn("if: ${{ !inputs.build_candidate && !inputs.installed_rehearsal }}", workflow)
        self.assertIn("if: ${{ inputs.build_candidate && !inputs.installed_rehearsal }}", workflow)
        self.assertIn("probe_linux_host.sh", workflow)

    def test_installed_rehearsal_verifies_candidate_before_running_one_case(self):
        root = Path(__file__).resolve().parents[2]
        workflow = (root / ".github/workflows/qa-linux-host-preflight.yml").read_text(
            encoding="utf-8"
        )
        installed = workflow.split("\n  installed:\n", 1)[1]
        self.assertIn("if: ${{ inputs.installed_rehearsal && !inputs.build_candidate }}", installed)
        self.assertIn("actions: read", installed)
        self.assertIn("linux_candidate_handoff.py", installed)
        self.assertIn('--expected-sha256 "$CANDIDATE_SHA"', installed)
        self.assertIn('--variant "$QA_VARIANT" --case "$QA_CASE"', installed)
        self.assertLess(
            installed.index("linux_candidate_handoff.py"),
            installed.index("run_linux_full_matrix.sh"),
        )
        for forbidden in ("contents: write", "gh release", "dispatches"):
            self.assertNotIn(forbidden, installed)
