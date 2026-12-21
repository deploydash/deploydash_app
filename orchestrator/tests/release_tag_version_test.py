from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator import release_helpers
from orchestrator.release_helpers import (
    ReleaseContractError,
    debian_package_version,
    default_build_metadata,
    flutter_build_args,
    git_commit_count,
    git_tag_at_head,
    resolve_build_metadata,
    snap_package_version,
    windows_store_package_version,
)


def _hermetic_git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    return env


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.email=release-test@example.com",
            "-c",
            "user.name=Release Test",
            *args,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env=_hermetic_git_env(),
    )
    return result.stdout.strip()


def _make_repo(
    root: Path,
    *,
    commits: int = 1,
    tag: str | None = None,
    annotated: bool = False,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    for index in range(commits):
        (root / f"file{index}.txt").write_text(f"{index}\n", encoding="utf-8")
        _git(root, "add", ".")
        _git(root, "commit", "-q", "-m", f"commit {index}")
    if tag is not None:
        if annotated:
            _git(root, "tag", "-a", tag, "-m", tag)
        else:
            _git(root, "tag", tag)
    return root


def _write_pubspec(app_dir: Path, version: str) -> None:
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "pubspec.yaml").write_text(
        f"name: deploydash\nversion: {version}\n",
        encoding="utf-8",
    )


class TestReleaseTagVersion(unittest.TestCase):
    def _resolve_name(self, ref_name: str | None) -> dict[str, str]:
        return resolve_build_metadata(
            input_build_name="",
            input_build_number="9",
            github_run_number="",
            github_ref_type="tag",
            github_ref_name=ref_name,
        )

    def test_tag_ref_accepts_v_prefixed_release(self):
        result = self._resolve_name("v1.2.3")
        self.assertEqual(result["DEPLOYDASH_BUILD_NAME"], "1.2.3")

    def test_tag_ref_accepts_bare_release_version(self):
        result = self._resolve_name("1.2.3")
        self.assertEqual(result["DEPLOYDASH_BUILD_NAME"], "1.2.3")

    def test_tag_ref_ignores_surrounding_whitespace(self):
        result = self._resolve_name("  v2.0.1  ")
        self.assertEqual(result["DEPLOYDASH_BUILD_NAME"], "2.0.1")

    def test_tag_ref_rejects_non_release_tags(self):
        for ref in (
            "release-candidate",
            "v1.2",
            "v1.2.3.4",
            "vv1.2.3",
            "v1.2.3-rc1",
            "latest",
            "",
        ):
            with self.subTest(ref=ref):
                result = self._resolve_name(ref)
                self.assertNotIn("DEPLOYDASH_BUILD_NAME", result)
                self.assertEqual(result["DEPLOYDASH_BUILD_NUMBER"], "9")

    def test_branch_ref_never_sets_build_name(self):
        result = resolve_build_metadata(
            input_build_name="",
            input_build_number="",
            github_run_number="3",
            github_ref_type="branch",
            github_ref_name="v9.9.9",
        )
        self.assertEqual(result, {"DEPLOYDASH_BUILD_NUMBER": "3"})


class TestGitTagAtHead(unittest.TestCase):
    def test_head_tag_reports_release_version(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = _make_repo(Path(temp_dir), commits=3, tag="v1.2.3")
            self.assertEqual(git_tag_at_head(repo_dir=repo), "1.2.3")

    def test_head_tag_reports_annotated_release(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = _make_repo(Path(temp_dir), commits=2, tag="v2.0.0", annotated=True)
            self.assertEqual(git_tag_at_head(repo_dir=repo), "2.0.0")

    def test_head_tag_ignores_non_release_tag(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = _make_repo(Path(temp_dir), tag="nightly")
            self.assertIsNone(git_tag_at_head(repo_dir=repo))

    def test_head_tag_reports_none_ahead_of_tag(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = _make_repo(Path(temp_dir), tag="v1.2.3")
            (repo / "later.txt").write_text("later\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-q", "-m", "later")
            self.assertIsNone(git_tag_at_head(repo_dir=repo))

    def test_head_tag_reports_none_without_tags(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = _make_repo(Path(temp_dir), commits=2)
            self.assertIsNone(git_tag_at_head(repo_dir=repo))

    def test_head_tag_reports_none_outside_repo(self):
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": temp_dir}),
        ):
            self.assertIsNone(git_tag_at_head(repo_dir=Path(temp_dir)))

    def test_head_tag_resolves_from_nested_app_dir(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = _make_repo(Path(temp_dir), commits=2, tag="v1.2.3")
            app_dir = repo / "app" / "ui"
            app_dir.mkdir(parents=True)
            self.assertEqual(git_tag_at_head(repo_dir=app_dir), "1.2.3")

    def test_head_tag_reports_none_when_git_missing(self):
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(
                release_helpers.subprocess,
                "run",
                side_effect=FileNotFoundError("git"),
            ),
        ):
            self.assertIsNone(git_tag_at_head(repo_dir=Path(temp_dir)))


class TestGitCommitCount(unittest.TestCase):
    def test_commit_count_counts_tagged_history(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = _make_repo(Path(temp_dir), commits=4, tag="v1.0.0")
            self.assertEqual(git_commit_count(ref="v1.0.0", repo_dir=repo), "4")

    def test_commit_count_counts_head(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = _make_repo(Path(temp_dir), commits=2)
            self.assertEqual(git_commit_count(ref="HEAD", repo_dir=repo), "2")

    def test_commit_count_returns_none_for_unknown_ref(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = _make_repo(Path(temp_dir))
            self.assertIsNone(git_commit_count(ref="v9.9.9", repo_dir=repo))

    def test_commit_count_returns_none_outside_repo(self):
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": temp_dir}),
        ):
            self.assertIsNone(git_commit_count(ref="HEAD", repo_dir=Path(temp_dir)))

    def test_commit_count_rejects_non_numeric_output(self):
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(release_helpers, "_run_git_command", return_value="not-a-count"),
        ):
            self.assertIsNone(git_commit_count(ref="HEAD", repo_dir=Path(temp_dir)))


class TestDefaultBuildMetadata(unittest.TestCase):
    def test_default_metadata_prefers_tag_over_stale_pubspec(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _write_pubspec(root / "ui", "1.1.0+353")
            _make_repo(root, commits=3, tag="v1.2.5")
            self.assertEqual(
                default_build_metadata(root / "ui"),
                ("1.2.5", "3"),
            )

    def test_default_metadata_falls_back_to_pubspec_off_tag(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _write_pubspec(root / "ui", "1.1.0+353")
            _make_repo(root, commits=2)
            self.assertEqual(
                default_build_metadata(root / "ui"),
                ("1.1.0", "353"),
            )

    def test_default_metadata_falls_back_to_pubspec_outside_repo(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            app_dir = Path(temp_dir)
            (app_dir / "pubspec.yaml").write_text(
                "name: deploydash\nversion: 2.3.4+9\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": temp_dir}):
                self.assertEqual(default_build_metadata(app_dir), ("2.3.4", "9"))

    def test_default_metadata_propagates_pubspec_errors_off_tag(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            app_dir = Path(temp_dir)
            (app_dir / "pubspec.yaml").write_text(
                "name: deploydash\nversion: latest\n",
                encoding="utf-8",
            )
            with (
                patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": temp_dir}),
                self.assertRaisesRegex(
                    ReleaseContractError,
                    "version: X.Y.Z\\+N",
                ),
            ):
                default_build_metadata(app_dir)

    def test_default_metadata_fails_closed_when_tag_uncountable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _write_pubspec(root / "ui", "1.1.0+353")
            _make_repo(root, tag="v1.2.5")
            with (
                patch.object(release_helpers, "git_commit_count", return_value=None),
                self.assertRaisesRegex(
                    ReleaseContractError,
                    "Unable to determine the commit count",
                ),
            ):
                default_build_metadata(root / "ui")


class TestTagBuildDerivation(unittest.TestCase):
    def test_tag_build_derives_commit_count_not_run_number(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = _make_repo(Path(temp_dir), commits=5, tag="v0.0.7")
            result = resolve_build_metadata(
                input_build_name="",
                input_build_number="",
                github_run_number="6",
                github_ref_type="tag",
                github_ref_name="v0.0.7",
                repo_dir=repo,
            )
            self.assertEqual(
                result,
                {
                    "DEPLOYDASH_BUILD_NAME": "0.0.7",
                    "DEPLOYDASH_BUILD_NUMBER": "5",
                },
            )

    def test_tag_build_requires_repository_checkout(self):
        with self.assertRaisesRegex(
            ReleaseContractError,
            "require a repository checkout",
        ):
            resolve_build_metadata(
                input_build_name="",
                input_build_number="",
                github_run_number="6",
                github_ref_type="tag",
                github_ref_name="v0.0.7",
            )

    def test_tag_build_fails_when_tag_missing_from_checkout(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = _make_repo(Path(temp_dir), commits=2)
            with self.assertRaisesRegex(
                ReleaseContractError,
                "Unable to determine the commit count for release tag",
            ):
                resolve_build_metadata(
                    input_build_name="",
                    input_build_number="",
                    github_run_number="6",
                    github_ref_type="tag",
                    github_ref_name="v9.9.9",
                    repo_dir=repo,
                )

    def test_explicit_number_skips_git_on_tag_build(self):
        result = resolve_build_metadata(
            input_build_name="",
            input_build_number="44",
            github_run_number="6",
            github_ref_type="tag",
            github_ref_name="v0.0.7",
        )
        self.assertEqual(
            result,
            {
                "DEPLOYDASH_BUILD_NAME": "0.0.7",
                "DEPLOYDASH_BUILD_NUMBER": "44",
            },
        )

    def test_dispatch_build_counts_head(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = _make_repo(Path(temp_dir), commits=4)
            result = resolve_build_metadata(
                input_build_name="",
                input_build_number="",
                github_run_number="7",
                github_ref_type="branch",
                github_ref_name="main",
                repo_dir=repo,
            )
            self.assertEqual(result, {"DEPLOYDASH_BUILD_NUMBER": "4"})

    def test_dispatch_build_falls_back_to_run_number(self):
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(release_helpers, "_run_git_command", return_value=None),
        ):
            result = resolve_build_metadata(
                input_build_name="",
                input_build_number="",
                github_run_number="7",
                github_ref_type="branch",
                github_ref_name="main",
                repo_dir=Path(temp_dir),
            )
            self.assertEqual(result, {"DEPLOYDASH_BUILD_NUMBER": "7"})

    def test_explicit_name_only_returns_name_only(self):
        result = resolve_build_metadata(
            input_build_name="9.9.9",
            input_build_number="",
            github_run_number="",
            github_ref_type="branch",
            github_ref_name="main",
        )
        self.assertEqual(result, {"DEPLOYDASH_BUILD_NAME": "9.9.9"})


class TestVersionFunctionsPreferTag(unittest.TestCase):
    def _tagged_app(self, temp_dir: str) -> Path:
        root = Path(temp_dir)
        _write_pubspec(root / "ui", "1.1.0+353")
        _make_repo(root, commits=6, tag="v2.0.0")
        return root / "ui"

    def test_debian_prefers_tag_over_pubspec(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            app_dir = self._tagged_app(temp_dir)
            self.assertEqual(
                debian_package_version(app_dir=app_dir, build_name="", build_number=""),
                "2.0.0+6",
            )

    def test_snap_prefers_tag_over_pubspec(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            app_dir = self._tagged_app(temp_dir)
            self.assertEqual(
                snap_package_version(app_dir=app_dir, build_name="", build_number=""),
                "2.0.0+6",
            )

    def test_store_prefers_tag_over_pubspec(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            app_dir = self._tagged_app(temp_dir)
            self.assertEqual(
                windows_store_package_version(app_dir=app_dir, build_name=""),
                "2.0.0.0",
            )

    def test_flutter_args_prefer_tag_over_pubspec(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            app_dir = self._tagged_app(temp_dir)
            self.assertEqual(
                flutter_build_args(
                    app_dir=app_dir,
                    dart_defines_file="",
                    build_name="",
                    build_number="",
                    default_to_repo_version=True,
                ),
                [
                    "--build-name=2.0.0",
                    "--dart-define=DEPLOYDASH_RELEASE_VERSION=2.0.0",
                    "--build-number=6",
                    "--dart-define=DEPLOYDASH_RELEASE_BUILD=6",
                ],
            )


if __name__ == "__main__":
    unittest.main()
