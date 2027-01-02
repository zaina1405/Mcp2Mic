"""Virtual mics: places to play Audio so that other apps hear it as a microphone.

A virtual mic is a cable with two ends. We play into one end, and apps such as
Discord record from the other. The names confuse everyone: on Windows we play into
"CABLE Input", and the app selects "CABLE Output" as its microphone.
"""

import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable
from itertools import chain
from typing import Protocol

from .audio import Audio
from .errors import Mcp2MicError

BLOCK_SECONDS = 0.05  # How often playback checks whether it should stop.


class Mic(Protocol):
    app_device: str
    """The microphone name to pick in Discord, Zoom, and so on."""

    def play(self, audio: Audio, stopped: Callable[[], bool]) -> bool:
        """Play until the end or until `stopped()`. Return True if it reached the end."""
        ...

    def play_stream(
        self, audios: Iterable[Audio], stopped: Callable[[], bool]
    ) -> bool:
        """Play audio chunks until the end or until `stopped()`."""
        ...


def _blocks(audio: Audio):
    size = max(1, int(audio.rate * BLOCK_SECONDS))
    for start in range(0, len(audio.samples), size):
        yield audio.samples[start : start + size]


class CableMic:
    """An installed virtual cable: VB-CABLE on Windows, BlackHole on macOS."""

    def __init__(self, device_index: int, device_name: str, app_device: str):
        self._index = device_index
        self.device_name = device_name
        self.app_device = app_device

    def play(self, audio: Audio, stopped: Callable[[], bool]) -> bool:
        return self.play_stream(iter([audio]), stopped)

    def play_stream(
        self, audios: Iterable[Audio], stopped: Callable[[], bool]
    ) -> bool:
        import sounddevice as sd

        try:
            return self._play_stream(audios, stopped)
        except sd.PortAudioError as error:
            raise Mcp2MicError(f"Could not play into {self.device_name!r}: {error}") from error

    def _play_stream(
        self, audios: Iterable[Audio], stopped: Callable[[], bool]
    ) -> bool:
        import sounddevice as sd
        iterator = iter(audios)
        try:
            first = next(iterator)
        except StopIteration:
            return True
        info = sd.query_devices(self._index)
        channels = min(2, info["max_output_channels"])
        is_wasapi = sd.query_hostapis(info["hostapi"])["name"] == "Windows WASAPI"
        with sd.OutputStream(
            device=self._index,
            samplerate=first.rate,
            channels=channels,
            dtype="int16",
            # WASAPI rejects any sample rate but the device's own unless told to convert.
            extra_settings=sd.WasapiSettings(auto_convert=True) if is_wasapi else None,
        ) as stream:
            for audio in chain((first,), iterator):
                for block in _blocks(audio):
                    if stopped():
                        stream.abort()
                        return False
                    stream.write(block.repeat(channels).reshape(-1, channels))
        return True


def find_cable(name: str, app_device: str | None = None) -> CableMic | None:
    """Find an output device whose name contains `name`, preferring WASAPI on Windows."""
    import sounddevice as sd

    matches = [
        (index, device)
        for index, device in enumerate(sd.query_devices())
        if name.lower() in device["name"].lower() and device["max_output_channels"] > 0
    ]
    if not matches:
        return None
    # Windows lists a device once per audio API. WASAPI is the modern one, and
    # the only one of the common ones that doesn't cut names off at 31 characters.
    index, device = max(
        matches,
        key=lambda match: sd.query_hostapis(match[1]["hostapi"])["name"] == "Windows WASAPI",
    )
    return CableMic(index, device["name"], app_device or device["name"])


def _output_names() -> str:
    import sounddevice as sd

    names = {d["name"] for d in sd.query_devices() if d["max_output_channels"] > 0}
    return ", ".join(sorted(names)) or "none"


class PulseMic:
    """A virtual mic we create ourselves. Works on PulseAudio and PipeWire."""

    SINK = "mcp2mic_sink"
    SOURCE = "mcp2mic"
    app_device = "Mcp2Mic"

    def __init__(self):
        for tool in ("pactl", "pacat"):
            if not shutil.which(tool):
                raise Mcp2MicError(
                    f"{tool} is not installed. On Debian or Ubuntu: sudo apt install"
                    " pulseaudio-utils"
                )
        self._create_missing()

    def _create_missing(self) -> None:
        if not self._exists("sinks", self.SINK):
            self._pactl(
                "load-module",
                "module-null-sink",
                f"sink_name={self.SINK}",
                "sink_properties=device.description=Mcp2Mic-Input",
            )
        # Apps often hide a sink's monitor from their microphone list, so wrap it
        # in a source that looks like a real microphone.
        if not self._exists("sources", self.SOURCE):
            self._pactl(
                "load-module",
                "module-remap-source",
                f"master={self.SINK}.monitor",
                f"source_name={self.SOURCE}",
                f"source_properties=device.description={self.app_device}",
            )

    @staticmethod
    def _pactl(*args: str) -> str:
        result = subprocess.run(
            ["pactl", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10
        )
        if result.returncode != 0:
            raise Mcp2MicError(f"pactl {args[0]} failed: {result.stderr.strip()}")
        return result.stdout

    def _exists(self, kind: str, name: str) -> bool:
        lines = self._pactl("list", "short", kind).splitlines()
        return any(line.split("\t")[1] == name for line in lines)

    def play(self, audio: Audio, stopped: Callable[[], bool]) -> bool:
        return self.play_stream(iter([audio]), stopped)

    def play_stream(
        self, audios: Iterable[Audio], stopped: Callable[[], bool]
    ) -> bool:
        # The devices vanish if the audio server restarts while we are running.
        self._create_missing()
        iterator = iter(audios)
        try:
            first = next(iterator)
        except StopIteration:
            return True
        player = subprocess.Popen(
            [
                "pacat",
                "--playback",
                f"--device={self.SINK}",
                # Without this, PipeWire plays into the default output if the sink is missing.
                "--property=node.dont-fallback=true",
                "--format=s16le",
                f"--rate={first.rate}",
                "--channels=1",
                "--latency-msec=100",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            for audio in chain((first,), iterator):
                for block in _blocks(audio):
                    if stopped():
                        player.kill()
                        return False
                    player.stdin.write(block.tobytes())
                    player.stdin.flush()
        except BrokenPipeError:
            pass  # pacat quit early. Its exit code and stderr below say why.
        finally:
            _, errors = player.communicate()
        if player.returncode != 0:
            raise Mcp2MicError(f"pacat failed: {errors.decode(errors='replace').strip()}")
        return True


def open_mic(device: str | None = None) -> Mic:
    """Find or create the virtual mic. `device` picks an output device by name instead.

    There is deliberately no fallback to the default output: an agent that talks
    out of your speakers when you expected a mic is worse than an error.
    """
    if device:
        if mic := find_cable(device):
            return mic
        raise Mcp2MicError(f"No output device has {device!r} in its name. Found: {_output_names()}")
    if sys.platform == "win32":
        # VB-CABLE's setup names the device "CABLE Input", but Windows can also call it
        # "Speakers (VB-Audio Virtual Cable)", so fall back to the driver's name.
        for name in ("CABLE Input", "VB-Audio Virtual Cable"):
            if mic := find_cable(name, "CABLE Output (VB-Audio Virtual Cable)"):
                return mic
        raise Mcp2MicError(
            "VB-CABLE was not found. Install it from https://vb-audio.com/Cable/ (run the"
            f" setup as administrator, then reboot). Output devices found: {_output_names()}"
        )
    if sys.platform == "darwin":
        if mic := find_cable("BlackHole"):
            return mic
        raise Mcp2MicError("BlackHole was not found. Install it with: brew install blackhole-2ch")
    return PulseMic()
