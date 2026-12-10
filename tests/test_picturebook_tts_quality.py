from __future__ import annotations

from io import BytesIO
import struct
import wave

from taletoon.picturebook.tts_client import inspect_wav_silence


def _wav(samples: list[int], rate: int = 1000) -> bytes:
    output = BytesIO()
    with wave.open(output, "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(rate)
        target.writeframes(b"".join(struct.pack("<h", sample) for sample in samples))
    return output.getvalue()


def test_inspect_wav_silence_accepts_short_edges() -> None:
    result = inspect_wav_silence(_wav([0] * 400 + [1200] * 500 + [0] * 500))
    assert result["inspected"] is True
    assert result["valid"] is True


def test_inspect_wav_silence_rejects_long_internal_pause() -> None:
    result = inspect_wav_silence(_wav([1200] * 300 + [0] * 1400 + [1200] * 300))
    assert result["inspected"] is True
    assert result["valid"] is False
    assert result["max_internal_silence_ms"] >= 1400
