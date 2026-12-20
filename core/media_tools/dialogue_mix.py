"""多轨人声的等增益自然叠加，所有起点均相对于混合 WAV 的零点。"""

from __future__ import annotations

import math
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from core.media_assets import max_media_bytes, wav_duration

from .ffmpeg import FFmpeg, write_input

RATE = 48000


def mix_dialogue(tracks: list[tuple[bytes, float]]) -> bytes:
    if len(tracks) < 2:
        raise ValueError("合成至少需要两条人声。")
    tools = FFmpeg.discover()
    if tools is None:
        raise ValueError("混合人声需要本机 ffmpeg 和 ffprobe。")
    with TemporaryDirectory(prefix="slatehand-dialogue-") as tmp:
        root = Path(tmp)
        args = [tools.ffmpeg, "-nostdin", "-v", "error"]
        filters = []
        for index, (wav, start) in enumerate(tracks):
            if (
                not math.isfinite(start)
                or start < 0
                or start + wav_duration(wav) > (max_media_bytes("audio/wav") - 1024) / (2 * RATE)
            ):
                raise ValueError("声部开始时间无效或合成结果超出 WAV 资产大小限制。")
            source = write_input(root, f"{index}.wav", wav)
            args.extend(["-f", "wav", "-i", str(source)])
            filters.append(
                f"[{index}:a]aresample={RATE}:rematrix_maxval=1,"
                "aformat=sample_fmts=fltp:channel_layouts=mono,"
                f"adelay={round(start * RATE)}S:all=1[a{index}]"
            )
        # 固定增益，不在短轨结束后放大其余声部。保留源音频中的停顿及尾音。
        n = len(tracks)
        filters.append(
            "".join(f"[a{i}]" for i in range(n))
            + f"amix=inputs={n}:duration=longest:normalize=0,volume=1/{n}[mix]"
        )
        output = root / "mix.wav"
        args.extend(
            [
                "-filter_complex",
                ";".join(filters),
                "-map",
                "[mix]",
                "-c:a",
                "pcm_s16le",
                "-bitexact",
                str(output),
            ]
        )
        try:
            subprocess.run(args, check=True, capture_output=True, timeout=60)
            return output.read_bytes()
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("人声混合失败，请检查各轨 WAV 和本机 ffmpeg。") from exc
