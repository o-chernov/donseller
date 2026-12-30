"""Короткие WAV для проверки приёма записи без микрофона и внешних файлов."""

import io
import struct
import wave


def wav(*, frames: int = 16000, rate: int = 16000, channels: int = 1, silence: bool = False) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as file:
        file.setparams((channels, 2, rate, 0, "NONE", "NONE"))
        sample = 0 if silence else 12000
        file.writeframes(struct.pack("<h", sample) * frames * channels)
    return output.getvalue()


def append_chunk(data: bytes, kind: bytes, payload: bytes) -> bytes:
    extra = struct.pack("<4sI", kind, len(payload)) + payload + b"\x00" * (len(payload) % 2)
    return data[:4] + struct.pack("<I", len(data) - 8 + len(extra)) + data[8:] + extra
