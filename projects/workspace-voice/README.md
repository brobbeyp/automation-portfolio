# Workspace Voice

I plan software by talking. Workspace Voice lets me click one button, describe what I want to an AI coding agent, and hear its reply in a voice I chose. What I say shapes the written plan, and I review that plan before any build starts.

**Demo** (under 3 minutes, uncut). I describe a small feature out loud, the agent asks two questions, and I answer by voice. It writes a plan for me to review before anything is built. Response times are real, and I designed the agent's voice in ElevenLabs.

https://github.com/user-attachments/assets/336ce9e2-b950-473b-9f31-12c49906a7ff

If the player doesn't load, [open the video file](docs/demo.mp4).

<img src="docs/window.png" alt="The Workspace Voice window during a sample conversation with a coding agent" width="640">

*Sample conversation.*

> **Work in progress.** I use this on my own Windows 11 computer. It has automated tests, and AI agents have reviewed its security, but no outside expert has, and it isn't a finished product.

## Why I built it

I like talking with AI, but the voice modes in the desktop apps usually weren't enough for me. I started with a simple way to use my own ElevenLabs voices in a voice chat with one assistant.

Then I began running several coding agents at once in Herdr, a desktop app that shows each agent in its own terminal pane. The app grew into a voice layer for that setup. I pick an agent, talk to it, and hear its answer read back. Saying everything at once is much faster for me than typing it, and the agent gets more context to plan from.

## What it does

- **Talk to an agent.** Click the microphone on an agent's pane, speak, and click Send. Your words are typed into that agent.
- **Hear replies.** The agent's answer is read aloud in the ElevenLabs voice you choose, skipping code, tables and links.
- **Switch agents.** One agent is active at a time. Click another agent's speaker button to switch—if a live call is running, it stops automatically, and a separate End call button stays beside the speaker icon while a call is active.
- **Just chat.** Have a live voice conversation with an assistant, interrupt it, and replay answers. You can talk for up to five minutes at a time. It remembers short facts between calls, in a text file you can edit.

It works with Claude Code, Antigravity CLI, Codex CLI and Gemini CLI.

## How it works

![Diagram: planning software by voice, as a loop. I speak, OpenAI turns the recording into text, the text is typed into the agent I chose, the agent replies, ElevenLabs reads the reply aloud, and I answer or review the written plan.](../../docs/assets/workspace-voice-flow.svg)

The diagram shows talking to a coding agent. Live chat works differently: it uses OpenAI's Realtime API to listen and answer, and ElevenLabs to speak. The app is Python, with a small web page as its window.

| Part | Files |
|---|---|
| Live calls, turns and replies | `voice.py` |
| Microphone and speakers | `audio.py` |
| ElevenLabs speech | `speech.py` |
| Shared web helpers | `net.py` |
| Talking to an agent | `talk.py` |
| Hearing an agent | `agent_voice.py`, `herdr/speak.ps1` |
| Memory between calls | `memory.py` |
| App logic, separate from the window | `engine.py` |
| Window | `window.py`, `web/`, and `classic.py` as a fallback |
| Buttons in Herdr | `herdr/voice-pane/` |

The [guide](docs/guide.md) covers every behavior in detail.

## Safety choices

- **No approvals by voice.** This is deliberate. When an agent is waiting for permission, nothing is typed. I read the request and answer it myself.
- **No commands by voice.** Marks that agents read as commands, such as `/` and `!`, are removed from the start of a message.
- **The microphone has limits.** When talking to an agent, it is on only between two clicks, and turns off after five minutes without sending.
- **Keys are encrypted** for your Windows account and never shown again in the window.
- **Your words are not logged.** Logs hold error types and code locations, not conversations.
- **Programs under my Windows account are trusted.** Other programs running under the same account, including the coding agents, could press the app's buttons, edit its memory file or read the saved keys. Windows encryption protects the keys from other accounts, not from programs in this one. The app doesn't protect against any of that.

**What leaves the computer:** recordings and saved memories go to OpenAI, and text to be spoken goes to ElevenLabs. The app blocks some common kinds of secrets from being saved to memory, but it can't catch them all.

## How it was built

I directed AI coding agents, and they wrote the code. I decided what to build, set the limits, tested features by hand, and approved each merge.

For the larger features, one agent built from a written spec, a separate agent checked the work, and the findings were fixed before the tests ran again. Two examples of what that caught:

- A key test could have said a key worked when it didn't. A second agent found this in the spec, before any code was written.
- A background run started by the chosen agent would have been read aloud too. The checker suspected it, a live test confirmed it, and it was fixed.

The window's design follows UI guidance I adapted from [Impeccable](https://github.com/pbakaus/impeccable) by Paul Bakaus.

## Setup

You need Windows, Python 3.13 (older versions are untested), and [OpenAI](https://platform.openai.com/) and [ElevenLabs](https://elevenlabs.io/) API keys. **Both services charge for use.**

In PowerShell, from this folder:

```powershell
py -m venv "$env:LOCALAPPDATA\WorkspaceVoice\venv"
& "$env:LOCALAPPDATA\WorkspaceVoice\venv\Scripts\python.exe" -m pip install -r requirements.txt
```

`requirements.txt` pins exact versions with file hashes, so pip refuses a file that has been altered.

Then double-click **Open Workspace Voice.cmd**. The first time, it asks for your keys, a voice, a microphone and speakers. To try changes without touching your everyday settings, memories or log, open **Open Workspace Voice Lab.cmd** instead—it runs as a separate copy that can stay open beside the normal app.

Voice chat works on its own. Talking to agents also needs Herdr and the pieces in [`herdr/`](herdr/README.md), which take some manual setup.

## Tests

```powershell
$python = "$env:LOCALAPPDATA\WorkspaceVoice\venv\Scripts\python.exe"
& $python -m pip install playwright
& $python -m playwright install chromium
& $python -B -m unittest
```

The tests use stand-ins for OpenAI and ElevenLabs, so they need no keys and cost nothing.

## Known limits

- Windows only, and tested on one computer.
- One agent at a time.
- Unplugging and reconnecting a microphone during a live call has only been tried once, with one microphone. Switching to a different one has only been tested in simulation.
- The Herdr buttons have no automated tests of their own.

## License

[MIT](LICENSE), except `herdr/voice-pane/`, which is based on Herdr's code and uses the [Apache License 2.0](herdr/voice-pane/LICENSE).
