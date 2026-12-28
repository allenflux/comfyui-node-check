"""Cross-check detached evidence. Reports are operator input, not attestations."""

from hashlib import sha256
import json

from artifact import MIB, read_file
from compat import _json, _unique, _validate, compare_runtime

GATES = {
    "provenance": "licenses, upstream revision, dependencies, build and reviewed warnings",
    "install": "wrong digest rejected, no installers or hooks, tracking and vendor paths",
    "startup": "offline cold start, lightweight registration, ID ownership and conflicts",
    "schema": "isolated registration on this ZIP in the target image",
    "workflow": "uncached execution, equivalent normal/boundary/error outputs and UI",
    "memory": "preflight, near/over budget, service survival and small follow-up",
    "security": "no workflow RCE/credential leak, path/SSRF confinement, bounded downloads and timeouts",
    "record": "packaging notes, environment and reproducible test references",
    "registry": "download digest, signed report accepted, indexed schemas and exact ID resolution",
}
ENVIRONMENT = ("image_digest", "arch", "python", "glibc", "pytorch", "device", "cuda", "upstream_revision")
MEASUREMENTS = ("api_ms_before", "api_ms_after", "idle_ram_before", "idle_ram_after",
                "ram_limit", "peak_ram", "oom_kill_delta")
GPU = ("idle_vram_before", "idle_vram_after", "peak_vram")


def bound(doc, package, digest, *, verifier=False):
    name, key = ("node_id", "archive_sha256") if verifier else ("name", "sha256")
    if (doc.get(name) != package["node_id"] or doc.get("version") != package["version"]
            or not digest or doc.get(key) != digest):
        raise ValueError("Package ID, version and SHA-256 must all match this ZIP")


def runtime_input(args, package, digest):
    choices = set(map(tuple, args.dynamic_choice))
    if args.runtime:
        return read_file(args.runtime, 32 * MIB), choices
    if not args.verification:
        if choices:
            raise ValueError("--dynamic-choice requires --runtime or --verification")
        return None, choices
    doc = _json(read_file(args.verification, 8 * MIB))
    bound(doc, package, digest, verifier=True)
    if (doc.get("embedded_manifest") is not True
            or doc.get("schema_check") != "declared_schemas_matched"):
        raise ValueError("Expected embedded manifest and a full schema match")
    rules = doc.get("dynamic_choices", [])
    if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):
        raise ValueError("Invalid dynamic_choices")
    declared = {(r.get("id"), r.get("section"), r.get("input")) for r in rules}
    if declared != choices:
        raise ValueError("Review and explicitly supply exactly the report's --dynamic-choice triples")
    return json.dumps(doc.get("manifest"), ensure_ascii=False, separators=(",", ":")).encode(), choices


def check_install(path, package, digest):
    data = _json(read_file(path, 8 * MIB))
    bound({**data, "name": data.get("package")}, package, digest)
    if (data.get("network") != "none" or data.get("mode") != "local"
            or not all(data.get(k) is True for k in ("passed", "no_deps", "exit_on_fail"))
            or type(data.get("unchanged_distributions")) is not int
            or data["unchanged_distributions"] <= 0):
        raise ValueError("Installer must pass offline without changing installed distributions")
    rows = data.get("cases")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Expected installation test cases")
    cases = {row.get("case"): row for row in rows}
    if len(cases) != len(rows) or set(cases) != {"wrong_sha", "ci", "manager"}:
        raise ValueError("Expected exactly wrong_sha, ci and manager installation cases")
    for name, case in cases.items():
        bad_pin = name == "wrong_sha"
        if (type(case.get("returncode")) is not int or (case["returncode"] != 0) != bad_pin
                or case.get("result") != ("rejected_before_extraction" if bad_pin else "ok")
                or case.get("trace") != ([] if bad_pin else ["extract_package_as_zip"])):
            raise ValueError(f"Unexpected installer result or hook trace in {name}")


def check_smoke(paths, package, nodes):
    summary = _json(read_file(paths[0], 8 * MIB))
    catalog = json.loads(read_file(paths[1], 4 * MIB).decode(), object_pairs_hook=_unique)
    _validate(catalog)
    if not all(isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
               for rows in (catalog, summary.get("results"), summary.get("packages"))):
        raise ValueError("Invalid smoke summary or cases file")
    target = package["node_id"]
    registered = [row for row in summary["packages"] if row.get("name") == target]
    if (len(registered) != 1 or registered[0].get("result") != "pass"
            or type(registered[0].get("expected")) is not int or registered[0]["expected"] != len(nodes)
            or registered[0].get("missing") != [] or registered[0].get("other_provider") != []):
        raise ValueError("Smoke tests require registration with a complete package inventory")
    names = [row.get("file") for row in catalog if row.get("package") == target]
    if not names or not all(_text(n) for n in names) or len(set(names)) != len(names):
        raise ValueError("Expected a unique list of workflow files for this package")
    for name in names:
        results = [row.get("result") for row in summary["results"] if row.get("name") == name]
        if results != ["pass"]:
            raise ValueError(f"Workflow {name!r} needs one uncached pass")


def check_reports(args, package, digest, nodes, files, emit):
    if args.install:
        check_install(args.install, package, digest)
    if args.smoke:
        check_smoke(args.smoke, package, nodes)
        emit("info", "SMOKE", "workflow", "Smoke results match the catalog. Check deployment SHA separately.")
    runtime, choices = runtime_input(args, package, digest)
    if runtime is not None:
        compare_runtime(files, runtime, emit, dynamic_choices=choices)
        observed = _json(runtime)
        records = observed.get("nodes")
        schemas = ([r.get("schema", {}) for r in records if isinstance(r, dict)]
                   if isinstance(records, list) else observed.values())
        if package:
            for schema in schemas:
                owner = schema.get("python_module") if isinstance(schema, dict) else None
                if owner != "custom_nodes." + package["node_id"]:
                    emit("error", "OWNER", "runtime", "Expected python_module custom_nodes.<package ID>")
                    break
    if args.startup:
        status = _json(read_file(args.startup, 8 * MIB))
        bound(status, package, digest)
        ids = status.get("graph_node_ids")
        if (status.get("state") != "startup_passed" or status.get("network") != "none"
                or not isinstance(ids, list) or sorted(ids) != nodes
                or status.get("graph_node_count") != len(nodes)):
            raise ValueError("Startup report must confirm offline startup and the complete node set")
    if args.index:
        index = _json(read_file(args.index, 8 * MIB))
        bound(index, package, digest)
        if (index.get("indexed") is not True or index.get("verified_download") is not True
                or index.get("latest") != package["version"] or index.get("representative") not in nodes
                or type(index.get("classes")) is not int or index["classes"] != len(nodes)):
            raise ValueError("Index mismatch. Check verified_download, indexed, latest, classes and representative")
    return sha256(runtime).hexdigest() if runtime is not None else None


def template(package, digest, runtime_hash, files):
    gates = dict(GATES)
    if any(path.endswith((".so", ".dll", ".dylib", ".pyd")) or ".so." in path for path in files):
        gates["native"] = "architecture, dependencies, ABI, glibc, allocation, error and free paths"
    return {
        "name": package["node_id"], "version": package["version"], "sha256": digest,
        "runtime_sha256": runtime_hash, "environment": dict.fromkeys(ENVIRONMENT),
        "gpu_required": None,
        "tests": dict.fromkeys(("offline", "wrong_digest_rejected", "no_install_hooks",
                                "uncached_workflow", "boundary_cases", "preflight",
                                "over_budget_safe", "same_process_recovery",
                                "security_and_bounded_downloads")),
        "measurements": dict.fromkeys((*MEASUREMENTS, *GPU)),
        "checks": {key: {"scope": scope, "result": "pending", "evidence": ""} for key, scope in gates.items()},
    }


def _text(value):
    return isinstance(value, str) and value.strip() and value.strip().lower() not in {
        "pending", "todo", "unknown", "未验收", "tbd", "...", "-"
    }


def _number(value):
    return type(value) in (int, float) and value >= 0


def acceptance(args, package, digest, runtime_hash, files, emit):
    """Only machine-check evidence consistency. Leave unwitnessed results pending."""
    draft = template(package, digest, runtime_hash, files)
    if args.init_evidence:
        with args.init_evidence.open("x", encoding="utf-8") as out:
            json.dump(draft, out, indent=2, ensure_ascii=False)
            out.write("\n")
        return {}
    if not args.evidence:
        if args.accept:
            emit("error", "NO_EVIDENCE", "acceptance", "Supply --evidence and the matching runtime export")
        return {}

    doc = _json(read_file(args.evidence, 2 * MIB))
    bound(doc, package, digest)
    for test in draft["tests"]:
        if not isinstance(doc.get("tests"), dict) or doc["tests"].get(test) is not True:
            emit("error", "UNCONFIRMED_TEST", test, "Record the observed test outcome")
    checks = doc.get("checks")
    env = doc.get("environment")
    values = doc.get("measurements")
    if not all(isinstance(v, dict) for v in (checks, env, values)):
        raise ValueError("Expected checks, environment and measurements objects")
    if not runtime_hash or doc.get("runtime_sha256") != runtime_hash:
        emit("error", "UNBOUND_RUNTIME", "schema", "Provide the runtime export used for this evidence")
    for key in ENVIRONMENT:
        if not _text(env.get(key)):
            emit("error", "ENVIRONMENT", key, "Record the tested environment and reference revision")
    gpu = doc.get("gpu_required")
    if type(gpu) is not bool:
        emit("error", "GPU_SCOPE", "gpu_required", "Declare whether this package promises GPU execution")
    if gpu and str(env.get("device", "")).lower().startswith("cpu"):
        emit("error", "GPU_SCOPE", "device", "CPU-only results cannot demonstrate GPU execution")
    for key in MEASUREMENTS + (GPU if gpu else ()):
        if not _number(values.get(key)):
            emit("error", "MEASUREMENT", key, "Expected a nonnegative measurement in bytes or ms")
    if values.get("oom_kill_delta") != 0:
        emit("error", "OOM_KILL", "memory", "Expected zero additional OOM kills")
    if not all(_number(values.get(k)) and values[k] > 0 for k in ("ram_limit", "peak_ram")):
        emit("error", "RAM_SCOPE", "memory", "Record positive peak and limit in bytes")
    if gpu and not (_number(values.get("peak_vram")) and values["peak_vram"] > 0):
        emit("error", "VRAM_SCOPE", "memory", "Record a measured positive GPU peak in bytes")

    summary = {}
    for key in draft["checks"]:
        record = checks.get(key, {})
        if not isinstance(record, dict):
            raise ValueError(f"Invalid check entry for {key}")
        result = record.get("result", "pending")
        summary[key] = result
        if key == "registry":
            if args.accept != "published" and result == "pending":
                continue
            if not args.index:
                emit("error", "NO_INDEX", key, "Supply a matching --index report")
        if result != "pass" or not _text(record.get("evidence")):
            emit("error", "GATE_INCOMPLETE", key, "Expected pass plus a specific test or review reference")
    return summary
