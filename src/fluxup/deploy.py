from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from fluxup import __version__


DEFAULT_VERSION = "0.1.1"
DEFAULT_RELEASE_ROOT = "https://greenpipe.partners/release/flux"
DEFAULT_PUBLIC_KEY_URL = "https://greenpipe.partners/release/flux/flux-release.pub"
DEFAULT_WORK_DIR = Path("/var/tmp/fluxup")
USER_AGENT = "fluxup/%s" % __version__


class FluxupError(RuntimeError):
    pass


@dataclass
class InstallOptions:
    manifest_url: Optional[str] = None
    manifest_path: Optional[Path] = None
    version: str = DEFAULT_VERSION
    release_root: str = DEFAULT_RELEASE_ROOT
    public_key_url: str = DEFAULT_PUBLIC_KEY_URL
    claim_token: str = ""
    events_url: str = ""
    work_dir: Path = field(default_factory=lambda: DEFAULT_WORK_DIR)
    json_output: bool = False
    dry_run: bool = False
    skip_signature: bool = False
    artifact: Optional[Path] = None
    allowed_hosts: str = "localhost,127.0.0.1"
    csrf_trusted_origins: str = ""
    web_bind: str = "0.0.0.0:8000"
    web_workers: int = 8
    web_threads: int = 2
    field_agent_base_port: int = 4850
    start: bool = True
    enable: bool = True
    database_url: str = ""
    database_url_env: str = ""
    external_postgres: bool = False


class Reporter:
    def __init__(self, *, json_output: bool, events_url: str, claim_token: str) -> None:
        self.json_output = json_output
        self.events_url = events_url
        self.claim_token = claim_token
        self.deployment_id = ""

    def emit(self, stage: str, state: str, message: str) -> None:
        payload = {
            "deployment_id": self.deployment_id,
            "stage": stage,
            "state": state,
            "message": message,
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        if self.json_output:
            print(json.dumps(payload, sort_keys=True), flush=True)
        else:
            print("[%s] %s: %s" % (state.upper(), stage, message), flush=True)
        self.post_event(payload)

    def post_event(self, payload: Dict[str, Any]) -> None:
        if not self.events_url:
            return
        data = json.dumps(payload).encode("utf-8")
        headers = request_headers(self.claim_token, accept="application/json")
        headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.events_url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=10):
                return
        except urllib.error.URLError:
            return


def plan(options: InstallOptions) -> Dict[str, Any]:
    manifest = load_manifest(options)
    return {
        "manifest": manifest.get("metadata", {}),
        "release": manifest["spec"]["release"],
        "installer_args": build_installer_args(manifest, dry_run=True),
    }


def apply(options: InstallOptions) -> int:
    reporter = Reporter(
        json_output=options.json_output,
        events_url=options.events_url,
        claim_token=options.claim_token,
    )
    manifest = load_manifest(options)
    metadata = manifest.get("metadata", {})
    release = manifest["spec"]["release"]
    deployment_id = str(metadata.get("deployment_id", "manual"))
    reporter.deployment_id = deployment_id
    if not reporter.events_url:
        reporter.events_url = manifest.get("spec", {}).get("reporting", {}).get("events_url", "")

    run_dir = options.work_dir / safe_name(deployment_id)
    download_dir = run_dir / "download"
    unpack_dir = run_dir / "unpack"
    download_dir.mkdir(parents=True, exist_ok=True)

    reporter.emit("manifest", "ok", "loaded FluxInstall manifest")
    sudo_command = None
    if options.dry_run:
        reporter.emit("preflight", "ok", "dry-run selected; host mutations limited to installer dry-run")
    else:
        sudo_command = ensure_unpack_tools(reporter)

    artifact = options.artifact or download_artifact(release, download_dir, reporter)
    verify_sha256(artifact, release["sha256"])
    reporter.emit("artifact", "ok", "verified artifact checksum")

    verify_release_signature(options, release, artifact, download_dir, reporter)

    reset_dir(unpack_dir)
    unpack_artifact(artifact, unpack_dir, reporter)
    source_dir = find_source_dir(unpack_dir, str(release["version"]))
    reporter.emit("unpack", "ok", "unpacked release artifact to %s" % source_dir)

    command = build_installer_args(manifest, dry_run=options.dry_run)
    reporter.emit("installer", "running", "running native installer")
    run_native_installer(
        command,
        cwd=source_dir,
        dry_run=options.dry_run,
        reporter=reporter,
        sudo_command=sudo_command,
    )
    reporter.emit("installer", "ok", "native installer completed")
    return 0


def load_manifest(options: InstallOptions) -> Dict[str, Any]:
    if options.manifest_url:
        raw = read_url(options.manifest_url, token=options.claim_token)
        manifest = parse_manifest(raw, "manifest URL")
    elif options.manifest_path:
        manifest = parse_manifest(options.manifest_path.read_bytes(), str(options.manifest_path))
    else:
        manifest = build_public_manifest(options)
    validate_manifest(manifest)
    return manifest


def parse_manifest(raw: bytes, source: str) -> Dict[str, Any]:
    try:
        loaded = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise FluxupError("FluxInstall manifests must be JSON: %s: %s" % (source, exc)) from exc
    if not isinstance(loaded, dict):
        raise FluxupError("FluxInstall manifest must be a JSON object: %s" % source)
    return loaded


def build_public_manifest(options: InstallOptions) -> Dict[str, Any]:
    version = options.version
    root = options.release_root.rstrip("/")
    release_dir = "%s/%s" % (root, version)
    artifact_name = "flux-%s.tar.zst" % version
    artifact_url = "%s/%s" % (release_dir, artifact_name)
    checksum_url = "%s/%s.sha256" % (release_dir, artifact_name)
    signature_url = "%s/%s.sig" % (release_dir, artifact_name)
    checksum_text = read_url(checksum_url).decode("utf-8")
    release = {
        "version": version,
        "artifact_url": artifact_url,
        "sha256": parse_checksum_text(checksum_text, artifact_name),
        "checksum_url": checksum_url,
        "signature_url": signature_url,
    }
    if options.public_key_url:
        release["public_key_url"] = options.public_key_url
    return {
        "apiVersion": "flux.greenpipe.partners/v1",
        "kind": "FluxInstall",
        "metadata": {"deployment_id": "public-%s" % version, "site": "public"},
        "spec": {
            "release": release,
            "target": generated_target(options),
            "database": generated_database(options),
            "services": generated_services(options),
        },
    }


def generated_target(options: InstallOptions) -> Dict[str, Any]:
    target = {"allowed_hosts": options.allowed_hosts, "web_bind": options.web_bind}
    if options.csrf_trusted_origins:
        target["csrf_trusted_origins"] = options.csrf_trusted_origins
    return target


def generated_database(options: InstallOptions) -> Dict[str, Any]:
    if options.database_url:
        return {"mode": "external", "database_url": options.database_url}
    if options.database_url_env:
        return {"mode": "external", "database_url_env": options.database_url_env}
    if options.external_postgres:
        return {"mode": "external", "database_url_env": "FLUX_DATABASE_URL"}
    return {"mode": "local"}


def generated_services(options: InstallOptions) -> Dict[str, Any]:
    return {
        "enable": options.enable,
        "start": options.start,
        "web_workers": options.web_workers,
        "web_threads": options.web_threads,
        "field_agent_base_port": options.field_agent_base_port,
    }


def validate_manifest(manifest: Dict[str, Any]) -> None:
    if manifest.get("apiVersion") != "flux.greenpipe.partners/v1":
        raise FluxupError("unsupported apiVersion")
    if manifest.get("kind") != "FluxInstall":
        raise FluxupError("unsupported manifest kind")
    spec = required_dict(manifest, "spec")
    release = required_dict(spec, "release")
    for key in ("version", "artifact_url", "sha256"):
        if not release.get(key):
            raise FluxupError("manifest spec.release.%s is required" % key)


def required_dict(value: Dict[str, Any], key: str) -> Dict[str, Any]:
    child = value.get(key)
    if not isinstance(child, dict):
        raise FluxupError("manifest %s must be an object" % key)
    return child


def parse_checksum_text(text: str, filename: str) -> str:
    fallback = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        digest = parts[0].lower()
        if not is_sha256_digest(digest):
            continue
        if len(parts) == 1:
            fallback = digest
            continue
        candidate_name = parts[-1].lstrip("*")
        if Path(candidate_name).name == filename:
            return digest
        fallback = fallback or digest
    if fallback:
        return fallback
    raise FluxupError("checksum file did not contain a valid sha256 for %s" % filename)


def is_sha256_digest(value: str) -> bool:
    return len(value) == 64 and all(char in "0123456789abcdef" for char in value.lower())


def read_url(url: str, token: str = "", *, timeout: int = 60) -> bytes:
    request = urllib.request.Request(url, headers=request_headers(token))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.URLError as exc:
        raise FluxupError("failed to fetch %s: %s" % (url, exc)) from exc


def request_headers(token: str = "", *, accept: str = "application/octet-stream") -> Dict[str, str]:
    headers = {"Accept": accept, "User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = "Bearer %s" % token
        headers["X-Flux-Claim-Token"] = token
    return headers


def download_artifact(release: Dict[str, Any], download_dir: Path, reporter: Reporter) -> Path:
    url = str(release["artifact_url"])
    filename = Path(urllib.parse.urlparse(url).path).name
    if not filename:
        raise FluxupError("artifact_url must end with a filename")
    target = download_dir / filename
    reporter.emit("artifact", "running", "downloading %s" % url)
    request = urllib.request.Request(url, headers=request_headers())
    try:
        with urllib.request.urlopen(request, timeout=120) as response, target.open("wb") as file_obj:
            shutil.copyfileobj(response, file_obj)
    except urllib.error.URLError as exc:
        raise FluxupError("failed to download artifact: %s" % exc) from exc
    return target


def verify_sha256(path: Path, expected: str) -> None:
    normalized = expected.strip().lower()
    if not is_sha256_digest(normalized):
        raise FluxupError("manifest sha256 must be a 64-character hex digest")
    digest = hashlib.sha256()
    with path.open("rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if actual != normalized:
        raise FluxupError("artifact checksum mismatch: expected %s got %s" % (normalized, actual))


def verify_release_signature(
    options: InstallOptions,
    release: Dict[str, Any],
    artifact: Path,
    download_dir: Path,
    reporter: Reporter,
) -> None:
    if options.skip_signature:
        reporter.emit("signature", "skipped", "signature verification skipped by operator flag")
        return
    signature_url = release.get("signature_url")
    if not signature_url:
        raise FluxupError("manifest spec.release.signature_url is required unless --skip-signature")
    if not shutil.which("gpg"):
        raise FluxupError("gpg is required for signature verification")
    signature = download_file(str(signature_url), download_dir, reporter, "signature")
    public_key_url = release.get("public_key_url")
    if public_key_url:
        public_key = download_file(str(public_key_url), download_dir, reporter, "public-key")
        verify_signature_with_temp_keyring(signature, artifact, public_key)
    else:
        run_subprocess(["gpg", "--verify", str(signature), str(artifact)])
    reporter.emit("signature", "ok", "verified release signature")


def download_file(url: str, download_dir: Path, reporter: Reporter, stage: str) -> Path:
    filename = Path(urllib.parse.urlparse(url).path).name
    if not filename:
        raise FluxupError("URL must end with a filename: %s" % url)
    target = download_dir / filename
    reporter.emit(stage, "running", "downloading %s" % url)
    request = urllib.request.Request(url, headers=request_headers())
    try:
        with urllib.request.urlopen(request, timeout=60) as response, target.open("wb") as file_obj:
            shutil.copyfileobj(response, file_obj)
    except urllib.error.URLError as exc:
        raise FluxupError("failed to download %s: %s" % (url, exc)) from exc
    return target


def verify_signature_with_temp_keyring(signature: Path, artifact: Path, public_key: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="fluxup-gnupg-") as temp_name:
        gnupg_home = Path(temp_name)
        gnupg_home.chmod(stat.S_IRWXU)
        run_subprocess(["gpg", "--homedir", str(gnupg_home), "--batch", "--import", str(public_key)])
        run_subprocess(
            ["gpg", "--homedir", str(gnupg_home), "--batch", "--verify", str(signature), str(artifact)]
        )


def ensure_unpack_tools(reporter: Reporter) -> Optional[str]:
    if shutil.which("tar") and shutil.which("zstd"):
        return None
    sudo_command = None
    if needs_elevation(dry_run=False):
        sudo_command = request_sudo(reporter)
    distro = detect_distro_family()
    reporter.emit("bootstrap-packages", "running", "installing tar/zstd bootstrap dependencies")
    if distro == "apt":
        run_privileged_subprocess(["apt-get", "update"], sudo_command=sudo_command)
        run_privileged_subprocess(
            ["apt-get", "install", "-y", "tar", "zstd", "ca-certificates", "gnupg"],
            sudo_command=sudo_command,
        )
    elif distro == "dnf":
        manager = shutil.which("dnf") or shutil.which("yum") or "dnf"
        run_privileged_subprocess(
            [manager, "install", "-y", "tar", "zstd", "ca-certificates", "gnupg"],
            sudo_command=sudo_command,
        )
    else:
        raise FluxupError("unsupported distro for bootstrap dependency install")
    return sudo_command


def needs_elevation(*, dry_run: bool) -> bool:
    return not dry_run and hasattr(os, "geteuid") and os.geteuid() != 0


def request_sudo(reporter: Reporter) -> str:
    sudo_command = shutil.which("sudo")
    if not sudo_command:
        raise FluxupError("Flux install requires root but sudo is not installed; re-run with sudo")
    reporter.emit("elevation", "running", "Flux install requires root; requesting sudo credentials")
    try:
        run_subprocess([sudo_command, "-v"])
    except FluxupError as exc:
        raise FluxupError("sudo elevation failed; re-run with sudo or fix sudo access") from exc
    reporter.emit("elevation", "ok", "sudo credentials accepted")
    return sudo_command


def run_privileged_subprocess(command: list[str], *, sudo_command: Optional[str]) -> None:
    run_subprocess(privileged_command(command, sudo_command=sudo_command))


def run_native_installer(
    command: list[str],
    *,
    cwd: Path,
    dry_run: bool,
    reporter: Reporter,
    sudo_command: Optional[str] = None,
) -> None:
    if needs_elevation(dry_run=dry_run):
        sudo_command = sudo_command or request_sudo(reporter)
    run_subprocess(privileged_command(command, sudo_command=sudo_command), cwd=cwd)


def privileged_command(command: list[str], *, sudo_command: Optional[str]) -> list[str]:
    if not sudo_command:
        return command
    return [sudo_command, *command]


def detect_distro_family() -> str:
    os_release = Path("/etc/os-release")
    data = {}
    if os_release.exists():
        for line in os_release.read_text(encoding="utf-8").splitlines():
            if "=" not in line or line.startswith("#"):
                continue
            key, value = line.split("=", 1)
            data[key] = value.strip().strip('"').lower()
    ids = set([data.get("ID", "")]) | set(data.get("ID_LIKE", "").split())
    if ids & {"ubuntu", "debian"}:
        return "apt"
    if ids & {"rhel", "fedora", "centos", "rocky", "almalinux"}:
        return "dnf"
    return "unknown"


def reset_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)


def unpack_artifact(artifact: Path, unpack_dir: Path, reporter: Reporter) -> None:
    reporter.emit("unpack", "running", "extracting %s" % artifact.name)
    run_subprocess(["tar", "--zstd", "-xf", str(artifact), "-C", str(unpack_dir)])


def find_source_dir(unpack_dir: Path, version: str) -> Path:
    expected = unpack_dir / ("flux-%s" % version)
    if expected.exists():
        return expected
    dirs = [path for path in unpack_dir.iterdir() if path.is_dir()]
    if len(dirs) == 1:
        return dirs[0]
    raise FluxupError("artifact must unpack to one source directory")


def build_installer_args(manifest: Dict[str, Any], *, dry_run: bool) -> list[str]:
    spec = manifest["spec"]
    target = spec.get("target", {})
    database = spec.get("database", {})
    services = spec.get("services", {})
    command = ["python3", "install/flux_installer.py"]
    if dry_run:
        command.append("--dry-run")
    if services.get("start"):
        command.append("--start")
    if services.get("enable") is False:
        command.append("--no-enable")
    add_option(command, "--allowed-hosts", target.get("allowed_hosts"))
    add_option(command, "--csrf-trusted-origins", target.get("csrf_trusted_origins"))
    add_option(command, "--web-bind", target.get("web_bind"))
    add_option(command, "--web-workers", services.get("web_workers"))
    add_option(command, "--web-threads", services.get("web_threads"))
    add_option(command, "--field-agent-base-port", services.get("field_agent_base_port"))
    if database.get("mode") == "external":
        database_url = database.get("database_url") or os.environ.get(
            database.get("database_url_env", "FLUX_DATABASE_URL")
        )
        if not database_url:
            raise FluxupError("external database mode requires database_url or FLUX_DATABASE_URL")
        command.extend(["--database-url", str(database_url), "--skip-postgres-setup"])
    return command


def add_option(command: list[str], flag: str, value: Any) -> None:
    if value is None or value == "":
        return
    command.extend([flag, str(value)])


def run_subprocess(command: list[str], *, cwd: Optional[Path] = None) -> None:
    try:
        subprocess.run(command, cwd=str(cwd) if cwd else None, check=True)
    except subprocess.CalledProcessError as exc:
        raise FluxupError("command failed with exit code %s: %s" % (exc.returncode, command)) from exc


def safe_name(value: str) -> str:
    return "".join(char if char.isalnum() or char in "._-" else "_" for char in value) or "manual"


def doctor_payload(options: InstallOptions) -> Dict[str, Any]:
    tools = {name: bool(shutil.which(name)) for name in ("python3", "tar", "zstd", "gpg")}
    release = {
        "version": options.version,
        "release_root": options.release_root.rstrip("/"),
        "checksum_url": "%s/%s/flux-%s.tar.zst.sha256"
        % (options.release_root.rstrip("/"), options.version, options.version),
    }
    return {"distro": detect_distro_family(), "tools": tools, "release": release}
