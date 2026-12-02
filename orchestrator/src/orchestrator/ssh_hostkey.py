import base64
import hashlib
import subprocess

from .addressing import format_host_port, normalize_host


def host_key_mismatch_message(*, known_hosts_file):
    if known_hosts_file:
        return (
            "This server's identity looks different from what Deploy Dash "
            "saved before. Review the old and new fingerprints, then "
            "confirm the change if you expected it."
        )
    return (
        "This server's identity looks different from what Deploy Dash "
        "saved before. Review the fingerprint details, then confirm the "
        "change if you expected it."
    )


def is_host_key_mismatch_error(error_message):
    lowered = error_message.lower()
    return (
        ("host key" in lowered and "does not match" in lowered)
        or "remote host identification has changed" in lowered
        or "ssh host key error" in lowered
    )


def read_known_host_fingerprint(*, host, port, known_hosts_file):
    normalized_host = normalize_host(host)
    if not known_hosts_file or normalized_host is None:
        return None

    entries = [normalized_host]
    if port is not None:
        entries.append(format_host_port(normalized_host, port))

    for entry in entries:
        try:
            found = subprocess.run(
                ["ssh-keygen", "-F", entry, "-f", known_hosts_file],
                check=False,
                capture_output=True,
                text=True,
            )
        except Exception:
            continue
        if found.returncode != 0 or not found.stdout.strip():
            continue
        fingerprint = _fingerprint_for_key_material(found.stdout)
        if fingerprint:
            return fingerprint
    return None


def scan_remote_host_fingerprint(*, host, port):
    normalized_host = normalize_host(host)
    if normalized_host is None:
        return None
    try:
        keyscan = subprocess.run(
            [
                "ssh-keyscan",
                "-T",
                "5",
                "-p",
                str(port or 22),
                normalized_host,
            ],
            check=False,
            capture_output=True,
            text=True,
        )
    except Exception:
        return None
    if keyscan.returncode != 0 or not (keyscan.stdout or "").strip():
        return None
    return _fingerprint_for_key_material(keyscan.stdout)


def sha256_fingerprint_for_key_bytes(key_bytes):
    """Render raw key bytes exactly as `ssh-keygen -E sha256` prints them."""
    if not isinstance(key_bytes, bytes) or not key_bytes:
        return None
    digest = hashlib.sha256(key_bytes).digest()
    encoded = base64.b64encode(digest).decode("ascii").rstrip("=")
    return f"SHA256:{encoded}"


def _key_bytes_from_pkey(key):
    asbytes = getattr(key, "asbytes", None)
    if not callable(asbytes):
        return None
    try:
        raw = asbytes()
    except Exception:
        return None
    return raw if isinstance(raw, bytes) and raw else None


def host_keys_from_exception(error):
    """Recover (expected, got) raw key bytes from a failed SSH handshake.

    The SSH layer reports a changed host key as an exception carrying the
    key it expected and the key the server presented; the connector wraps
    that failure, so walk the cause/context chain to find it. Duck-typed
    on purpose: the orchestrator must not import the connector's SSH
    library directly, and anything unusable reads as absent.
    """
    current = error
    for _ in range(8):
        if current is None:
            break
        got = _key_bytes_from_pkey(getattr(current, "got_key", None))
        expected = _key_bytes_from_pkey(getattr(current, "expected_key", None))
        if got is not None or expected is not None:
            return expected, got
        current = getattr(current, "__cause__", None) or getattr(current, "__context__", None)
    return None, None


def build_host_key_mismatch_payload(
    *,
    host,
    port,
    known_hosts_file,
    error=None,
):
    expected_bytes, got_bytes = host_keys_from_exception(error)
    old_fingerprint = sha256_fingerprint_for_key_bytes(expected_bytes)
    if old_fingerprint is None:
        old_fingerprint = read_known_host_fingerprint(
            host=host,
            port=port,
            known_hosts_file=known_hosts_file,
        )
    new_fingerprint = sha256_fingerprint_for_key_bytes(got_bytes)
    if new_fingerprint is None:
        new_fingerprint = scan_remote_host_fingerprint(host=host, port=port)
    return {
        "host": normalize_host(host) or host,
        "port": port,
        "known_hosts_file": known_hosts_file,
        "old_fingerprint": old_fingerprint,
        "new_fingerprint": new_fingerprint,
    }


def _fingerprint_for_key_material(key_material):
    try:
        fingerprint = subprocess.run(
            ["ssh-keygen", "-lf", "-", "-E", "sha256"],
            input=key_material,
            check=False,
            capture_output=True,
            text=True,
        )
    except Exception:
        return None
    if fingerprint.returncode != 0:
        return None
    line = (fingerprint.stdout or "").strip().splitlines()
    if not line:
        return None
    parts = line[0].split()
    if len(parts) < 2:
        return None
    return parts[1]
