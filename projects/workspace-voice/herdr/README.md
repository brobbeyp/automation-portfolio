# Herdr pieces

These connect Workspace Voice to agents running in [Herdr](../README.md#how-it-works), a desktop app for running several terminal agents side by side. The app itself works without them, for voice chat.

- **`speak.ps1`**: runs from an agent's own reply hook and hands the reply to the app. It does nothing unless that agent is the one turned on. Hook settings for each agent are in the [guide](../docs/guide.md#talking-to-the-agent).
- **`voice-pane/`**: the buttons on each agent's pane. Copy the folder to `~/.config/herdr-app/mods/`, set the two paths at the top of `main.js`, and use `voice-pane` in place of `sheet-pane` in your layout.

`voice-pane` is based on Herdr's own `sheet-pane` mod, licensed under the [Apache License 2.0](voice-pane/LICENSE). The added parts are the speaker, talk and call buttons. Because it is a copy, it doesn't get Herdr's updates.

Used with Herdr on one Windows 11 computer. Other setups are untested.
