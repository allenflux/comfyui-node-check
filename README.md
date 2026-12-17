<p align="center"><img src="assets/logo.png" width="90" height="90" alt="ComfyUI Node Check"></p>

# ComfyUI Node Check

[![Check](https://github.com/allenflux/comfyui-node-check/actions/workflows/check.yml/badge.svg)](https://github.com/allenflux/comfyui-node-check/actions/workflows/check.yml) · [English](README.en.md) · [验收手册](skills/comfyui-node-check/references/acceptance.md) · [发布版本](https://github.com/allenflux/comfyui-node-check/releases)

**翻译、改写 ComfyUI 自定义节点后，先检查旧工作流还能不能用。** 比如你可以把界面里的 “Double an integer” 翻成“整数翻倍”。如果把工作流保存的 `Example Double` 也改了，插件会指出原来的节点 ID 已经找不到。

支持 Codex 插件、命令行和 GitHub Actions。检查器只用 Python 3.11+ 标准库，读取本地源码、ZIP 和报告。静态检查不需要启动 ComfyUI、下载模型或登录 Registry。

## 安装插件

在支持插件的 Codex CLI 中运行以下两条命令。安装到 Codex 即可，无需放进 ComfyUI 的 `custom_nodes`。

```bash
codex plugin marketplace add allenflux/comfyui-node-check
codex plugin add comfyui-node-check@comfyui-node-check
```

打开新会话，输入 `@` 并选择 **ComfyUI Node Check**。在桌面端也可以从插件目录选择已添加的同名来源。若当前客户端尚不支持 CLI 安装，请参考 [OpenAI 插件安装说明](https://developers.openai.com/plugins/build/plugins) 或直接使用下方命令行。

> @ComfyUI Node Check 对照 ./upstream 检查 ./translated。只改界面文字，列出可能破坏工作流的改动、文件位置和修复建议。

> @ComfyUI Node Check 检查 ./dist/demo.zip 和 ./reports 里的实测记录。按制品、安装、启动、接口、工作流、内存、记录和索引分别给出结论。

仓库也提供 Claude Code 兼容清单。可以在其会话里依次执行 `/plugin marketplace add allenflux/comfyui-node-check` 和 `/plugin install comfyui-node-check@comfyui-node-check`。

## 先跑一个翻译示例

```bash
git clone https://github.com/allenflux/comfyui-node-check.git
cd comfyui-node-check
S=skills/comfyui-node-check/scripts
python3 -I "$S/check.py" examples/translated --baseline examples/upstream --strict
python3 -I "$S/check.py" examples/translated/locales/zh/nodeDefs.json \
  --locale --baseline examples/translated/locales/en/nodeDefs.json --strict
```

两条命令都应通过。删掉中文版示例里的 `{example}` 后再运行，检查器会报 `LOCALE_PLACEHOLDER`。检查自己的节点时替换两条路径。建议在改写前先保存上游版本。

| 要检查的内容 | 用法 | 主要检查项 |
| --- | --- | --- |
| 整个节点 | `check.py translated/ --baseline original/` | 原始 ID、输入键与顺序、默认值、下拉枚举、输出、静态可见的执行方法 |
| 只翻译了 JSON | `check.py zh.json --locale --baseline en.json --strict` | 缺失和多余的键、空译文、占位符、类型、重复 JSON 键 |
| 离线改写 | `check.py staged/ --offline` | 启动联网、运行时安装、全局导入污染、延迟加载、内存分配风险、清单和元数据 |
| 最终 ZIP | `check.py demo.zip --offline --runtime observed.json` | 文件布局、CRC、SHA-256、包身份、运行时节点来源和 Schema |
| 发布验收 | `check.py demo.zip --runtime observed.json --evidence record.json --accept pre` | 核对同一制品的测试记录、结果、资源测量和恢复测试。发布后加 `--accept published --index index.json` 替换预发布阶段 |

命令行支持源码目录、单个 Python 文件、节点 ZIP 和 v1 清单。用 `--json` 输出全部发现，用 `--strict` 将警告视为失败。终端默认只展示每种问题的前四处。退出码 0 表示所选检查通过，1 表示发现错误或输入无效，2 表示参数错误。

## 怎样证明节点真的可用

1. 在隔离、断网的目标环境分别采集禁用自定义节点和只启用目标包时的 `/object_info`。用 `observe.py` 得到该包的实际接口，避免把内置节点算进来。
2. 用可信的 `.zip.sha256` 或 `--sha256` 固定最终 ZIP，安装后**重新采集**接口，检查实际执行、输出一致性和超限后的恢复。可接入 [ComfyUI 工作流测试](https://github.com/allenflux/comfyui-workflow-checks) 的 `summary.json` 和 `cases.json`。
3. 按[验收手册](skills/comfyui-node-check/references/acceptance.md)生成并填写包外记录。缺证据时，正式验收会失败。仅做翻译或静态审查时，`acceptance: not_evaluated` 表示还没有评估发布条件。

**检查范围**　脚本不会导入待测节点、提交工作流或上传文件。动态注册、复杂 ICU 文案和模型输出需要实测或人工检查。内存与启动规则采用静态分析，可能误报或漏报。提交的报告只做一致性检查，不验证签名和真实性。详见[数据处理说明](PRIVACY.md)。

## 在其他仓库的 PR 里运行

例如，自定义节点仓库把原文和译文放在 `locales/` 下时，可以在工作流里使用以下步骤。

```yaml
name: Translation check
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
      - uses: allenflux/comfyui-node-check@v1.0.0
        with:
          profile: locale
          baseline: locales/en/nodeDefs.json
          target: locales/zh/nodeDefs.json
          strict: 'true'
```

检查完整节点时把 profile 改成 `review`，传入已检出的上游目录和候选目录。离线打包使用 `offline`。本仓库的回归测试可用 `python3 -m unittest discover -s tests -v` 运行。
