"""The first window, in tkinter. It is a fallback for where the new one can't open, and gets no new features."""

import os
import subprocess
import tkinter as tk
from tkinter import messagebox, ttk

import agent_voice
from diagnostics import LOG, LOG_PATH, log_exception
from engine import AGENT_POLL, Engine
from settings import NAME


# Engine state that one variable or button shows, by its name in the window
TEXTS = ("status", "settings_status", "mic_status", "speaker_status", "voice", "voice_choice", "memory_note",
         "spoken_voice", "model", "speech_model", "mic_name", "speaker_name", "agent_name")
BUTTONS = {"start_enabled": "start_button", "stop_enabled": "stop_button", "interrupt_enabled": "cut_button",
           "replay_enabled": "replay_button", "talk_enabled": "talk_button", "reconnect_enabled": "mic_button",
           "refresh_enabled": "refresh_button"}


class App:
    """The window: shows what the engine holds and passes clicks on to it."""

    def __init__(self, root, devices, host_apis, default_devices=None):
        self.root = root
        self.engine = Engine(devices, host_apis, default_devices, open_settings=self.open_settings,
                             bring_forward=lambda: agent_voice.show_window(0))
        for name in TEXTS:
            setattr(self, name, tk.StringVar())
        self.voice_note = tk.StringVar()
        self.openai_key = tk.StringVar(value=self.engine.key("openai"))
        self.eleven_key = tk.StringVar(value=self.engine.key("eleven"))
        self.openai_note = tk.StringVar()
        self.eleven_note = tk.StringVar()
        self.test_results = tk.StringVar()
        self.input = tk.StringVar()
        self.output = tk.StringVar()
        self.picker_voices = {}  # Dropdown label to voice ID, as last opened
        root.title(NAME)
        root.minsize(660, 430)  # "Mic disconnected · retrying" needs 655 at 100% scaling
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True)
        panel = ttk.Frame(self.tabs, padding=18)
        self.settings_tab = settings_panel = ttk.Frame(self.tabs, padding=18)
        self.tabs.add(panel, text="Call")
        self.tabs.add(settings_panel, text="Settings")
        panel.columnconfigure(1, weight=1)
        panel.rowconfigure(8, weight=1)
        settings_panel.columnconfigure(1, weight=1)
        self.entry(settings_panel, 0, "OpenAI API key", self.openai_key, show="•")
        ttk.Label(settings_panel, textvariable=self.openai_note).grid(row=1, column=1, sticky="w")
        self.entry(settings_panel, 2, "ElevenLabs API key", self.eleven_key, show="•")
        ttk.Label(settings_panel, textvariable=self.eleven_note).grid(row=3, column=1, sticky="w")
        self.entry(settings_panel, 4, "ElevenLabs voice ID", self.voice)
        self.input_picker = self.device_picker(settings_panel, 5, "Microphone", self.input)
        self.output_picker = self.device_picker(settings_panel, 6, "Speakers", self.output)
        ttk.Button(settings_panel, text="Save settings", command=self.apply_settings).grid(
            row=7, column=1, sticky="e", pady=(12, 0))
        ttk.Button(settings_panel, text="Test keys", command=self.test_keys).grid(
            row=7, column=1, sticky="w", pady=(12, 0))
        ttk.Button(settings_panel, text="Open diagnostic log", command=self.open_log).grid(
            row=7, column=0, sticky="w", pady=(12, 0))
        ttk.Label(settings_panel, textvariable=self.settings_status, wraplength=510).grid(
            row=8, column=0, columnspan=2, sticky="w", pady=(7, 0))
        ttk.Label(settings_panel, textvariable=self.test_results, wraplength=510).grid(
            row=9, column=0, columnspan=2, sticky="w", pady=(7, 0))

        ttk.Label(panel, text="Voice").grid(row=0, column=0, sticky="w", padx=(0, 12), pady=3)
        self.voice_picker = ttk.Combobox(panel, textvariable=self.voice_choice, state="readonly",
                                         postcommand=self.fill_voice_picker)
        self.voice_picker.grid(row=0, column=1, sticky="ew")
        self.voice_picker.bind("<<ComboboxSelected>>", self.choose_voice)
        # Scrolling over the box would otherwise change and save the voice by accident
        self.voice_picker.bind("<MouseWheel>", lambda event: "break")
        self.refresh_button = ttk.Button(panel, text="Refresh", command=self.engine.refresh_voices)
        self.refresh_button.grid(row=0, column=2, sticky="e", padx=(8, 0))
        self.voice_note_label = self.wrapped_label(panel, self.voice_note)
        self.voice_note_label.grid(row=1, column=1, columnspan=2, sticky="ew")
        for row, label, variable in (
            (2, "Conversation model", self.model),
            (3, "Speech model", self.speech_model),
            (4, "Microphone", self.mic_name),
            (5, "Speakers", self.speaker_name),
            (6, "Agent voice", self.agent_name),
        ):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="nw", padx=(0, 12), pady=3)
            self.wrapped_label(panel, variable).grid(row=row, column=1, columnspan=2, sticky="ew", pady=3)

        ttk.Label(panel, text="Reply").grid(row=7, column=0, sticky="w", pady=(9, 0))
        ttk.Label(panel, textvariable=self.spoken_voice).grid(row=7, column=1, columnspan=2, sticky="e", pady=(9, 0))
        self.reply = tk.Text(panel, height=8, wrap="word", state="disabled")
        self.reply.grid(row=8, column=0, columnspan=3, sticky="nsew")

        controls = ttk.Frame(panel)
        controls.grid(row=9, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.start_button = ttk.Button(controls, text="Start", command=self.engine.start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(controls, text="Stop", command=self.engine.stop_call)
        self.stop_button.pack(side="left", padx=5)
        self.cut_button = ttk.Button(controls, text="Interrupt", command=self.engine.interrupt)
        self.cut_button.pack(side="left")
        self.replay_button = ttk.Button(controls, text="Replay reply", command=self.engine.replay)
        self.replay_button.pack(side="left", padx=5)
        self.talk_button = ttk.Button(controls, width=13, command=self.engine.press_talk)
        self.talk_button.pack(side="left")
        self.meter = ttk.Progressbar(controls, maximum=1, length=45)
        self.meter.pack(side="right", fill="x", expand=True)  # As wide as the window allows
        ttk.Label(controls, textvariable=self.mic_status).pack(side="right", padx=5)
        self.wrapped_label(panel, self.status).grid(row=10, column=0, columnspan=3, sticky="ew", pady=(7, 0))
        self.mic_button = ttk.Button(panel, text="Reconnect microphone", command=self.choose_microphone)
        self.mic_button.grid(row=11, column=0, columnspan=2, sticky="w")
        ttk.Label(panel, textvariable=self.speaker_status).grid(row=11, column=1, columnspan=2, sticky="e")
        self.memory_button = ttk.Button(panel, text="Open memory", command=self.open_memory)
        self.memory_button.grid(row=12, column=0, sticky="nw", pady=(5, 0))
        self.wrapped_label(panel, self.memory_note).grid(
            row=12, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=(5, 0))
        self.engine.changed = self.engine_changed
        for name, value in self.engine.state.items():
            self.engine_changed(name, value)
        self.engine.load_voices()
        root.after(30, self.poll)

    def engine_changed(self, name, value):
        """Show one change in the engine's state."""
        if name in TEXTS:
            getattr(self, name).set(value)
        elif name in BUTTONS:
            getattr(self, BUTTONS[name]).configure(state="normal" if value else "disabled")
        elif name == "talk_label":
            self.talk_button.configure(text=value)
        elif name == "meter":
            self.meter["value"] = value
        elif name in ("reply", "reply_append"):
            self.reply.configure(state="normal")
            if name == "reply":
                self.reply.delete("1.0", "end")
                self.reply.insert("end", value)
            else:
                self.reply.insert("end", value)
                self.reply.see("end")
            self.reply.configure(state="disabled")
        elif name == "voice_note":
            self.voice_note.set(value)
            if value:
                self.voice_note_label.grid()
            else:
                self.voice_note_label.grid_remove()
        elif name == "input_options":
            self.input_picker.configure(values=value)
        elif name == "output_options":
            self.output_picker.configure(values=value)
        elif name == "input_selected":
            self.input.set(value)
        elif name == "output_selected":
            self.output.set(value)
        elif name == "keys":
            self.openai_note.set(value["openai"]["note"])
            self.eleven_note.set(value["eleven"]["note"])
        elif name in ("openai_test", "eleven_test"):
            state = self.engine.state
            self.test_results.set("\n".join(filter(None, [state["openai_test"], state["eleven_test"]])))

    def wrapped_label(self, panel, variable):
        """A label that wraps long text to its own width instead of widening the window."""
        label = ttk.Label(panel, textvariable=variable, wraplength=380)
        label.bind("<Configure>", lambda event: label.configure(wraplength=max(event.width, 100)))
        return label

    def entry(self, panel, row, label, variable, **kwargs):
        ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(panel, textvariable=variable, **kwargs).grid(row=row, column=1, sticky="ew")

    def device_picker(self, panel, row, label, selection):
        ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", pady=3)
        picker = ttk.Combobox(panel, textvariable=selection, state="readonly")
        picker.grid(row=row, column=1, sticky="ew")
        return picker

    def apply_settings(self):
        if self.engine.save(self.openai_key.get(), self.eleven_key.get(), self.voice.get(),
                            self.input.get(), self.output.get()):
            # The fields show the keys now in use, such as the Windows one in place of an empty field
            self.openai_key.set(self.engine.key("openai"))
            self.eleven_key.set(self.engine.key("eleven"))

    def test_keys(self):
        self.engine.test_keys(self.openai_key.get(), self.eleven_key.get())

    def open_settings(self):
        self.tabs.select(self.settings_tab)

    def fill_voice_picker(self):
        """Fill the dropdown only as it opens. Tk selects by row number, so changing the
        values under an open list would make a click pick a different voice."""
        options = self.engine.state["voice_options"]
        self.picker_voices = {option["label"]: option["id"] for option in options}
        self.voice_picker.configure(values=list(self.picker_voices))

    def choose_voice(self, event=None):
        label = self.voice_choice.get()
        self.voice_picker.selection_clear()
        self.engine.choose_voice(self.picker_voices[label])

    def open_log(self):
        try:
            os.startfile(LOG_PATH)
        except OSError:
            messagebox.showwarning("Workspace Voice", "The local diagnostic log is unavailable.")

    def open_memory(self):
        try:
            self.engine.memory.create()
            subprocess.Popen([agent_voice.notepad_program(), str(self.engine.memory.path)])
        except OSError:
            messagebox.showwarning("Workspace Voice", "The memory file could not be opened.")

    def choose_microphone(self):
        import sounddevice as sd

        call = self.engine.microphone_token()
        dialog = tk.Toplevel(self.root)
        dialog.title("Reconnect microphone")
        options = {"Windows default": None}
        try:
            for index, device in enumerate(sd.query_devices()):
                if device["max_input_channels"]:
                    host = sd.query_hostapis(device["hostapi"])["name"]
                    options[f"{device['name']} ({index})"] = (index, [device["name"], host])
        except sd.PortAudioError:
            LOG.warning("Microphone enumeration failed during recovery")
        selection = tk.StringVar(dialog, value="Windows default")
        ttk.Combobox(dialog, textvariable=selection, values=list(options), state="readonly", width=42).pack(padx=12, pady=8)

        def reconnect():
            self.engine.reconnect_microphone(call, options[selection.get()])
            dialog.destroy()

        ttk.Button(dialog, text="Connect", command=reconnect).pack(pady=(0, 8))

    def watch_agent(self):
        self.root.after(AGENT_POLL, self.watch_agent)
        self.engine.watch_agent()

    def poll(self):
        self.engine.poll()
        self.root.after(30, self.poll)

    def close(self):
        if self.engine.close():
            self.root.destroy()
        else:
            self.root.after(50, self.close)


def run(devices, host_apis, default_devices, logging_available):
    """Show the window and return once it is closed. Raises sounddevice's PortAudioError if devices can't be opened."""
    root = tk.Tk()

    def callback_failed(kind, error, trace):
        log_exception("Window action", error)

    root.report_callback_exception = callback_failed
    app = App(root, devices, host_apis, default_devices)
    if not logging_available:
        app.engine.log_unavailable()
    app.watch_agent()
    root.mainloop()
