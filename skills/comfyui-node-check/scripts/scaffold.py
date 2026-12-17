#!/usr/bin/env python3
"""Scaffold a clean, offline-safe, OOM-resilient ComfyUI custom node package. Python 3.11+."""

import argparse
from datetime import date
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer is required")

_PKG_RE = re.compile(r"[a-z0-9](?:[a-z0-9._-]{0,98}[a-z0-9])?")
_VER_RE = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")

_MEMORY_HELPER = '''"""Preflight additional working memory before large allocations."""


class MemoryBudgetExceeded(RuntimeError):
    """Raised when an operation exceeds the current RAM or VRAM safety budget."""


def tensor_bytes(tensor) -> int:
    return int(tensor.numel() * tensor.element_size())


def check_allocation(required_bytes: int, device, operation: str) -> None:
    """Verify additional RAM/VRAM headroom before allocating large buffers."""
    if required_bytes <= 0:
        return
    import torch
    from comfy import memory_management, model_management

    target = torch.get_default_device() if device is None else torch.device(device)
    if target.type == "cpu":
        memory_management.check_cpu_allocation(required_bytes, target, operation)
        return
    if target.type == "meta":
        return
    if target.type == "mps":
        memory_management.check_cpu_allocation(required_bytes, torch.device("cpu"), operation)
        if not hasattr(torch.mps, "recommended_max_memory"):
            return
        available = torch.mps.recommended_max_memory() - torch.mps.driver_allocated_memory()
    else:
        available = model_management.get_free_memory(target)
    available = max(0, int(available))
    # Reserve 10% headroom for allocator rounding and neighboring graph buffers.
    budget = available - available // 10
    if required_bytes > budget:
        raise MemoryBudgetExceeded(
            f"{operation} needs {required_bytes / 2**20:.1f} MiB of additional memory on "
            f"{target}, but the available budget is {budget / 2**20:.1f} MiB. "
            "Reduce image dimensions, batch size, or frame count and try again."
        )
'''


def _v1_init(node_id: str, display_name: str) -> str:
    return (
        '"""Lightweight package entrypoint: registration only, no heavy imports or I/O."""\n\n'
        "from .nodes import DemoImageScaleNode\n\n"
        f"NODE_CLASS_MAPPINGS = {{{node_id!r}: DemoImageScaleNode}}\n"
        f"NODE_DISPLAY_NAME_MAPPINGS = {{{node_id!r}: {display_name!r}}}\n"
        '__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS"]\n'
    )


def _v1_nodes(category: str) -> str:
    return f'''"""Offline-safe V1 node implementation with lazy imports and memory preflight."""

from ._offline_memory import check_allocation


class DemoImageScaleNode:
    @classmethod
    def INPUT_TYPES(cls):
        return {{
            "required": {{
                "image": ("IMAGE", {{"tooltip": "Input image batch [B, H, W, C]"}}),
                "width": ("INT", {{"default": 512, "min": 16, "max": 8192, "step": 8,
                                   "tooltip": "Target output width in pixels"}}),
                "height": ("INT", {{"default": 512, "min": 16, "max": 8192, "step": 8,
                                    "tooltip": "Target output height in pixels"}}),
                "mode": (["bilinear", "nearest", "bicubic"], {{"default": "bilinear",
                                                               "tooltip": "Interpolation mode"}}),
            }}
        }}

    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("image",)
    FUNCTION = "execute"
    CATEGORY = {category!r}

    def execute(self, image, width, height, mode):
        # Lazy-import heavy runtime modules at execution time, never at startup.
        import torch.nn.functional as F

        batch, _, _, channels = image.shape
        elem = image.element_size()
        # Account for transposed input, resized NCHW buffer, and output NHWC buffer.
        additional_bytes = (
            batch * height * width * channels * elem * 2
            + image.numel() * elem
        )
        check_allocation(additional_bytes, image.device, "DemoImageScaleNode.execute")

        nchw = image.movedim(-1, 1)
        kwargs = {{"align_corners": False}} if mode in ("bilinear", "bicubic") else {{}}
        resized = F.interpolate(nchw, size=(height, width), mode=mode, **kwargs)
        output = resized.movedim(1, -1).contiguous()
        del nchw, resized
        return (output,)
'''


def _v3_init() -> str:
    return (
        '"""Lightweight V3 package entrypoint: registration only, no heavy imports or I/O."""\n\n'
        "from .nodes import DemoExtension\n\n\n"
        "async def comfy_entrypoint():\n"
        "    return DemoExtension()\n"
    )


def _v3_nodes(node_id: str, display_name: str, category: str) -> str:
    return f'''"""Offline-safe V3 node implementation with lazy imports and memory preflight."""

from comfy_api.latest import ComfyExtension, io

from ._offline_memory import check_allocation


class DemoImageScaleNode(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(
            node_id={node_id!r},
            display_name={display_name!r},
            category={category!r},
            inputs=[
                io.Image.Input("image", tooltip="Input image batch [B, H, W, C]"),
                io.Int.Input("width", default=512, min=16, max=8192, step=8,
                             tooltip="Target output width in pixels"),
                io.Int.Input("height", default=512, min=16, max=8192, step=8,
                             tooltip="Target output height in pixels"),
                io.Combo.Input("mode", options=["bilinear", "nearest", "bicubic"],
                               default="bilinear", tooltip="Interpolation mode"),
            ],
            outputs=[io.Image.Output(display_name="image")],
        )

    @classmethod
    def execute(cls, image, width, height, mode) -> io.NodeOutput:
        import torch.nn.functional as F

        batch, _, _, channels = image.shape
        elem = image.element_size()
        additional_bytes = (
            batch * height * width * channels * elem * 2
            + image.numel() * elem
        )
        check_allocation(additional_bytes, image.device, "DemoImageScaleNode.execute")

        nchw = image.movedim(-1, 1)
        kwargs = {{"align_corners": False}} if mode in ("bilinear", "bicubic") else {{}}
        resized = F.interpolate(nchw, size=(height, width), mode=mode, **kwargs)
        output = resized.movedim(1, -1).contiguous()
        del nchw, resized
        return io.NodeOutput(output)


class DemoExtension(ComfyExtension):
    async def get_node_list(self) -> list[type[io.ComfyNode]]:
        return [DemoImageScaleNode]
'''


def _pyproject(name: str, version: str, repo: str, publisher: str, display_name: str) -> str:
    return (
        "[project]\n"
        f'name = "{name}"\n'
        f'version = "{version}"\n'
        f'description = "{display_name} - offline-safe ComfyUI custom node"\n'
        'license = { file = "LICENSE" }\n'
        "dependencies = []\n\n"
        "[project.urls]\n"
        f'Repository = "{repo}"\n\n'
        "[tool.comfy]\n"
        f'PublisherId = "{publisher}"\n'
        f'DisplayName = "{display_name}"\n'
    )


def _license(publisher: str) -> str:
    year = date.today().year
    return (
        f"MIT License\n\nCopyright (c) {year} {publisher}\n\n"
        "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
        "of this software and associated documentation files (the \"Software\"), to deal\n"
        "in the Software without restriction, including without limitation the rights\n"
        "to use, copy, modify, merge, publish, distribute, sublicense, and/or sell\n"
        "copies of the Software, and to permit persons to whom the Software is\n"
        "furnished to do so, subject to the following conditions:\n\n"
        "The above copyright notice and this permission notice shall be included in all\n"
        "copies or substantial portions of the Software.\n\n"
        "THE SOFTWARE IS PROVIDED \"AS IS\", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR\n"
        "IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,\n"
        "FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.\n"
    )


def _packaging_md(name: str, version: str, repo: str, style: str) -> str:
    return (
        f"# {name} {version} Packaging & Acceptance Record\n\n"
        "## Provenance\n"
        f"- **Repository**: {repo}\n"
        f"- **Node API Style**: {style.upper()}\n"
        "- **License**: MIT (`LICENSE`)\n"
        "- **Vendored Dependencies**: None (uses base ComfyUI PyTorch runtime only)\n\n"
        "## Offline & Stability Design\n"
        "- `__init__.py` performs registration only (no network calls, no model/native loads, no `install.py`).\n"
        "- Heavy imports are deferred inside node execution.\n"
        "- Memory/VRAM preflight runs via `_offline_memory.check_allocation()` before large allocations.\n\n"
        "## Target Environment & Test Plan\n"
        "- **ComfyUI Version / Image**: `<record target image digest>`\n"
        "- **Python / PyTorch / CUDA / glibc**: `<record target versions>`\n"
        "- **Acceptance**: Generate `comfy-nodes.json` via `observe.py`, package via `pack.py`,\n"
        "  re-observe on the exact final ZIP, and store the completed `*.evidence.json` outside the ZIP.\n"
    )


def _locales(node_id: str, display_name: str) -> tuple[dict, dict]:
    en = {
        node_id: {
            "display_name": display_name,
            "inputs": {
                "image": {"name": "Image", "tooltip": "Input image batch [B, H, W, C]"},
                "width": {"name": "Width", "tooltip": "Target output width in pixels"},
                "height": {"name": "Height", "tooltip": "Target output height in pixels"},
                "mode": {"name": "Mode", "tooltip": "Interpolation mode"},
            },
            "outputs": {
                "0": {"name": "Image"},
            },
        }
    }
    zh = {
        node_id: {
            "display_name": f"{display_name}",
            "inputs": {
                "image": {"name": "图像", "tooltip": "输入图像批次 [B, H, W, C]"},
                "width": {"name": "宽度", "tooltip": "目标输出宽度（像素）"},
                "height": {"name": "高度", "tooltip": "目标输出高度（像素）"},
                "mode": {"name": "插值模式", "tooltip": "图像缩放插值算法"},
            },
            "outputs": {
                "0": {"name": "图像"},
            },
        }
    }
    return en, zh


def scaffold(out_dir: Path, *, name: str, version: str, node_id: str,
             display_name: str, category: str, publisher: str, repo: str, style: str) -> list[str]:
    if not _PKG_RE.fullmatch(name):
        raise ValueError("Package --name must be a lowercase Registry ID (2-100 chars, a-z0-9._-)")
    if not _VER_RE.fullmatch(version):
        raise ValueError("--version must be SemVer X.Y.Z without leading zeroes")
    if not node_id.strip():
        raise ValueError("--node-id must be non-empty")
    if not publisher.strip():
        raise ValueError("--publisher must be non-empty")
    parsed = urlsplit(repo)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
        raise ValueError("--repo must be a credential-free http(s) URL")
    if out_dir.exists():
        if not out_dir.is_dir() or any(out_dir.iterdir()):
            raise ValueError(f"Output directory already exists and is non-empty: {out_dir}")
    else:
        out_dir.mkdir(parents=True, exist_ok=True)

    en_locale, zh_locale = _locales(node_id, display_name)
    files = {
        "__init__.py": _v1_init(node_id, display_name) if style == "v1" else _v3_init(),
        "nodes.py": _v1_nodes(category) if style == "v1" else _v3_nodes(node_id, display_name, category),
        "_offline_memory.py": _MEMORY_HELPER,
        "pyproject.toml": _pyproject(name, version, repo, publisher, display_name),
        "LICENSE": _license(publisher),
        "PACKAGING.md": _packaging_md(name, version, repo, style),
        "locales/en/nodeDefs.json": json.dumps(en_locale, indent=2, ensure_ascii=False) + "\n",
        "locales/zh/nodeDefs.json": json.dumps(zh_locale, indent=2, ensure_ascii=False) + "\n",
    }
    written = []
    for rel, content in files.items():
        target = out_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        written.append(rel)
    return written


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="New target directory for the custom node package")
    parser.add_argument("--name", required=True, help="Lowercase package ID, e.g. my-node-offline")
    parser.add_argument("--version", default="0.1.0", help="SemVer X.Y.Z (default: 0.1.0)")
    parser.add_argument("--node-id", default="MyOfflineScaleNode", help="Exact class_type / node_id")
    parser.add_argument("--display-name", default="Offline Image Scale", help="UI display name")
    parser.add_argument("--category", default="image/transform", help="ComfyUI node category")
    parser.add_argument("--publisher", default="example", help="[tool.comfy] PublisherId")
    parser.add_argument("--repo", default="https://github.com/example/my-node-offline",
                        help="Credential-free project.urls.Repository URL")
    parser.add_argument("--style", choices=("v1", "v3"), default="v1",
                        help="Node API style: v1 (NODE_CLASS_MAPPINGS) or v3 (comfy_entrypoint)")
    args = parser.parse_args()
    try:
        written = scaffold(
            args.out, name=args.name, version=args.version, node_id=args.node_id,
            display_name=args.display_name, category=args.category,
            publisher=args.publisher, repo=args.repo, style=args.style,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Scaffolded {args.name} ({args.style.upper()}) into {args.out} ({len(written)} files).")
    print("Next: implement your node, export comfy-nodes.json with observe.py, pack with pack.py, and verify with check.py --offline.")


if __name__ == "__main__":
    main()
