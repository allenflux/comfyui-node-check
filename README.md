<p align="center"><img src="assets/logo.png" width="90" height="90" alt="ComfyUI Node Check"></p>

# ComfyUI Node Check

[![Check](https://github.com/allenflux/comfyui-node-check/actions/workflows/check.yml/badge.svg)](https://github.com/allenflux/comfyui-node-check/actions/workflows/check.yml) · [English](README.en.md) · [新节点开发指南](skills/comfyui-node-check/references/authoring.md) · [安全与下载限流规范](skills/comfyui-node-check/references/security.md) · [验收手册](skills/comfyui-node-check/references/acceptance.md) · [最新版本 v1.2.0](https://github.com/allenflux/comfyui-node-check/releases)

> **版本提示**：请确保使用最新版本（当前 **`v1.2.0`** / `main`）。新版本在从零编写离线节点、V1/V3 脚手架（`scaffold.py`）、确定性打包（`pack.py`）与 Linux ELF `.so` 校验基础上，新增了**工作流安全与下载限流规范**及只读 AST 静态检测（工作流 RCE/`eval`/`exec`/Shell/不安全反序列化、动态环境变量读取、敏感路由、未校验重定向、HTTP/子进程缺超时、无界下载与无限轮询），并在验收模板中增加 `security` 门禁。如果你此前安装过旧版插件或克隆过仓库，请先更新到最新版再使用。

**编写新的 ComfyUI 离线自定义节点，或在翻译、改写已有节点后验证旧工作流兼容性与发布验收。**

支持 Codex 插件、Claude Code 插件、Antigravity/通用 Agent Skill、命令行和 GitHub Actions。内置脚本全部仅使用 Python 3.11+ 标准库，只读写本地文件，不导入待测节点，不需要启动 ComfyUI、下载模型或登录 Registry 即可完成建骨架、静态检查与确定性打包。

## 安装插件 / Skill

在支持插件的 Codex CLI 中运行以下两条命令。安装到 Codex 即可，无需放进 ComfyUI 的 `custom_nodes`。

```bash
codex plugin marketplace add allenflux/comfyui-node-check
codex plugin add comfyui-node-check@comfyui-node-check
```

打开新会话，输入 `@` 并选择 **ComfyUI Node Check**。

> @ComfyUI Node Check 帮我按离线和防爆内存规范新建一个 ComfyUI 自定义节点（支持图像缩放），生成骨架并跑通 `--offline --strict`。

> @ComfyUI Node Check 对照 ./upstream 检查 ./translated。只改界面文字，列出可能破坏旧工作流的改动、文件位置和修复建议。

> @ComfyUI Node Check 检查 ./dist/demo.zip 和 ./reports 里的实测记录。按制品、安装、启动、接口、工作流、内存、记录和索引分别给出结论。

- **Claude Code**：依次执行 `/plugin marketplace add allenflux/comfyui-node-check` 和 `/plugin install comfyui-node-check@comfyui-node-check`。
- **Antigravity / 通用 Agent Skill**：可将 `skills/comfyui-node-check` 放入工作区 `.agents/skills/comfyui-node-check` 直接使用。

## 场景一：从零写一个新离线自定义节点

完整规范见 [新节点开发指南](skills/comfyui-node-check/references/authoring.md)，可直接参考通过 `--offline --strict` 的完整示例 `examples/offline-node`。

```bash
git clone https://github.com/allenflux/comfyui-node-check.git
cd comfyui-node-check
S=skills/comfyui-node-check/scripts

# 1. 生成标准骨架（支持 --style v1 或 v3，内置 _offline_memory.py 防爆内存预检与双语 locales）
python3 -I "$S/scaffold.py" /tmp/my-node-offline \
  --name my-node-offline --node-id MyOfflineScale --publisher myorg \
  --repo https://github.com/myorg/my-node-offline --style v1

# 2. 静态检查示例完整离线包（0 error / 0 warning）
python3 -I "$S/check.py" examples/offline-node --offline --strict

# 3. 隔离环境导出 comfy-nodes.json 后，用 pack.py 打确定性 ZIP 与 .zip.sha256
python3 -I "$S/pack.py" examples/offline-node --out /tmp/dist
python3 -I "$S/check.py" /tmp/dist/example-offline-scale-1.0.0.zip --offline --strict
```

## 场景二：翻译 / 改写已有节点并检查兼容

```bash
S=skills/comfyui-node-check/scripts
python3 -I "$S/check.py" examples/translated --baseline examples/upstream --strict
python3 -I "$S/check.py" examples/translated/locales/zh/nodeDefs.json \
  --locale --baseline examples/translated/locales/en/nodeDefs.json --strict
```

两条命令都应通过。删掉中文版示例里的 `{example}` 后再运行，检查器会报 `LOCALE_PLACEHOLDER`。

| 场景 / 检查内容 | 命令 | 主要作用与检查项 |
| --- | --- | --- |
| 新建节点骨架 | `scaffold.py ./my-node --name ... --style v1\|v3` | 生成轻量注册 `__init__.py`、`_offline_memory.py`、元数据、双语 `locales` 与 `PACKAGING.md` |
| 确定性离线打包 | `pack.py ./my-node --out ./dist` | 打包前自动跑离线与安全门禁（拦截缺清单/许可证、`install.py`/私钥/硬编码密钥/RCE/Shell/不安全反序列化/启动联网/非 Linux `.so`），生成确定性 ZIP、`.zip.sha256` 与 `pkg@ver#sha` |
| 整个节点对照 | `check.py translated/ --baseline original/` | 原始 ID（支持 V1 与静态 V3）、输入键与顺序、默认值、下拉枚举、输出、静态可见执行方法、高危 RCE/Shell/反序列化与下载超时风险 |
| 只翻译了 JSON | `check.py zh.json --locale --baseline en.json --strict` | 缺失和多余的键、空译文、占位符、类型、重复 JSON 键 |
| 离线规范检查 | `check.py staged/ --offline` | 安全与下载限流（RCE/凭证外带/敏感路由/SSRF/超时/无界下载/无限轮询）、启动联网/装包、硬编码凭据与 `.env`/`.npmrc`、全局导入污染、延迟加载、内存预检、Linux ELF `.so` 校验、清单和元数据 |
| 最终 ZIP | `check.py demo.zip --offline --runtime observed.json` | 文件布局、CRC、SHA-256、包身份、原生库格式、运行时节点来源和 Schema |
| 发布验收 | `check.py demo.zip --runtime observed.json --evidence record.json --accept pre` | 核对同一制品的测试记录、结果、资源测量和恢复测试。发布后加 `--accept published --index index.json` |

命令行支持源码目录、单个 Python 文件、节点 ZIP 和 v1 清单。用 `--json` 输出全部发现，用 `--strict` 将警告视为失败。退出码 0 表示通过，1 表示发现错误或输入无效，2 表示参数错误。

## 怎样证明节点真的可用

1. 在隔离、断网的目标环境分别采集禁用自定义节点和只启用目标包时的 `/object_info`。用 `observe.py` 得到该包的实际接口，避免把内置节点算进来。
2. 用 `pack.py` 生成最终 ZIP 与 `.zip.sha256`，在干净环境安装后**重新采集** `final-observed.json`，先 `POST /free` 清缓存再检查实际执行、输出一致性和超限后的恢复。可接入 [ComfyUI 工作流测试](https://github.com/allenflux/comfyui-workflow-checks) 的 `summary.json`、`cases.json` 与 `reliability.py --mode oom_guard`。
3. 按 [验收手册](skills/comfyui-node-check/references/acceptance.md) 生成并填写包外记录。缺证据时，正式验收会失败。仅做翻译或静态审查时，`acceptance: not_evaluated` 表示还没有评估发布条件。

**检查范围**　脚本不会导入待测节点、提交工作流或上传文件。动态注册、复杂 ICU 文案和模型输出需要实测或人工检查。内存与启动规则采用静态分析，可能误报或漏报。提交的报告只做一致性检查，不验证签名和真实性。详见 [数据处理说明](PRIVACY.md)。

## 在其他仓库的 PR / CI 里运行

```yaml
name: ComfyUI Node Check
on: [pull_request]
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
      - uses: allenflux/comfyui-node-check@v1.2.0
        with:
          profile: offline
          target: .
          strict: 'true'
```

`action.yml` 还支持传入 `baseline`、`sha256`、`runtime`、`verification`、`startup`、`install`、`smoke-summary` + `smoke-cases`、`index`、`evidence`、`accept` 与 `json-out`。本仓库回归测试可用 `python3 -m unittest discover -s tests -v` 运行。
