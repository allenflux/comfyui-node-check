#!/usr/bin/env python3
"""Review a ComfyUI custom node without importing it. Python 3.11+."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import zipfile
import zlib

if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer is required")

# Also support python -I, keeping the user's node tree off the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import artifact
from compat import check_compat, check_locale_pair
from evidence import acceptance, check_reports
from source_checks import check_source


def options():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="custom node directory, Python file, v1 manifest or ZIP")
    parser.add_argument("--baseline", type=Path, help="original directory, Python file, ZIP or package-only JSON")
    parser.add_argument("--locale", action="store_true", help="compare two translation JSON files only")
    parser.add_argument("--offline", action="store_true", help="enforce offline pack policy including manifest")
    parser.add_argument("--sha256", help="expected ZIP digest (also checks a sibling .zip.sha256 if present)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--runtime", type=Path, help="observed v1 manifest or package-only /object_info JSON")
    group.add_argument("--verification", type=Path, help="detached runtime verifier result for this ZIP")
    parser.add_argument("--dynamic-choice", nargs=3, action="append", default=[],
                        metavar=("ID", "SECTION", "PORT"), help="allow only this runtime choice list to change")
    parser.add_argument("--startup", type=Path, help="check a detached startup status report")
    parser.add_argument("--install", type=Path, help="check a detached offline installer summary")
    parser.add_argument("--smoke", type=Path, nargs=2, metavar=("SUMMARY", "CASES"),
                        help="check workflow smoke results using the supplied case catalog")
    parser.add_argument("--index", type=Path, help="check a detached registry index report")
    parser.add_argument("--init-evidence", type=Path, help="create a new pending acceptance record for a ZIP")
    parser.add_argument("--evidence", type=Path, help="validate a completed acceptance record")
    parser.add_argument("--accept", choices=("pre", "published"), help="require complete release evidence")
    parser.add_argument("--strict", action="store_true", help="treat warnings as failures")
    parser.add_argument("--json", action="store_true", help="write a machine-readable report to stdout")
    args = parser.parse_args()
    if args.init_evidence and (args.accept or args.evidence):
        parser.error("create a draft separately from validating it")
    if args.evidence and not args.accept:
        args.accept = "pre"
    if args.accept or args.init_evidence or args.verification or args.startup or args.index or args.install or args.smoke:
        args.offline = True
    if args.locale and (not args.baseline or args.offline or args.runtime or args.sha256 or args.dynamic_choice):
        parser.error("--locale requires --baseline and only supports file comparison")
    return args


def run(args):
    findings = []
    report = {"profile": "offline" if args.offline else "review", "findings": findings,
              "acceptance": "not_evaluated", "node_ids": [], "runtime_compared": False,
              "baseline_supplied": bool(args.baseline), "executed_node": False}

    def emit(level, code, path, message):
        findings.append({"level": level, "code": code, "path": path, "message": message})

    _ALWAYS_ERRORS = {"PY_SYNTAX", "HARDCODED_SECRET", "DYNAMIC_EXEC", "SHELL_INJECTION", "UNSAFE_DESERIALIZE"}

    def source_finding(level, code, path, message):
        if not args.offline and level == "error" and code not in _ALWAYS_ERRORS:
            level = "warning"
        emit(level, code, path, message)

    def scan_pack():
        files, digest = artifact.load(args.target)
        if digest:
            report["sha256"] = digest
            artifact.checksum(args.target, digest, args.sha256, args.offline, emit)
        elif any((args.sha256, args.accept, args.init_evidence, args.verification, args.startup,
                  args.index, args.install, args.smoke)):
            raise ValueError("Pinned checks and acceptance require a final ZIP")
        if not any(path.endswith(".py") or path == "comfy-nodes.json"
                   or path.startswith("locales/") and path.endswith(".json") for path in files):
            raise ValueError("No Python, manifest or translation files found")
        package = artifact.metadata(files, emit, archived=bool(digest)) if args.offline else {}
        report["package"] = package
        baseline = artifact.load(args.baseline)[0] if args.baseline else None
        check_source(files, source_finding)
        nodes = check_compat(files, baseline, emit, require_manifest=args.offline)
        report["node_ids"] = nodes
        if args.baseline and (not nodes or any(f["code"] == "REGISTRATION_UNKNOWN" for f in findings)):
            emit("error", "NO_COMPARISON", "baseline", "Supply resolvable registrations or package manifests")
        n = len(findings)
        runtime_hash = check_reports(args, package, digest, nodes, files, emit)
        if runtime_hash and not any(f["level"] == "error" for f in findings[n:]):
            report["runtime_compared"] = True
        if args.init_evidence and any(f["level"] == "error" for f in findings):
            emit("error", "DRAFT_BLOCKED", "acceptance", "Resolve errors before generating a record")
        elif args.init_evidence or args.accept:
            report["checks"] = acceptance(args, package, digest, runtime_hash, files, emit)
            if args.init_evidence:
                report["draft_created"] = True
    try:
        if args.locale:
            report["profile"] = "locale"
            check_locale_pair(artifact.read_file(args.target, 16 * artifact.MIB),
                              artifact.read_file(args.baseline, 16 * artifact.MIB), emit,
                              args.target.name, args.baseline.name)
        else:
            scan_pack()
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError,
            zipfile.BadZipFile, NotImplementedError, EOFError, zlib.error) as error:
        emit("error", "INPUT", args.target.name, str(error))

    errors = sum(f["level"] == "error" for f in findings)
    warnings = sum(f["level"] == "warning" for f in findings)
    failed = bool(errors or (args.strict and warnings))
    report.update(errors=errors, warnings=warnings, status="fail" if failed else "pass")
    if args.accept:
        report["acceptance"] = "blocked" if failed else f"{args.accept}_evidence_consistent"
    return report


def main():
    args = options()
    report = run(args)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=True))
    else:
        print(f"ComfyUI Node Check | {report['profile']} | {len(report['node_ids'])} node IDs")
        if report.get("sha256"):
            print(f"SHA-256  {report['sha256']}")
        counts = Counter(f["code"] for f in report["findings"])
        shown = Counter()
        for f in sorted(report["findings"], key=lambda item: ("error", "warning", "info").index(item["level"])):
            shown[f["code"]] += 1
            if shown[f["code"]] > 4:
                if shown[f["code"]] == 5:
                    print(f"... {counts[f['code']] - 4} more {f['code']} findings (use --json for all)")
                continue
            line = f"{f['level'].upper()} {f['code']}  {f['path']}  {f['message']}"
            print("".join(c if c.isprintable() else repr(c)[1:-1] for c in line))
        if report.get("draft_created"):
            print("Created a pending evidence record. Fill it from actual test results.")
        print(f"{report['status'].upper()} | {report['errors']} errors | {report['warnings']} warnings")
        print(f"Runtime compared: {report['runtime_compared']} | Acceptance: {report['acceptance']}")
        print("No node was executed. Reports are supplied evidence, not independent runtime tests.")
    return int(report["status"] != "pass")


if __name__ == "__main__":
    sys.exit(main())
