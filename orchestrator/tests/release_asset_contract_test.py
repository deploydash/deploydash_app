import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from orchestrator.release_helpers import ReleaseContractError, windows_store_artifact_names


class ReleaseAssetContractTest(unittest.TestCase):
    """Keeps website download suffixes synchronized with release outputs."""

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "requires POSIX Bash")
    def test_release_build_number_is_commit_count_at_tag(self):
        root = Path(__file__).resolve().parents[2]
        workflow = (root / ".github/workflows/release.yml").read_text()
        step = workflow.split("id: resolve\n", 1)[1].split("\n      - name:", 1)[0]
        script = textwrap.dedent(step.split("run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp) / "repo"
            repo.mkdir()
            git_env = os.environ.copy()
            git_env["GIT_CONFIG_GLOBAL"] = os.devnull
            git_env["GIT_CONFIG_SYSTEM"] = os.devnull

            def git(*args):
                subprocess.run(
                    [
                        "git",
                        "-c",
                        "user.email=release-test@example.com",
                        "-c",
                        "user.name=Release Test",
                        *args,
                    ],
                    cwd=repo,
                    check=True,
                    capture_output=True,
                    env=git_env,
                )

            git("init", "-q")
            # Mirror the helper layout so the workflow step runs the real code.
            scripts = repo / "orchestrator" / "scripts"
            scripts.mkdir(parents=True)
            shutil.copy(
                root / "orchestrator/scripts/resolve_build_metadata.py",
                scripts / "resolve_build_metadata.py",
            )
            shutil.copytree(
                root / "orchestrator/src/orchestrator",
                repo / "orchestrator/src/orchestrator",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            for index in range(3):
                (repo / f"file{index}.txt").write_text(f"{index}\n", encoding="utf-8")
                git("add", ".")
                git("commit", "-q", "-m", f"commit {index}")
            git("tag", "v1.2.0")

            for run in ("8", "9"):
                with self.subTest(run=run):
                    output = Path(temp) / f"github-output-{run}"
                    result = subprocess.run(
                        ["bash", "-e", "-c", script],
                        cwd=repo,
                        env={
                            "EVENT_NAME": "push",
                            "GITHUB_REF_TYPE": "tag",
                            "GITHUB_REF_NAME": "v1.2.0",
                            "GITHUB_RUN_NUMBER": run,
                            "GITHUB_OUTPUT": str(output),
                            "GITHUB_WORKSPACE": str(repo),
                            "GIT_CONFIG_GLOBAL": os.devnull,
                            "GIT_CONFIG_SYSTEM": os.devnull,
                            "PATH": os.environ.get("PATH", ""),
                        },
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    lines = output.read_text().splitlines()
                    self.assertIn("build_name=1.2.0", lines)
                    self.assertIn("build_number=3", lines)

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "requires POSIX Bash")
    def test_ci_dart_defines_require_both_github_oauth_inputs(self):
        root = Path(__file__).resolve().parents[2]
        action = (root / ".github/actions/ci-dart-defines/action.yml").read_text()
        script = textwrap.dedent(action.split("\n      run: |\n", 1)[1])
        client_id = "DEPLOYDASH_GITHUB_CLIENT_ID"
        client_secret = "DEPLOYDASH_GITHUB_CLIENT_SECRET"

        for label, oauth, missing in (
            ("neither supplied", {}, (client_id, client_secret)),
            ("missing client ID", {client_secret: "fixture-secret"}, (client_id,)),
            ("missing client secret", {client_id: "fixture-id"}, (client_secret,)),
            (
                "whitespace only",
                {client_id: "fixture-id", client_secret: " \t"},
                (client_secret,),
            ),
            (
                "both supplied",
                {client_id: "fixture-id", client_secret: "fixture-secret"},
                (),
            ),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as temp:
                workspace = Path(temp)
                output = workspace / "ui/config/dart-defines.ci.json"
                output.parent.mkdir(parents=True)
                github_env = workspace / "github-env"
                result = subprocess.run(
                    ["bash", "-e", "-o", "pipefail", "-c", script],
                    cwd=workspace,
                    env={
                        "GITHUB_ENV": str(github_env),
                        "GITHUB_WORKSPACE": str(workspace),
                        **oauth,
                    },
                    capture_output=True,
                    text=True,
                )
                logs = result.stdout + result.stderr
                self.assertNotIn("fixture-id", logs)
                self.assertNotIn("fixture-secret", logs)
                if missing:
                    self.assertEqual(result.returncode, 1, logs)
                    for name in missing:
                        self.assertIn(f"::error::{name} is required", logs)
                    self.assertFalse(output.exists())
                    self.assertFalse(github_env.exists())
                else:
                    self.assertEqual(result.returncode, 0, logs)
                    defines = json.loads(output.read_text())
                    self.assertEqual({name: defines[name] for name in oauth}, oauth)
                    self.assertIn("GitHub OAuth build inputs are set.", logs)
                    self.assertEqual(
                        github_env.read_text(), f"DEPLOYDASH_DART_DEFINES_FILE={output}\n"
                    )

    def test_linux_release_builds_both_architectures_with_stable_artifact_names(self):
        """The website can resolve Linux x64 and arm64 only if both are built distinctly."""
        root = Path(__file__).resolve().parents[2]
        workflow = (root / ".github/workflows/desktop-direct-builds.yml").read_text()
        build_script = (root / "ui/scripts/build_deb.sh").read_text()
        release_docs = (root / "ui/RELEASING.md").read_text()

        self.assertIn("runner: ubuntu-24.04-arm", workflow)
        self.assertIn("package_arch: amd64", workflow)
        self.assertIn("package_arch: arm64", workflow)
        self.assertIn(
            "name: deploydash-ubuntu-deb-${{ matrix.package_arch }}",
            workflow,
        )
        self.assertIn('amd64) FLUTTER_ARCH="x64"', build_script)
        self.assertIn('arm64) FLUTTER_ARCH="arm64"', build_script)
        self.assertIn("Unsupported Debian package architecture", build_script)
        self.assertIn(
            'BUNDLE_DIR="${APP_DIR}/build/linux/${FLUTTER_ARCH}/release/bundle"',
            build_script,
        )
        self.assertIn("`_amd64.deb`", release_docs)
        self.assertIn("`_arm64.deb`", release_docs)

    def test_macos_release_suffixes_stay_documented_for_the_website(self):
        """The resolver contract must change alongside either macOS filename suffix."""
        root = Path(__file__).resolve().parents[2]
        rebuild_script = (root / "ui/scripts/rebuild_macos_dmg.sh").read_text()
        release_docs = (root / "ui/RELEASING.md").read_text()

        self.assertIn('DMG_NAME="$(', rebuild_script)
        self.assertIn('"${CONTRACTS_SCRIPT}" macos-dmg-name', rebuild_script)
        self.assertIn("`-x64.dmg`", release_docs)
        self.assertIn("`-arm64.dmg`", release_docs)

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "requires POSIX Bash")
    def test_patched_macos_engine_reports_missing_build_tools_before_creating_output(self):
        root = Path(__file__).resolve().parents[2]
        script = root / "ui/scripts/build_patched_macos_flutter_engine.sh"
        with tempfile.TemporaryDirectory() as temp:
            fixture = Path(temp)
            tools = fixture / "bin"
            tools.mkdir()
            for command_name in ("dirname", "basename", "mkdir", "cat"):
                (tools / command_name).symlink_to(shutil.which(command_name))
            uname = tools / "uname"
            uname.write_text('#!/bin/sh\ncase "$1" in -s) echo Darwin ;; -m) echo arm64 ;; esac\n')
            uname.chmod(0o755)
            output = fixture / "output/FlutterMacOS"
            command = [shutil.which("bash"), str(script), str(output)]
            for missing_tool in ("Flutter", "Ninja"):
                with self.subTest(missing_tool=missing_tool):
                    if missing_tool == "Ninja":
                        flutter = tools / "flutter"
                        flutter.write_text("#!/bin/sh\nexit 0\n")
                        flutter.chmod(0o755)
                    result = subprocess.run(
                        command, env={"PATH": str(tools)}, capture_output=True, text=True
                    )
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(f"{missing_tool} is required on PATH", result.stderr)
                    self.assertFalse(output.parent.exists())

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "requires POSIX Bash")
    def test_macos_dmg_passes_release_version_without_optional_dart_defines(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as temp:
            fixture = Path(temp)
            scripts = fixture / "ui/scripts"
            scripts.mkdir(parents=True)
            (scripts / "lib").symlink_to(root / "ui/scripts/lib", target_is_directory=True)
            build_script = scripts / "build_macos_dmg.sh"
            build_script.symlink_to(root / "ui/scripts/build_macos_dmg.sh")
            tools = fixture / "bin"
            tools.mkdir()
            for name, body in (
                ("hdiutil", "exit 42"),
                ("flutter", 'printf "%s\\n" "$@"; exit 23'),
            ):
                executable = tools / name
                executable.write_text(f"#!/usr/bin/env bash\n{body}\n")
                executable.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
                "DEPLOYDASH_ORCHESTRATOR_ROOT": str(root / "orchestrator"),
                "ORCHESTRATOR_VENV_PYTHON": sys.executable,
                "DEPLOYDASH_MACOS_APP_SIGN_IDENTITY": "unused test identity",
                "DEPLOYDASH_BUILD_NAME": "1.2.0",
                "DEPLOYDASH_BUILD_NUMBER": "100008",
            }
            env.pop("DEPLOYDASH_DART_DEFINES_FILE", None)
            command = ["bash", str(build_script), "--package-only"]
            result = subprocess.run(command, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 23, result.stderr)
            self.assertIn("--build-name=1.2.0", result.stdout.splitlines())
            self.assertIn("--build-number=100008", result.stdout.splitlines())

            env["DEPLOYDASH_DART_DEFINES_FILE"] = "missing.json"
            result = subprocess.run(command, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("DEPLOYDASH_DART_DEFINES_FILE does not exist", result.stderr)
            self.assertNotIn("--build-name", result.stdout)

    def test_windows_submission_archives_are_not_customer_downloads(self):
        """Submission-only Windows archives must never become website installers."""
        root = Path(__file__).resolve().parents[2]
        workflow = (root / ".github/workflows/desktop-direct-builds.yml").read_text()
        release_docs = (root / "ui/RELEASING.md").read_text()

        self.assertIn("DeployDash_*_${{ matrix.arch }}.msixupload", workflow)
        self.assertIn("website must never offer", release_docs)

    def test_windows_release_assets_reject_unknown_architectures(self):
        """An unknown architecture must not create an unresolvable release filename."""
        with self.assertRaisesRegex(
            ReleaseContractError,
            "Windows Store architecture must be x64 or arm64",
        ):
            windows_store_artifact_names("1.2.3.0", arch="riscv64")

    def test_tag_release_attaches_one_consolidated_checksum_manifest(self):
        """One checksum owner prevents parallel jobs from clobbering partial manifests."""
        root = Path(__file__).resolve().parents[2]
        workflow = (root / ".github/workflows/desktop-direct-builds.yml").read_text()

        self.assertIn("release-checksums:", workflow)
        self.assertIn("name: Generate consolidated SHA256SUMS", workflow)
        self.assertIn('sha256sum "${assets[@]}" > SHA256SUMS', workflow)
        self.assertIn(
            'gh release upload "${GITHUB_REF_NAME}" SHA256SUMS --clobber',
            workflow,
        )

    def test_store_cert_watch_skips_cleanly_until_credentials_are_configured(self):
        """An optional read-only monitor must not make main permanently red before setup."""
        root = Path(__file__).resolve().parents[2]
        watch = (root / ".github/workflows/store-cert-watch.yml").read_text()
        submit = (root / ".github/workflows/store-submit.yml").read_text()

        self.assertIn("name: Check Store credential availability", watch)
        self.assertIn("id: store_credentials", watch)
        self.assertIn('echo "configured=false" >> "${GITHUB_OUTPUT}"', watch)
        self.assertIn("Store certification watch skipped", watch)
        self.assertEqual(
            watch.count("if: steps.store_credentials.outputs.configured == 'true'"),
            4,
        )
        # Submission fails closed in the shared Store CLI wrapper, which both
        # the pipeline and the manual retry workflow call.
        store_cli = (root / "ui/scripts/lib/store_cli.sh").read_text()
        self.assertIn("Store submission secrets are not configured.", store_cli)
        self.assertIn("return 1", store_cli)
        self.assertIn("bash ui/scripts/store_submit_release.sh", submit)

    def test_store_submit_downloads_draft_releases_by_list_not_tag_lookup(self):
        """Get-by-tag 404s for drafts; list + asset API is the durable download path."""
        root = Path(__file__).resolve().parents[2]
        script = (root / "ui/scripts/store_submit_release.sh").read_text()
        release_workflow = (root / ".github/workflows/release.yml").read_text()
        retry_workflow = (root / ".github/workflows/store-submit.yml").read_text()

        self.assertNotIn('gh release download "${tag}"', script)
        self.assertIn("repos/${REPO}/releases?per_page=100", script)
        self.assertIn("Accept: application/octet-stream", script)
        self.assertIn("repos/${REPO}/releases/assets/", script)
        # Marker edit on the draft needs write; read-only cannot list/edit drafts
        # reliably under GITHUB_TOKEN for this job.
        self.assertRegex(
            release_workflow,
            r"store-submit:[\s\S]*?permissions:\n(?:\s+#[^\n]*\n)*\s+contents: write",
        )
        self.assertRegex(
            retry_workflow,
            re.compile(
                r"^permissions:\n(?:\s+#[^\n]*\n)*\s+contents: write",
                re.MULTILINE,
            ),
        )

    def test_store_submit_treats_msstore_package_publish_as_commit(self):
        """Current msstore publish commits; a second commit step races Certification."""
        root = Path(__file__).resolve().parents[2]
        script = (root / "ui/scripts/store_submit_release.sh").read_text()
        store_cli = (root / "ui/scripts/lib/store_cli.sh").read_text()

        self.assertIn('msstore publish "${package}"', script)
        self.assertNotIn("msstore submission publish", script)
        self.assertNotIn("msstore submission poll", script)
        self.assertIn("msstore_submission_json_from_text", script)
        self.assertIn('-f tag_name="${tag}"', script)
        self.assertIn("msstore_capture", script)
        # Capture helpers live once in store_cli.sh (one owner).
        self.assertIn("msstore_capture()", store_cli)
        self.assertIn("msstore_submission_json_from_text()", store_cli)

    def test_store_publish_watch_avoids_msstore_pipefail_and_draft_get_by_tag(self):
        """Watcher must not die on sed EPIPE or draft get-by-tag 404s."""
        root = Path(__file__).resolve().parents[2]
        script = (root / "ui/scripts/store_publish_watch.sh").read_text()

        self.assertNotIn("store_cli_session msstore submission get", script)
        self.assertNotIn("grep -m1 '^{'", script)
        self.assertIn("msstore_capture", script)
        self.assertIn("msstore_submission_json_from_text", script)
        self.assertNotIn('gh release view "${tag}"', script)
        self.assertIn("repos/${REPO}/releases/${release_id}", script)
        self.assertIn("-F draft=false", script)

    def test_publish_watch_finish_mode_completes_a_published_release(self):
        """A tick that dies after flipping (v1.1.1) must be resumable by dispatch."""
        root = Path(__file__).resolve().parents[2]
        script = (root / "ui/scripts/store_publish_watch.sh").read_text()
        workflow = (root / ".github/workflows/store-publish-watch.yml").read_text()

        # Dispatch input reaches the script as --finish <tag>.
        self.assertIn("finish_tag:", workflow)
        self.assertIn("--finish", workflow)
        self.assertIn('"--finish"', script)
        # Finish reuses the one prune owner and the verified fetch path,
        # never a second inline copy: define once, call from both paths.
        self.assertEqual(script.count("prune_internal_assets()"), 1)
        self.assertEqual(len(re.findall(r"prune_internal_assets ", script)), 2)
        self.assertIn("store_fetch_web_installer.sh", script)
        # Published releases are get-by-tag addressable, but list +
        # select-by-tag stays the durable resolution everywhere.
        self.assertNotIn('gh release view "${tag}"', script)

    def test_release_runs_hosted_windows_slim_before_qa_handoff(self):
        """The private Windows suite runs on hosted runners in the push run."""
        root = Path(__file__).resolve().parents[2]
        release = (root / ".github/workflows/release.yml").read_text()

        self.assertIn("slim-windows:", release)
        self.assertIn("uses: ./.github/workflows/qa-public-windows-slim.yml", release)
        self.assertIn("app-ref: ${{ github.ref_name }}", release)
        self.assertIn("base-version: ${{ needs.version.outputs.base_version }}", release)
        self.assertIn("candidate-version: ${{ needs.version.outputs.build_name }}", release)

    def test_qa_handoff_waits_for_slim_and_skips_qa_windows_leg(self):
        """Handoff fires only after slim passes and tells QA Windows is covered."""
        root = Path(__file__).resolve().parents[2]
        release = (root / ".github/workflows/release.yml").read_text()

        self.assertRegex(
            release,
            r"needs:\s*\[\s*version,\s*build-direct,\s*build-snap,\s*slim-windows,\s*slim-macos\s*\]",
        )
        self.assertIn("needs.slim-windows.result == 'success'", release)
        self.assertIn("client_payload[skip_windows]", release)

    def test_qa_handoff_waits_for_macos_slim_and_skips_qa_macos_leg(self):
        """Handoff fires only after the macOS slim passes and tells QA macOS is covered."""
        root = Path(__file__).resolve().parents[2]
        release = (root / ".github/workflows/release.yml").read_text()

        self.assertIn("needs.slim-macos.result == 'success'", release)
        self.assertIn("client_payload[skip_macos]", release)
        self.assertIn("macOS slim QA (hosted)", release)

    def test_publish_refuses_without_hosted_slim_success(self):
        """validate-qa re-checks the push run's slim conclusion (D7)."""
        root = Path(__file__).resolve().parents[2]
        release = (root / ".github/workflows/release.yml").read_text()

        self.assertIn("Require hosted Windows slim success for this SHA", release)
        self.assertIn('select(.name | startswith("Windows slim QA (hosted)"))', release)
        self.assertIn("Require hosted macOS slim success for this SHA", release)
        self.assertIn('select(.name | startswith("macOS slim QA (hosted)"))', release)
        self.assertIn("refusing to publish", release)


if __name__ == "__main__":
    unittest.main()
