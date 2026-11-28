"""Spoken replies: text to a voice message, on this computer, with Piper.

Part of the ``voice`` extra. The voice model (about 60 MB) is downloaded on
first use and unloaded again after a quiet spell.
"""

from __future__ import annotations

import asyncio
import logging
import re
import tempfile
import time
import wave
from pathlib import Path

log = logging.getLogger(__name__)

PIPER_VOICES_REVISION = "5ec43b186ef915a195d3ddbcfd9916e76c503c3f"
MAX_SPOKEN = 1500  # characters; longer replies are cut, and the text is in the chat anyway


def speakable(markdown_text: str) -> str:
    """Strip what doesn't read aloud well: code, links, markup."""
    t = re.sub(r"```.*?```", " (code in the chat) ", markdown_text, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "a link", t)
    t = re.sub(r"^\s*[-*+]\s+", "", t, flags=re.M)
    t = re.sub(r"^\s*#+\s*", "", t, flags=re.M)
    t = re.sub(r"[*_~|>#]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > MAX_SPOKEN:
        cut = t.rfind(". ", 0, MAX_SPOKEN)
        t = t[: cut + 1 if cut > MAX_SPOKEN // 2 else MAX_SPOKEN] + " The rest is in the chat."
    return t


class Speaker:
    def __init__(self, voice: str = "en_GB-jenny_dioco-medium", idle_minutes: int = 10):
        self.voice_name = voice
        self.idle_seconds = idle_minutes * 60
        self._voice = None
        self._lock = asyncio.Lock()
        self._last_used = 0.0

    @staticmethod
    def available() -> bool:
        try:
            import av  # noqa: F401
            import piper  # noqa: F401
        except ImportError:
            return False
        return True

    def _load(self):
        from huggingface_hub import hf_hub_download
        from piper import PiperVoice

        lang_region, speaker, quality = self.voice_name.split("-", 2)
        lang = lang_region.split("_")[0]
        base = f"{lang}/{lang_region}/{speaker}/{quality}/{self.voice_name}.onnx"
        log.info("loading voice %s (downloaded on first use)", self.voice_name)
        # Pinned to the voices repository as it was checked for this release
        model = hf_hub_download("rhasspy/piper-voices", base, revision=PIPER_VOICES_REVISION)
        hf_hub_download("rhasspy/piper-voices", base + ".json", revision=PIPER_VOICES_REVISION)
        return PiperVoice.load(model)

    def _run(self, text: str, out: Path) -> float:
        import av

        if self._voice is None:
            self._voice = self._load()
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "reply.wav"
            with wave.open(str(wav_path), "wb") as w:
                self._voice.synthesize_wav(text, w)
            with wave.open(str(wav_path), "rb") as w:
                seconds = w.getnframes() / float(w.getframerate())
            # Opus in Ogg is what chat apps send as voice messages.
            src = av.open(str(wav_path))
            dst = av.open(str(out), "w", format="ogg")
            stream = dst.add_stream("libopus", rate=48000)
            stream.bit_rate = 32000
            stream.layout = "mono"
            resampler = av.AudioResampler(format="s16", layout="mono", rate=48000)
            for frame in src.decode(audio=0):
                for f in resampler.resample(frame):
                    for packet in stream.encode(f):
                        dst.mux(packet)
            for f in resampler.resample(None) or []:
                for packet in stream.encode(f):
                    dst.mux(packet)
            for packet in stream.encode(None):
                dst.mux(packet)
            dst.close()
            src.close()
        return seconds

    async def speak(self, text: str, out: Path) -> float:
        """Write ``text`` as an Ogg Opus voice message to ``out``. Returns its length in seconds."""
        async with self._lock:
            try:
                return await asyncio.to_thread(self._run, text, out)
            finally:
                self._last_used = time.monotonic()

    def unload_if_idle(self) -> None:
        if self._voice is not None and not self._lock.locked() and time.monotonic() - self._last_used > self.idle_seconds:
            log.info("unloading voice after %d idle minutes", self.idle_seconds // 60)
            self._voice = None
