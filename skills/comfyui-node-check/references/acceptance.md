# 离线节点验收手册

普通汉化用 [翻译检查](translation.md)，从零开发新离线节点先看 [新离线节点开发指南](authoring.md)，安全与下载限流细则见 [安全与下载限流规范](security.md)。以下流程适用于需要保留工作流兼容性、安全边界、离线安装和目标环境验收的节点包。检查器只读数据，不启动服务，不签名，不上传。记录由测试人员提供，检查器只能核对内容是否一致。

## 1. 固定交付物

记录上游 URL、作者、版本或提交、原包 SHA-256、改动和许可范围。逐项列出镜像已有依赖、包内依赖、开发依赖以及缺省不支持的分支。核对宿主实际 Python、PyTorch、CUDA 和 glibc 版本。

- Python 依赖放入 `_vendor/`，保留许可证、数据和子依赖。固定来源版本、摘要和每一处改动。检查直接、延迟和内部导入都使用包相对路径。移除全局同名包后验证 `__file__`，避免更改 `sys.path` 或借用其他节点的同名模块。
- Rust 模块在目标 Linux 架构和 glibc 基线上构建锁定版本的 cdylib。用 `file`、`readelf -h -d -Ws --version-info` 检查 ELF、依赖、符号和版本。FFI 使用定宽类型、明确长度和容量、可检查的状态码、明确的缓冲区所有权及配套释放函数。核对 ctypes 参数、返回类型、对齐、溢出检查和可失败分配。隔离验证边界、错误、释放和重复调用。禁止 panic 跨越 ABI。
- 在包内 `PACKAGING.md` 写明来源、许可证、依赖、改动、支持范围、目标环境和测试计划。验收结束后把最终 ZIP 摘要和实测记录放在**包外**，避免回写改变被验收的字节。发布后修改内容必须递增版本。
- ZIP 根目录直接包含 `__init__.py`、`pyproject.toml`、`LICENSE`（或 `pyproject.toml` 中 `project.license.file` 指定的根目录许可证文件）、`PACKAGING.md` 和 `comfy-nodes.json`。版本使用三段数字。可用 `python3 -I "$S/pack.py" <staging> --out <dist>` 在暂存目录之外生成确定性 ZIP 与 `.zip.sha256`。打包前确保不含 `install.py`、`.env`/密钥文件和 macOS/Windows 原生二进制（检查器会校验 `.so` 的 Linux ELF 文件头）。示例元数据如下。

```toml
[project]
name = "demo"
version = "1.2.3"
license = { file = "LICENSE" }
dependencies = []

[project.urls]
Repository = "https://example.org/demo"

[tool.comfy]
PublisherId = "example"
```

只有在确认运行时全部依赖来源后才移除安装依赖。检查器限制 ZIP 为 512 MiB、展开总量 2 GiB、20,000 个条目、TOML 256 KiB、清单 2 MiB、单节点 Schema 256 KiB、最多 512 个节点。单份待分析源码或文本上限 16 MiB，总计 128 MiB。超限单独审查。拒绝加密、路径冲突、软链接和非常规文件。ZIP 仅允许存储或 Deflate 压缩。使用隔离、有限资源的环境审查不可信归档。

## 2. 采集上游和候选接口

在独立、无外网、无密钥的测试环境中，仅加载已审查代码。用同一 ComfyUI 版本和模型目录，先禁用所有自定义节点，再只启用待测包。分别将两次本机 `GET /object_info` 的完整 JSON 保存为 `before.json` 与 `after.json`。切换包后重新启动服务。以下示例在插件仓库根目录运行，安装后将 S 指向技能目录下的 scripts。

```sh
S=skills/comfyui-node-check/scripts
python3 -I "$S/observe.py" before.json after.json --module custom_nodes.demo --out observed.json
python3 -I "$S/check.py" observed.json --baseline upstream.json
```

`--module` 对应实际的 `python_module`。该工具拒绝已有 ID 被抢占或其他包混入。对上游单独采集一份得到 `upstream.json`。将候选清单作为 `comfy-nodes.json` 放入暂存目录后再打包。最终 ZIP 安装后**重新采集**为新的 `final-observed.json`，不要复制包内清单充当实测结果。工具包无图节点或仅有 ID 时，无法据此证明完整接口兼容。

## 3. 安装和冷启动

- 从可信来源获得预期 SHA-256。核对压缩文件全量摘要及旁边的 `.zip.sha256`，同一批次固定 `包名@版本#摘要`。在干净的目标镜像里做反例，错误摘要必须在解包前拒绝。使用同一 ZIP 验证正式安装。检查文件清单、跟踪记录、安装前后 Python 发行包和子进程记录。确保没有调用 pip、uv、安装钩子、编译器或下载器。
- 用空载和启用节点两次测量服务 API 就绪时间、空闲 RAM、适用时的空闲显存。检查导入日志、预启动脚本、V3 入口、on_load、INPUT_TYPES 和 Schema 生成。启动仅做必要注册，模型、动态库、预热、大缓冲和可选重依赖延迟到执行阶段。测首个工作流，复查常用包组合的 ID 冲突。
- 对最终 ZIP 比对**独立采集**的 ID、所有者和完整稳定 Schema。环境造成的模型列表变化可用 `--dynamic-choice "Node ID" required model_name` 逐项声明，只豁免该输入选项列表，记录理由。不得用它掩盖下拉选项的误译。

## 4. 实际执行与资源验证

使用同一个输入和种子，对照上游核验正常、边界和错误路径。记录输入尺寸、预期值、容差和实际值。检查目标节点的执行历史、输出、可选分支、网页扩展与实际支持的设备。注册、命中缓存、排队、停止、超时均不算成功执行（执行前建议先调用 `POST /free` 清除 ComfyUI 执行缓存）。可使用 [comfyui-workflow-checks](https://github.com/allenflux/comfyui-workflow-checks) 的 `--bust-cache`、`--inventory` 与 `reliability.py --mode oom_guard` 产出对应的冒烟与超限恢复记录。预览尺寸正确仍需核对功能和内容。

1. 在解码、缩放、拼接、设备拷贝和 FFI 前，按 batch、帧、宽、高、通道和 dtype 核算同时存活的输入、输出、中间副本、拼接和临时空间。总峰值包括已驻留输入，比较剩余预算时只计额外峰值。
2. 分别检查 RAM、VRAM 和 CPU 回退。目标分支提供时，在 CPU 分配前调用 `comfy.memory_management.check_cpu_allocation`。显存保留余量，沿用宿主卸载和分块机制。统一内存设备同时考虑主机占用。原生层检查形状、步长、乘加溢出和分配失败。
3. 通过隔离限额或故障注入测试正常、接近上限、超限和超限后再次执行小工作流。不得耗尽生产机器内存。超限需在大额分配前清晰拒绝，或验证结果等价、内存有界的方案。核对同一进程存活、cgroup `memory.events` 的 `oom_kill` 增量为 0、下一次执行成功。记录 RSS 或容器峰值、限制和设备峰值。GPU 功能需用目标 GPU 实测，模拟拒绝只能证明对应错误路径。

## 5. 安全与下载限流验收

发布前按 [安全与下载限流规范](security.md) 逐项核对，并在 `evidence.json` 的 `checks.security` 与 `tests.security_and_bounded_downloads` 中记录依据：

1. **零工作流 RCE 与反序列化风险**：静态扫描无未豁免的 `DYNAMIC_EXEC`、`SHELL_INJECTION`、`UNSAFE_DESERIALIZE`，动态导入与外部二进制路径均已白名单收口。
2. **零凭证外带与未鉴权敏感路由**：禁止工作流动态读取任意环境变量；复用服务端 API Key 时强制校验可信域名/白名单并禁用跨源重定向；自定义管理路由（重启、密钥保存、下载等）默认禁用或强制恒定时间校验独立服务端管理员 Token。
3. **路径收口与 SSRF 防护**：文件读写限制在 ComfyUI `input`/`output`/`temp` 目录内（校验早于 `makedirs`，禁软链、禁 `.py` 写、禁 `file://`）；所有远端 URL 仅允许 `http`/`https`、解析 DNS 阻断云元数据与内网 IP、默认 `trust_env=False` 且不盲目跟随重定向。
4. **四重下载超时与体积上限**：对运行期仍需发起外部请求的节点（含模型下载、API 媒体拉取、`yt-dlp`/`ffmpeg`），实测正常下载、超大 `Content-Length` 秒拒、无 `Content-Length` 流式超限中断与临时文件零残留、慢速滴流总时长熔断、重定向到元数据 IP 拦截，以及轮询循环总时长上限。

## 6. 验收记录与发布复核

以下命令假设已生成 `demo.zip.sha256`。也可传入 `--sha256`。记录文件必须使用新路径。

```sh
python3 -I "$S/check.py" demo.zip --runtime final-observed.json --init-evidence demo.evidence.json
# 完成实测并填写记录后运行
python3 -I "$S/check.py" demo.zip --runtime final-observed.json --evidence demo.evidence.json --accept pre
# 经授权由发布系统上传、签名和重新下载验证后运行
python3 -I "$S/check.py" demo.zip --runtime final-observed.json --evidence demo.evidence.json --accept published --index index.json
```

填写模板的环境与测试结果。时间单位为毫秒，内存单位为字节。纯 CPU 的 `gpu_required` 设为 false，CUDA 写明不适用原因。每个 `tests` 字段只有实测成功才能填 true。每个 `checks` 条目填写 `result` 和可核查的 `evidence`，例如日志路径、测试名、设备范围和审查理由。结果可记为 pass、fail、pending 或 n/a 加原因。预发布要求除 registry 外各必选项均通过，registry 可 pending。原生库会增加 native 项。未测、失败或不适用的必选项不会通过。若另一项目采用不同验收要求，使用普通审查并列出实际覆盖范围。

- `--runtime` 使用原始观测文件。也可改用 `--verification`，输入包含 `archive_sha256, node_id, version, manifest, embedded_manifest=true, schema_check="declared_schemas_matched", dynamic_choices` 的离线验证器报告。声明的动态例外必须逐项与命令行一致。记录绑定 ZIP 和运行时清单的摘要。同一批验收保持输入格式一致。
- 可附加 `--install installer.json` 检查独立安装器报告中的 wrong_sha、ci、manager 三个用例及解包轨迹，或 `--startup status.json` 检查断网状态、包身份和完整节点集合。`--smoke summary.json cases.json` 核对上述工作流项目的注册所有者、注册数和该包各案例的执行结果。运行工作流测试时用 --inventory 指定完整节点清单。冒烟汇总没有 ZIP 摘要，另查部署记录。上述格式的可运行示例见仓库的 `tests/test_cli.py`。
- 发布后从 Registry 重新下载固定版本，复算摘要。签名由独立可信环境完成，导入节点的进程不得接触签名密钥。核对已索引节点、Schema、精确 ID 解析和最新可安装版本。将实际结果保存为 `index.json`，字段为 `name, version, sha256, verified_download, indexed, latest, classes, representative`。前两个布尔结果必须为 true，latest 为目标版本，classes 为数量，representative 为已解析的具体 ID。记录签名接受和逐项核对的证据。若必须固定旧版本，注明限制，不能声称最新版本已通过。
- 脚本检查文件一致性，不验证报告签名、日志真实性、模型质量或真实硬件性能。绝不自动把模板改成通过。任何 ZIP 字节变化都要重新验收。
