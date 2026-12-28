# ComfyUI Node Check

[中文](README.md) · [New node authoring guide (Chinese)](skills/comfyui-node-check/references/authoring.md) · [Security & bounded-download guide (Chinese)](skills/comfyui-node-check/references/security.md) · [Translation checklist](skills/comfyui-node-check/references/translation.md) · [Acceptance guide (Chinese)](skills/comfyui-node-check/references/acceptance.md) · [Latest Release v1.2.0](https://github.com/allenflux/comfyui-node-check/releases)

> **Version Notice**: Always use the latest version (currently **`v1.2.0`** / `main`), which includes the offline custom node authoring guide, V1/V3 scaffolding (`scaffold.py`), pre-pack gated deterministic packaging (`pack.py`), workflow security & bounded-download static checks (RCE/`eval`/`exec`/shell/unsafe `pickle`/`yaml`, dynamic env reads, sensitive routes, unvalidated redirects, missing HTTP/download timeouts, unbounded downloads and infinite polling), hardcoded secret scanning, and Linux ELF `.so` validation. Pull or reinstall the plugin if you installed an earlier version.

Author, check, translate, package, and accept ComfyUI custom nodes with offline safety, OOM-resilient memory preflight, and workflow compatibility verification. Uses only the Python 3.11+ standard library—never imports the target node, contacts a server, or modifies the scanned target.

## Install in Codex / Claude Code / Agent Skills

```sh
codex plugin marketplace add allenflux/comfyui-node-check
codex plugin add comfyui-node-check@comfyui-node-check
```

- **Codex**: Start a new session and select **@ComfyUI Node Check**.
- **Claude Code**: Run `/plugin marketplace add allenflux/comfyui-node-check` then `/plugin install comfyui-node-check@comfyui-node-check`.
- **Generic Agent Skill (e.g., Antigravity)**: Copy `skills/comfyui-node-check` into `.agents/skills/comfyui-node-check`.

## Author a new offline custom node

```sh
git clone https://github.com/allenflux/comfyui-node-check.git
cd comfyui-node-check
S=skills/comfyui-node-check/scripts

# 1. Scaffold a V1 or V3 offline-safe, OOM-resilient node package
python3 -I "$S/scaffold.py" /tmp/my-node-offline \
  --name my-node-offline --node-id MyOfflineScale --publisher myorg \
  --repo https://github.com/myorg/my-node-offline --style v1

# 2. Verify the bundled offline reference example
python3 -I "$S/check.py" examples/offline-node --offline --strict

# 3. Package a clean deterministic ZIP + .zip.sha256 outside staging
python3 -I "$S/pack.py" examples/offline-node --out /tmp/dist
python3 -I "$S/check.py" /tmp/dist/example-offline-scale-1.0.0.zip --offline --strict
```

## Check a translation or port

```sh
S=skills/comfyui-node-check/scripts
python3 -I "$S/check.py" examples/translated --baseline examples/upstream --strict
python3 -I "$S/check.py" examples/translated/locales/zh/nodeDefs.json \
  --locale --baseline examples/translated/locales/en/nodeDefs.json --strict
python3 -I "$S/check.py" --help
```

Normal review accepts a folder, a Python file, a ZIP or a v1 manifest. Use `--locale` for a standalone pair of JSON files. Use `--strict` to fail on warnings, `--json` for all locations. Exit codes are 0 on success for the selected scope, 1 on findings or invalid data, 2 for argument errors.

## Offline packs and release evidence

Use two saved full `/object_info` responses from a clean, isolated target with no custom nodes and with only the reviewed pack enabled. Build the manifest for staging, package with `pack.py`, then collect a fresh observation after installing the exact final ZIP.

```sh
python3 -I "$S/observe.py" before.json after.json --module custom_nodes.demo --out observed.json
python3 -I "$S/check.py" demo.zip --offline --runtime observed.json --init-evidence record.json
# Complete the detached record using measurements and references to actual test runs.
python3 -I "$S/check.py" demo.zip --runtime observed.json --evidence record.json --accept pre
```

Record cold start in milliseconds, memory in bytes, and the OOM kill count delta. Clear ComfyUI cache (`POST /free`) before uncached workflow verification. Set each observed test to true only after it passes. For published artifacts use `--accept published --index index.json`. See [report fixtures](tests/test_cli.py) and the [workflow smoke suite](https://github.com/allenflux/comfyui-workflow-checks). Read [Privacy](PRIVACY.md) before sharing results.
