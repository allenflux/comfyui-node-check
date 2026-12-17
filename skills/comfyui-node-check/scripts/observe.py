"""Build a package manifest from two saved ComfyUI /object_info responses."""

import argparse
import json
import math
from pathlib import Path
import unicodedata


SNAPSHOT_LIMIT = 32 * 1024**2
SCHEMA_LIMIT = 256 * 1024
MANIFEST_LIMIT = 2 * 1024**2


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key[:80]!r}")
        result[key] = value
    return result


def _finite(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def _label(value, size):
    return (isinstance(value, str) and value.strip()
            and len(value.encode("utf-8")) <= size
            and all(unicodedata.category(c) != "Cc" for c in value))


def _read(path):
    if not path.is_file():
        raise ValueError(f"{path} must be a regular file")
    with path.open("rb") as stream:
        raw = stream.read(SNAPSHOT_LIMIT + 1)
    if len(raw) > SNAPSHOT_LIMIT:
        raise ValueError(f"{path} exceeds 32 MiB")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                      parse_constant=_finite, parse_float=_finite)
    if not isinstance(data, dict) or not data:
        raise ValueError(f"{path} must contain a complete, nonempty /object_info object")
    for key, schema in data.items():
        if (not _label(key, 256) or not isinstance(schema, dict)
                or schema.get("name") != key or not _label(schema.get("python_module"), 512)
                or not isinstance(schema.get("input"), dict)
                or not isinstance(schema.get("output"), list)):
            raise ValueError(f"{path} has invalid /object_info fields for {key[:80]!r}")
    return data


def _check_tree(value, depth=3):
    if depth > 64:
        raise ValueError("manifest schema exceeds 64 levels")
    if isinstance(value, dict):
        for key, item in value.items():
            if "\0" in key:
                raise ValueError("NUL in schema key")
            _check_tree(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_tree(item, depth + 1)
    elif isinstance(value, str) and "\0" in value:
        raise ValueError("NUL in schema value")
    elif type(value) is int and len(str(value)) > 128:
        raise ValueError("integer outside manifest limits")


def _encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def observe(before, after, module):
    """Require an isolated run. Preserve schema contents and input port order."""
    prefix = "custom_nodes."
    if not module.startswith(prefix) or not _label(module[len(prefix):], 512):
        raise ValueError("--module must be custom_nodes.<installed folder>")
    base = _read(before)
    loaded = _read(after)
    for key, schema in base.items():
        owner = schema["python_module"]
        if owner.startswith(prefix):
            raise ValueError(f"disable all custom nodes before taking BEFORE (found {owner!r})")
        if key not in loaded:
            raise ValueError(f"built-in node {key!r} is missing in AFTER")
        if loaded[key]["python_module"] != owner:
            raise ValueError(f"built-in node {key!r} changed owner in AFTER")

    added = sorted(loaded.keys() - base.keys())
    if not 1 <= len(added) <= 512:
        raise ValueError(f"expected 1–512 new node IDs, found {len(added)}")

    nodes = []
    for key in added:
        schema = loaded[key]
        if schema["python_module"] != module:
            raise ValueError(f"unexpected owner for new node {key!r}, expected {module!r}")
        _check_tree(schema)
        if len(_encode(schema)) > SCHEMA_LIMIT:
            raise ValueError(f"schema for {key!r} exceeds 256 KiB")
        entry = {"id": key, "schema": schema}
        for field, label in (("display_name", "name"), ("category", "category")):
            if _label(schema.get(field), 512):
                entry[label] = schema[field]
        nodes.append(entry)
    result = _encode({"version": 1, "nodes": nodes}) + b"\n"
    if len(result) > MANIFEST_LIMIT:
        raise ValueError("manifest exceeds 2 MiB")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path, help="full response with custom nodes disabled")
    parser.add_argument("after", type=Path, help="same environment with only this package enabled")
    parser.add_argument("--module", required=True, help="exact python_module, e.g. custom_nodes.demo")
    parser.add_argument("--out", type=Path, required=True, help="new manifest file")
    args = parser.parse_args()
    try:
        result = observe(args.before, args.after, args.module)
        with args.out.open("xb") as output:
            output.write(result)
    except (ValueError, OSError, RecursionError) as exc:
        parser.error(str(exc))
    print(f"Wrote {args.out} for {args.module}. Snapshot comparison only.")


if __name__ == "__main__":
    main()
