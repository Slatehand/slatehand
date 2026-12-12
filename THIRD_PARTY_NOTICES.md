# 第三方来源说明

Slatehand 自身代码与文档以 Apache License 2.0 发布（见根目录 `LICENSE`）。下列第三方材料按各自许可证使用，
不因随本仓库分发而改为 Apache-2.0。
作者默认部署的 Provider 实现（独立仓库 `slatehand-providers-example`）随插件发布的第三方 Skill、模板与转谱脚本，
登记在该仓库自己的 `THIRD_PARTY_NOTICES.md`。

## Pannellum 全景查看器

- 上游项目：https://github.com/mpetroff/pannellum
- 固定版本：2.5.7（npm `pannellum`）
- 上游许可证：MIT License
- 使用范围：Web 室内地点的实时全景机位预览

Slatehand 不修改 Pannellum 上游源码；`web/src/director_workspace/PanoramaCameraEditor.tsx` 是独立编写的 React 生命周期与
Slatehand 机位字段适配层。上游许可证全文与集成说明见 `web/third_party/pannellum/`。

## agy-powerline

- 上游项目：https://github.com/wassim-azi/agy-powerline
- 固定版本：2.1.2（npm `agy-powerline`）
- 使用范围：Slatehand 隔离镜像内的 Antigravity CLI 状态栏
- 集成：镜像安装原 npm 包，启动器通过 AGY 的原生 `statusLine` 调用渲染命令。上游源码原样使用。

```text
MIT License

Copyright (c) 2026 agy-powerline contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## OpenMontage Creative Intake 思想参考

- 上游项目：OpenMontage
- 上游仓库：https://github.com/calesthio/OpenMontage
- 上游许可证：GNU Affero General Public License v3.0 only

本仓库不包含 OpenMontage 的文字或其衍生文件。Slatehand 只采用过渐进式访谈、区分已确认与未决定信息等通用
产品思想，相关能力已按 Slatehand 的产品边界独立重写，没有复制 OpenMontage 的文字、字段 schema、Reviewer
流程或 Pipeline 结构。

## DirectorSKILL 导演方法参考

- 上游项目：DirectorSKILL（cinematic-director）
- 上游仓库：https://github.com/wuwangzhang1216/DirectorSKILL
- 上游版本：剧情戏参考最初取自 `47db7d9`，调度、动作提示词、剪辑与返修参考来自 `c65ae0d14457053efb1e354c7e7f7e120d97fad1`
- 上游许可证：[MIT](core/director_proposals/skills/slatehand-video-prompt/references/directorskill-license.txt)
- Slatehand 路径：`core/director_proposals/skills/` 下的 `slatehand-structured-director-script`、`slatehand-keyframe-planner` 和 `slatehand-video-prompt`

参考上游 `SKILL.md`、`cinematic-language.md`、`blocking-and-staging.md`、`editing-and-assembly.md`、
`sound-and-dialogue.md`、`genre-playbooks.md` 与 `failure-modes.md` 中的空间调度、观众视点、动作起落、声音接续和成片返修方法。
Slatehand 将这些方法按自己的 Shot 与 Segment、Keyframe、插件契约和候选审核方式重新表述，示例独立编写。
