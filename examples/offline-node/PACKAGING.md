# example-offline-scale 1.0.0 Packaging & Acceptance Record

## Provenance
- **Repository**: https://github.com/allenflux/comfyui-node-check
- **Node API Style**: V1
- **License**: MIT (`LICENSE`)
- **Vendored Dependencies**: None (uses base ComfyUI PyTorch runtime only)

## Offline & Stability Design
- `__init__.py` performs registration only (no network calls, no model/native loads, no `install.py`).
- Heavy imports are deferred inside node execution.
- Memory/VRAM preflight runs via `_offline_memory.check_allocation()` before large allocations.

## Target Environment & Test Plan
- **ComfyUI Version / Image**: `<record target image digest>`
- **Python / PyTorch / CUDA / glibc**: `<record target versions>`
- **Acceptance**: Generate `comfy-nodes.json` via `observe.py`, package via `pack.py`,
  re-observe on the exact final ZIP, and store the completed `*.evidence.json` outside the ZIP.
