"""Speech to text for voice messages, on this computer, with faster-whisper.

faster-whisper is an optional extra (``wrong-number[voice]``). The model is
loaded on the first voice message and unloaded again when voice messages stop
for a while, so it only uses memory while you're using it.
"""

from __future__ import annotations

import asyncio
import logging
import time

from .render import voice_install_command

log = logging.getLogger(__name__)


# Hugging Face commits checked when this release was made (Systran/faster-whisper-<name>)
PINNED_MODELS = {"small.en": "d1d751a5f8271d482d14ca55d9e2deeebbae577f"}

class VoiceUnavailable(RuntimeError):
    pass


class Transcriber:
    def __init__(self, model: str = "small.en", language: str = "en", idle_minutes: int = 10):
        self.model_name = model
        self.language = language or None
        self.idle_seconds = idle_minutes * 60
        self._model = None
        self._lock = asyncio.Lock()
        self._last_used = 0.0

    @staticmethod
    def available() -> bool:
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            return False
        return True

    def _load(self):
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            raise VoiceUnavailable(
                f"voice messages need the voice extra. Reinstall with: {voice_install_command()}"
            ) from None
        log.info("loading speech model %s (downloaded on first use)", self.model_name)
        # The default model is pinned to a known revision, so a changed upload can't swap it
        revision = PINNED_MODELS.get(self.model_name)
        return WhisperModel(self.model_name, device="cpu", compute_type="int8", revision=revision)

    def _run(self, path: str) -> str:
        if self._model is None:
            self._model = self._load()
        segments, _info = self._model.transcribe(path, language=self.language, vad_filter=True, beam_size=5)
        return " ".join(seg.text.strip() for seg in segments).strip()

    async def transcribe(self, path: str) -> str:
        async with self._lock:
            self._last_used = time.monotonic()
            try:
                return await asyncio.to_thread(self._run, path)
            finally:
                self._last_used = time.monotonic()

    def unload_if_idle(self) -> None:
        if self._model is not None and not self._lock.locked() and time.monotonic() - self._last_used > self.idle_seconds:
            log.info("unloading speech model after %d idle minutes", self.idle_seconds // 60)
            self._model = None
