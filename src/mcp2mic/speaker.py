"""Ties an engine to a mic, one utterance at a time."""

import threading
from collections.abc import Callable, Iterable

import numpy as np

from .audio import Audio
from .engines import Engine
from .errors import Mcp2MicError
from .mics import Mic

MAX_CHARACTERS = 2000


class Speaker:
    def __init__(self, engine: Engine, open_mic: Callable[[], Mic], voice: str | None = None):
        self.engine = engine
        self._open_mic = open_mic
        self._voice = voice
        self._mic: Mic | None = None
        self._mic_lock = threading.Lock()
        self._turn = threading.Lock()
        # stop() bumps this. Anything that started under an older number gives up,
        # which cancels the current utterance and every one still waiting its turn.
        self._generation = 0

    def mic(self) -> Mic:
        """Open the mic on first use, so that a missing driver doesn't stop the server."""
        with self._mic_lock:
            if self._mic is None:
                self._mic = self._open_mic()
            return self._mic

    def say(self, text: str, voice: str | None = None) -> bool:
        """Speak and wait. Return False if stop() cut it short."""
        if not text.strip():
            raise Mcp2MicError("There is no text to speak.")
        if len(text) > MAX_CHARACTERS:
            raise Mcp2MicError(
                f"The text has {len(text)} characters and the limit is {MAX_CHARACTERS}."
                " Split it into several calls."
            )
        generation = self._generation

        def stopped() -> bool:
            return generation != self._generation

        with self._turn:
            if stopped():
                return False
            mic = self.mic()
            stream_synthesize = getattr(self.engine, "stream_synthesize", None)
            if stream_synthesize is None:
                return mic.play(
                    self.engine.synthesize(text, voice or self._voice), stopped
                )
            audios = stream_synthesize(text, voice or self._voice)
            play_stream = getattr(mic, "play_stream", None)
            if play_stream is not None:
                return play_stream(audios, stopped)
            return mic.play(_join(audios), stopped)

    def stop(self) -> None:
        self._generation += 1


def _join(audios: Iterable[Audio]) -> Audio:
    iterator = iter(audios)
    try:
        first = next(iterator)
    except StopIteration:
        raise Mcp2MicError("The speech engine produced no audio.") from None
    samples = [first.samples]
    samples.extend(audio.samples for audio in iterator)
    return Audio(np.concatenate(samples), first.rate)
