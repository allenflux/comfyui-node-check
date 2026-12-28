import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/comfyui-node-check/scripts"))
from source_checks import check_source


def findings(source="", **extra):
    files = {"__init__.py": source.encode(), **extra}
    results = []
    check_source(files, lambda level, code, path, message: results.append((level, code, path)))
    return results


class SourceChecks(unittest.TestCase):
    def test_never_executes_and_validates_scope_and_syntax(self):
        self.assertEqual([], findings("raise RuntimeError('do not import')"))
        self.assertCountEqual(findings("bad !", **{"other.py": b"\nreturn 1"}), [
            ("error", "PY_SYNTAX", "__init__.py:1"), ("error", "PY_SYNTAX", "other.py:2")])

    def test_eager_class_and_default_argument(self):
        self.assertCountEqual(findings(
            "from ctypes import CDLL as load\n"
            "class Node:\n"
            "    library = load(path)\n"
            "    def execute(self, m=torch.load(path)): pass\n"), [
            ("error", "STARTUP_NATIVE", "__init__.py:3"), ("error", "STARTUP_MODEL", "__init__.py:4")])

    def test_standalone_module_and_eager_constructor(self):
        results = []
        check_source({"example.py": (b"class Config:\n"
                                     b"    def __init__(self): subprocess.run(['curl', url])\n"
                                     b"config = Config()\n")},
                     lambda *finding: results.append(finding[:3]))
        self.assertEqual(results, [("error", "STARTUP_NETWORK", "example.py:2")])

    def test_tiny_sentinel_does_not_hide_later_unchecked_allocation(self):
        self.assertEqual(findings(
            "def execute():\n"
            "    if not frames: return torch.empty((0, 0, 0, 3))\n"
            "    return torch.stack(frames)\n"), [("warning", "MEMORY_PREFLIGHT", "__init__.py:3")])

    def test_lazy_load_and_type_checking(self):
        self.assertEqual([], findings(
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING: import transformers\n"
            "if __name__ == '__main__': requests.get(url)\n"
            "def execute():\n"
            "    import transformers, ctypes\n"
            "    model = Model.from_pretrained(path, local_files_only=True)\n"
            "    return ctypes.CDLL(path)\n"))

    def test_relative_imports_helpers_and_cycles(self):
        result = findings("from .nodes import MyNode", **{
            "nodes.py": b"from .helpers import init as prepare\nprepare()",
            "helpers.py": b"from . import nodes\nimport requests as r\ndef init(): r.get(url)",
            "prestartup_script.py": b"from urllib.request import urlopen\nurlopen(url)"})
        self.assertCountEqual(result, [
            ("error", "STARTUP_NETWORK", "helpers.py:3"), ("error", "STARTUP_NETWORK", "prestartup_script.py:2")])

    def test_schema_and_async_hooks(self):
        result = findings(
            "class Node:\n"
            "    def INPUT_TYPES(cls): return cls.options()\n"
            "    def options(cls): return torch.ones(size)\n"
            "    def define_schema(cls): import diffusers\n"
            "async def comfy_entrypoint(): return Model.from_pretrained(path)\n"
            "async def on_load(): return requests.post(url)\n")
        self.assertCountEqual(result, [
            ("warning", "STARTUP_ALLOCATION", "__init__.py:3"), ("warning", "HEAVY_IMPORT", "__init__.py:4"),
            ("error", "STARTUP_MODEL", "__init__.py:5"), ("error", "STARTUP_NETWORK", "__init__.py:6")])

    def test_nested_startup_helper_and_disabled_code(self):
        self.assertEqual(findings(
            "def define_schema():\n"
            "    def build(): return torch.hub.load(repo, name)\n"
            "    if False: requests.get(url)\n"
            "    return build()\n"), [("error", "STARTUP_MODEL", "__init__.py:2")])

    def test_install_commands_not_comments_or_unrelated_processes(self):
        self.assertCountEqual(findings(
            "from subprocess import run as launch\n"
            "# pip install something\n"
            "launch([sys.executable, '-m', 'pip', 'install', name])\n"
            "os.system('uv pip install foo')\n"
            "launch(['ffmpeg', '-version'])\n"), [
            ("error", "INSTALL_CALL", "__init__.py:3"), ("error", "INSTALL_CALL", "__init__.py:4")])

    def test_global_state_and_vendor_imports(self):
        result = findings(
            "import sys as s\n"
            "s.path.insert(0, root)\n"
            "s.modules['helper'] = mod\n"
            "from ._vendor import helper\n"
            "import helper\n",
            **{"_vendor/helper/__init__.py": b"from helper.impl import start"})
        self.assertCountEqual(result, [
            ("error", "GLOBAL_IMPORT_STATE", "__init__.py:2"),
            ("error", "GLOBAL_IMPORT_STATE", "__init__.py:3"),
            ("warning", "VENDOR_IMPORT", "__init__.py:5"),
            ("warning", "VENDOR_IMPORT", "_vendor/helper/__init__.py:1")])

    def test_preflight_must_precede_allocation_in_same_scope(self):
        self.assertEqual(findings(
            "import numpy as np\n"
            "def guarded():\n"
            "    check_allocation(n, device, label)\n"
            "    return torch.cat(batch)\n"
            "def late():\n"
            "    x = np.zeros(shape)\n"
            "    check_cpu_allocation(n, device, label)\n"), [
            ("warning", "MEMORY_PREFLIGHT", "__init__.py:6")])

    def test_offline_asset_warnings(self):
        self.assertCountEqual(findings(
            "def execute():\n"
            "    requests.get(url, timeout=(10, 30))\n"
            "    Model.from_pretrained(path)\n",
            **{"web/app.js": b"// derived from https://example.org\nfetch('https://example.org/lib')",
               "web/base.css": b"p { background: url(//example.org/a.png) }",
               "web/local.js": b"import {app} from '../../scripts/app.js'"}), [
            ("warning", "RUNTIME_NETWORK", "__init__.py:2"), ("warning", "REMOTE_MODEL", "__init__.py:3"),
            ("warning", "REMOTE_WEB", "web/app.js:2"), ("warning", "REMOTE_WEB", "web/base.css:1")])

    def test_security_rce_shell_deserialize_and_no_pytorch_eval_false_positive(self):
        result = findings(
            "import importlib, os, pickle, subprocess, yaml\n"
            "from simpleeval import simple_eval\n"
            "def execute(code, mod_name, raw, path):\n"
            "    model.eval()\n"
            "    yaml.safe_load(raw)\n"
            "    yaml.load(raw, Loader=yaml.SafeLoader)\n"
            "    eval(code)\n"
            "    exec(code)\n"
            "    simple_eval(code)\n"
            "    subprocess.run(code, shell=True)\n"
            "    os.system(code)\n"
            "    pickle.loads(raw)\n"
            "    yaml.load(raw)\n"
            "    torch.load(path, weights_only=False)\n"
            "    importlib.import_module('json')\n"
            "    importlib.import_module(mod_name)\n")
        self.assertCountEqual(result, [
            ("error", "DYNAMIC_EXEC", "__init__.py:7"),
            ("error", "DYNAMIC_EXEC", "__init__.py:8"),
            ("error", "DYNAMIC_EXEC", "__init__.py:9"),
            ("error", "SHELL_INJECTION", "__init__.py:10"),
            ("error", "SHELL_INJECTION", "__init__.py:11"),
            ("error", "UNSAFE_DESERIALIZE", "__init__.py:12"),
            ("error", "UNSAFE_DESERIALIZE", "__init__.py:13"),
            ("warning", "UNSAFE_DESERIALIZE", "__init__.py:14"),
            ("warning", "DYNAMIC_IMPORT", "__init__.py:16"),
        ])

    def test_credential_exfil_and_sensitive_routes(self):
        result = findings(
            "import os\n"
            "def read_secret(var_name):\n"
            "    a = os.getenv('FIXED_ENV')\n"
            "    b = os.environ.get('FIXED_ENV')\n"
            "    c = os.environ['FIXED_ENV']\n"
            "    d = os.getenv(var_name)\n"
            "    e = os.environ.get(var_name)\n"
            "    f = os.environ[var_name]\n"
            "    return a, b, c, d, e, f\n"
            "@PromptServer.instance.routes.post('/custom/save_key')\n"
            "async def save_key(request): pass\n"
            "@PromptServer.instance.routes.get('/custom/status')\n"
            "async def status(request): pass\n")
        self.assertCountEqual(result, [
            ("warning", "DYNAMIC_ENV_READ", "__init__.py:6"),
            ("warning", "DYNAMIC_ENV_READ", "__init__.py:7"),
            ("warning", "DYNAMIC_ENV_READ", "__init__.py:8"),
            ("warning", "SENSITIVE_ROUTE", "__init__.py:10"),
        ])

    def test_bounded_downloads_timeouts_redirects_and_polling(self):
        result = findings(
            "import aiohttp, http.client, requests, subprocess, time, urllib.request, wget, yt_dlp\n"
            "def bad(url, dst):\n"
            "    requests.get(url)\n"
            "    requests.get(url, timeout=(5, 20), allow_redirects=True)\n"
            "    urllib.request.urlretrieve(url, dst)\n"
            "    wget.download(url, dst)\n"
            "    aiohttp.ClientSession()\n"
            "    http.client.HTTPSConnection('example.com')\n"
            "    subprocess.run(['yt-dlp', url])\n"
            "    yt_dlp.YoutubeDL({'quiet': True})\n"
            "    while True:\n"
            "        time.sleep(1)\n"
            "        requests.get(url, timeout=10)\n"
            "def good(url):\n"
            "    aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))\n"
            "    http.client.HTTPSConnection('example.com', timeout=30)\n"
            "    subprocess.run(['yt-dlp', url], timeout=300)\n"
            "    yt_dlp.YoutubeDL({'quiet': True, 'socket_timeout': 20, 'max_filesize': 1024})\n"
            "    deadline = time.monotonic() + 60\n"
            "    while True:\n"
            "        if time.monotonic() > deadline: break\n"
            "        requests.get(url, timeout=(5, 15))\n")
        self.assertCountEqual(result, [
            ("warning", "RUNTIME_NETWORK", "__init__.py:3"),
            ("warning", "MISSING_TIMEOUT", "__init__.py:3"),
            ("warning", "RUNTIME_NETWORK", "__init__.py:4"),
            ("warning", "UNVALIDATED_REDIRECT", "__init__.py:4"),
            ("warning", "UNBOUNDED_DOWNLOAD", "__init__.py:5"),
            ("warning", "RUNTIME_NETWORK", "__init__.py:5"),
            ("warning", "UNBOUNDED_DOWNLOAD", "__init__.py:6"),
            ("warning", "RUNTIME_NETWORK", "__init__.py:7"),
            ("warning", "MISSING_TIMEOUT", "__init__.py:7"),
            ("warning", "RUNTIME_NETWORK", "__init__.py:8"),
            ("warning", "MISSING_TIMEOUT", "__init__.py:8"),
            ("warning", "MISSING_TIMEOUT", "__init__.py:9"),
            ("warning", "UNBOUNDED_DOWNLOAD", "__init__.py:10"),
            ("warning", "UNBOUNDED_POLL", "__init__.py:11"),
            ("warning", "RUNTIME_NETWORK", "__init__.py:13"),
            ("warning", "RUNTIME_NETWORK", "__init__.py:15"),
            ("warning", "RUNTIME_NETWORK", "__init__.py:16"),
            ("warning", "RUNTIME_NETWORK", "__init__.py:22"),
        ])

    def test_vendor_code_skipped_for_security_heuristics(self):
        result = findings(
            "from ._vendor import lib\n",
            **{"_vendor/lib/__init__.py": b"import pickle\ndef f(b): return pickle.loads(b)\n"})
        self.assertEqual(result, [])

    def test_extra_network_and_git_clone_detectors(self):
        result = findings(
            "import aiohttp, gdown, subprocess\n"
            "from modelscope.hub.snapshot_download import snapshot_download as ms_dl\n"
            "aiohttp.ClientSession()\n"
            "def run():\n"
            "    gdown.download(url)\n"
            "    ms_dl('org/repo')\n"
            "    subprocess.run(['git', 'clone', 'https://example.org/repo.git'])\n")
        self.assertCountEqual(result, [
            ("error", "STARTUP_NETWORK", "__init__.py:3"),
            ("warning", "RUNTIME_NETWORK", "__init__.py:5"),
            ("warning", "RUNTIME_NETWORK", "__init__.py:6"),
            ("warning", "RUNTIME_NETWORK", "__init__.py:7"),
        ])

    def test_hardcoded_secret_detection(self):
        tok = "ghp_" + "A" * 36
        result = findings(f'TOKEN = "{tok}"\n')
        self.assertEqual(result, [("error", "HARDCODED_SECRET", "__init__.py:1")])
