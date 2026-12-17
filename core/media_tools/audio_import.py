"""将项目与 Playground 上传的 MP3 规范化为现有 WAV Asset 输入。"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from core.media_assets import max_media_bytes

from .ffmpeg import FFmpeg, write_input


async def normalize_media_import(media_type: str, content: bytes) -> tuple[str, bytes]:
    if media_type not in {"audio/mpeg", "audio/mp3", "audio/x-mp3"}:
        return media_type, content
    return "audio/wav", await asyncio.to_thread(_decode_mp3, content)


def _decode_mp3(content: bytes) -> bytes:
    tools = FFmpeg.discover()
    if tools is None:
        raise ValueError("导入 MP3 需要本机 ffmpeg 和 ffprobe。")
    limit = max_media_bytes("audio/wav")
    with TemporaryDirectory(prefix="slatehand-mp3-") as tmp:
        try:
            root = Path(tmp)
            source = write_input(root, "input", content)
            probe = tools.probe(
                source,
                "-format_whitelist",
                "mp3",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=codec_name",
                timeout=15,
            )
            if not any(stream.get("codec_name") == "mp3" for stream in probe.get("streams", [])):
                raise ValueError("上传内容不是 MP3 音频。")
            # 可寻址文件保留 MP3 首尾填充信息，并让 ffmpeg 回填 WAV 的真实帧数。
            output = root / "audio.wav"
            args = [
                tools.ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-xerror",
                "-f",
                "mp3",
                "-i",
                str(source),
                "-map",
                "0:a:0",
                "-map_metadata",
                "-1",
                "-c:a",
                "pcm_s16le",
                "-bitexact",
                "-fs",
                str(limit + 1),
                str(output),
            ]
            subprocess.run(args, check=True, stderr=subprocess.DEVNULL, timeout=60)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise ValueError("无法解码 MP3，请检查音频文件和本机 ffmpeg。") from exc
        # -fs 达到上限也会正常退出，禁止把截断结果作为完整素材入库。
        if output.stat().st_size > limit:
            raise ValueError(f"MP3 解码后超过 WAV 的 {limit // 1024**2} MiB 限制，请分段导入。")
        return output.read_bytes()
