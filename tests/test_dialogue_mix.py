import io
import wave
from struct import pack, unpack

import pytest

from core.media_tools.dialogue_mix import mix_dialogue
from core.media_tools.ffmpeg import FFmpeg


def tone(value, rate=48000, channels=1):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams((channels, 2, rate, 0, "NONE", ""))
        out.writeframes(pack("<h", value) * (rate // 10) * channels)
    return buf.getvalue()


@pytest.mark.skipif(not FFmpeg.discover(), reason="需要 ffmpeg")
def test_natural_mix_preserves_onsets_overlaps_and_tail():
    tracks = [(tone(20000), 0.02), (tone(30000, 24000, 2), 0.05)]
    result = mix_dialogue(tracks)
    assert result == mix_dialogue(tracks)
    with wave.open(io.BytesIO(result)) as mixed:
        assert (mixed.getframerate(), mixed.getnchannels(), mixed.getnframes()) == (48000, 1, 7200)
        samples = unpack("<7200h", mixed.readframes(7200))
        assert samples[959] == 0
        assert samples[960] == 10000
        assert samples[3000] == pytest.approx(25000, abs=2)
        assert samples[6100] == pytest.approx(15000, abs=2)
    with pytest.raises(ValueError):
        mix_dialogue([(tone(1), 0), (tone(1), 1e20)])
