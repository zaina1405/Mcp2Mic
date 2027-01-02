# Mcp2Mic

**Give your AI agent a microphone.** Mcp2Mic is a small [MCP](https://modelcontextprotocol.io)
server that lets agents such as Claude speak into a virtual mic, so they can talk in Discord,
Zoom, a game, or anything else that takes a microphone.

```text
agent ──MCP──▶ mcp2mic ──text to speech──▶ virtual mic ──▶ Discord, Zoom, OBS, ...
```

It is early, it is small enough to read in one sitting, and [help is welcome](CONTRIBUTING.md).

## Set it up

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and a virtual mic:

| System | Virtual mic | Microphone to select in your call app |
| --- | --- | --- |
| Windows | Install [VB-CABLE](https://vb-audio.com/Cable/) as administrator, then reboot | `CABLE Output` |
| macOS | `brew install blackhole-2ch` | `BlackHole 2ch` |
| Linux | `sudo apt install espeak-ng pulseaudio-utils libportaudio2` (Mcp2Mic makes the mic itself) | `Mcp2Mic` |

Check that it works:

```sh
uvx --from git+https://github.com/dangtuanminh08/Mcp2Mic mcp2mic doctor
```

Then add it to your agent. For Claude Code:

```sh
claude mcp add mcp2mic -- uvx --from git+https://github.com/dangtuanminh08/Mcp2Mic mcp2mic
```

For Claude Desktop, Cursor, and other apps that use a JSON config:

```json
{
  "mcpServers": {
    "mcp2mic": {
      "command": "uvx",
      "args": [
        "--no-cache",
        "--from",
        "git+https://github.com/dangtuanminh08/Mcp2Mic",
        "mcp2mic"
      ]
    }
  },
```

Pick the microphone from the table in your call app, and ask your agent to say hello.

**In Discord**, set the microphone under User Settings > Voice & Video. If words get cut off,
turn off noise suppression and automatic input sensitivity, because both can mistake a
synthetic voice for noise.

## What the agent can do

| Tool | What it does |
| --- | --- |
| `speak` | Says some text, and returns once it has been spoken |
| `stop_speaking` | Goes quiet now, and drops anything still waiting |
| `list_voices` | Lists the voices that `speak` accepts |
| `mic_status` | Checks the mic, and names the one to select in the call app |

You can also try it without an agent: `mcp2mic say "hello"`.

## Settings

Set these as environment variables.

| Variable | Meaning |
| --- | --- |
| `MCP2MIC_VOICE` | The default voice. `mcp2mic voices` lists them |
| `MCP2MIC_DEVICE` | Play into another output device: any part of its name |
| `MCP2MIC_ENGINE` | The speech engine. Only `system` exists so far |

## What works

CI runs the whole path on Linux, on Windows with VB-CABLE, and on macOS with BlackHole: it asks
the server to speak, and records the virtual mic to check that the words arrive. Nobody has
reported on a live call yet, so [tell us how yours went](https://github.com/zaina1405/Mcp2Mic/issues).

The agent can speak but not listen yet. If you need a full two-way voice runtime now, look at
[audio-use](https://github.com/audio-use/audio-use). Mcp2Mic aims to stay the small, simple one.

## Use it kindly

- Make sure people know that mcp to mic is being used .
- Many apps forbid automating your account so use responsibly.
  Mcp2Mic only provides a microphone and never touches your account. Join the call yourself,
  and don't let an agent run the account for you.

## License

[Apache 2.0](LICENSE)
