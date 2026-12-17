import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/comfyui-node-check/scripts"))
from compat import MANIFEST, check_compat, compare_runtime


def encode(obj):
    return json.dumps(obj, ensure_ascii=False).encode()


NODE = "Sample +"
SCHEMA = {
    "name": NODE,
    "display_name": "Sample",
    "category": "Examples",
    "input": {"required": {
        "level": ["INT", {"default": 1, "tooltip": "Set level"}],
        "mode": [["a", "b"], {"default": "a"}],
    }},
    "output": ["IMAGE", "MASK"],
    "output_name": ["image", "mask"],
    "output_node": False,
    "output_is_list": [False, True],
}


def pack(schema=SCHEMA):
    entry = {"id": NODE, "name": "Sample", "schema": schema}
    return {MANIFEST: encode({"version": 1, "nodes": [entry]})}


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.issues = []
        self.candidate = copy.deepcopy(SCHEMA)

    def emit(self, level, code, path, message):
        if level != "info":
            self.issues.append(code)

    def test_baseline_ignores_localized_display_text(self):
        self.candidate["display_name"] = "示例"
        self.candidate["input"]["required"]["level"][1]["tooltip"] = "等级"
        self.candidate["output_name"][1] = "蒙版"
        ids = check_compat(pack(self.candidate), {MANIFEST: encode({NODE: SCHEMA})}, self.emit)
        self.assertEqual(ids, [NODE])
        self.assertEqual(self.issues, [])

    def test_schema_differences(self):
        for path, new in [
            (("input", "required", "level", 1, "default"), True),
            (("input", "required", "mode", 0), ["b", "a"]),
            (("output",), ["MASK", "IMAGE"]),
            (("output_node",), True),
            (("output_is_list", 1), False),
            (("input_order",), {"required": ["mode", "level"]}),
        ]:
            with self.subTest(path=path):
                value = copy.deepcopy(SCHEMA)
                field = value
                for k in path[:-1]:
                    field = field[k]
                field[path[-1]] = new
                self.issues.clear()
                check_compat(pack(value), pack(), self.emit)
                self.assertEqual(self.issues, ["SCHEMA_CHANGED"])

    def test_exact_ids(self):
        self.candidate["name"] = NODE.lower()
        compare_runtime(pack(), encode({NODE.lower(): self.candidate}), self.emit)
        self.assertEqual(self.issues, ["NODE_MISSING", "NODE_EXTRA"])

    def test_invalid_manifest(self):
        doc = json.loads(pack()[MANIFEST])
        for raw in [
            b'{"version":1,"version":1,"nodes":[]}',
            encode({**doc, "version": True}),
            encode({**doc, "nodes": doc["nodes"] * 2}),
            encode({**doc, "nodes": [{"id": NODE}]}),
            encode({**doc, "nodes": [{"id": "Wrong", "schema": SCHEMA}]}),
            encode({**doc, "nodes": []}),
            pack({**SCHEMA, "input_order": {}})[MANIFEST],
            pack({**SCHEMA, "default": float("nan")})[MANIFEST],
            pack({**SCHEMA, "output": {}})[MANIFEST],
        ]:
            self.issues.clear()
            check_compat({MANIFEST: raw}, None, self.emit, require_manifest=True)
            self.assertEqual(self.issues, ["MANIFEST_INVALID"])

    def test_runtime_requires_declared_label_and_output_names(self):
        compare_runtime(pack(), pack()[MANIFEST], self.emit)
        self.assertEqual(self.issues, [])
        self.candidate["display_name"] = "示例"
        self.candidate["output_name"][1] = "蒙版"
        compare_runtime(pack(), encode({NODE: self.candidate}), self.emit)
        self.assertEqual(self.issues, ["LABEL_CHANGED", "SCHEMA_CHANGED"])

    def test_dynamic_legacy_choices_keep_default(self):
        rules = [(NODE, "required", "mode")]
        mode = self.candidate["input"]["required"]["mode"]
        mode[0].append("c")
        runtime = encode({NODE: self.candidate})
        compare_runtime(pack(), runtime, self.emit, dynamic_choices=rules)
        self.assertEqual(self.issues, [])
        compare_runtime(pack(), runtime, self.emit)
        self.assertEqual(self.issues, ["SCHEMA_CHANGED"])
        mode[1]["default"] = "b"
        compare_runtime(pack(), encode({NODE: self.candidate}), self.emit, rules)
        self.assertEqual(self.issues, ["SCHEMA_CHANGED", "SCHEMA_CHANGED"])

    def test_combo_and_invalid_exceptions(self):
        self.candidate["input"]["required"]["mode"] = ["COMBO", {"options": ["a"]}]
        declared = pack(self.candidate)
        self.candidate["input"]["required"]["mode"][1]["options"] = ["b"]
        compare_runtime(declared, encode({NODE: self.candidate}), self.emit,
                        [(NODE, "required", "mode"), (NODE, "required", "level")])
        self.assertEqual(self.issues, ["CHOICE_INVALID"])

    def test_static_registration_and_relative_import(self):
        source = b"""
raise RuntimeError("never run")
class A:
    RETURN_TYPES = ("STRING",)
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"key": ("INT", {"default": 7})}}
NODE_CLASS_MAPPINGS = {"Node": A}
"""
        old = {"__init__.py": b"from .nodes import NODE_CLASS_MAPPINGS", "nodes.py": source}
        new = {**old, "nodes.py": source.replace(b"7", b"8")}
        self.assertEqual(check_compat(new, old, self.emit), ["Node"])
        self.assertEqual(self.issues, ["SCHEMA_CHANGED"])
        changed = {**old, "nodes.py": source + b'NODE_CLASS_MAPPINGS.update(others)'}
        check_compat(changed, old, self.emit)
        self.assertIn("REGISTRATION_UNKNOWN", self.issues)

    def test_stale_manifest(self):
        source = b'NODE_CLASS_MAPPINGS = {"SAMPLE +": ImportedClass}'
        check_compat({**pack(), "__init__.py": source}, None, self.emit)
        self.assertEqual(self.issues, ["NODE_MISSING", "NODE_EXTRA"])

    def test_translated_dispatch_and_keywords(self):
        source = '''
class Node:
    FUNCTION = "resize"
    RETURN_TYPES = ("IMAGE",)
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"image": ("IMAGE",)}, "optional": {"width": ("INT",)},
                "hidden": {"id": "UNIQUE_ID"}}
    def resize(self, image, *, width=32): pass
NODE_CLASS_MAPPINGS = {"Test": Node}
'''
        entry = {"__init__.py": b"from .nodes import NODE_CLASS_MAPPINGS"}
        for old, replacement, expected in [
            ('"resize"', '"缩放"', ["FUNCTION_MISSING"]),
            ("width=32", "宽度=32", ["FUNCTION_ARGUMENT"]),
            ("width=32", "width=32", []),
            ("*, width=32", "**kwargs", []),
            ("class Node:", "class Node(Base):", []),
            ("def resize(self,", "@staticmethod\n    def resize(", []),
            ("def resize(self, image, *, width=32): pass", "resize = wrapper()", []),
        ]:
            with self.subTest(replacement=replacement):
                self.issues.clear()
                new = {**entry, "nodes.py": source.replace(old, replacement).encode()}
                check_compat(new, {**entry, "nodes.py": source.encode()}, self.emit)
                self.assertEqual(self.issues, expected)

    def test_locale_format_fields_and_keys(self):
        files = {
            **pack(),
            "locales/en/nodeDefs.json": encode({NODE: {
                "name": "Title", "tip": "{n} {n} %s ${x}", "good": "OK {name} %d",
            }}),
            "locales/zh/nodeDefs.json": encode({NODE: {
                "tip": "{n} %s ${x}", "good": "%d {name} 好",
            }}),
            "locales/zh/main.json": b'{"x": 1, "x": 2}',
        }
        check_compat(files, None, self.emit)
        self.assertCountEqual(self.issues, [
            "LOCALE_INVALID", "LOCALE_KEYS_MISSING", "LOCALE_PLACEHOLDER",
        ])

    def test_locale_containers_and_positional_order(self):
        files = {
            **pack(),
            "locales/en/menu.json": encode({"items": ["a"], "more": {}, "fmt": "%s %d", "ok": "%1$s %2$d"}),
            "locales/zh/menu.json": encode({"items": {"0": "a"}, "fmt": "%d %s", "ok": "%2$d %1$s"}),
        }
        check_compat(files, None, self.emit)
        self.assertCountEqual(self.issues, ["LOCALE_KEYS_MISSING", "LOCALE_TYPE", "LOCALE_PLACEHOLDER"])

    def test_locale_stale_keys_without_english(self):
        locale = {
            "示例": {"display_name": "示例"},
            NODE: {"inputs": {"级别": {"name": "等级"}}, "outputs": {"2": {"name": "图像"}}},
        }
        check_compat({**pack(), "locales/zh/nodeDefs.json": encode(locale)}, None, self.emit)
        self.assertCountEqual(self.issues, ["LOCALE_UNKNOWN_PORT_OR_ID", "LOCALE_UNPAIRED"])

    def test_v3_static_entrypoint_resolution(self):
        v3_init = b"from .nodes import MyExt\nasync def comfy_entrypoint():\n    return MyExt()\n"
        v3_nodes = (
            b"class AlphaNode:\n"
            b"    @classmethod\n"
            b"    def define_schema(cls):\n"
            b"        return io.Schema(node_id='V3Alpha', display_name='Alpha')\n"
            b"class MyExt:\n"
            b"    async def get_node_list(self):\n"
            b"        return [AlphaNode]\n"
        )
        ids = check_compat({"__init__.py": v3_init, "nodes.py": v3_nodes}, None, self.emit)
        self.assertEqual(ids, ["V3Alpha"])
        self.assertNotIn("REGISTRATION_UNKNOWN", self.issues)


if __name__ == "__main__":
    unittest.main()
