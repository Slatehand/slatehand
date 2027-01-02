# Slatehand

[中文](README.md)

**Your AI agent is the crew. You are the director.** Start with a complete director's plan in Markdown.
Your agent breaks it down into scenes, designs shots, prepares references and submits generation jobs at your
request. You review the script, listen to narration, pick video takes and approve the film in one workspace.

> The product UI, agent instructions and detailed documentation are in Chinese. This page is an English overview.

## How it works

1. **Import your plan.** Choose a title, aspect ratio and narration languages (Chinese, English or both).
   If you have an idea or a storyboard, the import page offers prompts you can give your preferred AI to draft the plan.
2. **Review the script first.** Connect your agent and ask it to identify characters and turn the plan into a
   structured script. Edit and confirm the draft. The agent then fills in the character looks, reference voices
   and narrator profiles the script needs. You review the library. Projects that need no references skip this review.
3. **Time each scene.** A film can mix two kinds of scenes. Put narration and spoken dialogue in separate,
   adjacent scenes when you need both.

   | Scene | First draft | After review |
   | --- | --- | --- |
   | Narration | One narration cue, with shots left open | Listen to the synthesized narration and choose a take for each language. The agent designs shots to fit the audio and the Core adjusts timing automatically. Bilingual versions share the picture, timed to the longer recording. |
   | Drama | Design shots, then group them into segments. Dialogue is optional. | For each line, synthesize speech or reuse a recording. Use the selected audio to set line starts and segment length. |

   A **shot** is a continuous camera take. A **segment** is the unit you generate as a video clip. A segment can cover several
   adjacent shots, and a long shot can span several segments. Navigate by scene and segment in the sidebar and
   edit shots on the scene page.

4. **Prepare the visuals.** Optionally build a location library for recurring spaces. Unlocking visual production
   creates empty keyframe and video cards for each segment. You or your agent can generate in-segment reference
   images, enable start or end frames, or reuse existing images.
5. **Generate video by segment.** Write the prompt and attach images, dialogue audio and video references as
   supported by your plugin. Submit individual segments or a batch. You review the takes, pick one for each segment
   and optionally upscale it.
6. **Render scenes, then assemble the film.** Each scene combines the selected clips and narration, with optional
   subtitles drawn from the script. Once every scene render is up to date, the Core joins them in script order.
   You select a cut for each language and approve all versions together.

You can revisit the script or change assets during production. The Core tracks which selections and renders are
affected and keeps unlocked tools available. See the [production workflow](docs/production-workflow.md).

## Why Slatehand

### What you can delegate

- **Isolated execution.** The launcher runs your agent in an unprivileged Docker container without direct access
  to project files or media service credentials. Even with full execution permissions inside the container,
  project changes go through the MCP gateway. The Core checks scope, permissions, revisions and dependencies.
- **Shared material selection.** Your agent can select character looks, reference voices, location images,
  keyframes, segment reference images and dialogue recordings. You can change those choices. You alone confirm
  the script, review the reference library, choose narration and video takes, and approve the finished film.
- **Traceable generation.** Each job records its inputs, parameters and provider settings. You can check the
  status after an interruption. The Core never automatically retries a submission with an unknown outcome.

### Keeping shots consistent

- **Locations.** Track changes in time of day, weather and set dressing within one location. Use individual
  images or frame several camera angles from a single 2:1 panorama to preserve the layout.
- **Character looks.** Give a character different costumes or looks for different periods and choose the look
  for each visible character in a keyframe.
- **Segment boundaries.** Start and end frames are off by default. Adjacent segments can share and enable a
  boundary frame for a short blend at the seam. You can also extract a frame from the previous clip as a
  candidate for the next segment's opening frame.

### Bring your own agent and models

- **Use the agent you already have.** Pi, Codex CLI, Antigravity CLI, Kimi Code, DeepSeek Harness, Grok Build and Claude Code
  connect in one step; the agent manages its own model and account. Switching agents does not change the project,
  and the same rules apply to every agent.
- **Models are plugins.** Image, video, TTS, upscaling, ASR and audio processing are plugins, chosen per
  capability, and can run on your own GPU (for example MiniMax H3 video, Qwen Image, IndexTTS, SeedVR2). A plugin
  translates an external HTTP API into the Core's generation semantics, so changing models does not affect the
  project or the agent. The repository ships a
  [`slatehand-provider-plugin`](.agents/skills/slatehand-provider-plugin/SKILL.md) skill so Claude Code or Codex can
  build a plugin for any cloud API or self-hosted model with you.
- **A project is a folder.** One `project.json` plus an assets directory, no database. Assets are verified by
  content hash and immutable, which makes backup and migration simple.

## Who it is for

- Individual creators and small teams who want to make multi-shot narrative films (drama shorts, narrated
  documentaries, motion comics) and make the directing decisions themselves;
- People who already use AI coding agents and want them to do the heavy lifting without losing control;
- Advanced users who can deploy their own model services.

The launcher targets macOS. Hardware requirements for video and speech depend on your provider.
You can connect cloud APIs or run your own GPU node.

The [Playground](docs/playground.md) uses the same plugins in a separate workspace for image generation
and editing, multi-speaker speech synthesis, transcription, video, upscaling and audio processing.

## Quick start

On macOS, install Python 3.11 or later, Node.js (24 recommended), npm and FFmpeg. Run the following commands
from the repository root, replacing `/path/to/provider` with a configured provider directory. You can also run
`./start.sh` on its own to use local media tools without loading a provider.

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
npm --prefix web ci
./start.sh --provider-dir /path/to/provider
```

The Core host needs `ffmpeg` and `ffprobe` (for example `brew install ffmpeg`): scene and final assembly,
animatics, frame extraction, panorama views and audio remixing run locally inside the Core.

Model capabilities come from **provider directories**: a `slatehand-provider.toml` at the directory root names the
bundle factory, `--provider-dir` can be repeated and its order sets the default plugin for each capability, and
directories you always use can go in `SLATEHAND_PROVIDER_DIRS` in the git-ignored `start.local.env` (see
`start.local.env.example`). The author's own deployment is the separate repository
[slatehand-providers-example](https://github.com/Slatehand/slatehand-providers-example), which also serves as a
reference for writing your own; keep both repositories in one workspace:

```text
SlatehandWorkspace/
├── slatehand/                      this repository (Core)
└── slatehand-providers-example/    provider implementation
```

`start.sh` builds the web app, starts the Core and the web server (provider services start and stop with the Core),
and opens a signed-in page; run it again to reopen the page, and press Ctrl+C to stop everything.

Inside a project, click "进入容器" (Enter container) next to the logo and paste the launch command into a terminal
with Docker Desktop or OrbStack running. The command opens an interactive shell. Type `codex`, `claude`, or another
agent command listed in the terminal.
For a new project, try this first instruction.

> Turn the director’s plan into a structured script. List the characters and shot decisions I should review.
> Stop at script review and wait for my confirmation.

The "Provider 设置" (Provider settings) menu chooses a plugin for each capability and adjusts its settings; changes
apply to tasks submitted afterwards.

## Documentation

Detailed documentation is in Chinese: start from the [documentation index](docs/README.md),
[architecture](docs/architecture.md) and [external agents](docs/external-agents.md). To develop Slatehand itself,
start from [AGENTS.md](AGENTS.md) and [STRUCT.md](STRUCT.md).

## License and responsible use

Slatehand's own code and documentation are released under the [Apache License 2.0](LICENSE). See
[third-party notices](THIRD_PARTY_NOTICES.md) for other materials. Provider plugins, bundled skills, models
and weights are subject to their respective licenses.

Slatehand is a personal open-source project provided "as is", without warranty of any kind. Only create content you
have the right to create: no deepfakes impersonating real people, no use of someone's likeness or voice without
permission, no copyright infringement, and nothing illegal, fraudulent or harassing. You are solely responsible for
what you generate and distribute.
