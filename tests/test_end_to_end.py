"""Talks to the server over real MCP and records the virtual mic, as Discord would."""

import asyncio
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

import numpy as np
import pytest
from mcp import Client, StdioServerParameters

from mcp2mic.audio import Audio
from mcp2mic.errors import Mcp2MicError
from mcp2mic.mics import PulseMic, open_mic

SERVER = StdioServerParameters(command=sys.executable, args=["-m", "mcp2mic"], env=dict(os.environ))


RATE = 48000


def mic_is_ready() -> bool:
    try:
        open_mic()
    except Mcp2MicError:
        return False
    return True


# Skipping suits a contributor's laptop. CI sets this so that a broken setup can't pass.
needs_mic = pytest.mark.skipif(
    "MCP2MIC_TEST_AUDIO" not in os.environ and not mic_is_ready(),
    reason="no virtual mic on this computer",
)


@contextmanager
def recording(device: str):
    """Record from a microphone, as a call app would. Yields a list of sample blocks."""
    blocks = []
    if sys.platform == "linux":
        # PortAudio can't see PulseAudio sources by name, so use Pulse's own recorder.
        command = ["parec", "--device=mcp2mic", "--format=s16le", f"--rate={RATE}", "--channels=1"]
        # By default parec holds audio back in large chunks, and loses the last one when it stops.
        command.append("--latency-msec=50")
        # Record to a file, because a pipe that nobody reads fills up in under a second.
        with tempfile.TemporaryFile() as file:
            recorder = subprocess.Popen(command, stdout=file)
            try:
                yield blocks
            finally:
                recorder.terminate()
                recorder.wait()
                file.seek(0)
                blocks.append(np.frombuffer(file.read(), dtype="<i2"))
    else:
        import sounddevice as sd

        # Names cut off at 31 characters still match, and any audio API will do.
        index = next(
            i
            for i, d in enumerate(sd.query_devices())
            if d["max_input_channels"] > 0 and d["name"][:31] == device[:31]
        )
        with sd.InputStream(
            device=index,
            samplerate=RATE,
            channels=1,
            dtype="int16",
            callback=lambda data, *_: blocks.append(data[:, 0].copy()),
        ):
            yield blocks


def test_tools_are_listed():
    async def run():
        async with Client(SERVER) as client:
            return {tool.name for tool in (await client.list_tools()).tools}

    assert asyncio.run(run()) == {"speak", "stop_speaking", "list_voices", "mic_status"}


@needs_mic
def test_speech_reaches_the_microphone():
    async def run():
        async with Client(SERVER) as client:
            status = await client.call_tool("mic_status", {})
            device = status.content[0].text.split("microphone: ")[1]
            with recording(device) as blocks:
                await asyncio.sleep(0.5)
                result = await client.call_tool("speak", {"text": "Hello, can everyone hear me?"})
                await asyncio.sleep(0.5)
            return result, np.concatenate(blocks)

    result, heard = asyncio.run(run())
    assert result.content[0].text == "Spoken."
    seconds_of_sound = (np.abs(heard) > 1000).sum() / RATE
    assert seconds_of_sound > 0.1


@needs_mic
def test_stop_reaches_the_server_during_speech():
    async def run():
        async with Client(SERVER) as client:
            text = "one two three " * 15
            speech = asyncio.create_task(client.call_tool("speak", {"text": text}))
            await asyncio.sleep(3)
            await client.call_tool("stop_speaking", {})
            return await speech

    assert asyncio.run(run()).content[0].text == "Stopped before the end."


@needs_mic
def test_playback_stops_quickly():
    # Plays silence rather than speech, because making speech takes a while on a slow computer.
    audio = Audio(np.zeros(RATE * 20, dtype=np.int16), RATE)
    began = time.monotonic()
    finished = open_mic().play(audio, lambda: time.monotonic() - began > 1)
    assert not finished
    assert time.monotonic() - began < 3


def remove_pulse_mic():
    """Unload the virtual mic, which is what a restart of the audio server does to it."""
    modules = PulseMic._pactl("list", "short", "modules").splitlines()
    for module in reversed(modules):  # The source goes before the sink it depends on.
        if PulseMic.SINK in module:
            PulseMic._pactl("unload-module", module.split("\t")[0])


linux_only = pytest.mark.skipif(sys.platform != "linux", reason="only Linux creates its own mic")


@linux_only
@needs_mic
def test_mic_comes_back_after_the_audio_server_loses_it():
    async def run():
        async with Client(SERVER) as client:
            await client.call_tool("mic_status", {})  # The server now holds an open mic.
            remove_pulse_mic()
            result = await client.call_tool("speak", {"text": "Can you still hear me?"})
            with recording("Mcp2Mic") as blocks:
                await asyncio.sleep(0.5)
                await client.call_tool("speak", {"text": "Can you still hear me?"})
                await asyncio.sleep(0.5)
            return result, np.concatenate(blocks)

    result, heard = asyncio.run(run())
    assert result.content[0].text == "Spoken."
    assert (np.abs(heard) > 1000).sum() / RATE > 0.1


@linux_only
@needs_mic
def test_missing_sink_is_an_error_and_not_the_speakers(monkeypatch):
    mic = PulseMic()
    remove_pulse_mic()
    monkeypatch.setattr(mic, "_create_missing", lambda: None)
    silence = Audio(np.zeros(4800, dtype=np.int16), RATE)
    with pytest.raises(Mcp2MicError, match="pacat failed"):
        mic.play(silence, lambda: False)
