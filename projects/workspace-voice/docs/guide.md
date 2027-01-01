# How Workspace Voice behaves

The details behind the [README](../README.md): keys, the window, memory, and working with agents in Herdr.

## Configuration

The app needs an OpenAI key and an ElevenLabs key. Enter them under Settings, or set them as Windows environment variables:

```batch
setx OPENAI_API_KEY your_openai_api_key_here
setx ELEVEN_LABS_API_KEY your_elevenlabs_api_key_here
```

Then open the app again. While a key is missing, the app opens on a short setup: enter and test the keys, then choose a voice, a microphone and speakers. Which key is used, for each one:

- After you click **Save**, a key saved in Settings is used. If none is saved, the Windows one is used.
- Before the first save, the Windows key still wins over a saved one, so an old saved key can't suddenly take over.
- Key fields start empty, because saved keys are never shown. Leave a field empty to keep the key in use, type to replace it, or click **Remove saved key** and then **Save** to go back to the Windows one. A Windows key is never copied into the settings file.

The line under each field says which is in use. Each **Test** button checks one key, as it would be after saving, without saving it. For OpenAI it lists the models and for ElevenLabs your voices, both free. An ElevenLabs key without the Voices (Read) permission fails this test even if it can speak.

The voice is not read from the environment. Choose it from the Voice list: it is saved right away and applies from the next reply, even during a call. The list needs an ElevenLabs key with the Voices (Read) permission. Click Refresh after changing the voices in your account.

If the list is unavailable, or a voice is not in it, open Settings, click **Use a voice ID instead**, paste the ID and click **Save**. The default is George, one of ElevenLabs' stock voices.

**Preview** in Settings plays the sample ElevenLabs keeps for the voice, on the speakers selected there. No speech is generated. It is unavailable during a call, a reading or a recording.

**Details**, at the bottom of the window, shows the conversation model, speech model, microphone and speakers in use. Change the devices under Settings; they apply to the next call. To use another conversation model, set `WORKSPACE_VOICE_OPENAI_MODEL` before opening the app.

### The window

The window shows what the app is doing, one main button (**Start call**, **End call** or **Send**), and the conversation: what you said, the assistant's replies and the agent's. The last 200 entries are kept until the app closes and are never written to disk. **Clear** empties them. **Esc** is Interrupt.

**Hide conversation** takes the text out of the window, for when you share your screen, and remembers that choice in `%LOCALAPPDATA%\WorkspaceVoice\window.json`. Nothing is lost: **Show conversation** brings it back.

The window is drawn with the files in `web/` in Windows' WebView2, and nothing is served or loaded from the internet by it. If pywebview or WebView2 is missing, or with `python app.py --classic`, the older tkinter window opens instead. It is a fallback and gets no new features.

### Live calls

You can talk for up to five minutes at a time; the call waits for what you said instead of dropping it.

### Memory between calls
The assistant keeps short, dated facts between calls: lasting goals, preferences, decisions, people and projects it hears about, plus anything you ask it to remember. Say "forget that" or "that's changed" to update them. A notice under **Details** shows what was saved, updated or forgotten; warnings and failures also show outside it.

- Click **Open memory** to read, edit or delete entries in Notepad. They are plain text, one fact per line, in `%LOCALAPPDATA%\WorkspaceVoice\memories.md`. Your edits apply from the next call. If you edit during a call, save promptly and reopen the file before editing again, because Notepad can overwrite what the assistant saved while it was open.
- Only one Workspace Voice window can be open. Opening it again brings the first window forward.
- Memory holds 8,000 characters and warns from 80%. When it is full, new facts are refused and nothing is removed for you.
- The saved facts are sent to OpenAI at the start of every call. Keep passwords, keys and card, bank or ID numbers out of the file. The app refuses to save some common kinds, but it cannot catch them all.

### Hearing one Herdr agent
Click the speaker button on a Claude Code, Antigravity CLI, Codex CLI or Gemini CLI pane in Herdr to have that agent's replies read aloud in your chosen voice. This opens the app if needed. Click it again to turn it off, or click another agent's button to switch. The window shows which agent is on.

- Only one agent is read at a time, and it always starts off: closing the app turns it off, and so does the agent ending.
- Reading a reply uses only ElevenLabs, not OpenAI or the microphone (talking to the agent, below, uses both). The text of each reply is sent to ElevenLabs.
- Code blocks, tables and web addresses are skipped. Long replies are read in full, as in calls; click Interrupt to stop.
- Replies that arrive during a call wait until it ends. Only the newest waiting reply is read.
- **Interrupt** stops a reading and **Replay reply** repeats the last one.
- While an agent is on, its pane also has **Start call**, **Interrupt** and **Replay reply** buttons. They press the same buttons in the app, so they are dimmed when those are. **Start call** turns on the microphone, as in the app. A press the app can't act on within 5 seconds is dropped, except **Send** and **Interrupt** while you are being recorded (below), because the microphone is on until then.
- While a live call is active, an **End call** button appears beside the speaker icon on agent panes, so you can end the call from Herdr even on another pane or after turning agent voice off.
- Turning on an agent during a live call, whether another one or the same one again, stops the call and reads that agent. Turning the active agent off during a live call keeps the call running and brings the window forward.

#### Talking to the agent
Click the microphone button on that agent's pane, or **Talk to agent** in the app, and speak. Click it again (now **Send**) when you are done. Your words are typed into the agent and submitted right away, and its reply is read aloud.

- The microphone is on only between the two clicks. **Interrupt** cancels: nothing is sent. It also works while your words are being turned into text, but not once they are being sent.
- The recording is sent to OpenAI to become text, using the microphone chosen in Settings. It is kept in memory only, never in a file, and your words are not logged.
- The message goes to the agent whose voice was on when you started. If you switch agents, turn the voice off or the agent ends, nothing is sent.
- Nothing is typed while the agent waits for a permission or an answer. Answer it in its pane first.
- If your words could not be sent, they stay in the window to copy, and the status line says why. If it says they may or may not have arrived, or may not have been submitted, look at the agent's pane before sending them again.
- After 5 minutes the microphone turns off. The words are shown in the app but not sent.
- Marks that agents read as commands (`/ ! # @ $`) are removed from the start of a message, so you can't run a command by voice.
- If you have an unfinished message typed in the agent's pane, Herdr waits up to a minute for you to finish it before typing yours. After a few seconds the app says so. If it's still there after the minute, your words are added to it and both are submitted.
- Talking and calls can't overlap. Agent replies that arrive while you talk wait until your message is sent, canceled or failed.

Each agent runs [`herdr/speak.ps1`](../herdr/speak.ps1) from a hook when it finishes a reply. The hook must be set up once in that agent's own settings:

| Agent | Hook | Command ends with | Reply comes from |
|---|---|---|---|
| Claude Code | `Stop` | `speak.ps1` | `last_assistant_message` |
| Antigravity CLI | `Stop` | `speak.ps1 -Agent antigravity` | the latest reply in the file at `transcriptPath` |
| Codex CLI | `Stop` | `speak.ps1 -Agent codex` | `last_assistant_message` |
| Gemini CLI | `AfterAgent` | `speak.ps1 -Agent gemini` | `prompt_response` |

- **Codex CLI**: start it with `codex --no-daemon`, so its hooks run in the Herdr terminal, and approve the hook once with `/hooks`.
- **Antigravity CLI**: a turn that was canceled or ended in an error is not read.
- Always pass `-Agent` for Antigravity and Gemini. They expect an answer from the hook even while nothing is read aloud.
- An agent that Claude Code runs inside its own terminal, such as `codex exec`, is not read. This relies on the `CLAUDECODE` variable, so don't run `hc server start` from inside Claude Code: other agents' terminals could then inherit it and stay silent.
- Agents run inside Codex, Antigravity or Gemini are not told apart, except `claude -p`. If their hook is set up, their replies are read as the pane's own.

The hook passes replies to the app through `%LOCALAPPDATA%\WorkspaceVoice\agent-voice`, where each is deleted as soon as it is read. The buttons in Herdr use the same folder.

### Encrypted Settings File
Settings, including saved keys, are stored encrypted for your Windows account in:
`%LOCALAPPDATA%\WorkspaceVoice\settings.dat`

### The lab copy

Double-click **Open Workspace Voice Lab.cmd** to open a second copy for experiments. It is titled Workspace Voice Lab, and both copies can be open at the same time. The lab has its own settings, memories, log and window choice in `%LOCALAPPDATA%\WorkspaceVoice-Lab`, and starts empty: enter the keys there again. It never reads or copies the normal app's files. Herdr's buttons and agent replies always go to the normal app.

## Troubleshooting

If the app says to enter your API keys, or a service refuses one:

1. Open Settings. The line under each key field says whether the key saved there or the Windows one is in use.
2. Click **Test** beside each key to check it.
3. A change to a Windows environment variable applies when the app is opened again.
