"""Text-to-speech engines: text in, Audio out.

To add an engine, write a class with `synthesize` and `voices`, then add it to ENGINES.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Protocol

import numpy as np

from .audio import Audio, read_wav
from .errors import Mcp2MicError


class Engine(Protocol):
    def synthesize(self, text: str, voice: str | None) -> Audio: ...

    def voices(self) -> list[str]: ...


def _run(command: list[str], env: dict[str, str] | None = None) -> str:
    # stdin must not be inherited: under MCP it carries the protocol, and a child
    # process that holds it can swallow messages or hang the server.
    result = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, **(env or {})},
        timeout=120,
    )
    if result.returncode != 0:
        raise Mcp2MicError(f"{command[0]} failed: {result.stderr.strip()}")
    return result.stdout


class _CommandEngine:
    """Base for engines that turn a text file into a WAV file with a command."""

    def synthesize(self, text: str, voice: str | None) -> Audio:
        # The text travels in a file, never on the command line, so nothing an
        # agent says can be read as an option or as shell code.
        with tempfile.TemporaryDirectory(prefix="mcp2mic-") as folder:
            source, target = Path(folder, "speech.txt"), Path(folder, "speech.wav")
            source.write_text(text, encoding="utf-8")
            self._render(source, target, voice)
            return read_wav(target)

    def stream_synthesize(self, text: str, voice: str | None) -> Iterator[Audio]:
        """Render the first word first, then the rest, so playback can start early."""
        match = re.match(r"^(.{20,}?[,.!?;:])\s+(.+)$", text, re.DOTALL)
        first, rest = match.groups() if match else (text, "")
        if not rest:
            yield from self._stream_chunk(first, voice)
            return
        with ThreadPoolExecutor(1) as pool:
            later = pool.submit(lambda: list(self._stream_chunk(rest, voice)))
            yield from self._stream_chunk(first, voice)
            yield from later.result()

    def _stream_chunk(self, text: str, voice: str | None) -> Iterator[Audio]:
        with tempfile.TemporaryDirectory(prefix="mcp2mic-") as folder:
            source, target = Path(folder, "speech.txt"), Path(folder, "speech.wav")
            source.write_text(text, encoding="utf-8")
            self._render(source, target, voice)
            yield read_wav(target)

    def _render(self, source: Path, target: Path, voice: str | None) -> None:
        raise NotImplementedError


class WindowsEngine(_CommandEngine):
    """The voices built into Windows, through .NET's System.Speech."""

    _SETUP = (
        "$ErrorActionPreference = 'Stop';"
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8;"
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
    )

    def _powershell(self, script: str, env: dict[str, str] | None = None) -> str:
        # powershell.exe (5.1) ships with Windows. PowerShell 7 has no System.Speech.
        return _run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", self._SETUP + script],
            env,
        )

    def _render(self, source: Path, target: Path, voice: str | None) -> None:
        self._powershell(
            "if ($env:MCP2MIC_PS_VOICE) { $s.SelectVoice($env:MCP2MIC_PS_VOICE) };"
            "$s.SetOutputToWaveFile($env:MCP2MIC_PS_TARGET);"
            "$s.Speak([IO.File]::ReadAllText($env:MCP2MIC_PS_SOURCE));"
            "$s.Dispose()",
            {
                "MCP2MIC_PS_VOICE": voice or "",
                "MCP2MIC_PS_SOURCE": str(source),
                "MCP2MIC_PS_TARGET": str(target),
            },
        )

    def voices(self) -> list[str]:
        return self._powershell(
            "$s.GetInstalledVoices() | Where-Object Enabled | ForEach-Object VoiceInfo"
            " | ForEach-Object Name"
        ).splitlines()

class SapiEngine(WindowsEngine):
    """Windows voices in-process. voices() is inherited."""

    def synthesize(self, text: str, voice: str | None) -> Audio:
        import pythoncom

        pythoncom.CoInitialize()  # each worker thread needs this
        try:
            return self._speak(text, voice)
        finally:
            pythoncom.CoUninitialize()

    def _stream_chunk(self, text: str, voice: str | None) -> Iterator[Audio]:
        yield self.synthesize(text, voice)

    def _speak(self, text: str, voice: str | None) -> Audio:
        from win32com.client import Dispatch

        speaker = Dispatch("SAPI.SpVoice")
        stream = Dispatch("SAPI.SpMemoryStream")
        stream.Format.Type = 22  # 22.05 kHz, 16-bit mono
        speaker.AllowAudioOutputFormatChangesOnNextSet = False
        speaker.AudioOutputStream = stream
        if voice:
            tokens = speaker.GetVoices()
            for i in range(tokens.Count):
                token = tokens.Item(i)
                if token.GetDescription().startswith(voice):
                    speaker.Voice = token
                    break
            else:
                raise Mcp2MicError(f"Unknown voice {voice!r}")
        speaker.Speak(text, 16)  # plain text, never XML
        samples = np.frombuffer(bytes(stream.GetData()), dtype=np.int16)
        return Audio(samples, 22050)

class MacEngine(_CommandEngine):
    """The voices built into macOS, through `say`."""

    def _render(self, source: Path, target: Path, voice: str | None) -> None:
        command = ["say", "-f", str(source), "-o", str(target), "--data-format=LEI16@22050"]
        if voice:
            command += ["-v", voice]
        _run(command)

    def voices(self) -> list[str]:
        # Lines look like "Bad News            en_US    # Hello! ..."
        lines = _run(["say", "-v", "?"]).splitlines()
        return [m[1] for line in lines if (m := re.match(r"(.+?)\s+\w+\s+#", line))]


class EspeakEngine(_CommandEngine):
    """eSpeak NG, the usual choice on Linux. Robotic, but tiny and offline."""

    def _command(self) -> str:
        command = shutil.which("espeak-ng")
        if not command:
            raise Mcp2MicError(
                "espeak-ng is not installed. On Debian or Ubuntu: sudo apt install espeak-ng"
            )
        return command

    def _render(self, source: Path, target: Path, voice: str | None) -> None:
        command = [self._command(), "-b", "1", "-f", str(source), "-w", str(target)]
        if voice:
            command += ["-v", voice]
        _run(command)

    def voices(self) -> list[str]:
        # Columns: Pty Language Age/Gender VoiceName File Other. -v takes the language.
        lines = _run([self._command(), "--voices"]).splitlines()[1:]
        return [line.split()[1] for line in lines]


def _system_engine() -> Engine:
    if sys.platform == "win32":
        return SapiEngine()
    if sys.platform == "darwin":
        return MacEngine()
    return EspeakEngine()


ENGINES: dict[str, Callable[[], Engine]] = {
    "system": _system_engine,
}


def create_engine(name: str) -> Engine:
    if name not in ENGINES:
        raise Mcp2MicError(f"Unknown engine {name!r}. Available: {', '.join(ENGINES)}")
    return ENGINES[name]()
