# 自定义节点安全与下载限流规范

本规范用于 ComfyUI 自定义节点的开发、代码审查、离线打包与发布验收，防止工作流参数注入导致的远程代码执行（RCE）、宿主机凭证外带、任意文件读写、内网探测（SSRF），以及下载无超时/无上限导致的任务永久卡死与磁盘/内存耗尽。

配套检查脚本 `scripts/source_checks.py` 提供只读静态 AST 扫描，**绝不导入或执行待测节点**；静态告警是审查线索，发布前仍需结合可达性与真实隔离测试复核。

---

## 1. 严禁工作流注入代码执行（RCE）

1. **禁止动态执行任意代码**（`DYNAMIC_EXEC`）：
   - 禁止在节点执行路径或路由中调用 `eval()`、`exec()`、`builtins.eval`、`builtins.exec`、`simpleeval` / `SimpleEval`。
   - 数学表达式、采样步长公式或条件分支必须改为白名单 AST 求值器（仅允许字面量、显式白名单变量与有限算术运算符，并限制节点深度/幂次/表达式长度）或结构化枚举参数。
2. **禁止 Shell 命令注入与任意可执行文件路径**（`SHELL_INJECTION`）：
   - 禁止 `os.system`、`os.popen`、`subprocess.getoutput`、`asyncio.create_subprocess_shell` 以及 `subprocess.*(..., shell=True)`。
   - 调用系统工具（如 `ffmpeg`、`ffprobe`、`yt-dlp`）必须使用显式 `argv` 列表、传入 `--` 终止选项解析，且只允许服务端 `PATH` 或服务端环境变量白名单指定的固定可执行文件；禁止将工作流字符串直接作为二进制路径执行。
3. **禁止不可信反序列化**（`UNSAFE_DESERIALIZE`）：
   - 禁止对远端 HTTP 响应或用户可控路径执行 `pickle.load` / `pickle.loads`、`marshal.loads`、`dill`、`cloudpickle` 或不带 `SafeLoader` 的 `yaml.load`。
   - 加载本地模型权重优先使用 `safetensors`；必须调用 `torch.load` 时默认使用 `weights_only=True`，若显式 `weights_only=False` 必须严格校验来源与摘要。
4. **限制动态模块导入**（`DYNAMIC_IMPORT`）：
   - 禁止将工作流输入的模块名或本地 `.py` 路径传给 `importlib.import_module` / `importlib.util.spec_from_file_location`（如自定义 `compiler` 参数须白名单限制为固定允许值）。

---

## 2. 严禁环境变量与服务端凭证外带

1. **禁止动态环境变量读取**（`DYNAMIC_ENV_READ`）：
   - 禁止用工作流参数作为变量名调用 `os.environ.get(var)`、`os.getenv(var)` 或 `os.environ[var]`，防止读取宿主机 `AWS_*`、Kubernetes Token、数据库密码或 API Key。
   - 如需按名称选择密钥，必须限定在包内固定只读白名单集合内。
2. **防止服务端密钥转发至不可信端点**：
   - 当节点复用服务端环境变量或本地持久化的 API Key（而非本次请求显式传入的临时 Key）时，必须校验目标 `base_url` 属于以下之一：
     - 该服务的官方 HTTPS 域名；
     - 服务端环境变量预先配置的固定 URL（严格匹配 `scheme + host + port`）；
     - 服务端环境变量显式配置的允许域名白名单（如 `*_ALLOWED_HOSTS`）。
   - 向外部端点发送凭证时必须禁用自动重定向（`allow_redirects=False`）或跨源重定向自动剥离 `Authorization` / `Cookie` / `Proxy-Authorization` 请求头，并禁止把原始上游响应体或异常中的密钥明文打印到日志与报错信息。
3. **加固自定义 HTTP 路由**（`SENSITIVE_ROUTE`）：
   - 禁止暴露无鉴权的重启（`/reboot`）、模型下载（`/model/download`）、代码生成/执行、密钥读写（`/save_key`）或任意代理接口。
   - 确需保留的管理路由必须通过服务端环境变量配置独立管理员 Token，采用恒定时间比对（`hmac.compare_digest`）校验 `Authorization: Bearer <token>`；未配置环境变量时默认返回 `403` 禁用。

---

## 3. 路径收口与 SSRF 防护

1. **本地文件读写严格收口**：
   - 任何接收路径或文件名的节点（文本/JSON/CSV/图片/音视频/3D 网格/训练输出）必须使用 `Path.resolve().is_relative_to(...)` 严格限定在 ComfyUI 允许目录内（读取限 `input`/`output`/`temp`，写入限 `output`/`temp`）。
   - 校验顺序必须在 `os.makedirs` / 文件创建**之前**；拒绝软链接、硬链接、路径穿越（`..`）、控制字符与 `file://` URL；禁止写入 `.py`、`.sh` 等可执行脚本扩展名，也禁止把任意本地文件复制到 `temp/` 或静态 Web 目录供 `/view` 下载。
2. **外部 URL 请求统一防 SSRF**（`UNVALIDATED_REDIRECT`）：
   - 仅允许 `http` 与 `https` 协议，拒绝内嵌 `user:pass@host` 凭据。
   - 解析主机名及 DNS 返回的所有 A/AAAA 记录，默认阻断云元数据地址（`169.254.169.254`、`169.254.170.2`、`100.100.100.200`、`fd00:ec2::254`、`metadata.google.internal` 等）、链路本地（`169.254.0.0/16`）、CGNAT（`100.64.0.0/10`）、回环与内网保留段（仅显式加入服务端 `*_ALLOWED_HOSTS` 环境变量的内部主机放行）。
   - 默认设置 `trust_env=False`（避免意外继承宿主代理凭据）与 `allow_redirects=False`；确需跟随重定向时必须手动逐跳限制跳数（`<= 5`），每跳重新执行 SSRF 校验并剥离跨源敏感头。

---

## 4. 四重下载超时与体积上限规范

所有允许在运行期发起 HTTP/媒体/模型下载的节点（含外部 API 客户端与 `yt-dlp`/`ffmpeg` 子进程）必须落地四重边界，防止任务无限挂起或打爆内存/磁盘：

1. **连接超时与单次读超时**（`MISSING_TIMEOUT`）：
   - `requests` / `httpx` 必须显式设置 `(connect_timeout, read_timeout)`（建议连接 `5–15s`、单次读 `15–60s`）；
   - `aiohttp.ClientSession` 必须设置 `aiohttp.ClientTimeout(total=..., connect=..., sock_read=...)`；
   - `urllib.request.urlopen` 与 `http.client.HTTP(S)Connection` 必须传入 `timeout=`；
   - `subprocess.run` 调用外部下载/转码工具必须传入 `timeout=`。
2. **单调时钟总时长熔断（防慢速滴流 / Slowloris）**：
   - 流式读取循环每次读块前检查 `time.monotonic() > deadline`，超限立即抛 `TimeoutError` 中止（参考：API/图片 `30–60s`、音频 `90–180s`、视频 `300–600s`、大模型 `300–600s`）。
   - 使用 `urllib` 响应对象时优先调用 `getattr(resp, "read1", resp.read)(65536)`，防止远端低速滴流阻塞在 `read(65536)` 内部绕过 `deadline` 检查。
3. **双重下载体积硬上限**（`UNBOUNDED_DOWNLOAD`）：
   - 禁止使用无超时无上限的 `urllib.request.urlretrieve`、`wget.download`、`torch.hub.download_url_to_file`、`torch.hub.load_state_dict_from_url` 或直接读取无界 `response.content` / `resp.read()`。
   - 必须先校验 `Content-Length` 响应头，超限直接拒收；随后在流式分块循环中累计实际字节数，超限立即抛 `ValueError` 中止。建议默认分级上限：
     - JSON / 文本 API：`8–16 MiB`
     - 图片：`32–64 MiB`
     - 音频：`128–256 MiB`
     - 视频：`512 MiB–2 GiB`
     - 模型权重：`1–8 GiB`（允许通过环境变量覆写）
   - 使用 `yt-dlp` 时必须强制 `--ignore-config`、`--no-playlist`、`--socket-timeout`、`--retries`、`--max-filesize`，并配合进度钩子或子进程 `timeout` 实施总时长熔断。
4. **原子落盘、失败清理与轮询上限**（`UNBOUNDED_POLL`）：
   - 下载文件先写入目标同目录临时文件（`tempfile.NamedTemporaryFile(dir=dest.parent, delete=False)`），完整校验后再 `os.replace` 原子替换；任何超时/超限/网络异常在 `finally` 中自动删除临时文件，避免磁盘残留或半截权重损坏缓存。
   - 异步任务轮询（`while True`）与重试循环必须限制总等待时长（`time.monotonic() > deadline`）和最大重试次数（如 `<= 5`），超时立即抛出明确异常。

---

## 5. 检查器静态规则与实测验收

| 规则代码 | 默认级别 | 检查目标 |
| --- | --- | --- |
| `DYNAMIC_EXEC` | `error` | `eval`、`exec`、`simpleeval` / `SimpleEval` 动态代码执行 |
| `SHELL_INJECTION` | `error` | `subprocess(..., shell=True)`、`os.system`、`os.popen`、`create_subprocess_shell` |
| `UNSAFE_DESERIALIZE` | `error` / `warning` | `pickle`/`marshal`/`dill`/`cloudpickle`、不安全 `yaml.load`、`torch.load(..., weights_only=False)` |
| `DYNAMIC_IMPORT` | `warning` | 非字面量参数的 `importlib.import_module` / `spec_from_file_location` |
| `DYNAMIC_ENV_READ` | `warning` | 非字面量键名的 `os.environ.get` / `os.getenv` / `os.environ[...]` |
| `SENSITIVE_ROUTE` | `warning` | 疑似未鉴权密钥/重启/下载/执行类自定义 HTTP 路由 |
| `MISSING_TIMEOUT` | `warning` | 缺少 `timeout` 的 `requests`/`httpx`/`urlopen`/`http.client`/`aiohttp` 或外部媒体/下载子进程 |
| `UNBOUNDED_DOWNLOAD` | `warning` | 无超时或无上限的 `urlretrieve`/`wget.download`/`download_url_to_file`/`yt_dlp.YoutubeDL` |
| `UNVALIDATED_REDIRECT` | `warning` | 开启 `allow_redirects=True` 或 `follow_redirects=True` 的 HTTP 请求 |
| `UNBOUNDED_POLL` | `warning` | 缺少总时长/重试上限保护的 `while True` 网络轮询循环 |

发布验收时，在 `evidence.json` 的 `checks.security` 项记录静态审查结论与针对性安全/混沌验证结果（如本地 HTTP 服务模拟超大 `Content-Length` 秒拒、无 `Content-Length` 流式超限与临时文件零残留、慢速滴流总时长熔断、302 跳转元数据 IP 拦截以及越界路径拒绝）。
