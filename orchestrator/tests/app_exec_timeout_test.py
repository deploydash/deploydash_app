"""Live-container proof that one-off command timeouts kill the tree.

The unit suite pins the wrapper shape; these tests run the rendered wrapper
against a real container, because timeout/kill semantics (docker exec client
death, orphaned grandchildren, dash quoting) cannot be mocked into existence.

Skipped wherever no Docker daemon answers. The managed-server path runs the
same wrapper under the same /bin/sh, so a green run here covers it.
"""

import re
import shutil
import subprocess
import time
import unittest
from types import SimpleNamespace

from orchestrator.app_runtime_parts import command_execution


def _docker_daemon_answers():
    if shutil.which("docker") is None:
        return False
    try:
        rendered = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return rendered.returncode == 0


def _first_available_image():
    for candidate in (
        "debian:bookworm-slim",
        "ubuntu:24.04",
        "alpine:latest",
    ):
        try:
            rendered = subprocess.run(
                ["docker", "image", "inspect", candidate],
                capture_output=True,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if rendered.returncode == 0:
            return candidate
    return None


class TestAppExecTimeoutLive(unittest.TestCase):
    CONTAINER = "deploydash-app-exec-timeout-probe"

    @classmethod
    def setUpClass(cls):
        if not _docker_daemon_answers():
            raise unittest.SkipTest("no Docker daemon answers")
        image = _first_available_image()
        if image is None:
            raise unittest.SkipTest("no probe image is present locally")
        subprocess.run(
            ["docker", "rm", "-f", cls.CONTAINER],
            capture_output=True,
            timeout=30,
        )
        started = subprocess.run(
            ["docker", "run", "-d", "--name", cls.CONTAINER, image, "sleep", "600"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if started.returncode != 0:
            raise unittest.SkipTest(f"could not start probe container: {started.stderr}")

    @classmethod
    def tearDownClass(cls):
        subprocess.run(
            ["docker", "rm", "-f", cls.CONTAINER],
            capture_output=True,
            timeout=30,
        )

    def _render(self, command, timeout_seconds):
        app_config = SimpleNamespace(container_name=self.CONTAINER)
        return command_execution._app_exec_shell_command(
            app_config,
            command,
            timeout_seconds=timeout_seconds,
        )

    def _container_top(self):
        rendered = subprocess.run(
            ["docker", "top", self.CONTAINER, "-o", "pid,args"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return rendered.stdout

    def _container_has_file(self, path):
        rendered = subprocess.run(
            ["docker", "exec", self.CONTAINER, "sh", "-c", f"test -f {path} && echo yes"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return "yes" in rendered.stdout

    def test_timeout_kills_the_container_side_tree(self):
        marker = "/tmp/deploydash-qa-timeout-completed"
        subprocess.run(
            ["docker", "exec", self.CONTAINER, "sh", "-c", f"rm -f {marker}"],
            capture_output=True,
            timeout=30,
        )
        wrapper = self._render(
            "sleep 60; touch /tmp/deploydash-qa-timeout-completed",
            timeout_seconds=3,
        )
        started = time.monotonic()
        rendered = subprocess.run(
            ["sh", "-c", wrapper],
            capture_output=True,
            text=True,
            timeout=60,
        )
        elapsed = time.monotonic() - started

        self.assertEqual(rendered.returncode, 0)
        self.assertIn("__DEPLOYDASH_APP_EXEC_TIMEOUT__", rendered.stdout)
        self.assertIn("__DEPLOYDASH_APP_EXEC_EXIT_CODE__=124", rendered.stdout)
        self.assertLess(elapsed, 25)
        # The sequenced marker must never appear: the shell died first.
        self.assertFalse(self._container_has_file(marker))
        # The command and its child are gone; the container lives on.
        time.sleep(2)
        top = self._container_top()
        self.assertIsNone(re.search(r"\bsleep 60\b", top))
        self.assertIn("sleep 600", top)

    def test_timeout_kills_sibling_subtrees(self):
        # A branching tree: the middle shell forks two sleepers. The
        # collector recurses per child, so a shared (non-local) root skips
        # every sibling after the first one's subtree (PR #123 review).
        wrapper = self._render(
            "sh -c 'sleep 60 & sleep 60 & wait'",
            timeout_seconds=3,
        )
        rendered = subprocess.run(
            ["sh", "-c", wrapper],
            capture_output=True,
            text=True,
            timeout=60,
        )

        self.assertIn("__DEPLOYDASH_APP_EXEC_TIMEOUT__", rendered.stdout)
        time.sleep(2)
        top = self._container_top()
        self.assertIsNone(re.search(r"\bsleep 60\b", top))
        self.assertIn("sleep 600", top)

    def test_success_reports_output_and_cleans_up(self):
        wrapper = self._render("echo hello-timeout-probe", timeout_seconds=30)
        rendered = subprocess.run(
            ["sh", "-c", wrapper],
            capture_output=True,
            text=True,
            timeout=60,
        )

        self.assertEqual(rendered.returncode, 0)
        self.assertIn("hello-timeout-probe", rendered.stdout)
        self.assertNotIn("__DEPLOYDASH_APP_EXEC_TIMEOUT__", rendered.stdout)
        self.assertIn("__DEPLOYDASH_APP_EXEC_EXIT_CODE__=0", rendered.stdout)
        leftovers = subprocess.run(
            [
                "docker",
                "exec",
                self.CONTAINER,
                "sh",
                "-c",
                "ls /tmp/deploydash-app-exec-*.pid 2>/dev/null || true",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()
        self.assertEqual(leftovers, "")


if __name__ == "__main__":
    unittest.main()
