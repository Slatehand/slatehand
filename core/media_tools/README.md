# core/media_tools

Core 本机执行的五个确定性媒体工具：Scene 成片与全片装配、Scene Animatic、按帧号抽帧、全景取景、
视频音轨重混。它们实现领域规则（接缝融合、旁白对轨、帧号、全景几何），不是可替换的模型能力，
所以不经 Provider 插件，也不需要任何远端服务。

`audio_import.py` 在项目与 Playground 的媒体导入入口用 ffprobe 校验 MP3 音轨，再用 ffmpeg 解码为 PCM16 WAV。转换在写锁外的工作线程执行，保留采样率和声道数。临时文件用完即清理，超出 WAV 大小限制时拒绝整条导入。

`dialogue_mix.py` 由对白选音命令同步调用。各声部按组内秒数延迟到对应采样点，统一到 48 kHz 单声道，以固定的 1/N 增益叠加到最晚尾音，生成 PCM16 WAV。

## 运行要求

Core 主机需要 `ffmpeg` 与 `ffprobe`（`v360` 滤镜、`libx264`、`aac`）。按环境变量
`SLATEHAND_FFMPEG` / `SLATEHAND_FFPROBE` 或 `PATH` 查找；找不到时五个工具不注册，相关操作提示服务尚未配置。

## 结构

```mermaid
flowchart LR
    S[StructuredDirectorService / PlaygroundService] -->|contracts.*Request| P[providers.py 端口实现]
    P -->|submit| E[executor.py LocalMediaExecutor]
    E -->|lane 线程| T[tools.py 渲染函数]
    T --> TL[timeline.py 时间线与片段规格化]
    T --> F[ffmpeg.py 可取消子进程]
    P -->|observe / cancel / read_artifact| E
```

- `ffmpeg.py`：可执行文件发现、可取消子进程（取消时终止进程组）、`ffprobe` 探测与任务目录写入。
- `timeline.py`：成片与 Animatic 共用的时间线——片段统一为同一画布、24 fps、48 kHz 立体声，
  默认硬切，`seam_blend` 边界做不超过 `transition_seconds`（且不超过两侧时长一半）的淡化；
  旁白按起始片段的开始时间混入，旁白更长时冻结最后一帧补齐。
- `tools.py`：五个渲染函数，输入是 `core.model_providers.contracts` 的请求对象，输出是任务目录内的产物。
  全景取景单线程、bitexact，同输入逐字节相同。
- `executor.py`：进程内执行器。`heavy` lane（成片、Animatic、音轨重混）与 `light` lane（抽帧、全景）各 1 个并发；
  排队中的任务取消立即结束，运行中的任务取消会终止 ffmpeg。完成的任务目录保留 24 小时供读取产物。
- `providers.py`：五个端口实现，句柄 `plugin_id` 为 `ffmpeg.*`、版本 1。

## 成片体积

本机装配在已知目标时长后按 2 GiB 项目 Asset 上限配置 FFmpeg 码率峰值和缓冲。
最终成片按顺序流式暂存各 Scene 源文件并验证 SHA-256。纯硬切时间线以顺序输入渲染，
保留转场和旁白的时间线仍按对应滤镜装配。回收通过只读内存映射和增量文件摘要处理产物。

## 生命周期

运行中的任务在 Core 进程内执行。完成时将产物摘要写入任务目录（`.stories/.runtime/media-tools/`），
保留期内重启可按原句柄继续导入。重启前未完成的任务或产物已过期的任务得到 `local_task_lost`，
由用户显式重试。

Scene 字幕以剧本对白与所选语言的旁白原文为唯一文字来源，按标点与画幅可读长度自动拆分为短句。
若已配置支持时间码的 `speech.recognize` 插件，只截取有台词/旁白覆盖的音轨窗口送去转写，
在所属片段与计划时间窗内对齐每条短句的真实起止时间，并结合人声频段（250–3400Hz）能量包络收紧首尾静音，
防止无对白片段的音效或远端幻觉导致字幕提前出现或跨段滞留；
匹配度不足或服务不可用时回退到剧本校准时序按语速权重分配；重叠对白在同一时间分行显示。
普通字幕作为可选的 MP4 文字轨保留，烧录模式通过 libass 用全局样式渲染画面，并在生成 ASS 时按画布安全宽度与字号显式均衡换行（避免依赖 libass 的中文自动断行）。
烧录优先使用当前 FFmpeg 的 ASS filter，也支持 `SLATEHAND_SUBTITLE_FFMPEG` 指定带 libass 的 FFmpeg。
macOS 还可使用 Homebrew 的 `ffmpeg-full` 或已安装 Kdenlive 随附的 FFmpeg。独立 SRT 导出读取成片中的剧本字幕轨。
有字幕需烧录时，Core 在入队前检查 ASS filter，检查失败时在 Generation 上记录具体原因。

字幕预览绘制单帧，使用接近真实长句的示例文本，复用 Scene 输出画布、ASS 样式、显式换行和字体。背景使用黑色，也可把项目图片铺满画布后叠加字幕。

接缝修复沿用 Scene 片段标准化和转场时间线。预览截取边界附近，成片只在确定的帧区间回贴生成画面，复制已混音的音轨并在之后处理字幕。
