"""Read-only heuristics for ComfyUI node packs. Never import a scanned module."""

import ast
from collections import defaultdict
from importlib.util import resolve_name
import re
import warnings


_HOOKS = {"INPUT_TYPES", "define_schema", "comfy_entrypoint", "on_load", "get_node_list"}
_HEAVY = {"transformers", "diffusers", "onnxruntime", "tensorflow", "cv2", "insightface"}
_NATIVE = {"ctypes.CDLL", "ctypes.PyDLL", "ctypes.WinDLL", "ctypes.cdll.LoadLibrary",
           "torch.ops.load_library"}
_LOAD = {"torch.load", "torch.jit.load", "torch.hub.load", "safetensors.torch.load_file",
         "comfy.utils.load_torch_file", "onnxruntime.InferenceSession"}
_NET = re.compile(r"(?:httpx|requests)(?:\.api)?\.(?:get|post|put|delete|head|patch|request|options)"
                  r"|urllib\.request\.url(?:open|retrieve)|socket\.create_connection"
                  r"|aiohttp\.ClientSession|urllib3\.(?:PoolManager|request)"
                  r"|http\.client\.HTTP(?:S)?Connection"
                  r"|gdown\.download(?:_folder)?|huggingface_hub\.HfApi"
                  r"|modelscope\.hub(?:\.file_download)?\.(?:snapshot_download|model_file_download)"
                  r"|torch\.hub\.(?:download_url_to_file|load_state_dict_from_url)")
_ALLOC = re.compile(r"(?:torch|numpy|np)\.(?:cat|concat|concatenate|stack|empty|zeros|ones|full"
                    r"|randn?|repeat|tile|empty_like|zeros_like|ones_like)"
                    r"|torch\.nn\.functional\.interpolate|cv2\.(?:resize|imdecode)|PIL\.Image\.new")
_GUARDS = {"check_allocation", "check_cpu_allocation", "check_memory_budget",
           "_guard", "_guard_group", "_preflight_shape"}
_COMMAND = re.compile(r"(?:subprocess\.(?:Popen|run|call|check_call|check_output|getoutput|getstatusoutput)"
                      r"|os\.(?:system|popen|exec\w+)|asyncio\.create_subprocess_(?:shell|exec))")
_SHELL_ONLY = {"os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput",
               "asyncio.create_subprocess_shell"}
_EXEC = {"eval", "exec", "builtins.eval", "builtins.exec",
         "simpleeval.simple_eval", "simpleeval.SimpleEval", "SimpleEval"}
_PICKLE_LOAD = {"pickle.load", "pickle.loads", "_pickle.load", "_pickle.loads",
                "cPickle.load", "cPickle.loads", "marshal.load", "marshal.loads",
                "dill.load", "dill.loads", "cloudpickle.load", "cloudpickle.loads"}
_SAFE_YAML_LOADERS = {"SafeLoader", "CSafeLoader", "BaseLoader", "CBaseLoader"}
_UNBOUNDED_DL = {"urllib.request.urlretrieve", "wget.download",
                 "torch.hub.download_url_to_file", "torch.hub.load_state_dict_from_url"}
_HTTP_TIMEOUT_CALLS = re.compile(r"(?:httpx|requests)(?:\.api)?\.(?:get|post|put|delete|head|patch|request|options)"
                                 r"|urllib\.request\.urlopen|http\.client\.HTTP(?:S)?Connection"
                                 r"|aiohttp\.ClientSession")
_REDIRECT_CALLS = re.compile(r"(?:httpx|requests)(?:\.api)?\.(?:get|post|put|delete|head|patch|request|options)")
_DL_SUBPROCESS_CMD = re.compile(r"(?:^|[\s/\\])(?:curl|wget|yt-dlp|youtube-dl)(?:\.exe)?(?:$|\s)")
_SENSITIVE_ROUTE = re.compile(r"(?:^|/)(?:reboot|restart|save_key|set_key|api_key|secret|token|credential|"
                              r"download|install|exec|eval|shell|omni_build)(?:$|/|_)", re.I)
_POLL_BOUND_NAMES = {"deadline", "monotonic", "timeout", "max_retries", "max_attempts",
                     "max_wait", "max_poll", "elapsed", "attempts", "retries"}
_INSTALL = re.compile(r"(?:^|[\s/\\])(?:pip[0-9.]*|uv)(?:\.exe)?\s+"
                      r"(?:--?\w[\w-]*\s+)*(?:install|sync|add)(?:$|\s)")
_DOWNLOAD = re.compile(r"(?:^|[\s/\\])(?:(?:curl|wget)(?:\.exe)?\s+|git(?:\.exe)?\s+clone(?:\s|$))")
_WEB = re.compile(
    rb"""(?:\b(?:fetch|import|url)\s*\(\s*|\b(?:src|href)\s*=\s*|\b(?:import|from)\s+(?=['"]))"""
    rb"""['"`]?(?:https?:)?//[\w-]""", re.I,
)
_SECRET = re.compile(
    rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
    rb"|\bghp_[A-Za-z0-9]{36}\b"
    rb"|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
    rb"|\bAKIA[0-9A-Z]{16}\b"
    rb"|\bCF_Authorization=eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
)


def _command_text(node):
    """Read literal command fragments without expanding names or executing code."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, (ast.Tuple, ast.List, ast.JoinedStr, ast.BinOp)):
        return " ".join(_command_text(child) for child in ast.iter_child_nodes(node))
    return ""


def _module(path):
    return ("@." + path[:-3].replace("/", ".")).removesuffix(".__init__")


def _tiny_shape(leaf, args):
    if not args or leaf not in {"empty", "zeros", "ones", "rand", "randn", "full"}:
        return False
    dims = args[0].elts if isinstance(args[0], (ast.List, ast.Tuple)) else args
    count = 1
    for dim in dims:
        if not isinstance(dim, ast.Constant) or type(dim.value) is not int or dim.value < 0:
            return False
        count *= dim.value
        if count > 1024:
            return False
    return True


class _Scan(ast.NodeVisitor):
    """Track direct calls and eager relative imports from startup and schema hooks."""

    def __init__(self, files, emit):
        self.emit = emit
        self.modules = {_module(p) for p in files if p.endswith(".py")}
        self.vendors = {p.split("/")[1].removesuffix(".py") for p in files if p.startswith("_vendor/")}
        self.edges = defaultdict(set)
        for module in self.modules:
            parent = module.rpartition(".")[0]
            if parent in self.modules:
                self.edges[module].add(parent)
        self.start = {"@", "@.prestartup_script"}
        if len(self.modules) == 1:
            self.start.update(self.modules)  # standalone .py nodes need no package entrypoint
        self.deferred = []

    def scan(self, path, tree):
        self.path = path
        self.in_vendor = path.startswith("_vendor/") or "/_vendor/" in path
        self.scope = self.module = _module(path)
        self.package = self.module if path.split("/")[-1] == "__init__.py" else self.module.rpartition(".")[0]
        self.aliases = {}
        self.owner = ""
        self.guarded = self.reported = False
        self.visit(tree)

    def _kw(self, node, name):
        for kw in node.keywords:
            if kw.arg == name:
                return kw.value
        return None

    def _is_const_str(self, node):
        return isinstance(node, ast.Constant) and isinstance(node.value, str)

    def _has_timeout(self, node, name):
        if self._kw(node, "timeout") is not None:
            return True
        if name in {"urllib.request.urlopen", "http.client.HTTPConnection", "http.client.HTTPSConnection"}:
            return len(node.args) >= 3
        return False

    def visit_While(self, node):
        if not self.in_vendor and isinstance(node.test, ast.Constant) and node.test.value is True:
            has_net = False
            has_bound = False
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name) and any(tok in sub.id.lower() for tok in _POLL_BOUND_NAMES):
                    has_bound = True
                elif isinstance(sub, ast.Attribute) and sub.attr.lower() in _POLL_BOUND_NAMES:
                    has_bound = True
                elif isinstance(sub, ast.Call):
                    cname = self.name(sub.func)
                    if _NET.fullmatch(cname) or (isinstance(sub.func, ast.Attribute) and sub.func.attr in {"get", "post", "request"}
                                                 and isinstance(sub.func.value, ast.Name)
                                                 and any(s in sub.func.value.id.lower() for s in ("sess", "client", "http"))):
                        has_net = True
            if has_net and not has_bound:
                self.emit("warning", "UNBOUNDED_POLL", self.location(node),
                          "Add a wall-clock deadline or retry cap to avoid infinite network polling.")
        self.generic_visit(node)

    def finish(self):
        todo = list(self.start)
        while todo:
            for target in self.edges.get(todo.pop(), ()):
                if target not in self.start:
                    todo.append(target)
                    self.start.add(target)
        for scope, finding, fallback in self.deferred:
            if scope in self.start:
                if finding:
                    self.emit(*finding)
            elif fallback:
                self.emit(*fallback)

    def name(self, node):
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return self.name(node.value) + "." + node.attr
        return ""

    def location(self, node):
        return f"{self.path}:{node.lineno}"

    def startup(self, node, code, message, *, level="error", fallback=None):
        finding = level, code, self.location(node), message
        self.deferred.append((self.scope, finding, fallback))

    def visit_If(self, node):
        disabled = isinstance(node.test, ast.Constant) and not node.test.value
        if disabled or self.name(node.test) in {"TYPE_CHECKING", "typing.TYPE_CHECKING"} or (
            isinstance(node.test, ast.Compare) and self.name(node.test.left) == "__name__"
            and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.Eq)
            and isinstance(node.test.comparators[0], ast.Constant)
            and node.test.comparators[0].value == "__main__"
        ):
            for statement in node.orelse:
                self.visit(statement)
        else:
            self.generic_visit(node)

    def visit_ClassDef(self, node):
        owner, aliases = self.owner, self.aliases
        self.owner, self.aliases = self.scope + "." + node.name, aliases.copy()
        self.edges[self.owner].add(self.owner + ".__init__")
        self.generic_visit(node)  # class bodies execute when the class is defined
        self.owner, self.aliases = owner, aliases

    def visit_FunctionDef(self, node):
        for dec in node.decorator_list:
            if not self.in_vendor and isinstance(dec, ast.Call):
                dname = self.name(dec.func)
                if dname.endswith((".routes.get", ".routes.post", ".routes.put", ".routes.delete", ".routes.patch")) or (
                    isinstance(dec.func, ast.Attribute) and dec.func.attr in {"get", "post", "put", "delete", "patch"}
                    and "routes" in dname
                ):
                    if dec.args and self._is_const_str(dec.args[0]) and _SENSITIVE_ROUTE.search(dec.args[0].value):
                        self.emit("warning", "SENSITIVE_ROUTE", self.location(dec),
                                  f"Review custom HTTP route {dec.args[0].value!r} for authentication, SSRF and path safety.")
            self.visit(dec)
        self.visit(node.args)  # defaults and decorators run in the defining scope
        saved = self.scope, self.owner, self.aliases, self.guarded, self.reported
        target = (self.owner or self.scope) + "." + node.name
        if not self.owner and self.scope != self.module:
            self.aliases[node.name] = target  # nested helper
        self.scope = target
        if node.name in _HOOKS:
            self.start.add(self.scope)
        self.aliases = self.aliases.copy()
        if self.owner:
            self.aliases.update(self=self.owner, cls=self.owner)
        self.owner = ""
        self.guarded = self.reported = False
        for stmt in node.body:
            self.visit(stmt)
        self.scope, self.owner, self.aliases, self.guarded, self.reported = saved

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node):
        self.visit(node.args)  # the body is deferred until invocation

    def visit_Import(self, node):
        for alias in node.names:
            self.check_import(node, alias.name)
            root = alias.name.split(".")[0]
            self.aliases[alias.asname or root] = alias.name if alias.asname else root

    def visit_ImportFrom(self, node):
        base = node.module or ""
        if node.level:
            try:
                base = resolve_name("." * node.level + base, self.package)
            except ImportError:
                return
            for module in (base, *(base + "." + a.name for a in node.names)):
                if module in self.modules:
                    self.edges[self.scope].add(module)
        else:
            self.check_import(node, base)
        for alias in node.names:
            self.aliases[alias.asname or alias.name] = base + "." + alias.name

    def check_import(self, node, name):
        root = name.split(".")[0]
        if root in self.vendors or root == "_vendor":
            self.emit("warning", "VENDOR_IMPORT", self.location(node),
                      "Absolute import may bypass _vendor. Use a package-relative import and check __file__.")
        if root in _HEAVY:
            self.startup(node, "HEAVY_IMPORT", f"Consider importing {root} only on execution.", level="warning")

    def visit_Attribute(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)) and self.name(node) in {"sys.path", "sys.modules"}:
            self.global_write(node)
        self.generic_visit(node)

    def visit_Subscript(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)) and self.name(node.value) in {"sys.path", "sys.modules"}:
            self.global_write(node, dynamic=self.name(node.value) == "sys.modules"
                              and not isinstance(node.slice, ast.Constant))
        elif not self.in_vendor and isinstance(node.ctx, ast.Load) and self.name(node.value) == "os.environ":
            if not self._is_const_str(node.slice):
                self.emit("warning", "DYNAMIC_ENV_READ", self.location(node),
                          "Dynamic os.environ lookup can leak host secrets if key name is workflow-controlled. Use a fixed allowlist.")
        self.generic_visit(node)

    def global_write(self, node, dynamic=False):
        self.emit("warning" if dynamic else "error", "GLOBAL_IMPORT_STATE", self.location(node),
                  "Avoid modifying global sys.path or sys.modules. Use package-relative imports.")

    def visit_Call(self, node):
        name = self.name(node.func)
        leaf = name.split(".")[-1]
        self.edges[self.scope].add(name if name.startswith("@.") else self.module + "." + name)
        local = any(k.arg == "local_files_only" and isinstance(k.value, ast.Constant)
                    and k.value.value is True for k in node.keywords)
        download = False
        is_install = False
        if name in {"sys.path.append", "sys.path.extend", "sys.path.insert", "sys.path.remove",
                    "sys.path.pop", "sys.path.clear", "sys.modules.update", "sys.modules.setdefault"}:
            self.global_write(node)
        elif _COMMAND.fullmatch(name) or name.startswith("pip."):
            args = [*node.args, *(k.value for k in node.keywords if k.arg in {"args", "cmd", "command"})]
            command = " ".join(map(_command_text, args))
            if name.startswith("pip.") or _INSTALL.search(command):
                is_install = True
                self.emit("error", "INSTALL_CALL", self.location(node),
                          "Move pip/uv installation out of node code and into the image build.")
            download = bool(_DOWNLOAD.search(command))
            if not self.in_vendor and not is_install:
                shell_kw = self._kw(node, "shell")
                if name in _SHELL_ONLY or (isinstance(shell_kw, ast.Constant) and shell_kw.value is True):
                    self.emit("error", "SHELL_INJECTION", self.location(node),
                              "Avoid shell command execution; pass an explicit argv list without shell=True.")
                elif (_DL_SUBPROCESS_CMD.search(command) and name.startswith("subprocess.")
                      and leaf in {"run", "call", "check_call", "check_output"} and self._kw(node, "timeout") is None):
                    self.deferred.append((
                        self.scope,
                        None,
                        ("warning", "MISSING_TIMEOUT", self.location(node),
                         "Set timeout= on subprocess calls invoking external download tools."),
                    ))
        elif name in _NATIVE:
            self.startup(node, "STARTUP_NATIVE", "Load native libraries lazily at execution time.")
        elif name in _LOAD or leaf == "from_pretrained":
            fallback = None
            if leaf == "from_pretrained" and not local:
                fallback = ("warning", "REMOTE_MODEL", self.location(node),
                            "Check model paths and set local_files_only=True where supported.")
            self.startup(node, "STARTUP_MODEL", "Move model loading out of startup and schema generation.",
                         fallback=fallback)
            if not self.in_vendor and name == "torch.load":
                wo = self._kw(node, "weights_only")
                if isinstance(wo, ast.Constant) and wo.value is False:
                    self.emit("warning", "UNSAFE_DESERIALIZE", self.location(node),
                              "Review torch.load(..., weights_only=False) on untrusted or remote checkpoints.")
        if not self.in_vendor:
            if name in _EXEC:
                self.emit("error", "DYNAMIC_EXEC", self.location(node),
                          "Do not execute dynamic Python code from node inputs; use a strict AST evaluator or fixed options.")
            elif name == "importlib.util.spec_from_file_location" or (
                name == "importlib.import_module" and node.args and not self._is_const_str(node.args[0])
            ):
                self.emit("warning", "DYNAMIC_IMPORT", self.location(node),
                          "Restrict dynamic module imports to a fixed allowlist; never import workflow-supplied paths or names.")
            elif name in _PICKLE_LOAD:
                self.emit("error", "UNSAFE_DESERIALIZE", self.location(node),
                          "Avoid unsafe pickle/marshal/dill deserialization on remote or workflow-controlled data.")
            elif name == "yaml.load":
                loader = self._kw(node, "Loader") or (node.args[1] if len(node.args) >= 2 else None)
                loader_leaf = self.name(loader).split(".")[-1] if loader is not None else ""
                if loader_leaf not in _SAFE_YAML_LOADERS:
                    self.emit("error", "UNSAFE_DESERIALIZE", self.location(node),
                              "Use yaml.safe_load or SafeLoader instead of unsafe yaml.load.")
            elif name in {"os.getenv", "os.environ.get"} and node.args and not self._is_const_str(node.args[0]):
                self.emit("warning", "DYNAMIC_ENV_READ", self.location(node),
                          "Dynamic environment variable lookup can leak host secrets if key name is workflow-controlled. Use a fixed allowlist.")
            elif name in _UNBOUNDED_DL:
                self.emit("warning", "UNBOUNDED_DOWNLOAD", self.location(node),
                          "Replace unbounded download helper with streaming download enforcing connect/read/wall-clock timeouts and a max byte limit.")
            elif name == "yt_dlp.YoutubeDL" and node.args and isinstance(node.args[0], ast.Dict):
                keys = {k.value for k in node.args[0].keys if self._is_const_str(k)}
                has_spread = any(k is None for k in node.args[0].keys)
                if not has_spread and not ({"max_filesize", "socket_timeout"} <= keys):
                    self.emit("warning", "UNBOUNDED_DOWNLOAD", self.location(node),
                              "Configure socket_timeout, max_filesize, noplaylist and a wall-clock progress deadline on yt_dlp.YoutubeDL.")
        if download or _NET.fullmatch(name) or (leaf in {"hf_hub_download", "snapshot_download"} and not local):
            self.startup(node, "STARTUP_NETWORK", "Remove network calls from registration and schema paths.",
                         fallback=("warning", "RUNTIME_NETWORK", self.location(node),
                                   "Review network call for offline execution and missing local assets."))
        elif _ALLOC.fullmatch(name) and not self.reported and not _tiny_shape(leaf, node.args):
            self.reported = True
            fallback = None if self.guarded else (
                "warning", "MEMORY_PREFLIGHT", self.location(node),
                "No earlier recognized preflight in this scope. Check peak RAM/VRAM before allocation.")
            self.startup(node, "STARTUP_ALLOCATION", "Check allocation size and defer large buffers.",
                         level="warning", fallback=fallback)
        if not self.in_vendor:
            if _HTTP_TIMEOUT_CALLS.fullmatch(name) and not self._has_timeout(node, name):
                self.deferred.append((
                    self.scope,
                    None,
                    ("warning", "MISSING_TIMEOUT", self.location(node),
                     "Set explicit connect/read and total wall-clock timeouts on outbound HTTP requests."),
                ))
            if _REDIRECT_CALLS.fullmatch(name):
                redir = self._kw(node, "allow_redirects") or self._kw(node, "follow_redirects")
                if isinstance(redir, ast.Constant) and redir.value is True:
                    self.emit("warning", "UNVALIDATED_REDIRECT", self.location(node),
                              "Review automatic redirects for SSRF and cross-origin credential forwarding; validate each hop.")
        self.generic_visit(node)
        if leaf in _GUARDS:
            self.guarded = True


def check_source(files: dict[str, bytes], emit):
    """Report syntax and probable offline compatibility risks, without running pack code."""
    scan = _Scan(files, emit)
    for path, data in files.items():
        if data:
            secret = _SECRET.search(data)
            if secret:
                line = data.count(b"\n", 0, secret.start()) + 1
                emit("error", "HARDCODED_SECRET", f"{path}:{line}",
                     "Remove hardcoded private keys, tokens, or auth cookies; read config from environment.")
        if path.endswith(".py"):
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    tree = ast.parse(data, filename=path)
                    compile(tree, path, "exec", dont_inherit=True)  # also reject illegal scope/return
                if len(scan.modules) == 1 or not path.startswith(("tests/", "test/", "docs/", "test_")):
                    scan.scan(path, tree)
            except (SyntaxError, ValueError, UnicodeError, OverflowError, RecursionError) as exc:
                line = getattr(exc, "lineno", None) or 1
                emit("error", "PY_SYNTAX", f"{path}:{line}",
                     "Cannot parse or compile Python source. Check syntax, encoding and interpreter version.")
        elif path.lower().endswith((".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".css", ".html", ".vue")):
            match = _WEB.search(data)
            if match:
                line = data.count(b"\n", 0, match.start()) + 1
                emit("warning", "REMOTE_WEB", f"{path}:{line}",
                     "Review external web requests and bundle required assets for offline use.")
    scan.finish()
