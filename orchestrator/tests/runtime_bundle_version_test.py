import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator import runtime_bundle


def _roots(temp_dir: str) -> tuple[Path, Path]:
    backend_root = Path(temp_dir) / "orchestrator"
    backend_root.mkdir()
    return backend_root, Path(temp_dir)


def _write_pyproject(backend_root: Path, body: str) -> Path:
    path = backend_root / "pyproject.toml"
    path.write_text(body, encoding="utf-8")
    return path


def _versioned_pyproject(backend_root: Path, version: str) -> Path:
    return _write_pyproject(
        backend_root,
        f'[project]\nname = "orchestrator"\nversion = "{version}"\n',
    )


def _resolve(backend_root: Path, repo_root: Path, env: dict[str, str]) -> str:
    with patch.dict(runtime_bundle.os.environ, env, clear=True):
        return runtime_bundle._resolve_backend_version(
            backend_root=backend_root,
            repo_root=repo_root,
        )


class TestResolveBackendVersion(unittest.TestCase):
    def test_derives_version_from_pyproject(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            _versioned_pyproject(backend_root, "0.2.0")
            self.assertEqual(_resolve(backend_root, repo_root, {}), "0.2.0")

    def test_prefers_explicit_version_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            _versioned_pyproject(backend_root, "0.2.0")
            override = repo_root / "custom" / "pinned.version"
            override.parent.mkdir()
            override.write_text("1.5.0\n", encoding="utf-8")
            self.assertEqual(
                _resolve(
                    backend_root,
                    repo_root,
                    {"DEPLOYDASH_BACKEND_VERSION_FILE": str(override)},
                ),
                "1.5.0",
            )

    def test_env_chain_skips_empty_first_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            override = repo_root / "pinned.version"
            override.write_text("0.0.7\n", encoding="utf-8")
            self.assertEqual(
                _resolve(
                    backend_root,
                    repo_root,
                    {
                        "DEPLOYDASH_ORCHESTRATOR_VERSION_FILE": "",
                        "DEPLOYDASH_BACKEND_VERSION_FILE": str(override),
                    },
                ),
                "0.0.7",
            )

    def test_resolves_relative_env_file_from_repo_root(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            override = repo_root / "pins" / "candidate.version"
            override.parent.mkdir()
            override.write_text("3.1.0\n", encoding="utf-8")
            self.assertEqual(
                _resolve(
                    backend_root,
                    repo_root,
                    {"DEPLOYDASH_BACKEND_VERSION_FILE": "pins/candidate.version"},
                ),
                "3.1.0",
            )

    def test_rejects_missing_env_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            with (
                patch.dict(
                    runtime_bundle.os.environ,
                    {"DEPLOYDASH_BACKEND_VERSION_FILE": "missing/pinned.version"},
                    clear=True,
                ),
                self.assertRaisesRegex(SystemExit, "Backend version file not found"),
            ):
                runtime_bundle._resolve_backend_version(
                    backend_root=backend_root,
                    repo_root=repo_root,
                )

    def test_rejects_directory_env_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            directory = repo_root / "pins"
            directory.mkdir()
            with (
                patch.dict(
                    runtime_bundle.os.environ,
                    {"DEPLOYDASH_BACKEND_VERSION_FILE": str(directory)},
                    clear=True,
                ),
                self.assertRaisesRegex(SystemExit, "Backend version file not found"),
            ):
                runtime_bundle._resolve_backend_version(
                    backend_root=backend_root,
                    repo_root=repo_root,
                )

    def test_rejects_unreadable_env_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            override = repo_root / "pinned.version"
            override.write_text("0.0.7\n", encoding="utf-8")
            with (
                patch.dict(
                    runtime_bundle.os.environ,
                    {"DEPLOYDASH_BACKEND_VERSION_FILE": str(override)},
                    clear=True,
                ),
                patch.object(
                    Path,
                    "read_text",
                    side_effect=PermissionError("denied"),
                ),
                self.assertRaisesRegex(SystemExit, "Unable to read backend version file"),
            ):
                runtime_bundle._resolve_backend_version(
                    backend_root=backend_root,
                    repo_root=repo_root,
                )

    def test_rejects_empty_env_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            override = repo_root / "pinned.version"
            override.write_text("", encoding="utf-8")
            with (
                patch.dict(
                    runtime_bundle.os.environ,
                    {"DEPLOYDASH_BACKEND_VERSION_FILE": str(override)},
                    clear=True,
                ),
                self.assertRaisesRegex(SystemExit, "Invalid backend package version"),
            ):
                runtime_bundle._resolve_backend_version(
                    backend_root=backend_root,
                    repo_root=repo_root,
                )

    def test_rejects_malformed_env_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            override = repo_root / "pinned.version"
            override.write_text("not-a-version\n", encoding="utf-8")
            with (
                patch.dict(
                    runtime_bundle.os.environ,
                    {"DEPLOYDASH_BACKEND_VERSION_FILE": str(override)},
                    clear=True,
                ),
                self.assertRaisesRegex(SystemExit, "Invalid backend package version"),
            ):
                runtime_bundle._resolve_backend_version(
                    backend_root=backend_root,
                    repo_root=repo_root,
                )

    def test_trims_version_whitespace(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            override = repo_root / "pinned.version"
            override.write_text("  1.2.3  \n", encoding="utf-8")
            self.assertEqual(
                _resolve(
                    backend_root,
                    repo_root,
                    {"DEPLOYDASH_BACKEND_VERSION_FILE": str(override)},
                ),
                "1.2.3",
            )

    def test_accepts_prerelease_suffix(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            override = repo_root / "pinned.version"
            override.write_text("1.2.3-rc.1\n", encoding="utf-8")
            self.assertEqual(
                _resolve(
                    backend_root,
                    repo_root,
                    {"DEPLOYDASH_BACKEND_VERSION_FILE": str(override)},
                ),
                "1.2.3-rc.1",
            )

    def test_requires_pyproject_without_env(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            with (
                patch.dict(runtime_bundle.os.environ, {}, clear=True),
                self.assertRaisesRegex(
                    SystemExit,
                    "Unable to read backend package version",
                ),
            ):
                runtime_bundle._resolve_backend_version(
                    backend_root=backend_root,
                    repo_root=repo_root,
                )

    def test_rejects_invalid_pyproject_toml(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            _write_pyproject(backend_root, "[[[")
            with (
                patch.dict(runtime_bundle.os.environ, {}, clear=True),
                self.assertRaisesRegex(
                    SystemExit,
                    "Unable to read backend package version",
                ),
            ):
                runtime_bundle._resolve_backend_version(
                    backend_root=backend_root,
                    repo_root=repo_root,
                )

    def test_rejects_pyproject_without_project_table(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            _write_pyproject(backend_root, "[tool.x]\na = 1\n")
            with (
                patch.dict(runtime_bundle.os.environ, {}, clear=True),
                self.assertRaisesRegex(
                    SystemExit,
                    "has no \\[project\\] version",
                ),
            ):
                runtime_bundle._resolve_backend_version(
                    backend_root=backend_root,
                    repo_root=repo_root,
                )

    def test_rejects_pyproject_without_version(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            _write_pyproject(backend_root, '[project]\nname = "orchestrator"\n')
            with (
                patch.dict(runtime_bundle.os.environ, {}, clear=True),
                self.assertRaisesRegex(
                    SystemExit,
                    "has no \\[project\\] version",
                ),
            ):
                runtime_bundle._resolve_backend_version(
                    backend_root=backend_root,
                    repo_root=repo_root,
                )

    def test_rejects_non_string_version(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            _write_pyproject(backend_root, "[project]\nversion = 123\n")
            with (
                patch.dict(runtime_bundle.os.environ, {}, clear=True),
                self.assertRaisesRegex(
                    SystemExit,
                    "has no \\[project\\] version",
                ),
            ):
                runtime_bundle._resolve_backend_version(
                    backend_root=backend_root,
                    repo_root=repo_root,
                )

    def test_rejects_blank_version(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            _versioned_pyproject(backend_root, "  ")
            with (
                patch.dict(runtime_bundle.os.environ, {}, clear=True),
                self.assertRaisesRegex(
                    SystemExit,
                    "has no \\[project\\] version",
                ),
            ):
                runtime_bundle._resolve_backend_version(
                    backend_root=backend_root,
                    repo_root=repo_root,
                )

    def test_rejects_invalid_pyproject_version(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend_root, repo_root = _roots(temp_dir)
            _versioned_pyproject(backend_root, "abc")
            with (
                patch.dict(runtime_bundle.os.environ, {}, clear=True),
                self.assertRaisesRegex(SystemExit, "Invalid backend package version"),
            ):
                runtime_bundle._resolve_backend_version(
                    backend_root=backend_root,
                    repo_root=repo_root,
                )


if __name__ == "__main__":
    unittest.main()
