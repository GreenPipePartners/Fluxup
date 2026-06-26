# fluxup

`fluxup` is the small public bootstrap CLI for installing Flux from signed GreenPipe release artifacts.

```bash
uvx fluxup init
```

The package does not contain the Flux platform runtime. It downloads the selected Flux release artifact from GreenPipe, verifies checksum/signature metadata, unpacks it, and runs the native installer on the target host.

`fluxup init` runs download and verification as the current user, then requests `sudo` only when host mutation is required for bootstrap packages or the native installer.

## Commands

```bash
fluxup init
fluxup init --version 0.1.1
fluxup init --manifest-url https://greenpipe.partners/api/flux/deployments/dep_123/manifest --claim-token TOKEN
fluxup plan
fluxup doctor
```

Use `--dry-run` to verify the deployment flow without mutating system paths:

```bash
fluxup init --dry-run --skip-signature
```

`--skip-signature` should be limited to preview/testing installs.
