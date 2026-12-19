import base64
import shutil
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pyinfra.api.exceptions import ConnectError

from orchestrator import ssh_hostkey


class TestSshHostkey(unittest.TestCase):
    def test_host_key_mismatch_message_variants(self):
        self.assertIn(
            "saved before",
            ssh_hostkey.host_key_mismatch_message(
                known_hosts_file="/tmp/known_hosts",
            ),
        )
        self.assertIn(
            "fingerprint details",
            ssh_hostkey.host_key_mismatch_message(known_hosts_file=None),
        )

    def test_is_host_key_mismatch_error_matches_supported_messages(self):
        self.assertTrue(
            ssh_hostkey.is_host_key_mismatch_error(
                "Host key does not match saved entry",
            ),
        )
        self.assertTrue(
            ssh_hostkey.is_host_key_mismatch_error(
                "REMOTE HOST IDENTIFICATION HAS CHANGED",
            ),
        )
        self.assertTrue(
            ssh_hostkey.is_host_key_mismatch_error("SSH host key error"),
        )
        self.assertFalse(
            ssh_hostkey.is_host_key_mismatch_error("Permission denied"),
        )

    @patch("orchestrator.ssh_hostkey.subprocess.run")
    def test_read_known_host_fingerprint_prefers_found_entries(self, run_mock):
        run_mock.side_effect = [
            SimpleNamespace(returncode=0, stdout="host ssh-ed25519 AAAA\n"),
            SimpleNamespace(returncode=0, stdout="123 SHA256:abc comment"),
        ]

        result = ssh_hostkey.read_known_host_fingerprint(
            host="example.com",
            port=22,
            known_hosts_file="/tmp/known_hosts",
        )

        self.assertEqual(result, "SHA256:abc")

    @patch("orchestrator.ssh_hostkey.subprocess.run")
    def test_read_known_host_fingerprint_returns_none_on_failures(self, run_mock):
        run_mock.side_effect = RuntimeError("boom")
        self.assertIsNone(
            ssh_hostkey.read_known_host_fingerprint(
                host="example.com",
                port=22,
                known_hosts_file="/tmp/known_hosts",
            ),
        )
        self.assertIsNone(
            ssh_hostkey.read_known_host_fingerprint(
                host="example.com",
                port=22,
                known_hosts_file=None,
            ),
        )
        self.assertIsNone(
            ssh_hostkey.read_known_host_fingerprint(
                host="   ",
                port=22,
                known_hosts_file="/tmp/known_hosts",
            ),
        )

    @patch("orchestrator.ssh_hostkey.subprocess.run")
    def test_read_known_host_fingerprint_tries_port_entry_and_handles_none_fingerprint(
        self,
        run_mock,
    ):
        run_mock.side_effect = [
            SimpleNamespace(returncode=0, stdout="first ssh-ed25519 AAAA\n"),
            SimpleNamespace(returncode=0, stdout="singlepart"),
            SimpleNamespace(returncode=0, stdout="second ssh-ed25519 BBBB\n"),
            SimpleNamespace(returncode=0, stdout="123 SHA256:port comment"),
        ]

        result = ssh_hostkey.read_known_host_fingerprint(
            host="example.com",
            port=22,
            known_hosts_file="/tmp/known_hosts",
        )

        self.assertEqual(result, "SHA256:port")

        with patch("orchestrator.ssh_hostkey.subprocess.run") as no_port_mock:
            no_port_mock.side_effect = [
                SimpleNamespace(returncode=0, stdout="first ssh-ed25519 AAAA\n"),
                SimpleNamespace(returncode=0, stdout="123 SHA256:host comment"),
            ]
            self.assertEqual(
                ssh_hostkey.read_known_host_fingerprint(
                    host="example.com",
                    port=None,
                    known_hosts_file="/tmp/known_hosts",
                ),
                "SHA256:host",
            )

    @patch("orchestrator.ssh_hostkey.subprocess.run")
    def test_read_known_host_fingerprint_tries_bracketed_port_entry(
        self,
        run_mock,
    ):
        run_mock.side_effect = [
            SimpleNamespace(returncode=1, stdout=""),
            SimpleNamespace(returncode=1, stdout=""),
            SimpleNamespace(returncode=0, stdout="host ssh-ed25519 AAAA\n"),
            SimpleNamespace(returncode=0, stdout="123 SHA256:bracket comment"),
        ]

        result = ssh_hostkey.read_known_host_fingerprint(
            host="example.com",
            port=2222,
            known_hosts_file="/tmp/known_hosts",
        )

        self.assertEqual(result, "SHA256:bracket")
        find_entries = [
            call.args[0][2] for call in run_mock.call_args_list if call.args[0][1] == "-F"
        ]
        self.assertEqual(
            find_entries,
            ["example.com", "example.com:2222", "[example.com]:2222"],
        )

    @patch("orchestrator.ssh_hostkey.subprocess.run")
    def test_scan_remote_host_fingerprint_and_parser(self, run_mock):
        run_mock.side_effect = [
            SimpleNamespace(returncode=0, stdout="host ssh-ed25519 AAAA\n"),
            SimpleNamespace(returncode=0, stdout="123 SHA256:def comment"),
            SimpleNamespace(returncode=1, stdout=""),
            RuntimeError("boom"),
            SimpleNamespace(returncode=0, stdout="123 SHA256:def comment"),
            SimpleNamespace(returncode=1, stdout=""),
            SimpleNamespace(returncode=0, stdout="no-fingerprint-here"),
        ]

        self.assertEqual(
            ssh_hostkey.scan_remote_host_fingerprint(host="example.com", port=22),
            "SHA256:def",
        )
        self.assertIsNone(
            ssh_hostkey.scan_remote_host_fingerprint(host="example.com", port=22),
        )
        self.assertIsNone(
            ssh_hostkey.scan_remote_host_fingerprint(host="example.com", port=22),
        )
        self.assertIsNone(
            ssh_hostkey.scan_remote_host_fingerprint(host="", port=22),
        )

    @patch("orchestrator.ssh_hostkey.subprocess.run")
    def test_fingerprint_parser_handles_exceptions_and_empty_output(self, run_mock):
        run_mock.side_effect = [
            RuntimeError("boom"),
            SimpleNamespace(returncode=1, stdout=""),
            SimpleNamespace(returncode=0, stdout=""),
            SimpleNamespace(returncode=0, stdout="singlepart"),
        ]

        self.assertIsNone(ssh_hostkey._fingerprint_for_key_material("key"))
        self.assertIsNone(ssh_hostkey._fingerprint_for_key_material("key"))
        self.assertIsNone(ssh_hostkey._fingerprint_for_key_material("key"))
        self.assertIsNone(ssh_hostkey._fingerprint_for_key_material("key"))

    @patch("orchestrator.ssh_hostkey.scan_remote_host_fingerprint")
    @patch("orchestrator.ssh_hostkey.read_known_host_fingerprint")
    def test_build_host_key_mismatch_payload(self, read_mock, scan_mock):
        read_mock.return_value = "SHA256:old"
        scan_mock.return_value = "SHA256:new"

        result = ssh_hostkey.build_host_key_mismatch_payload(
            host="example.com",
            port=2022,
            known_hosts_file="/tmp/known_hosts",
        )

        self.assertEqual(
            result,
            {
                "host": "example.com",
                "port": 2022,
                "known_hosts_file": "/tmp/known_hosts",
                "old_fingerprint": "SHA256:old",
                "new_fingerprint": "SHA256:new",
            },
        )

    def test_sha256_fingerprint_matches_ssh_keygen_format(self):
        # Oracle: printf 'deploydash-fingerprint-fixture' | sha256sum,
        # hex-decoded and base64-encoded, with padding stripped exactly as
        # `ssh-keygen -E sha256` prints it.
        self.assertEqual(
            ssh_hostkey.sha256_fingerprint_for_key_bytes(
                b"deploydash-fingerprint-fixture",
            ),
            "SHA256:OUyfk2oaZBXykU2Jvx1eR2C6EHOkg8Z7ix5VUkT/IjI",
        )
        self.assertIsNone(ssh_hostkey.sha256_fingerprint_for_key_bytes(None))
        self.assertIsNone(ssh_hostkey.sha256_fingerprint_for_key_bytes(b""))
        self.assertIsNone(
            ssh_hostkey.sha256_fingerprint_for_key_bytes("not-bytes"),
        )

    def test_sha256_fingerprint_matches_live_ssh_keygen(self):
        keygen = shutil.which("ssh-keygen")
        if keygen is None:
            self.skipTest("ssh-keygen is unavailable")
        public_b64 = "AAAAC3NzaC1lZDI1NTE5AAAAIPc5RvnXTiDyXzF0Xxkqbmyl8uxn8hiwqCdiz9AmN5uP"
        key_line = f"fixture-host ssh-ed25519 {public_b64} deploydash-fixture\n"
        rendered = subprocess.run(
            [keygen, "-lf", "-", "-E", "sha256"],
            input=key_line,
            capture_output=True,
            text=True,
            check=True,
        )
        expected = rendered.stdout.split()[1]
        self.assertEqual(
            expected,
            "SHA256:q3pFppRK4cEVAhZTfHROpv61sBJSaAJvUrfJzKCoIQc",
        )
        self.assertEqual(
            ssh_hostkey.sha256_fingerprint_for_key_bytes(
                base64.b64decode(public_b64),
            ),
            expected,
        )

    def _connect_error_with_host_key_cause(self, explicit_cause):
        expected_key = SimpleNamespace(asbytes=lambda: b"expected-raw")
        got_key = SimpleNamespace(asbytes=lambda: b"got-raw")
        cause = RuntimeError("Host key for 1.2.3.4 does not match.")
        cause.got_key = got_key
        cause.expected_key = expected_key
        try:
            try:
                raise cause
            except RuntimeError as chained:
                if explicit_cause:
                    raise ConnectError("SSH host key error") from chained
                # Mirrors pyinfra's bare `raise ConnectError`, so this
                # exercises the implicit __context__ production walks.
                raise ConnectError("SSH host key error")  # noqa: B904
        except ConnectError as caught:
            return caught
        raise AssertionError("unreachable")

    def test_host_keys_from_exception_chain_reads_bad_host_key_cause(self):
        for explicit_cause in (False, True):
            with self.subTest(explicit_cause=explicit_cause):
                error = self._connect_error_with_host_key_cause(explicit_cause)
                expected_bytes, got_bytes = ssh_hostkey.host_keys_from_exception(error)
                self.assertEqual(expected_bytes, b"expected-raw")
                self.assertEqual(got_bytes, b"got-raw")

    def test_host_keys_from_exception_chain_stops_after_eight_links(self):
        current = RuntimeError("root")
        for index in range(10):
            wrapper = RuntimeError(f"wrap-{index}")
            wrapper.__cause__ = current
            current = wrapper
        self.assertEqual(
            ssh_hostkey.host_keys_from_exception(current),
            (None, None),
        )

    def test_host_keys_from_exception_chain_ignores_unusable_keys(self):
        self.assertEqual(
            ssh_hostkey.host_keys_from_exception(None),
            (None, None),
        )
        self.assertEqual(
            ssh_hostkey.host_keys_from_exception(RuntimeError("boom")),
            (None, None),
        )

        def _exploding_asbytes():
            raise RuntimeError("boom")

        broken = RuntimeError("boom")
        broken.got_key = SimpleNamespace(asbytes=_exploding_asbytes)
        broken.expected_key = SimpleNamespace(asbytes=lambda: "not-bytes")
        self.assertEqual(
            ssh_hostkey.host_keys_from_exception(broken),
            (None, None),
        )

    @patch("orchestrator.ssh_hostkey.subprocess.run")
    def test_build_payload_prefers_exception_keys_without_subprocess(
        self,
        run_mock,
    ):
        # Missing workstation binaries raise FileNotFoundError: the payload
        # must still carry both fingerprints from the failed handshake.
        run_mock.side_effect = FileNotFoundError("ssh-keygen")
        error = self._connect_error_with_host_key_cause(explicit_cause=False)

        result = ssh_hostkey.build_host_key_mismatch_payload(
            host="1.2.3.4",
            port=22,
            known_hosts_file="/nonexistent-known-hosts",
            error=error,
        )

        self.assertEqual(
            result["old_fingerprint"],
            "SHA256:bDlDjl2mKfkBc1Pc35xHt5UjaczTd+GFMgSlZIMxYOM",
        )
        self.assertEqual(
            result["new_fingerprint"],
            "SHA256:qdRodMJfPYNdmGnqF0+cRKRPVfYsgCCzDQZKQhNP4FE",
        )
        run_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
