import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from orchestrator.release_helpers import ReleaseContractError, flutter_build_args
from tests.elf_fixture_support import write_minimal_elf64

ROOT = Path(__file__).resolve().parents[2]
CLIENT_ID = "DEPLOYDASH_GITHUB_CLIENT_ID"
CLIENT_SECRET = "DEPLOYDASH_GITHUB_CLIENT_SECRET"


class LinuxBundleSeedContractTest(unittest.TestCase):
    def test_linux_cmake_hands_its_resolved_python_to_bundle_prep(self):
        """Clean checkouts have no backend venv; Linux CMake must export the
        uv-resolved interpreter to the bundle step, mirroring Windows."""
        text = (ROOT / "ui/linux/CMakeLists.txt").read_text()
        start = text.index("set(ENGINE_BACKEND_PREP_SCRIPT")
        end = text.index('message(STATUS "Prepared orchestrator package', start)
        block = text[start:end]
        self.assertIn('"ORCHESTRATOR_VENV_PYTHON=${PYTHON_INTERPRETER_PATH}"', block)

    def test_linux_cmake_resolves_a_relocatable_managed_python(self):
        """A bare uv find can return the CI toolcache interpreter whose
        absolute RUNPATH breaks the staged bundle; require a managed build."""
        text = (ROOT / "ui/linux/CMakeLists.txt").read_text()
        self.assertIn("uv python install 3.13", text)
        self.assertIn("uv python find --managed-python 3.13", text)


class GitHubOAuthBuildArgsTest(unittest.TestCase):
    def test_required_oauth_explains_missing_defines_file(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            self.assertRaisesRegex(ReleaseContractError, CLIENT_SECRET),
        ):
            flutter_build_args(
                app_dir=Path(directory),
                dart_defines_file=None,
                build_name=None,
                build_number=None,
                require_github_oauth=True,
            )

    def test_required_oauth_validates_only_the_configured_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            app_dir = Path(directory)
            path = app_dir / "defines.json"
            options = {
                "app_dir": app_dir,
                "dart_defines_file": path.name,
                "build_name": None,
                "build_number": None,
                "require_github_oauth": True,
            }
            for payload, diagnostic in (
                ("{fixture-secret", "Unable to read GitHub OAuth Dart defines"),
                ('["fixture-secret"]', "must be a JSON object"),
                ("{}", CLIENT_SECRET),
                (json.dumps({CLIENT_SECRET: ""}), CLIENT_SECRET),
                (json.dumps({CLIENT_SECRET: "fixture-secret", CLIENT_ID: " "}), CLIENT_ID),
                (
                    json.dumps({CLIENT_SECRET: "replace_with_your_github_oauth_client_secret"}),
                    CLIENT_SECRET,
                ),
            ):
                with self.subTest(diagnostic=diagnostic):
                    path.write_text(payload)
                    with self.assertRaisesRegex(ReleaseContractError, diagnostic) as error:
                        flutter_build_args(**options)
                    self.assertNotIn("fixture-secret", str(error.exception))

            for payload in (
                {CLIENT_SECRET: "fixture-secret"},
                {CLIENT_ID: "fixture-id", CLIENT_SECRET: "fixture-secret"},
            ):
                with self.subTest(has_explicit_client_id=CLIENT_ID in payload):
                    path.write_text(json.dumps(payload))
                    self.assertEqual(
                        flutter_build_args(**options), ["--dart-define-from-file=defines.json"]
                    )

            for encoding, payload in (
                ("utf-16", json.dumps({CLIENT_SECRET: "fixture-secret"})),
                (
                    "utf-8",
                    "# flutter dotenv fixture\n"
                    f"  {CLIENT_ID}  = 'fixture-id' # explicit ID\n"
                    f'{CLIENT_SECRET}="fixture-secret"\n',
                ),
                ("utf-8-sig", f"{CLIENT_SECRET}=fixture-secret # built-in ID\n"),
            ):
                with self.subTest(encoding=encoding, format=payload.lstrip()[:1]):
                    path.write_text(payload, encoding=encoding)
                    self.assertEqual(
                        flutter_build_args(**options), ["--dart-define-from-file=defines.json"]
                    )


@unittest.skipUnless(
    shutil.which("dpkg-deb") and shutil.which("bash"), "requires Debian packaging tools"
)
class DebianPackagingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        fixture = Path(temp.name)
        self.ui = fixture / "ui"
        scripts = self.ui / "scripts"
        scripts.mkdir(parents=True)
        (scripts / "lib").symlink_to(ROOT / "ui/scripts/lib", target_is_directory=True)
        self.build_script = scripts / "build_deb.sh"
        self.build_script.symlink_to(ROOT / "ui/scripts/build_deb.sh")
        (self.ui / "pubspec.yaml").write_text("name: deploydash\nversion: 1.2.3+4\n")

        self.tools = fixture / "bin"
        self.tools.mkdir()
        self.flutter_args = fixture / "flutter-args"
        flutter = self.tools / "flutter"
        flutter.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "${FLUTTER_ARGS}"\n')
        flutter.chmod(0o700)
        self.env = {
            "PATH": f"{self.tools}{os.pathsep}{os.environ['PATH']}",
            "DEPLOYDASH_ORCHESTRATOR_ROOT": str(ROOT / "orchestrator"),
            "DEB_ARCHITECTURE": "amd64",
            "DEB_DEPENDS": "libc6",
            "FLUTTER_ARGS": str(self.flutter_args),
        }
        self.defines = self.ui / "config/dart-defines.local.json"
        self.defines.parent.mkdir()

        for name in (
            "packaging/linux/deploydash.desktop",
            "assets/icons/app_icon.png",
            "packaging/linux/deploydash-archive-keyring.asc",
            "packaging/linux/deploydash.sources",
        ):
            dest = self.ui / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "ui" / name, dest)
            dest.chmod(0o600)

        self.bundle = self.ui / "build/linux/x64/release/bundle"
        for name in ("data/flutter_assets", "data/py/site-packages/orchestrator"):
            path = self.bundle / name
            path.mkdir(parents=True)
        for name, mode in (
            ("deploydash", 0o700),
            ("data/icudtl.dat", 0o600),
            ("lib/libbridge.so", 0o600),
            ("lib/libapp.so", 0o600),
            ("lib/libflutter_linux_gtk.so", 0o600),
            ("lib/libpython3.13.so.1.0", 0o600),
        ):
            path = self.bundle / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Runtime fixture\n")
            path.chmod(mode)
        interpreter = self.bundle / "python/bin/python3.13"
        interpreter.parent.mkdir(parents=True, exist_ok=True)
        write_minimal_elf64(interpreter, dynamic=False)
        interpreter.chmod(0o700)
        (self.bundle / "lib/libpython3.13.so").symlink_to("libpython3.13.so.1.0")
        for path in [self.bundle, *self.bundle.rglob("*")]:
            if path.is_dir():
                path.chmod(0o700)

        self.deb = self.ui / "build/deb/deploydash_1.2.3+4_amd64.deb"

    def _build(self, *args, **env):
        return subprocess.run(
            ["bash", str(self.build_script), *args],
            env={**self.env, **env},
            umask=0o077,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def _archive(self):
        contents = subprocess.run(
            ["dpkg-deb", "--fsys-tarfile", str(self.deb)],
            check=True,
            capture_output=True,
            timeout=30,
        ).stdout
        return tarfile.open(fileobj=io.BytesIO(contents))

    def test_readable_archive_from_private_assets_and_bundle(self):
        result = self._build("--skip-build")
        self.assertEqual(result.returncode, 0, result.stderr)
        with self._archive() as archive:
            for member in archive.getmembers():
                with self.subTest(path=member.name):
                    self.assertEqual((member.uid, member.gid), (0, 0))
                    if member.isdir():
                        self.assertEqual(member.mode, 0o755)

            for name in (
                "usr/share/applications/com.deploydash.desktop.desktop",
                "usr/share/icons/hicolor/256x256/apps/com.deploydash.desktop.png",
                "usr/share/icons/hicolor/256x256/apps/deploydash.png",
                "usr/share/icons/hicolor/512x512/apps/com.deploydash.desktop.png",
                "usr/share/icons/hicolor/512x512/apps/deploydash.png",
                "usr/share/keyrings/deploydash-archive-keyring.asc",
                "usr/lib/deploydash/data/icudtl.dat",
                "usr/lib/deploydash/lib/libpython3.13.so.1.0",
                "etc/apt/sources.list.d/deploydash.sources",
            ):
                with self.subTest(path=name):
                    self.assertEqual(archive.getmember(f"./{name}").mode, 0o644)
            for name in (
                "usr/bin/deploydash",
                "usr/lib/deploydash/deploydash",
                "usr/lib/deploydash/python/bin/python3.13",
            ):
                self.assertEqual(archive.getmember(f"./{name}").mode, 0o755)
            self.assertEqual(
                archive.getmember("./usr/lib/deploydash/lib/libpython3.13.so").linkname,
                "libpython3.13.so.1.0",
            )
            source = archive.extractfile("./etc/apt/sources.list.d/deploydash.sources").read()
            self.assertIn(b"Enabled: no\n", source)
            self.assertIn(
                b"Signed-By: /usr/share/keyrings/deploydash-archive-keyring.asc\n", source
            )

        self.assertEqual((self.ui / "assets/icons/app_icon.png").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.bundle / "deploydash").stat().st_mode & 0o777, 0o700)
        self.assertFalse(self.flutter_args.exists())

    def test_source_can_be_enabled_for_a_signed_archive(self):
        result = self._build("--skip-build", DEB_ENABLE_APT_SOURCE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        with self._archive() as archive:
            source = archive.extractfile("./etc/apt/sources.list.d/deploydash.sources").read()
            self.assertIn(b"Enabled: yes\n", source)
            self.assertIn(
                b"Signed-By: /usr/share/keyrings/deploydash-archive-keyring.asc\n", source
            )

    def test_invalid_archive_setting_stops_before_packaging(self):
        result = self._build("--skip-build", DEB_ENABLE_APT_SOURCE="example-invalid")
        self.assertEqual(result.returncode, 1)
        self.assertIn("DEB_ENABLE_APT_SOURCE must be 0 or 1", result.stderr)
        self.assertFalse(self.deb.exists())

    def test_accepts_secret_only_and_explicit_client_id(self):
        for defines in (
            {CLIENT_SECRET: "fixture-secret"},
            {CLIENT_ID: "fixture-id", CLIENT_SECRET: "fixture-secret"},
        ):
            with self.subTest(has_explicit_client_id=CLIENT_ID in defines):
                self.defines.write_text(json.dumps(defines))
                result = self._build(DEPLOYDASH_DART_DEFINES_FILE=str(self.defines))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(
                    f"--dart-define-from-file={self.defines}",
                    self.flutter_args.read_text().splitlines(),
                )
                self.assertEqual(json.loads(self.defines.read_text()), defines)
                self.assertNotIn("fixture-secret", result.stdout + result.stderr)

    def test_rejects_incomplete_build_configuration_before_running_flutter(self):
        self.defines.write_text("{}")
        result = self._build()
        self.assertEqual(result.returncode, 1)
        self.assertIn(CLIENT_SECRET, result.stderr)
        self.assertFalse(self.flutter_args.exists())
        self.assertFalse(self.deb.exists())

    def test_reinstall_retains_installed_package_if_build_validation_fails(self):
        reinstall = self.ui / "scripts/reinstall_deb.sh"
        reinstall.symlink_to(ROOT / "ui/scripts/reinstall_deb.sh")
        for name, body in (
            ("dpkg-query", "echo 'install ok installed'"),
            ("apt", "exit 90"),
            ("sudo", "echo 'unexpected package mutation' >&2; exit 90"),
        ):
            tool = self.tools / name
            tool.write_text(f"#!/usr/bin/env bash\n{body}\n")
            tool.chmod(0o700)

        self.defines.write_text("{}")
        result = subprocess.run(
            ["bash", str(reinstall)],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(CLIENT_SECRET, result.stderr)
        self.assertNotIn("unexpected package mutation", result.stderr)
        self.assertNotIn("Removing installed package", result.stdout)
        self.assertFalse(self.deb.exists())
