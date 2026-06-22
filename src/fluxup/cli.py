from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

from fluxup import __version__
from fluxup.deploy import (
    DEFAULT_PUBLIC_KEY_URL,
    DEFAULT_RELEASE_ROOT,
    DEFAULT_VERSION,
    DEFAULT_WORK_DIR,
    FluxupError,
    InstallOptions,
    apply,
    doctor_payload,
    plan,
)


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        options = options_from_args(args)
        if args.command == "init":
            return apply(options)
        if args.command == "plan":
            print(json.dumps(plan(options), indent=2, sort_keys=True))
            return 0
        if args.command == "doctor":
            payload = doctor_payload(options)
            if args.json:
                print(json.dumps(payload, indent=2, sort_keys=True))
            else:
                print_doctor(payload)
            return 0 if all(payload["tools"].values()) else 1
    except FluxupError as exc:
        if getattr(args, "json", False):
            print(json.dumps({"stage": "fluxup", "state": "error", "message": str(exc)}), file=sys.stderr)
        else:
            print("fluxup: %s" % exc, file=sys.stderr)
        return 1
    raise AssertionError("unhandled command")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Install Flux from GreenPipe release artifacts.")
    parser.add_argument("--version", action="version", version="fluxup %s" % __version__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="Download, verify, and install Flux.")
    add_manifest_args(init_parser)
    add_release_args(init_parser)
    add_install_args(init_parser)
    init_parser.add_argument("--dry-run", action="store_true", help="Pass --dry-run to the native installer.")
    init_parser.add_argument(
        "--skip-signature", action="store_true", help="Skip GPG signature verification. Preview use only."
    )
    init_parser.add_argument("--artifact", type=Path, help="Use a local release artifact instead of downloading.")

    plan_parser = subparsers.add_parser("plan", help="Print the manifest and installer command plan.")
    add_manifest_args(plan_parser)
    add_release_args(plan_parser)
    add_install_args(plan_parser)

    doctor_parser = subparsers.add_parser("doctor", help="Check local bootstrap prerequisites.")
    add_release_args(doctor_parser)
    doctor_parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def add_manifest_args(parser: argparse.ArgumentParser) -> None:
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--manifest-url", help="HTTPS URL returning a FluxInstall JSON manifest.")
    source.add_argument("--manifest", type=Path, help="Local FluxInstall JSON manifest path.")
    parser.add_argument("--claim-token", default="", help="One-time managed deployment token.")
    parser.add_argument("--events-url", default="", help="Deployment event callback URL override.")
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR)
    parser.add_argument("--json", action="store_true", help="Emit JSON-lines status events.")


def add_release_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--version",
        "--flux-version",
        dest="flux_version",
        default=DEFAULT_VERSION,
        help="Flux release version to install.",
    )
    parser.add_argument("--release-root", default=DEFAULT_RELEASE_ROOT, help="GreenPipe Flux release root URL.")
    parser.add_argument(
        "--public-key-url",
        default=DEFAULT_PUBLIC_KEY_URL,
        help="Release signing public key URL. Empty string disables key download.",
    )


def add_install_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--allowed-hosts", default="localhost,127.0.0.1")
    parser.add_argument("--csrf-trusted-origins", default="")
    parser.add_argument("--web-bind", default="0.0.0.0:8000")
    parser.add_argument("--web-workers", type=int, default=8)
    parser.add_argument("--web-threads", type=int, default=2)
    parser.add_argument("--field-agent-base-port", type=int, default=4850)
    parser.add_argument("--no-start", action="store_true", help="Do not start services after install.")
    parser.add_argument("--no-enable", action="store_true", help="Do not enable services at boot.")
    parser.add_argument("--external-postgres", action="store_true", help="Use FLUX_DATABASE_URL for Postgres.")
    parser.add_argument("--database-url", default="", help="External DATABASE_URL. Prefer --database-url-env.")
    parser.add_argument("--database-url-env", default="", help="Environment variable containing DATABASE_URL.")


def options_from_args(args: argparse.Namespace) -> InstallOptions:
    return InstallOptions(
        manifest_url=getattr(args, "manifest_url", None),
        manifest_path=getattr(args, "manifest", None),
        version=getattr(args, "flux_version", DEFAULT_VERSION),
        release_root=getattr(args, "release_root", DEFAULT_RELEASE_ROOT),
        public_key_url=getattr(args, "public_key_url", DEFAULT_PUBLIC_KEY_URL),
        claim_token=getattr(args, "claim_token", ""),
        events_url=getattr(args, "events_url", ""),
        work_dir=getattr(args, "work_dir", DEFAULT_WORK_DIR),
        json_output=getattr(args, "json", False),
        dry_run=getattr(args, "dry_run", False),
        skip_signature=getattr(args, "skip_signature", False),
        artifact=getattr(args, "artifact", None),
        allowed_hosts=getattr(args, "allowed_hosts", "localhost,127.0.0.1"),
        csrf_trusted_origins=getattr(args, "csrf_trusted_origins", ""),
        web_bind=getattr(args, "web_bind", "0.0.0.0:8000"),
        web_workers=getattr(args, "web_workers", 8),
        web_threads=getattr(args, "web_threads", 2),
        field_agent_base_port=getattr(args, "field_agent_base_port", 4850),
        start=not getattr(args, "no_start", False),
        enable=not getattr(args, "no_enable", False),
        database_url=getattr(args, "database_url", ""),
        database_url_env=getattr(args, "database_url_env", ""),
        external_postgres=getattr(args, "external_postgres", False),
    )


def print_doctor(payload: dict) -> None:
    print("Fluxup doctor")
    print("distro: %s" % payload["distro"])
    for name, present in sorted(payload["tools"].items()):
        print("%s: %s" % (name, "ok" if present else "missing"))
    print("release: %s" % payload["release"]["checksum_url"])


if __name__ == "__main__":
    raise SystemExit(main())
