"""Read ComfyUI contracts and locale files as data. Never import a node package."""

import ast
from collections import Counter
import json
import math
import re

MANIFEST = "comfy-nodes.json"
DISPLAY_FIELDS = {
    "category", "description", "display_name", "essentials_category",
    "output_tooltips", "python_module", "search_aliases",
}


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _validate(value, depth=0):
    if depth > 64:
        raise ValueError("JSON nesting exceeds 64 levels")
    if isinstance(value, dict):
        for key, child in value.items():
            _validate(key, depth)
            _validate(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _validate(child, depth + 1)
    elif isinstance(value, str):
        if "\0" in value:
            raise ValueError("NUL in JSON text")
        value.encode("utf-8")  # reject unpaired surrogates
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    elif type(value) is int and len(str(value)) > 128:
        raise ValueError("integer exceeds 128 digits")


def _json(raw):
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    _validate(value)
    return value


def _label(value, size):
    return (isinstance(value, str) and len(value.encode()) <= size
            and not re.search(r"[\x00-\x1f\x7f-\x9f]", value))


def _validate_io(schema, node):
    inputs, outputs = schema.get("input"), schema.get("output")
    if not isinstance(inputs, dict) or not isinstance(outputs, list):
        raise ValueError(f"{node!r} needs input object and output array")
    if not all(isinstance(t, (str, list)) for t in outputs):
        raise ValueError(f"{node!r} has invalid output types")
    order = schema.get("input_order")
    if order is not None and (not isinstance(order, dict) or order.keys() != inputs.keys()):
        raise ValueError(f"{node!r} input_order groups disagree with input")
    for group, ports in inputs.items():
        if group not in ("required", "optional", "hidden") or not isinstance(ports, dict):
            raise ValueError(f"{node!r} invalid input group {group!r}")
        if order is not None:
            keys = order[group]
            if (not isinstance(keys, list) or not all(isinstance(k, str) for k in keys)
                    or sorted(keys) != sorted(ports)):
                raise ValueError(f"{node!r} input_order.{group} disagrees with its ports")
        for key, spec in ports.items():
            if group == "hidden" and isinstance(spec, (str, list)) and spec:
                continue
            if not isinstance(spec, list) or not spec or not isinstance(spec[0], (str, list)):
                raise ValueError(f"{node!r} invalid input {group}.{key}")
    flags = schema.get("output_is_list", [False] * len(outputs))
    if not isinstance(flags, list) or not all(isinstance(v, bool) for v in flags):
        raise ValueError(f"{node!r} invalid output_is_list")
    for key in ("is_input_list", "output_node", "has_intermediate_output"):
        if key in schema and not isinstance(schema[key], bool):
            raise ValueError(f"{node!r} invalid {key}")


def _records(raw, *, allow_snapshot=False, allow_ids=False):
    """Return records indexed by exact class_type, preserving manifest labels."""
    doc = _json(raw)
    snapshot = allow_snapshot and not isinstance(doc.get("nodes"), list)
    if snapshot:
        records = []
        for node, schema in doc.items():
            if not isinstance(schema, dict):
                raise ValueError("expected /object_info keyed by class_type or a v1 manifest")
            records.append({"id": node, "schema": schema,
                            "name": schema.get("display_name", ""),
                            "category": schema.get("category", "")})
    else:
        if (set(doc) != {"version", "nodes"} or type(doc["version"]) is not int
                or doc["version"] != 1 or not isinstance(doc["nodes"], list)):
            raise ValueError("expected a v1 manifest with a nodes array")
        if len(raw) > 2 * 1024**2:
            raise ValueError("manifest exceeds 2 MiB")
        records = doc["nodes"]

    if not 1 <= len(records) <= 512:
        raise ValueError("expected 1–512 nodes from this package only; empty utility packs cannot prove I/O")
    result = {}
    for entry in records:
        if not isinstance(entry, dict) or entry.keys() - {"id", "name", "category", "schema"}:
            raise ValueError("invalid node record")
        node = entry.get("id")
        if not _label(node, 256) or not node.strip() or node in result:
            raise ValueError(f"invalid or duplicate node ID {node!r}")
        for field in ("name", "category"):
            if field in entry and not _label(entry[field], 512):
                raise ValueError(f"{node!r} invalid {field}")
        schema = entry.get("schema")
        if "schema" not in entry:
            if not allow_ids:
                raise ValueError(f"{node!r} needs a schema to verify I/O; found IDs only")
            result[node] = {**entry, "schema": {}}
            continue
        if not isinstance(schema, dict) or schema.get("name", node if snapshot else None) != node:
            raise ValueError(f"{node!r} needs a matching schema.name")
        if len(json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode()) > 256 * 1024:
            raise ValueError(f"{node!r} schema exceeds 256 KiB")
        _validate_io(schema, node)
        result[node] = entry
    return result


def _contract(schema, *, runtime):
    # Schema labels can change during translation. The shipped manifest must still
    # match the exact runtime, including its output names and nested field options.
    result = {k: v for k, v in schema.items() if k not in DISPLAY_FIELDS and k != "name"}
    if "input" in schema:
        order = {group: list(ports) for group, ports in schema["input"].items()}
        result.setdefault("input_order", order)
    if runtime:
        return result
    result.pop("output_name", None)
    if "input" in result:
        result["input"] = {
            group: {key: _port(spec) for key, spec in ports.items()}
            for group, ports in schema["input"].items()
        }
    return result


def _port(spec):
    if not isinstance(spec, list) or len(spec) < 2 or not isinstance(spec[1], dict):
        return spec
    config = {k: v for k, v in spec[1].items()
              if k not in ("tooltip", "placeholder", "display_name", "label_on", "label_off")}
    if len(spec) == 2 and not config:
        return spec[:1]
    return [spec[0], config, *spec[2:]]


def _difference(expected, actual, prefix=""):
    """Locate the first break without printing defaults or other untrusted values."""
    if type(expected) is not type(actual):
        return prefix
    if isinstance(expected, dict):
        for key in sorted(expected.keys() | actual.keys()):
            field = f"{prefix}.{key}" if prefix else key
            if key not in expected or key not in actual:
                return field
            mismatch = _difference(expected[key], actual[key], field)
            if mismatch is not None:
                return mismatch
    elif isinstance(expected, list):
        if len(expected) != len(actual):
            return prefix
        for i, (a, b) in enumerate(zip(expected, actual)):
            mismatch = _difference(a, b, f"{prefix}[{i}]")
            if mismatch is not None:
                return mismatch
    elif expected != actual:
        return prefix
    return None


def _compare(expected, actual, emit, path, *, runtime=False, partial=False):
    for node in sorted(expected.keys() - actual.keys()):
        emit("error", "NODE_MISSING", path, f"Missing class_type {node!r}.")
    for node in sorted(actual.keys() - expected.keys()):
        emit("error", "NODE_EXTRA", path, f"Unexpected class_type {node!r}.")
    for node in sorted(expected.keys() & actual.keys()):
        before, after = expected[node], actual[node]
        if runtime:
            for key in ("name", "category"):
                if key in before and before[key] != after.get(key):
                    emit("error", "LABEL_CHANGED", path, f"{node!r} runtime {key} differs.")
        old = _contract(before["schema"], runtime=runtime)
        new = _contract(after["schema"], runtime=runtime)
        if partial:  # Source inspection only knows literal fields.
            common = old.keys() & new.keys()
            old, new = ({k: d[k] for k in common} for d in (old, new))
        diff = _difference(old, new)
        if diff is not None:
            emit("error", "SCHEMA_CHANGED", path, f"{node!r} differs at {diff!r}.")


def _choice(record, section, key):
    if not record or section not in ("required", "optional", "hidden"):
        return None
    port = record["schema"]["input"].get(section, {}).get(key)
    if not isinstance(port, list):
        return None
    if isinstance(port[0], list):
        return port[0]
    if port[0] == "COMBO" and len(port) >= 2 and isinstance(port[1], dict):
        options = port[1].get("options")
        if isinstance(options, list):
            return options
    return None


def compare_runtime(files, runtime: bytes, emit, dynamic_choices=()):
    """Compare an isolated package export (raw /object_info or a v1 manifest)."""
    if MANIFEST not in files:
        emit("error", "MANIFEST_MISSING", MANIFEST, "Runtime comparison requires a manifest.")
        return
    try:
        declared = _records(files[MANIFEST])
        observed = _records(runtime, allow_snapshot=True)
    except (ValueError, RecursionError) as error:
        emit("error", "RUNTIME_INVALID", "runtime", str(error))
        return
    for node, section, key in dynamic_choices:
        old = _choice(declared.get(node), section, key)
        new = _choice(observed.get(node), section, key)
        if old is None or new is None:
            emit("error", "CHOICE_INVALID", "runtime",
                 f"{node!r} {section}.{key} must be a choice input in both exports.")
        else:
            old.clear()
            new.clear()
            emit("info", "CHOICE_DYNAMIC", "runtime",
                 f"Ignored option lists only for {node!r} {section}.{key}.")
    _compare(declared, observed, emit, "runtime", runtime=True)


def _assignment(stmt):
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
        target = stmt.targets[0]
    elif isinstance(stmt, ast.AnnAssign):
        target = stmt.target
    else:
        return None
    return target.id if isinstance(target, ast.Name) else None


def _literal(node):
    try:
        value = ast.literal_eval(node)
        # Normalize tuples to arrays without executing descriptors or names.
        return json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError, RecursionError):
        return None


def _class_io(cls):
    schema = {}
    fields = {"RETURN_TYPES": "output", "INPUT_IS_LIST": "is_input_list",
              "OUTPUT_IS_LIST": "output_is_list", "OUTPUT_NODE": "output_node"}
    for stmt in cls.body:
        field = fields.get(_assignment(stmt))
        if field:
            value = _literal(stmt.value)
            if value is not None:
                schema[field] = value
        if isinstance(stmt, ast.FunctionDef) and stmt.name == "INPUT_TYPES":
            returns = [s for s in stmt.body if isinstance(s, ast.Return)]
            if len(returns) == 1:
                value = _literal(returns[0].value)
                if isinstance(value, dict) and all(isinstance(v, dict) for v in value.values()):
                    schema["input"] = value
    if not cls.bases:
        schema.setdefault("is_input_list", False)
        schema.setdefault("output_node", False)
        if isinstance(schema.get("output"), list):
            schema.setdefault("output_is_list", [False] * len(schema["output"]))
    return schema


def _check_function(cls, schema, module, emit):
    """Check plain V1 dispatch only when the method lookup is statically visible."""
    if cls.bases or cls.keywords or cls.decorator_list:
        return
    entries = [s for s in cls.body if _assignment(s) == "FUNCTION"]
    if len(entries) != 1 or not isinstance(name := _literal(entries[0].value), str):
        return
    methods = {}
    for stmt in cls.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if stmt.name in {"__getattr__", "__getattribute__"}:
                return
            methods[stmt.name] = stmt
        elif _assignment(stmt) == name or not isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.Expr, ast.Pass)):
            return  # may bind an alias or add methods dynamically
    method = methods.get(name)
    if method is None:
        emit("error", "FUNCTION_MISSING", f"{module}:{entries[0].lineno}",
             f"{cls.name}.FUNCTION refers to {name!r}, but the class defines no such method.")
        return
    args = method.args
    if args.kwarg or any(not isinstance(d, ast.Name) or d.id not in {"classmethod", "staticmethod"}
                         for d in method.decorator_list):
        return
    skip_receiver = not args.posonlyargs and not any(d.id == "staticmethod" for d in method.decorator_list)
    accepted = {arg.arg for arg in args.args[int(skip_receiver):] + args.kwonlyargs}
    ports = schema.get("input", {})
    unknown = (set(ports.get("required", {})) | set(ports.get("optional", {}))) - accepted
    if unknown:
        emit("warning", "FUNCTION_ARGUMENT", f"{module}:{method.lineno}",
             f"{cls.name}.{name} may not accept input keyword(s) {sorted(unknown)!r}.")


def _v3_node_id(cls):
    """Extract a literal V3 io.Schema(node_id='...') when statically visible."""
    for stmt in cls.body:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) or stmt.name != "define_schema":
            continue
        returns = [s for s in stmt.body if isinstance(s, ast.Return) and isinstance(s.value, ast.Call)]
        if len(returns) != 1:
            return None
        call = returns[0].value
        func = call.func
        leaf = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
        if leaf != "Schema":
            return None
        for kw in call.keywords:
            if kw.arg == "node_id" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                return kw.value.value
    return None


def _v3_source(files, resolve, root, emit, path):
    """Resolve simple literal V3 comfy_entrypoint -> ComfyExtension.get_node_list()."""
    if root not in files:
        return {}
    try:
        tree = ast.parse(files[root].decode("utf-8-sig"))
    except (SyntaxError, ValueError, RecursionError):
        return {}
    entry = next((s for s in tree.body
                  if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name == "comfy_entrypoint"), None)
    if entry is None:
        return {}
    returns = [s for s in entry.body if isinstance(s, ast.Return) and isinstance(s.value, ast.Call)]
    if len(returns) != 1:
        return {}
    ext_func = returns[0].value.func
    if not isinstance(ext_func, ast.Name):
        return {}
    ext_def = resolve(root, ext_func.id)
    if not ext_def or not isinstance(ext_def[1], ast.ClassDef):
        return {}
    ext_mod, ext_cls = ext_def
    getter = next((s for s in ext_cls.body
                   if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name == "get_node_list"), None)
    if getter is None:
        return {}
    node_returns = [s for s in getter.body if isinstance(s, ast.Return)
                    and isinstance(s.value, (ast.List, ast.Tuple))]
    if len(node_returns) != 1:
        return {}
    result = {}
    for elt in node_returns[0].value.elts:
        if not isinstance(elt, ast.Name):
            return {}
        cls_def = resolve(ext_mod, elt.id)
        if not cls_def or not isinstance(cls_def[1], ast.ClassDef):
            return {}
        node = _v3_node_id(cls_def[1])
        if node is None:
            return {}
        if not node.strip() or node in result:
            emit("error", "NODE_ID_INVALID", path, f"Empty or duplicate class_type {node!r}.")
        result[node] = {"schema": {}}
    return result


def _source(files, emit, path):
    """Follow simple relative imports only. Dynamic registrations need a snapshot."""
    cache = {}

    def resolve(module, name, depth=0):
        if depth > 8 or module not in files:
            return None
        if module not in cache:
            try:
                cache[module] = ast.parse(files[module].decode("utf-8-sig")).body
            except (SyntaxError, ValueError, RecursionError):
                return None
        if name == "NODE_CLASS_MAPPINGS":
            # Reject partial dictionaries and conditional registrations.
            registrations = 0
            for item in ast.walk(ast.Module(body=cache[module], type_ignores=[])):
                if isinstance(item, ast.Name) and item.id == name:
                    if isinstance(item.ctx, ast.Store):
                        registrations += 1
                    else:
                        return None
                if isinstance(item, ast.alias) and (item.asname or item.name) == name:
                    registrations += 1
            if registrations != 1:
                return None
        for stmt in cache[module]:
            if isinstance(stmt, ast.ImportFrom) and stmt.level == 1 and stmt.module:
                for alias in stmt.names:
                    if (alias.asname or alias.name) == name:
                        prefix = module.rpartition("/")[0]
                        relative = stmt.module.replace(".", "/")
                        leaf = f"{prefix}/{relative}" if prefix else relative
                        sub = f"{leaf}.py" if f"{leaf}.py" in files else f"{leaf}/__init__.py"
                        return resolve(sub, alias.name, depth + 1)
            if isinstance(stmt, ast.ClassDef) and stmt.name == name:
                return module, stmt
            if _assignment(stmt) == name:
                return module, stmt.value
        return None

    root = "__init__.py"
    if root not in files:
        modules = [f for f in files if f.endswith(".py")]
        if len(modules) == 1:
            root = modules[0]
    module, mapping = resolve(root, "NODE_CLASS_MAPPINGS") or (None, None)
    if not isinstance(mapping, ast.Dict) or not mapping.keys:
        return _v3_source(files, resolve, root, emit, path)
    result = {}
    for key, ref in zip(mapping.keys, mapping.values):
        if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
            return {}  # e.g. a **spread would make an exact ID comparison unsound
        node = key.value
        if not node.strip() or node in result:
            emit("error", "NODE_ID_INVALID", path, f"Empty or duplicate class_type {node!r}.")
        definition = resolve(module, ref.id) if isinstance(ref, ast.Name) else None
        cls = definition[1] if definition else None
        result[node] = {"schema": _class_io(cls) if isinstance(cls, ast.ClassDef) else {}}
        if path != "baseline" and isinstance(cls, ast.ClassDef):
            _check_function(cls, result[node]["schema"], definition[0], emit)
    return result


def _read(files, emit, *, baseline=False, require_manifest=False):
    path = "baseline" if baseline else MANIFEST
    if MANIFEST in files:
        try:
            records = _records(files[MANIFEST], allow_snapshot=baseline,
                               allow_ids=not require_manifest)
        except (ValueError, RecursionError) as error:
            emit("error", "MANIFEST_INVALID", path, str(error))
            return {}, False
        if "__init__.py" in files:
            literal = _source(files, emit, path)
            if literal:
                _compare(records, literal, emit, path, partial=True)
        partial = any(not entry["schema"] for entry in records.values())
        if partial:
            emit("warning", "SCHEMA_INCOMPLETE", path, "Missing schemas. Only IDs can be verified.")
        return records, partial
    if require_manifest:
        emit("error", "MANIFEST_MISSING", MANIFEST, "Export a v1 manifest in the target image.")
    path = "baseline" if baseline else "__init__.py"
    nodes = _source(files, emit, path)
    if not nodes:
        emit("warning", "REGISTRATION_UNKNOWN", path,
             "Could not resolve static node IDs. Supply a package-only /object_info export.")
    else:
        incomplete = sum(not {"input", "output"} <= n["schema"].keys() for n in nodes.values())
        emit("warning" if incomplete else "info", "SOURCE_PARTIAL", path,
             f"Compared literal definitions only. {incomplete}/{len(nodes)} have unresolved I/O. "
             "Use runtime exports for complete coverage.")
    return nodes, True


# Named/numbered format fields, mustache, JS interpolation, and common printf forms.
_TOKEN = re.compile(
    r"\{\{\s*[\w.]+\s*\}\}|\$?\{[\w.]*?(?:![rsa])?(?::[^{}\n]+)?\}"
    r"|(?<!%)%(?:\([\w.]+\)|\d+\$)?[-+#0\d.]*[diuoxXfFeEgGcsra]"
)


def _placeholders(text):
    tokens = _TOKEN.findall(text)
    positional = [t for t in tokens if re.match(r"^%(?!\(|\d+\$)|^\{(?=[:!}])", t)]
    return Counter(tokens), positional


def _flat(obj, path=()):
    if path:
        yield path, obj  # preserve empty containers and distinguish arrays from numeric keys
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield from _flat(value, (*path, key))
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            yield from _flat(value, (*path, str(index)))


def _locales(files, emit, prefix=""):
    result = {}
    for path, raw in files.items():
        if not re.fullmatch(r"locales/[^/]+/.+\.json", path):
            continue
        try:
            result[path] = dict(_flat(_json(raw)))
        except (ValueError, RecursionError) as error:
            emit("error", "LOCALE_INVALID", prefix + path, str(error))
    return result


def _node_keys(nodes, target, path, emit):
    stale = set()
    for key in target:
        if key[0] not in nodes:
            stale.add(key[:1])
            continue
        schema = nodes[key[0]]["schema"]
        if len(key) < 3:
            continue
        if key[1] == "inputs" and "input" in schema:
            if not any(key[2] in group for group in schema["input"].values()):
                stale.add(key[:3])
        if key[1] == "outputs" and isinstance(schema.get("output"), list):
            if not re.fullmatch(r"[0-9]{1,9}", key[2]) or int(key[2]) >= len(schema["output"]):
                stale.add(key[:3])
    if stale:
        emit("warning", "LOCALE_UNKNOWN_PORT_OR_ID", path,
             f"{len(stale)} unknown IDs or ports, e.g. {'/'.join(min(stale))!r}.")


def _compare_locales(files, baseline, nodes, emit):
    current = _locales(files, emit)
    previous = _locales(baseline or {}, emit, "baseline/")
    for path in sorted(previous.keys() - current.keys()):
        emit("warning", "LOCALE_MISSING", path, "Locale file present upstream is missing.")
    for path, target in current.items():
        _, lang, name = path.split("/", 2)
        if nodes and name == "nodeDefs.json":
            _node_keys(nodes, target, path, emit)
        english = "locales/en/" + name
        source = current.get(english) if lang != "en" else None
        if source is None:
            source = previous.get(path, previous.get(english))
        if source is None:
            if lang != "en":
                emit("warning", "LOCALE_UNPAIRED", path, "No English or upstream reference.")
            continue
        for keys, code in ((source.keys() - target.keys(), "LOCALE_KEYS_MISSING"),
                           (target.keys() - source.keys(), "LOCALE_KEYS_EXTRA")):
            if keys:
                emit("warning", code, path, f"{len(keys)} unmatched keys, e.g. {'/'.join(min(keys))!r}.")
        for key in sorted(source.keys() & target.keys()):
            old, new = source[key], target[key]
            if type(old) is not type(new):
                emit("error", "LOCALE_TYPE", path, f"Changed value type at {'/'.join(key)!r}.")
            elif isinstance(old, str):
                if old.strip() and not new.strip():
                    emit("warning", "LOCALE_EMPTY", path, f"Blank translation at {'/'.join(key)!r}.")
                if _placeholders(old) != _placeholders(new):
                    emit("error", "LOCALE_PLACEHOLDER", path,
                         f"Format placeholders differ at {'/'.join(key)!r}.")


def check_locale_pair(target, source, emit, target_name="translation", source_name="baseline"):
    """Compare two explicit locale files without assuming a registry or source tree."""
    def report(level, code, path, message):
        label = source_name if path.startswith("locales/en/") else target_name
        emit(level, code, label, message)
    _compare_locales({"locales/en/source.json": source, "locales/target/source.json": target},
                     None, {}, report)


def check_compat(files: dict[str, bytes], baseline: dict[str, bytes] | None, emit,
                 *, require_manifest=False) -> list[str]:
    """Compare a candidate to upstream without executing either one."""
    nodes, static = _read(files, emit, require_manifest=require_manifest)
    if baseline is not None:
        upstream, partial = _read(baseline, emit, baseline=True)
        if upstream and nodes:
            _compare(upstream, nodes, emit, "__init__.py" if static else MANIFEST,
                     partial=partial or static)
    _compare_locales(files, baseline, nodes, emit)
    return sorted(nodes)
