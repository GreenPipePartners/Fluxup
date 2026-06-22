from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from fluxup import cli, deploy
from fluxup.deploy import FluxupError, InstallOptions


def test_parse_checksum_text_selects_named_artifact() -> None:
    expected = "a" * 64
    other = "b" * 64
    text = "%s  other.tar.zst\n%s  flux-0.1.0.tar.zst\n" % (other, expected)
    assert deploy.parse_checksum_text(text, "flux-0.1.0.tar.zst") == expected


def test_verify_sha256_accepts_matching_file(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.tar.zst"
    artifact.write_bytes(b"flux")
    deploy.verify_sha256(artifact, hashlib.sha256(b"flux").hexdigest())


def test_verify_sha256_rejects_mismatch(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.tar.zst"
    artifact.write_bytes(b"flux")
    with pytest.raises(FluxupError):
        deploy.verify_sha256(artifact, "0" * 64)


def test_build_public_manifest_uses_greenpipe_release_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    digest = "c" * 64

    def fake_read_url(url: str, token: str = "", *, timeout: int = 60) -> bytes:
        assert url == "https://greenpipe.partners/release/flux/0.1.0/flux-0.1.0.tar.zst.sha256"
        return ("%s  flux-0.1.0.tar.zst\n" % digest).encode()

    monkeypatch.setattr(deploy, "read_url", fake_read_url)
    manifest = deploy.build_public_manifest(InstallOptions())
    release = manifest["spec"]["release"]
    assert release["artifact_url"] == "https://greenpipe.partners/release/flux/0.1.0/flux-0.1.0.tar.zst"
    assert release["checksum_url"].endswith("flux-0.1.0.tar.zst.sha256")
    assert release["signature_url"].endswith("flux-0.1.0.tar.zst.sig")
    assert release["public_key_url"] == "https://greenpipe.partners/release/flux/flux-release.pub"
    assert release["sha256"] == digest


def test_build_installer_args_maps_manifest_to_native_installer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLUX_DATABASE_URL", "postgres://flux:secret@db/flux")
    manifest = {
        "apiVersion": "flux.greenpipe.partners/v1",
        "kind": "FluxInstall",
        "spec": {
            "release": {
                "version": "0.1.0",
                "artifact_url": "https://example.test/flux-0.1.0.tar.zst",
                "sha256": "d" * 64,
            },
            "target": {"allowed_hosts": "flux.example", "web_bind": "0.0.0.0:9000"},
            "database": {"mode": "external", "database_url_env": "FLUX_DATABASE_URL"},
            "services": {"enable": False, "start": True, "web_workers": 4, "web_threads": 1},
        },
    }
    command = deploy.build_installer_args(manifest, dry_run=True)
    assert command[:3] == ["python3", "install/flux_installer.py", "--dry-run"]
    assert "--start" in command
    assert "--no-enable" in command
    assert command[command.index("--allowed-hosts") + 1] == "flux.example"
    assert command[command.index("--web-bind") + 1] == "0.0.0.0:9000"
    assert command[command.index("--database-url") + 1] == "postgres://flux:secret@db/flux"
    assert "--skip-postgres-setup" in command


def test_cli_plan_accepts_local_manifest(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    manifest = {
        "apiVersion": "flux.greenpipe.partners/v1",
        "kind": "FluxInstall",
        "metadata": {"deployment_id": "dep_test"},
        "spec": {
            "release": {
                "version": "0.1.0",
                "artifact_url": "https://example.test/flux-0.1.0.tar.zst",
                "sha256": "e" * 64,
            },
            "target": {"allowed_hosts": "localhost"},
            "database": {"mode": "local"},
            "services": {"enable": True, "start": False},
        },
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert cli.main(["plan", "--manifest", str(manifest_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["manifest"] == {"deployment_id": "dep_test"}
    assert payload["installer_args"][0:2] == ["python3", "install/flux_installer.py"]


def test_cli_init_version_selects_flux_release_version() -> None:
    args = cli.build_parser().parse_args(["init", "--version", "0.2.0"])
    options = cli.options_from_args(args)
    assert options.version == "0.2.0"
