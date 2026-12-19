import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orchestrator import engine_runtime_common
from tests.engine_context_fixtures import build_test_context


class _FakeOutput:
    def __init__(self, stderr_lines=None):
        self.stderr_lines = stderr_lines or []


class TestEngineRuntimeCommon(unittest.TestCase):
    def setUp(self):
        self.ctx = build_test_context()

    def test_command_error_details_parses_s3_xml_error(self):
        output = _FakeOutput(
            stderr_lines=[
                (
                    "<Error><Code>InvalidAccessKeyId</Code>"
                    "<Message>The AWS Access Key Id you provided does not "
                    "exist in our records.</Message></Error>"
                ),
            ],
        )

        details = engine_runtime_common._command_error_details(self.ctx, output)

        self.assertEqual(
            details,
            (
                "InvalidAccessKeyId: The AWS Access Key Id you provided does "
                "not exist in our records."
            ),
        )

    def test_command_error_details_parses_prefixed_xml_error(self):
        output = _FakeOutput(
            stderr_lines=[
                (
                    "wal-g failed to reach storage "
                    "<Error><Code>AccessDenied</Code>"
                    "<Message>Access Denied.</Message></Error>"
                ),
            ],
        )

        details = engine_runtime_common._command_error_details(self.ctx, output)

        self.assertEqual(
            details,
            "wal-g failed to reach storage: AccessDenied: Access Denied.",
        )

    def test_command_error_details_parses_json_error_payload(self):
        output = _FakeOutput(
            stderr_lines=[
                '{"error":{"code":"ExpiredToken","message":"The provided token has expired."}}',
            ],
        )

        details = engine_runtime_common._command_error_details(self.ctx, output)

        self.assertEqual(
            details,
            "ExpiredToken: The provided token has expired.",
        )

    def test_command_error_details_preserves_plain_text_lines(self):
        output = _FakeOutput(
            stderr_lines=[
                "plain failure",
                "plain failure",
                "second line",
            ],
        )

        details = engine_runtime_common._command_error_details(self.ctx, output)

        self.assertEqual(details, "plain failure; second line")


class TestResolveKnownHostsFile(unittest.TestCase):
    def test_prefers_explicit_known_hosts_override(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            override = Path(temp_dir) / "custom" / "known_hosts"
            with mock.patch.dict(
                os.environ,
                {
                    "DEPLOYDASH_SSH_KNOWN_HOSTS_FILE": str(override),
                    "DEPLOYDASH_DATA_DIR": str(Path(temp_dir) / "data"),
                },
                clear=False,
            ):
                resolved = engine_runtime_common._resolve_known_hosts_file()

            self.assertEqual(resolved, str(override))
            self.assertTrue(override.is_file())

    def test_uses_deploydash_data_dir_ssh_known_hosts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir) / "app-support"
            expected = data_dir / "ssh" / "known_hosts"
            with mock.patch.dict(
                os.environ,
                {"DEPLOYDASH_DATA_DIR": str(data_dir)},
                clear=False,
            ):
                os.environ.pop("DEPLOYDASH_SSH_KNOWN_HOSTS_FILE", None)
                resolved = engine_runtime_common._resolve_known_hosts_file()

            self.assertEqual(resolved, str(expected))
            self.assertTrue(expected.is_file())

    def test_falls_back_to_temp_when_data_dir_unset(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("DEPLOYDASH_SSH_KNOWN_HOSTS_FILE", None)
                os.environ.pop("DEPLOYDASH_DATA_DIR", None)
                with mock.patch.object(
                    engine_runtime_common.tempfile,
                    "gettempdir",
                    return_value=temp_dir,
                ):
                    resolved = engine_runtime_common._resolve_known_hosts_file()

            expected = Path(temp_dir) / "deploydash-known_hosts"
            self.assertEqual(resolved, str(expected))
            self.assertTrue(expected.is_file())
            self.assertNotIn(".deploydash", resolved)

    def test_does_not_use_home_dot_deploydash(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            legacy = Path(temp_dir) / "home" / ".deploydash" / "known_hosts"
            legacy.parent.mkdir(parents=True)
            legacy.write_text("legacy\n", encoding="utf-8")
            data_dir = Path(temp_dir) / "app-support"
            with mock.patch.dict(
                os.environ,
                {"DEPLOYDASH_DATA_DIR": str(data_dir)},
                clear=False,
            ):
                os.environ.pop("DEPLOYDASH_SSH_KNOWN_HOSTS_FILE", None)
                resolved = engine_runtime_common._resolve_known_hosts_file()

            self.assertEqual(resolved, str(data_dir / "ssh" / "known_hosts"))
            self.assertNotEqual(resolved, str(legacy))
            self.assertEqual(legacy.read_text(encoding="utf-8"), "legacy\n")


class TestFriendlyConnectErrorMessage(unittest.TestCase):
    def setUp(self):
        self.ctx = build_test_context()

    def test_maps_each_connect_failure_to_its_own_message(self):
        cases = [
            (
                "Authentication error (username=root)",
                "Authentication failed. Verify the SSH username and "
                "credentials (password/key), then try again.",
            ),
            (
                "Could not resolve hostname ([Errno -2] Name or service not known)",
                "Could not resolve hostname. Check the server host/address and DNS.",
            ),
            (
                "[h] SSH error (Error reading SSH protocol banner)",
                "The server took too long to answer SSH. If it was just "
                "created or rebooted, wait a minute and try again.",
            ),
            (
                "Could not connect ([Errno 111] Connection refused)",
                "Could not connect to the server. Verify host/port, firewall "
                "rules, and SSH service availability.",
            ),
            (
                "No hosts remaining!",
                "Could not establish SSH connection. Verify host, port, "
                "username, and authentication details.",
            ),
            (
                "some other failure",
                "some other failure",
            ),
        ]
        for raw_message, expected in cases:
            with self.subTest(raw_message=raw_message):
                self.assertEqual(
                    engine_runtime_common._friendly_connect_error_message(
                        self.ctx,
                        raw_message,
                    ),
                    expected,
                )

    def test_maps_mismatch_without_flag_details(self):
        message = engine_runtime_common._friendly_connect_error_message(
            self.ctx,
            "SSH host key error (Host key for 1.2.3.4 does not match.)",
        )
        self.assertIn("looks different", message)


class TestRefreshKnownHostEntry(unittest.TestCase):
    def test_returns_false_without_file_or_host(self):
        self.assertFalse(
            engine_runtime_common._refresh_known_host_entry("h", 22, None),
        )
        self.assertFalse(
            engine_runtime_common._refresh_known_host_entry(
                None,
                22,
                "/tmp/known_hosts",
            ),
        )
        self.assertFalse(
            engine_runtime_common._refresh_known_host_entry(
                "   ",
                22,
                "/tmp/known_hosts",
            ),
        )

    def test_removes_bare_entry_when_port_is_none(self):
        with mock.patch(
            "orchestrator.engine_runtime_common.subprocess.run",
        ) as run_mock:
            result = engine_runtime_common._refresh_known_host_entry(
                "example.com",
                None,
                "/tmp/known_hosts",
            )

        self.assertTrue(result)
        self.assertEqual(
            [call.args[0][2] for call in run_mock.call_args_list],
            ["example.com"],
        )

    def test_removes_every_port_spelling_including_bracketed(self):
        with mock.patch(
            "orchestrator.engine_runtime_common.subprocess.run",
        ) as run_mock:
            result = engine_runtime_common._refresh_known_host_entry(
                "example.com",
                2222,
                "/tmp/known_hosts",
            )

        self.assertTrue(result)
        self.assertEqual(
            [call.args[0][2] for call in run_mock.call_args_list],
            ["example.com", "example.com:2222", "[example.com]:2222"],
        )

    def test_returns_false_when_keygen_is_unavailable(self):
        with mock.patch(
            "orchestrator.engine_runtime_common.subprocess.run",
        ) as run_mock:
            run_mock.side_effect = FileNotFoundError("ssh-keygen")
            result = engine_runtime_common._refresh_known_host_entry(
                "example.com",
                2222,
                "/tmp/known_hosts",
            )

        self.assertFalse(result)


if __name__ == "__main__":
    unittest.main()
