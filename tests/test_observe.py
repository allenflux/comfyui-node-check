import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "comfyui-node-check" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import observe


def node(name, module="custom_nodes.demo"):
    return {"name": name, "python_module": module,
            "input": {"required": {"z": ["INT"], "a": ["INT"]}}, "output": ["INT"]}


class ObserveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.before = root / "before.json"
        self.after = root / "after.json"
        self.out = root / "manifest.json"
        self.base = {"Builtin": node("Builtin", "nodes")}
        self.before.write_bytes(json.dumps(self.base).encode())
        self.target = node("New ID")
        self.target.update(display_name="加法", category="demo")

    def convert(self, loaded, module="custom_nodes.demo"):
        self.after.write_bytes(json.dumps(loaded).encode())
        return json.loads(observe.observe(self.before, self.after, module))

    def test_package_only_and_exact_labels(self):
        data = self.convert({**self.base, "New ID": self.target, "A": node("A")})
        self.assertEqual(data["version"], 1)
        self.assertEqual([n["id"] for n in data["nodes"]], ["A", "New ID"])
        self.assertEqual(data["nodes"][1], {"id": "New ID", "name": "加法",
                                            "category": "demo", "schema": self.target})
        self.assertEqual(list(data["nodes"][1]["schema"]["input"]["required"]), ["z", "a"])

    def test_isolation_and_ownership(self):
        added = {"New ID": self.target}
        for loaded, reason in [
            (self.base, "1–512"),
            (added, "missing"),
            ({"Builtin": node("Builtin"), **added}, "changed owner"),
            ({**self.base, **added, "Other": node("Other", "custom_nodes.demo.v2")}, "unexpected owner"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.convert(loaded)
        with self.assertRaisesRegex(ValueError, "--module"):
            self.convert({**self.base, **added}, "demo")
        self.before.write_bytes(json.dumps(added).encode())
        with self.assertRaisesRegex(ValueError, "disable all custom"):
            self.convert({**self.base, **added})

    def test_invalid_json_and_schema(self):
        for raw, reason in ((b'{"N":{"flag":0,"flag":1}}', "duplicate JSON key"),
                            (b'{"N":NaN}', "non-finite"), (b'{"N":1e999}', "non-finite"),
                            (b'{"N":-Infinity}', "non-finite"),
                            (b'{}', "nonempty"), (b'[]', "nonempty"), (b'\xff', "utf-8")):
            self.after.write_bytes(raw)
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, reason):
                observe.observe(self.before, self.after, "custom_nodes.demo")
        for change in ({"input": []}, {"output": None}, {"name": "New ID "},
                       {"python_module": None}, {"extra": "\0"}, {"extra": 10**128}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.convert({**self.base, "New ID": {**self.target, **change}})

    def test_limits(self):
        many = {str(i): node(str(i)) for i in range(513)}
        with self.assertRaisesRegex(ValueError, "1–512"):
            self.convert({**self.base, **many})
        with self.assertRaisesRegex(ValueError, "256 KiB"):
            self.convert({**self.base, "A": dict(node("A"), text="a" * 262144)})
        with self.assertRaisesRegex(ValueError, "2 MiB"):
            self.convert({**self.base, **{str(i): dict(node(str(i)), text="a" * 240000)
                                         for i in range(9)}})
        with self.after.open("wb") as output:
            output.truncate(observe.SNAPSHOT_LIMIT + 1)
        with self.assertRaisesRegex(ValueError, "32 MiB"):
            observe.observe(self.before, self.after, "custom_nodes.demo")

    def test_cli_exclusive_output(self):
        expected = self.convert({**self.base, "New ID": self.target})
        cmd = [sys.executable, "-I", SCRIPTS / "observe.py", self.before, self.after,
               "--module", "custom_nodes.demo", "--out", self.out]
        subprocess.run(cmd, check=True, capture_output=True)
        self.assertEqual(json.loads(self.out.read_bytes()), expected)
        self.out.write_bytes(b"keep")
        self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        self.assertEqual(self.out.read_bytes(), b"keep")
