# 新离线自定义节点开发指南

本指南面向**从零开发**或**深度离线改写** ComfyUI 自定义节点的开发者。目标是让新节点默认满足：轻量冷启动、零运行时装包与外网依赖、防 RAM/VRAM 爆内存（OOM-Resilient）、接口契约稳定、可直接打包进离线 ZIP 并通过 [验收手册](acceptance.md)。

## 1. 一键生成标准骨架

先用内置脚手架创建规范目录（只使用 Python 3.11+ 标准库，不覆盖已有目录）：

```sh
S=skills/comfyui-node-check/scripts
# V1 经典节点（兼容所有 ComfyUI 版本）
python3 -I "$S/scaffold.py" ./my-node-offline \
  --name my-node-offline \
  --node-id MyOfflineScaleNode \
  --display-name "Offline Image Scale" \
  --publisher myorg \
  --repo https://github.com/myorg/my-node-offline \
  --style v1

# 或 V3 现代 Schema 节点（comfy_entrypoint / io.ComfyNode）
python3 -I "$S/scaffold.py" ./my-v3-node-offline \
  --name my-v3-node-offline \
  --node-id MyV3ScaleNode \
  --publisher myorg \
  --repo https://github.com/myorg/my-v3-node-offline \
  --style v3
```

生成的标准根目录布局如下（所有文件直接位于最终 ZIP 根目录）：

```text
my-node-offline/
├── __init__.py          # 仅做轻量注册，严禁重导入、联网或加载模型
├── nodes.py             # 节点核心实现（懒加载 + 内存预检）
├── _offline_memory.py   # RAM / VRAM / MPS 统一分配前预检工具
├── pyproject.toml       # 小写包名、三段 SemVer、license、Repository、PublisherId
├── LICENSE              # 许可证全文（或 pyproject.toml 声明的 license.file）
├── PACKAGING.md         # 来源、依赖、改动、环境与测试计划
├── comfy-nodes.json     # 目标环境导出后放入（见第 7 节）
└── locales/
    ├── en/nodeDefs.json # 英文界面文案与提示
    └── zh/nodeDefs.json # 中文界面文案（保留占位符，不改 class_type / 端口键名）
```

## 2. 接口稳定契约（避免破坏工作流）

1. **固定 `class_type` / `node_id`**：发布后不得修改 V1 `NODE_CLASS_MAPPINGS` 键名或 V3 `io.Schema(node_id=...)`（含大小写、空格和符号）。展示名可通过 `NODE_DISPLAY_NAME_MAPPINGS` 或 `locales/<lang>/nodeDefs.json` 调整。
2. **固定端口与序列化值**：输入端口键名、必填/可选分组、参数顺序、默认值、下拉枚举存储值（如 `"bilinear"`）和输出元组顺序一旦发布即视为兼容契约；中文化只改展示名与 `tooltip`。
3. **V1 与 V3 选型**：
   - 需要兼容较旧 ComfyUI 分支时使用 V1（`NODE_CLASS_MAPPINGS` + `INPUT_TYPES` + `FUNCTION` + `RETURN_TYPES`）。
   - 面向 ComfyUI V3 扩展体系时使用 `async def comfy_entrypoint()` 返回 `ComfyExtension`，节点继承 `io.ComfyNode` 并实现 `define_schema()` / `execute()`。

## 3. 轻量冷启动与零全局污染

ComfyUI 在服务就绪前会导入所有启用的自定义节点，并在 `/object_info` 时调用 `INPUT_TYPES()` / `define_schema()`。

- **严禁在启动路径执行**：网络请求（`requests`/`httpx`/`aiohttp`/`urllib`/`gdown`/`hf_hub_download`/`modelscope`）、运行时装包（`pip`/`uv`/`git clone`）、模型加载（`torch.load`/`from_pretrained`/`InferenceSession`）、加载原生库（`ctypes.CDLL`）、预热推理或大张量分配。
- **重型依赖全部延迟到执行函数内导入**：如 `cv2`、`transformers`、`diffusers`、`onnxruntime`、`insightface`、`av` 等，放在 `execute()` 内部按需 `import`。
- **禁止 `install.py`**：不得依赖 ComfyUI 启动钩子装依赖，所有依赖必须在镜像层或包内 `_vendor/` 固定。
- **禁止修改 `sys.path` 或 `sys.modules`**：
  - 所有包内模块一律使用**包相对导入**（如 `from ._offline_memory import check_allocation`、`from ._vendor import pkg`）。
  - **切勿**用 `importlib.util.spec_from_file_location` 顺手写入 `sys.modules[k] = mod`，否则会污染全局导入表并触发 `GLOBAL_IMPORT_STATE` 报错。

## 4. 防爆内存（OOM-Resilient）与显存释放

节点引发 Pod 重启的首要原因是大分辨率、长视频帧数或大 batch 下的未校验内存/显存放大。

1. **分配前先核算字节数**：在图像缩放、视频解帧、`torch.cat` / `stack` / `repeat` / `interpolate`、`cv2.resize`、`PIL.Image.new`、跨设备拷贝或原生缓冲区分配前，按 `batch * frames * H * W * C * dtype_bytes` 计算同时存活的**额外峰值字节数**（含输出、中间副本、掩码与临时工作区）。
2. **调用 `_offline_memory.check_allocation()`**：
   - CPU：底层调用 `comfy.memory_management.check_cpu_allocation(required_bytes, device, operation)`；任何 GPU→CPU 回退前必须重新检查 CPU 预算。
   - CUDA：基于 `comfy.model_management.get_free_memory(device)` 预留至少 10% 安全余量；大模型复用 ComfyUI 卸载与分块路径。
   - MPS：按统一内存同时检查主机内存与驱动配额。
3. **超限安全退出或分块**：
   - 超预算必须在真正分配**之前**抛出可读异常（说明需求 MiB、可用预算 MiB 与调小尺寸/batch/帧数的建议），或走结果等价的分块/流式路径。
   - 超限拒绝后，ComfyUI 进程必须存活、cgroup `oom_kill` 增量为 `0`，且紧接着运行小工作流能立即成功。
4. **及时释放大中间张量**：长视频、换脸、重模型节点执行完毕后，显式 `del` 大中间张量，不把历史帧/张量缓存在模块级全局变量里。

## 5. 离线依赖、原生库与前端资源

- **基础镜像已含依赖**：直接复用目标 ComfyUI 镜像中的 `torch`、`numpy`、`PIL`、`safetensors` 等，不要重复打包。
- **包内纯 Python 依赖（`_vendor/`）**：将节点独有且镜像未装的纯 Python 依赖及其传递依赖放入 `_vendor/`，保留其许可证与数据文件；把节点与 `_vendor/` 内部的绝对导入改为包相对导入，并在卸载全局同名包后验证 `mod.__file__` 指向 `_vendor/`。
- **Rust / C 原生扩展（`.so`）**：
  - 仅在目标 Linux 架构（如 `linux/amd64`）和对应 glibc 基线上构建锁定版本的 `cdylib`。
  - **严禁把 macOS（Mach-O / `.dylib`）或 Windows（PE / `.dll` / `.pyd`）二进制打进 Linux 离线包**（检查器会通过文件头魔数直接报 `NATIVE_NON_LINUX` / `NATIVE_FORMAT`）。
  - 窄 `extern "C"` ABI（定宽整数、指针+长度、输出容量、错误码），禁止 Rust panic 跨越 FFI；优先由调用方持有缓冲区，若原生侧分配则导出成对释放函数。
  - 通过 `ctypes.CDLL(str(Path(__file__).with_name("_lib.so")))` 在执行期懒加载，并显式声明 `argtypes` / `restype`。
- **模型与前端资产**：
  - Hugging Face / Transformers 加载模型时，默认仅从本地目录读取并传 `local_files_only=True`。
  - `web/` 下的 JS/CSS/HTML 必须内嵌所需字体、图标、脚本，禁止请求外部 CDN URL（避免触发 `REMOTE_WEB`）。

## 6. 外部配置与脱敏契约（缺失配置必须明确报错）

如果节点需要外部模型目录、环境变量、密钥或私有服务地址：

1. **严禁硬编码**任何内网域名、IP、Token、Cookie、密码，也禁止把 `.env`、私钥（`id_rsa` / `id_ed25519`）、`.npmrc`、`.pypirc`、`.netrc` 留在包目录中。
2. **缺失配置必须显式失败**：在执行阶段检查所需环境变量或模型文件是否存在；缺失时**必须抛出清晰的 `RuntimeError` / `ValueError`**，写明：
   - 缺少哪个配置项 / 环境变量名 / 本地模型路径；
   - 预期的配置格式或存放目录；
   - **禁止静默忽略错误或悄悄回退到外网下载**。

示例：

```python
import os
from pathlib import Path


def resolve_local_model(env_var: str, default_rel: str) -> Path:
    raw = os.environ.get(env_var, "").strip()
    if not raw:
        raise RuntimeError(
            f"Missing required offline configuration: environment variable {env_var} is not set. "
            f"Set {env_var} to the local model directory (e.g. /app/ComfyUI/models/{default_rel})."
        )
    path = Path(raw)
    if not path.exists():
        raise FileNotFoundError(
            f"Configured {env_var}={path} does not exist. "
            "Place the required model weights locally before running this offline node."
        )
    return path
```

## 7. 开发到发布的完整闭环步骤

1. **静态自检源码目录**：
   ```sh
   python3 -I "$S/check.py" ./my-node-offline --offline --strict
   ```
   （首次在尚未导出 `comfy-nodes.json` 时会提示 `MANIFEST_MISSING`，其他错误与警告需先全部清零。）
2. **在干净隔离的断网目标镜像中采集 `comfy-nodes.json`**：
   - 先禁用所有自定义节点，保存 `GET /object_info` 为 `before.json`。
   - 仅启用 `./my-node-offline`，重启 ComfyUI 后保存 `GET /object_info` 为 `after.json`。
   - 生成包内清单：
     ```sh
     python3 -I "$S/observe.py" before.json after.json \
       --module custom_nodes.my-node-offline \
       --out ./my-node-offline/comfy-nodes.json
     ```
3. **打确定性离线 ZIP 与 `.zip.sha256`（输出目录必须在源码目录之外）**：
   ```sh
   python3 -I "$S/pack.py" ./my-node-offline --out ./dist
   ```
   `pack.py` 打包前会自动运行离线与安全门禁检查（拦截缺 `comfy-nodes.json` / `LICENSE` / `__init__.py`、工作流 `eval`/`exec`/Shell/不安全反序列化、启动联网、`sys.modules` 污染、硬编码凭据与非 Linux `.so`），可加 `--strict` 同时阻断所有警告；涉及文件读写、外部 API、HTTP 路由或下载的节点请同时遵循 [安全与下载限流规范](security.md)。
4. **对最终 ZIP 做静态 + 隔离安装 + 运行时复测**：
   - 用同一最终 ZIP 在干净断网环境安装并重启，**重新采集** `final-observed.json`（禁止直接拿包里的 `comfy-nodes.json` 冒充）。
   - 先调用 `POST /free` 清理 ComfyUI 执行缓存，再跑正常输入、边界输入、超预算输入与超预算后的小工作流恢复测试（可接入 [comfyui-workflow-checks](https://github.com/allenflux/comfyui-workflow-checks) 的 `--bust-cache` 与 `reliability.py --mode oom_guard`）。
   - 接入 `comfyui-workflow-checks` 只需新增一条轻量 API 工作流 JSON（如 `workflows/181-my-node.json`）并在 `cases.json` 登记一条记录：
     ```json
     {"file": "181-my-node.json", "package": "my-node-offline", "target": "2", "output": "3", "expect": {"kind": "image", "width": 64, "height": 64}}
     ```
   - 生成并填写包外验收记录，执行最终门禁核验（详见 [验收手册](acceptance.md)）：
     ```sh
     python3 -I "$S/check.py" ./dist/my-node-offline-0.1.0.zip \
       --runtime final-observed.json --init-evidence ./dist/my-node-offline-0.1.0.evidence.json
     # 如实填完实测数据后：
     python3 -I "$S/check.py" ./dist/my-node-offline-0.1.0.zip \
       --runtime final-observed.json --evidence ./dist/my-node-offline-0.1.0.evidence.json --accept pre
     ```
