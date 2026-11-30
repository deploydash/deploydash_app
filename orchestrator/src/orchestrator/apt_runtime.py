"""Own the bounded dpkg-lock policy for Ubuntu host package operations."""

APT_LOCK_TIMEOUT_SECONDS = 300
APT_LOCK_TIMEOUT_CONFIG = f'DPkg::Lock::Timeout "{APT_LOCK_TIMEOUT_SECONDS}";\n'
_APT_LOCK_WAIT_MESSAGE = (
    f"Waiting for Ubuntu's package manager (up to {APT_LOCK_TIMEOUT_SECONDS} seconds)."
)


def apt_lock_notice_command() -> str:
    """Explain an observed package-manager wait before apt begins blocking."""
    return (
        "if command -v fuser >/dev/null 2>&1 "
        "&& fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1; then "
        f'printf "%s\\n" "{_APT_LOCK_WAIT_MESSAGE}"; '
        "fi"
    )


def apt_get_command(arguments: str) -> str:
    """Apply the one bounded lock policy to a trusted internal apt-get action."""
    return (
        f"{apt_lock_notice_command()}; "
        "DEBIAN_FRONTEND=noninteractive "
        f"apt-get -o DPkg::Lock::Timeout={APT_LOCK_TIMEOUT_SECONDS} {arguments}"
    )


def ubuntu_metadata_probe_command() -> str:
    """Verify fresh Ubuntu release metadata using the host's APT configuration."""
    return r"""set -eu
. /etc/os-release
probe_dir=$(mktemp -d)
trap 'rm -rf -- "$probe_dir"' EXIT
chmod 0711 "$probe_dir"
mkdir "$probe_dir/lists"
# Skip index downloads and update hooks. APT still authenticates Release files.
printf '%s\n' '#clear Acquire::IndexTargets;' '#clear APT::Update;' > "$probe_dir/apt.conf"
if ! timeout 18s apt-get -c "$probe_dir/apt.conf" \
    -o Dir::State::lists="$probe_dir/lists" \
    -o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache= \
    -o Acquire::Retries=0 --error-on=any update >/dev/null 2>&1; then
    printf '%s\n' 'APT could not retrieve or verify release metadata from the configured sources.'
    exit 1
fi
for metadata in "$probe_dir/lists/"*_InRelease "$probe_dir/lists/"*_Release; do
    if [ -f "$metadata" ] && grep -Fxq 'Origin: Ubuntu' "$metadata" \
        && grep -Fxq "Codename: ${VERSION_CODENAME:-}" "$metadata"; then
        printf '%s\n' 'APT verified fresh Ubuntu release metadata.'
        exit 0
    fi
done
printf '%s\n' 'The configured APT sources did not provide metadata for this Ubuntu release.'
exit 1"""
