# ComfyUI Node Check

[中文](README.md) · [Translation checklist](skills/comfyui-node-check/references/translation.md) · [Acceptance guide in Chinese](skills/comfyui-node-check/references/acceptance.md)

Check whether a ComfyUI custom node translation or port preserves existing workflows. Compare node IDs, input names, defaults, choices, port order, outputs, locale keys and placeholders. Review Python startup paths, installation side effects and offline ZIP evidence. The checker uses the Python 3.11+ standard library. It does not import the node, contact a server, or modify the target.

## Install in Codex

```sh
codex plugin marketplace add allenflux/comfyui-node-check
codex plugin add comfyui-node-check@comfyui-node-check
```

Start a new session and select **@ComfyUI Node Check**. Try “Compare ./translated with ./original. Check that existing workflows still load and explain what needs testing in ComfyUI.”

## Run directly

```sh
git clone https://github.com/allenflux/comfyui-node-check.git
cd comfyui-node-check
S=skills/comfyui-node-check/scripts
python3 -I "$S/check.py" examples/translated --baseline examples/upstream --strict
python3 -I "$S/check.py" examples/translated/locales/zh/nodeDefs.json \
  --locale --baseline examples/translated/locales/en/nodeDefs.json --strict
python3 -I "$S/check.py" --help
```

Replace the sample paths with your own. Normal review accepts a folder, a Python file, a ZIP or a v1 manifest. Use `--locale` for a standalone pair of JSON files. Use `--strict` to fail on warnings, `--json` for all locations. Exit codes are 0 on success for the selected scope, 1 on findings or invalid data, 2 for argument errors. [GitHub Actions example](README.md#在其他仓库的-pr-里运行).

## Offline packs and release evidence

Use two saved full `/object_info` responses from a clean, isolated target with no custom nodes and with only the reviewed pack enabled. Build the manifest for staging, then collect a fresh observation after installing the exact final ZIP. Pin the ZIP with a trusted sibling `.zip.sha256` or `--sha256`.

```sh
python3 -I "$S/observe.py" before.json after.json --module custom_nodes.demo --out observed.json
python3 -I "$S/check.py" demo.zip --offline --runtime observed.json --init-evidence record.json
# Complete the detached record using measurements and references to actual test runs.
python3 -I "$S/check.py" demo.zip --runtime observed.json --evidence record.json --accept pre
```

Record cold start in milliseconds, memory in bytes, and the OOM kill count delta. Set each observed test to true only after it passes. For each required check record `result` as `pass` and supply a concrete `evidence` reference. Leave unchecked gates pending. For published artifacts use `--accept published --index index.json`. See [report fixtures](tests/test_cli.py) and the [workflow smoke suite](https://github.com/allenflux/comfyui-workflow-checks).

A static pass does not establish runtime compatibility, translation quality or safe memory use. Dynamic registrations require runtime snapshots. Check real outputs, uncached execution, boundary cases, over-budget rejection and recovery on the target device. Evidence consistency does not authenticate reports or verify signatures. Read [Privacy](PRIVACY.md) before sharing results.
