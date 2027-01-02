# Slatehand（场记）

[English](README.en.md)

**让你常用的 AI Agent 当剧组，你当导演。** 从一份完整的 Markdown 导演方案开始，Agent 拆解脚本、规划镜头、
准备参考素材并按你的指令提交生成。你在同一个导演台里审脚本、听旁白、挑选视频，最后批准成片。

## 工作方式

1. **导入导演方案。** 创建项目时填写片名，选择画幅和旁白语言（中文、英文或双语）。如果还在构思或手上只有分镜表，
   可以先把导入页的「创作搭档提示词」或「方案整理提示词」交给常用的 AI，整理出完整方案。
2. **先确认脚本。** 进入容器并启动 Agent，请它按方案划分场景（Scene）、登记角色并提交结构化脚本。你可以在导演台修改初稿，
   确认后再让 Agent 按脚本补齐引用库里的角色造型、参考音色和旁白身份，由你审核。没有引用需求时跳过这一步。
3. **按场景安排声音和镜头。** 同一部影片可以交替使用两类场景。需要旁白和人物对白时，拆成相邻的场景。

   | 场景 | 脚本初稿 | 确认后 |
   | --- | --- | --- |
   | 旁白场 | 每场写一条旁白，暂不拆镜头 | 你分语言试听、选定合成的旁白，Agent 再按录音时长设计镜头。Core 自动校时，双语共用画面，以较长的录音为准。 |
   | 剧情场 | 先设计镜头，再划分视频片段，对白可有可无 | 有对白时，逐句合成或复用已有录音，选定音频后按录音长度安排每句起点和片段时长。 |

   **镜头（Shot）** 是一次连续拍摄，**片段（Segment）** 是一次视频生成的单位。一段可以包含几个相邻镜头，
   一个长镜头也可以分几段生成。导演台左侧按场景和片段导航，场景页可以编辑镜头设计。

4. **准备画面。** 需要复用同一空间时，可以先建地点库。解锁视觉生产只会为每段建立空的关键帧和视频卡片。
   你或 Agent 可以按镜头需要生成段内参考图、启用首尾帧，或复用已有图片。
5. **逐段生成视频。** 为每段写好提示词，按视频插件支持的方式绑定图片、对白音频和参考视频，再单段或批量提交。
   你审看片段、选定视频，按需超分。
6. **按场装配，再批准全片。** 先用选定的片段和旁白生成各场成片，可从剧本原文生成字幕。所有场景的成片都齐备且为最新版本后，
   按脚本顺序拼接全片。你为每种语言选定成片，再统一批准所有版本。

制作期间可以回改脚本或更换素材。Core 会标出哪些片段和成片受影响，已经解锁的功能仍然可用。
详见[生产工作流](docs/production-workflow.md)。

## 为什么是 Slatehand

### Agent 能做什么，哪些决定留给你

- **隔离运行。** 通过内置启动器连接的 Agent 在非特权 Docker 容器里运行，无法直接访问作品目录或模型服务凭据。
  即使 Agent 在容器内有完整执行权限，修改项目也要通过 MCP 网关，由 Core 校验项目范围、操作权限、版本和依赖关系。
- **素材可以委托挑选。** Agent 可以选用角色造型图、参考音色、地点图、关键帧、片段参考图和对白录音，你可以随时改选。
  脚本确认、引用库审核、旁白和视频选用、最终批准都由你在导演台完成。
- **生成过程可追溯。** 每次生成都记录输入、参数和所用的 Provider 设置。中断后可以查看任务状态，
  提交结果未知时系统不会自动重试。

### 怎样让镜头连贯

- **地点库。** 同一地点可以记录昼夜、天气和陈设变化。可以直接使用普通图片，也可以在 2:1 全景图中取景，
  为不同机位生成共享同一空间布局的参考图。
- **角色造型。** 同一角色可以有多套服装或不同时期的形象。制作关键帧时，可以逐帧指定出镜角色的造型。
- **片段衔接。** 首尾帧默认关闭。需要连续动作时，可以让相邻两段共享并启用同一张边界帧，装配时做短融合，
  也可以从上一段视频中抽一帧作为下一段的首帧候选。

### 自选 Agent 和模型

- **Agent 用你已有的：** Pi、Codex CLI、Antigravity CLI、Kimi Code、DeepSeek Harness、Grok Build、Claude Code 一键接入，
  模型和账号都由 Agent 自己管理。换 Agent 不用换项目，同样的规则对所有 Agent 生效。
- **模型是插件：** 图片、视频、TTS、超分、ASR、音频处理都以插件接入，每项能力单独选择插件，可以跑在本地
  显卡上（例如 MiniMax H3 视频、Qwen Image、IndexTTS、SeedVR2）。插件在 Core 侧把外部 HTTP API 翻译成统一的
  生成语义，换模型不影响项目和 Agent。仓库自带 [`slatehand-provider-plugin`](.agents/skills/slatehand-provider-plugin/SKILL.md)
  Skill，让 Claude Code 或 Codex 帮你接入任意云端 API 或本地部署的模型。
- **项目就是文件夹：** 一个 `project.json` 加一个素材目录，没有数据库。素材按内容哈希校验、不可变，
  易于备份和迁移。

## 适合谁

- 想认真做多镜头叙事影片（剧情短片、旁白纪录片、漫剧），愿意自己做导演决定的个人创作者和小团队；
- 已经在用 AI 编程 Agent，希望它承担繁重工作、又不想让它失控的人；
- 能自己部署模型服务的进阶用户。

目前的一键启动脚本面向 macOS。视频和语音模型的硬件需求取决于你选择的 Provider，
可以接入云端 API，也可以自建 GPU 节点。

只想单独试模型时，可以打开与项目隔离的 [Playground](docs/playground.md)，用同一批插件测试生图、改图、
多人配音、语音识别、视频、超分和音频处理。

## 快速开始

在 macOS 上准备 Python 3.11 或更高版本、Node.js（推荐 24）、npm 和 FFmpeg，然后在仓库根目录运行下面的命令。
将 `/path/to/provider` 换成已配置的 Provider 目录。只想使用本机媒体工具时，最后一行可以直接运行 `./start.sh`。

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
npm --prefix web ci
./start.sh --provider-dir /path/to/provider
```

Core 主机需要 `ffmpeg` 与 `ffprobe`（例如 `brew install ffmpeg`），成片装配、Animatic、抽帧、全景取景与音轨重混
都在 Core 本机执行。

模型能力由 **Provider 目录**提供：目录根部的 `slatehand-provider.toml` 声明 bundle 工厂，`--provider-dir` 可重复，
顺序即同一能力的默认优先级；常用目录可写进 Git 忽略的 `start.local.env` 的 `SLATEHAND_PROVIDER_DIRS`
（模板见 `start.local.env.example`）。作者自用的部署是独立仓库
[slatehand-providers-example](https://github.com/Slatehand/slatehand-providers-example)，也是编写自己 Provider 的参考；
推荐把两个仓库放在同一个工作区：

```text
SlatehandWorkspace/
├── slatehand/                      本仓库（Core）
└── slatehand-providers-example/    Provider 实现
```

`start.sh` 构建 Web，启动 Core 与 Web（Provider 自带的服务随 Core 启停），并打开已登录的页面；再次运行可重新打开页面，
Ctrl+C 同时停止全部服务。变量说明见 [部署说明](docs/providers-and-deployment.md#startsh)。
自定义部署可用 `./start.sh --access-policy-file /path/to/policy.json` 改用独立的 caller 策略。

项目和 Playground 默认保存在仓库根目录的 `.stories/`。要指定其他位置，可运行
`./start.sh --stories-directory /path/to/stories`，或在 `start.local.env` 中设置
`SLATEHAND_STORIES_DIRECTORY=../stories`。相对路径以仓库根目录为基准，命令行优先。

点击 Logo 旁的「进入容器」，把命令复制到本机终端运行。请先启动 Docker Desktop 或 OrbStack。
进入 Shell 后输入 `codex`、`claude` 或提示中的其他 Agent 命令。新项目可以从这条指令开始。

> 请根据导演方案建立结构化脚本，列出需要我确认的角色和镜头安排。先停在脚本审核，等我确认。

详见 [外部 Agent 接入](docs/external-agents.md)。

顶栏「Provider 设置」为每项能力选择插件并调整插件设置，只影响之后提交的任务。

## 技术边界

- 作品根目录下的 `<项目名>-<project_id>/project.json` 是唯一业务事实源（当前 schema v41），`assets/` 保存不可变媒体；
  更早版本不迁移，需新建项目。删除项目只移入同一根目录下的 `.trash/`。
- Core 是 ID、revision、scope、授权、失效、血缘、幂等和状态迁移的唯一 authority；Web 只消费 Core 返回的
  状态与 `allowed_actions`，不复制状态机。
- Agent 通过 HTTP/MCP 读取项目状态和专业 Skill，按授权提交结构化提案或命令。
  Slatehand 不内置 Agent、不持有厂商会话，也没有隐藏 fallback。
- 模型 Provider 只由 Core 调用，只接收完成媒体任务所需的受控输入。

完整产品说明书见 [docs/](docs/README.md)；开发 Slatehand 本身从 [AGENTS.md](AGENTS.md) 与 [目录说明](STRUCT.md)
开始，业务保护规则见 [业务状态保护](docs/business-state-protection.md)。

## 工程门禁

```bash
.venv/bin/ruff format --check .
.venv/bin/ruff check .
.venv/bin/python -m pytest -n auto
(cd web && npm run typecheck && npm test && npm run build)
git diff --check
```

运行 `./scripts/ci_local.sh` 可一次完成以上检查，并校验测试数据、Web 契约和文档链接。默认跳过标记为 `slow` 的测试。
合并分支或改动对应模块前运行 `./scripts/ci_local.sh --full`。远端检查见 [GitHub Actions](.github/workflows/ci.yml)。

## 文档

- [文档索引](docs/README.md)
- [产品概览](docs/product.md)
- [系统架构](docs/architecture.md)
- [数据模型](docs/data-model.md)
- [生产工作流](docs/production-workflow.md)
- [控制流](docs/control-flow.md)
- [数据流](docs/data-flow.md)
- [命令目录](docs/commands.md)
- [外部 Agent 接入](docs/external-agents.md)
- [媒体 Provider 与部署](docs/providers-and-deployment.md)
- [目录与依赖](STRUCT.md)

## 许可证与负责任使用

Slatehand 自身代码与文档以 [Apache License 2.0](LICENSE) 发布。第三方材料的来源与许可证见[第三方来源说明](THIRD_PARTY_NOTICES.md)。
Provider 插件及其附带的 Skill、模型与权重遵循各自的许可条款。

Slatehand 是个人开源项目，按“原样”提供，不附带任何担保。请只用它创作你有权使用的内容：不要生成冒充真实
人物的深度伪造、未经许可使用他人肖像或声音、侵犯版权，或制作违法、欺诈、骚扰性质的内容。使用者对生成
内容及其传播承担全部责任。
