import hashlib
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "skills/comfyui-node-check/scripts/check.py"
META = """[project]
name = "demo"
version = "1.2.3"
license = {file = "LICENSE"}
[project.urls]
Repository = "https://example.org/demo"
[tool.comfy]
PublisherId = "example"
"""


class TestCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.zip = self.root / "node.zip"
        self.sidecar = self.root / "node.zip.sha256"
        self.data = {"version": 1, "nodes": [{"id": "Demo",
                     "schema": {"name": "Demo", "input": {}, "output": ["INT"],
                                "python_module": "custom_nodes.demo"}}]}
        self.runtime = self.save("observed.json", self.data)
        self.files = {"__init__.py": 'raise RuntimeError("must not import")\nNODE_CLASS_MAPPINGS = {"Demo": Demo}\n',
                      "comfy-nodes.json": json.dumps(self.data), "PACKAGING.md": "Demo provenance",
                      "pyproject.toml": META, "LICENSE": "Sample terms"}
        self.build()

    def save(self, name, doc):
        path = self.root / name
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def build(self):
        with ZipFile(self.zip, "w") as z:
            for name, value in self.files.items():
                z.writestr(name, value)
        self.sha = hashlib.sha256(self.zip.read_bytes()).hexdigest()
        self.sidecar.write_text(self.sha + "  node.zip\n")
        self.identity = {"name": "demo", "version": "1.2.3", "sha256": self.sha}

    def check(self, *args, ok=True, target=None):
        res = subprocess.run([sys.executable, "-I", str(CHECK), "--json", str(target or self.zip),
                              *map(str, args)], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0 if ok else 1, res.stdout + res.stderr)
        doc = json.loads(res.stdout)
        self.assertFalse(doc["executed_node"])
        return doc

    def test_no_import_even_with_untrusted_working_directory(self):
        (self.root / "compat.py").write_text("raise RuntimeError()")
        doc = self.check("--offline", "--strict", "--runtime", self.runtime)
        self.assertEqual(doc["node_ids"], ["Demo"])
        self.assertTrue(doc["runtime_compared"])
        self.assertEqual(doc["acceptance"], "not_evaluated")
        self.check("--accept", "pre", "--runtime", self.runtime, ok=False)

    def test_fail_closed_without_known_baseline(self):
        source = self.root / "node.py"
        source.write_text("NODE_CLASS_MAPPINGS = build()")
        self.check("--baseline", source, ok=False)
        self.check("--baseline", self.runtime, target=self.runtime)
        self.check("--strict", target=source, ok=False)

    def test_locale_files(self):
        source = self.save("en.json", {"title": "Scale {x}", "input": "Width"})
        target = self.save("zh.json", {"title": "缩放 {x}", "input": "宽度"})
        doc = self.check("--locale", "--baseline", source, "--strict", target=target)
        self.assertEqual(doc["profile"], "locale")
        self.save("zh.json", {"title": "缩放 {y}", "input": "宽度"})
        self.check("--locale", "--baseline", source, target=target, ok=False)
        self.save("zh.json", {"title": "缩放 {x}"})
        self.check("--locale", "--baseline", source, "--strict", target=target, ok=False)

    def test_integrity(self):
        self.check("--offline", "--sha256", "0" * 64, ok=False)
        self.sidecar.write_text(self.sha + "  different.zip\n")
        self.check("--offline", ok=False)
        self.sidecar.unlink()
        self.check("--offline", ok=False)
        self.check("--offline", "--sha256", self.sha)

    def test_bad_members_and_paths(self):
        link = ZipInfo("link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for bad in [link, "../outside", "x/../foo", "/absolute", "C:/file", "x\\y", "LICENSE/a", "license"]:
            with self.subTest(bad=bad):
                self.files[bad] = "contents"
                self.build()
                self.check(ok=False)
                del self.files[bad]
        self.assertFalse((self.root.parent / "outside").exists())

    def test_security_rce_fails_even_in_review_profile(self):
        bad = self.root / "bad_rce.py"
        bad.write_text("def run(code): return eval(code)\nNODE_CLASS_MAPPINGS = {}\n")
        doc = self.check(target=bad, ok=False)
        self.assertTrue(any(f["level"] == "error" and f["code"] == "DYNAMIC_EXEC" for f in doc["findings"]))

    def test_offline_only_policy(self):
        self.files.update({"install.py": "pass", ".git/config": "demo", "_vendor/__pycache__/x.pyc": "x",
                           "pyproject.toml": META.replace("1.2.3", "01.2.3")})
        self.build()
        self.check()
        doc = self.check("--offline", ok=False)
        codes = [r["code"] for r in doc["findings"]]
        self.assertIn("VERSION", codes)
        self.assertEqual(codes.count("PACK_CLEAN"), 3)

    def test_same_id_wrong_owner(self):
        self.data["nodes"][0]["schema"]["python_module"] = "custom_nodes.other"
        self.check("--offline", "--runtime", self.save("other.json", self.data), ok=False)

    def test_detached_reports(self):
        report = {"node_id": "demo", "version": "1.2.3", "archive_sha256": self.sha,
                  "embedded_manifest": True, "schema_check": "declared_schemas_matched",
                  "dynamic_choices": [], "manifest": self.data}
        status = {**self.identity, "network": "none", "state": "startup_passed",
                  "graph_node_ids": ["Demo"], "graph_node_count": 1}
        self.check("--verification", self.save("verify.json", report), "--startup", self.save("status.json", status))
        for key, value in [("node_id", "other"), ("archive_sha256", "a" * 64), ("version", "1.2.2"),
                           ("embedded_manifest", False), ("schema_check", "ids_matched")]:
            self.check("--verification", self.save("bad.json", {**report, key: value}), ok=False)
        self.check("--startup", self.save("bad.json", {**status, "network": "online"}), ok=False)

    def test_install_trace(self):
        install = {**self.identity, "package": "demo", "network": "none", "mode": "local",
                   "no_deps": True, "exit_on_fail": True, "passed": True, "unchanged_distributions": 15,
                   "cases": [{"case": "wrong_sha", "trace": [], "result": "rejected_before_extraction",
                              "returncode": 1}] + [{"case": k, "trace": ["extract_package_as_zip"],
                              "result": "ok", "returncode": 0} for k in ("ci", "manager")]}
        self.check("--install", self.save("install.json", install))
        install["cases"][1]["trace"].append("pip")
        self.check("--install", self.save("install.json", install), ok=False)

    def test_smoke_rejects_cached_or_missing(self):
        cases = self.save("cases.json", [{"file": "case.json", "package": "demo"}])
        for outcome in ("pass", "cached", "busy", "stopped", "failed", None):
            summary = {"packages": [{"name": "demo", "result": "pass", "expected": 1, "missing": [], "other_provider": []}],
                       "results": [{"name": "case.json", "result": outcome}] if outcome else []}
            self.check("--smoke", self.save("summary.json", summary), cases, ok=outcome == "pass")
            if outcome == "pass":
                summary["packages"][0]["expected"] = 2
                self.check("--smoke", self.save("summary.json", summary), cases, ok=False)

    def test_pending_evidence_fails_and_never_overwrites(self):
        path = self.root / "evidence.json"
        base = ["--runtime", self.runtime]
        self.check(*base, "--init-evidence", path)
        self.check(*base, "--init-evidence", path, ok=False)
        self.check(*base, "--evidence", path, ok=False)
        evidence = json.loads(path.read_text())
        for key in evidence["environment"]:
            evidence["environment"][key] = "fixture"
        evidence["gpu_required"] = False
        evidence["environment"]["device"] = "cpu"
        evidence["tests"] = dict.fromkeys(evidence["tests"], True)
        evidence["measurements"] = dict.fromkeys(evidence["measurements"], 1024)
        evidence["measurements"]["oom_kill_delta"] = 0
        for name, row in evidence["checks"].items():
            if name != "registry":
                row.update(result="pass", evidence="fixture.log")
        args = [*base, "--evidence", self.save("filled.json", evidence)]
        doc = self.check(*args)
        self.assertEqual(doc["acceptance"], "pre_evidence_consistent")
        self.check(*args, "--accept", "published", ok=False)
        evidence["checks"]["registry"].update(result="pass", evidence="registry.log")
        args = [*base, "--evidence", self.save("post.json", evidence), "--accept", "published"]
        index = {**self.identity, "indexed": True, "verified_download": True,
                 "latest": "1.2.3", "representative": "Demo", "classes": 1}
        self.check(*args, "--index", self.save("index.json", index))
        index["latest"] = "1.2.2"
        self.check(*args, "--index", self.save("old.json", index), ok=False)
        evidence["checks"]["registry"]["result"] = "pending"
        for field, bad in [("runtime_sha256", "x"), ("sha256", "y"), ("gpu_required", True)]:
            self.check(*base, "--evidence", self.save("bad.json", {**evidence, field: bad}), ok=False)
        evidence["measurements"]["oom_kill_delta"] = 1
        self.check(*base, "--evidence", self.save("oom.json", evidence), ok=False)


class TestDistribution(unittest.TestCase):
    def test_manifest_and_skill(self):
        def read(name):
            return json.loads((ROOT / name).read_text(encoding="utf-8"))

        current = read("plugin.json")
        for path in (".codex-plugin/plugin.json", ".claude-plugin/plugin.json"):
            for k, v in read(path).items():
                if k not in ("interface", "skills"):
                    self.assertEqual(current[k], v)
        ui = current["extensions"]["com.openai"]["interface"]
        self.assertEqual(ui, read(".codex-plugin/plugin.json")["interface"])
        for key in ("logo", "composerIcon"):
            self.assertTrue((ROOT / ui[key]).read_bytes().startswith(b"\x89PNG"))
        for path in (".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json"):
            self.assertEqual(read(path)["plugins"][0]["name"], current["name"])
        skill = ROOT / "skills" / current["name"]
        self.assertIn("name: " + current["name"], (skill / "SKILL.md").read_text(encoding="utf-8"))
        for guide in ("translation.md", "acceptance.md", "authoring.md", "security.md"):
            self.assertTrue((skill / "references" / guide).is_file())
        res = subprocess.run(
            [sys.executable, "-I", str(CHECK), "--offline", "--strict", "--json",
             str(ROOT / "examples/offline-node")],
            capture_output=True, text=True,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(json.loads(res.stdout)["node_ids"], ["ExampleOfflineScale"])


class TestNewCapabilities(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_flexible_license_file_and_private_files(self):
        data = {"version": 1, "nodes": [{"id": "Demo",
                "schema": {"name": "Demo", "input": {}, "output": ["INT"],
                           "python_module": "custom_nodes.demo"}}]}
        meta = META.replace('file = "LICENSE"', 'file = "LICENSE.txt"')
        files = {
            "__init__.py": 'NODE_CLASS_MAPPINGS = {"Demo": Demo}\n',
            "comfy-nodes.json": json.dumps(data),
            "PACKAGING.md": "Provenance",
            "pyproject.toml": meta,
            "LICENSE.txt": "MIT",
            ".env.example": "EXAMPLE=1\n",
        }
        zp = self.root / "demo.zip"
        with ZipFile(zp, "w") as z:
            for k, v in files.items():
                z.writestr(k, v)
        sha = hashlib.sha256(zp.read_bytes()).hexdigest()
        (self.root / "demo.zip.sha256").write_text(f"{sha}  demo.zip\n")
        res = subprocess.run([sys.executable, "-I", str(CHECK), "--offline", "--strict", "--json", str(zp)],
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

        files[".env.production"] = "SECRET=1\n"
        with ZipFile(zp, "w") as z:
            for k, v in files.items():
                z.writestr(k, v)
        sha = hashlib.sha256(zp.read_bytes()).hexdigest()
        (self.root / "demo.zip.sha256").write_text(f"{sha}  demo.zip\n")
        res = subprocess.run([sys.executable, "-I", str(CHECK), "--offline", "--json", str(zp)],
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 1)
        codes = [f["code"] for f in json.loads(res.stdout)["findings"]]
        self.assertIn("PRIVATE_FILE", codes)

    def test_native_binary_header_validation(self):
        data = {"version": 1, "nodes": [{"id": "Demo",
                "schema": {"name": "Demo", "input": {}, "output": ["INT"],
                           "python_module": "custom_nodes.demo"}}]}
        base = {
            "__init__.py": b'NODE_CLASS_MAPPINGS = {"Demo": Demo}\n',
            "comfy-nodes.json": json.dumps(data).encode(),
            "PACKAGING.md": b"Provenance",
            "pyproject.toml": META.encode(),
            "LICENSE": b"MIT",
        }
        # Minimal valid ELF64 little-endian x86_64 header
        elf_x86_64 = bytearray(64)
        elf_x86_64[0:4] = b"\x7fELF"
        elf_x86_64[4] = 2  # 64-bit
        elf_x86_64[5] = 1  # little endian
        elf_x86_64[18:20] = (0x3E).to_bytes(2, "little")

        for filename, payload, expected_ok, expected_code in [
            ("_ok.so", bytes(elf_x86_64), True, "NATIVE_ELF"),
            ("_mac.so", b"\xcf\xfa\xed\xfe" + b"\x00" * 60, False, "NATIVE_NON_LINUX"),
            ("_win.dll", b"MZ" + b"\x00" * 62, False, "NATIVE_NON_LINUX"),
            ("_bad.so", b"NOT_AN_ELF_FILE" + b"\x00" * 49, False, "NATIVE_FORMAT"),
        ]:
            with self.subTest(filename=filename):
                zp = self.root / f"{filename}.zip"
                with ZipFile(zp, "w") as z:
                    for k, v in {**base, filename: payload}.items():
                        z.writestr(k, v)
                sha = hashlib.sha256(zp.read_bytes()).hexdigest()
                (self.root / f"{filename}.zip.sha256").write_text(f"{sha}  {zp.name}\n")
                res = subprocess.run([sys.executable, "-I", str(CHECK), "--offline", "--json", str(zp)],
                                     capture_output=True, text=True)
                self.assertEqual(res.returncode, 0 if expected_ok else 1, res.stdout + res.stderr)
                codes = [f["code"] for f in json.loads(res.stdout)["findings"]]
                self.assertIn(expected_code, codes)

    def test_scaffold_and_deterministic_pack(self):
        scaffold_script = ROOT / "skills/comfyui-node-check/scripts/scaffold.py"
        pack_script = ROOT / "skills/comfyui-node-check/scripts/pack.py"
        for style in ("v1", "v3"):
            with self.subTest(style=style):
                pkg_dir = self.root / f"node-{style}"
                res = subprocess.run(
                    [sys.executable, "-I", str(scaffold_script), str(pkg_dir),
                     "--name", f"sample-{style}-offline", "--node-id", f"Sample{style.upper()}Node",
                     "--publisher", "acme", "--repo", "https://example.org/sample", "--style", style],
                    capture_output=True, text=True,
                )
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                # Static review passes with zero errors and resolves the node ID (including V3!)
                chk = subprocess.run([sys.executable, "-I", str(CHECK), "--json", str(pkg_dir)],
                                     capture_output=True, text=True)
                self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
                doc = json.loads(chk.stdout)
                self.assertEqual(doc["node_ids"], [f"Sample{style.upper()}Node"])

        # Pack examples/offline-node twice into two dirs and confirm deterministic identical SHA-256
        d1, d2 = self.root / "dist1", self.root / "dist2"
        for d in (d1, d2):
            p = subprocess.run([sys.executable, "-I", str(pack_script),
                                str(ROOT / "examples/offline-node"), "--out", str(d)],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        z1 = d1 / "example-offline-scale-1.0.0.zip"
        z2 = d2 / "example-offline-scale-1.0.0.zip"
        self.assertEqual(hashlib.sha256(z1.read_bytes()).hexdigest(),
                         hashlib.sha256(z2.read_bytes()).hexdigest())
        chk = subprocess.run([sys.executable, "-I", str(CHECK), "--offline", "--strict", str(z1)],
                             capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)

        # Refuse packing staging that is missing comfy-nodes.json (pre-pack gate!)
        incomplete_pack = subprocess.run([sys.executable, "-I", str(pack_script),
                                          str(self.root / "node-v1"), "--out", str(self.root / "dist_inc")],
                                         capture_output=True, text=True)
        self.assertNotEqual(incomplete_pack.returncode, 0)
        self.assertIn("MANIFEST_MISSING", incomplete_pack.stderr)

        # Refuse packing into staging dir itself
        bad_out = subprocess.run([sys.executable, "-I", str(pack_script),
                                  str(self.root / "node-v1"), "--out", str(self.root / "node-v1/dist")],
                                 capture_output=True, text=True)
        self.assertNotEqual(bad_out.returncode, 0)
