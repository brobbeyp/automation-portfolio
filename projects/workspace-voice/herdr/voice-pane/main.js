import { View, div, svg, image } from "gpui-kit";
import { h_flex } from "gpui-base";
import { checking, exec, home, notify, panes, props, readTextFile, run, theme, window } from "herdr";

// Based on Herdr's sheet-pane mod (Apache License 2.0, see LICENSE in this folder).
// Changed for Workspace Voice: added the speaker, talk and call buttons, and what they need.

// Set these two for your computer
const APP_DATA = "C:/Users/YOU/AppData/Local/WorkspaceVoice";
const AGENT_VOICE = "C:/path/to/workspace-voice/agent_voice.py";

const PYTHON = `${APP_DATA}/venv/Scripts/pythonw.exe`;
const AGENT_FILE = `${APP_DATA}/agent-voice/agent.json`;
const CONTROLS_FILE = `${APP_DATA}/agent-voice/controls.json`;
const CALL_BUTTONS = [["start", "Start call"], ["interrupt", "Interrupt"], ["replay", "Replay reply"]];
const BUTTONS = ["talk", "send", ...CALL_BUTTONS.map(([button]) => button)]; // Talk and Send take turns in one place

function icon(p, size, color) {
  if (!p?.icon) return null;
  return p.tint ? svg(p.icon).size(size).flex_none().text_color(color) : image(p.icon).w(size).h(size).flex_none();
}

function folder(cwd) {
  if (!cwd) return "";
  const h = home();
  return cwd === h ? "~" : cwd.startsWith(h + "/") ? "~" + cwd.slice(h.length) : cwd;
}

function channels(color) {
  return [1, 3, 5].map(i => parseInt(color.slice(i, i + 2), 16));
}

function luminance(color) {
  const rgb = channels(color);
  const linear = channel => {
    const srgb = channel / 255;
    return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * linear(rgb[0]) + 0.7152 * linear(rgb[1]) + 0.0722 * linear(rgb[2]);
}

function contrast(one, other) {
  const [dark, light] = [luminance(one), luminance(other)].sort((a, b) => a - b);
  return (light + 0.05) / (dark + 0.05);
}

function programInk(theme, background) {
  const rgb = channels(background);
  const light = luminance(background);
  const black = (light + 0.05) / 0.05;
  const white = 1.05 / (light + 0.05);
  const ink = black >= white ? 0 : 255;
  const mix = weight => "#" + rgb.map(channel =>
    Math.round(channel + (ink - channel) * weight).toString(16).padStart(2, "0")
  ).join("");
  const foreground = mix(1);
  return {
    ...theme, foreground, muted: foreground, dim: mix(0.78), hover: mix(0.12),
    accent: foreground, working: foreground, blocked: foreground, done: foreground,
  };
}

// The filled Send button on a program's background: the theme's blocked color, or black or white where that wouldn't stand out
function sendChip(theme, background) {
  const fill = contrast(theme.blocked, background) >= 3 ? theme.blocked : programInk(theme, background).foreground;
  return { fill, ink: programInk(theme, fill).foreground };
}

function ownPane() {
  const pane = props()?.pane;
  return panes().find(p => p.pane === pane);
}

const VOICE_APPS = new Set(["claude-code", "antigravity", "codex", "gemini", "gemini-cli"]);
const VOICE_KEYS = new Set(["claude", "claude-code", "antigravity", "codex", "gemini", "gemini-cli"]);

// The pane's terminal, if it runs a supported agent on this computer
function voiceTerminal(p) {
  const supported = VOICE_APPS.has(p?.app) || (Boolean(p?.program?.agent) && VOICE_KEYS.has(p?.program?.key));
  return supported && /^t[0-9a-z]+$/.test(p.terminal ?? "") ? p.terminal : null;
}

export default class Pane extends View {
  init(_props, cx) {
    this.hovered = false;
    this.voice = null; // The terminal Workspace Voice reads aloud
    this.changing = false;
    this.callActive = false; // Whether Workspace Voice has a live call running
    this.enabled = []; // The call buttons that work now
    this.pressing = new Set();
    if (checking()) return;
    cx.timer.every(2000, (cx) => { if (window()?.visible) this.readVoice(cx); });
    cx.timer.every(500, (cx) => { if (window()?.visible) this.readControls(cx); });
    this.readVoice(cx);
    this.readControls(cx);
  }

  readVoice(cx) {
    if (!voiceTerminal(ownPane())) return;
    cx.spawn(async (cx) => {
      let voice = null;
      try {
        const text = await readTextFile(AGENT_FILE);
        if (text) voice = JSON.parse(text).terminal;
      } catch {
        return; // Being changed right now: look again next time
      }
      if (voice !== this.voice) {
        this.voice = voice;
        cx.notify();
        this.readControls(cx);
      }
    });
  }

  readControls(cx) {
    const terminal = voiceTerminal(ownPane());
    if (!terminal) {
      if (this.enabled.length || this.callActive) {
        this.enabled = [];
        this.callActive = false;
        cx.notify();
      }
      return;
    }
    cx.spawn(async (cx) => {
      let controls = null;
      try {
        controls = JSON.parse(await readTextFile(CONTROLS_FILE) ?? "null");
      } catch {
        // Unreadable: nothing works until it can be read again
      }
      const callActive = controls?.stop === true;
      const enabled = this.voice === terminal ? BUTTONS.filter(button => controls?.[button] === true) : [];
      if (callActive !== this.callActive || enabled.join() !== this.enabled.join()) {
        this.callActive = callActive;
        this.enabled = enabled;
        cx.notify();
      }
    });
  }

  pressButton(cx, terminal, button, label) {
    const allowed = button === "stop" ? this.callActive : this.enabled.includes(button);
    if (checking() || !allowed || this.pressing.has(button)) return;
    this.pressing.add(button);
    const clicked = String(Date.now()); // An old press is dropped, even if Windows is slow to run the command
    cx.spawn(async (cx) => {
      let failed = false;
      try {
        failed = (await exec(PYTHON, ["-B", AGENT_VOICE, "press", button, terminal, clicked], { timeout: 15000 })).code !== 0;
      } catch {
        failed = true;
      }
      this.pressing.delete(button);
      if (failed) notify({ title: "Workspace Voice", body: `${label} did not reach Workspace Voice.`, level: "error" });
      this.readControls(cx);
    });
  }

  toggleVoice(cx, terminal, name) {
    if (checking() || this.changing) return;
    this.changing = true;
    cx.spawn(async (cx) => {
      let failed = false;
      try {
        failed = (await exec(PYTHON, ["-B", AGENT_VOICE, "toggle", terminal, name], { timeout: 15000 })).code !== 0;
      } catch {
        failed = true;
      }
      this.changing = false;
      if (failed) notify({ title: "Workspace Voice", body: "Could not turn the voice on or off.", level: "error" });
      this.readVoice(cx);
    });
  }

  callButton(t, pane, terminal, button, label) {
    const cancels = button === "interrupt" && this.enabled.includes("send");
    const enabled = this.enabled.includes(button);
    return div()
      .id(`ph-${button}-${pane}`)
      .flex_none()
      .p(3)
      .rounded(4)
      .text_color(enabled ? t.muted : t.dim)
      .opacity(enabled ? 1 : 0.4)
      .when(enabled, (el) => el.hover((s) => s.bg(t.hover).text_color(t.foreground)))
      .tooltip(cancels ? "Cancel, don't send" : label)
      .on_click((_e, cx) => {
        cx.stop_propagation();
        this.pressButton(cx, terminal, button, label);
      })
      .child(svg(`mods/voice-pane/${button}.svg`).size(14));
  }

  // The microphone is on while Send works
  talkButton(t, pane, terminal, chip) {
    const recording = this.enabled.includes("send");
    const button = recording ? "send" : "talk";
    const enabled = recording || this.enabled.includes("talk");
    return div()
      .id(`ph-${button}-${pane}`)
      .flex_none()
      .p(3)
      .rounded(4)
      .text_color(recording ? chip?.ink ?? t.blocked : enabled ? t.muted : t.dim)
      .opacity(enabled ? 1 : 0.4)
      .when(recording && Boolean(chip), (el) => el.bg(chip.fill).hover((s) => s.opacity(0.85)))
      .when(recording && !chip, (el) => el.bg(t.blocked + "26").hover((s) => s.bg(t.blocked + "38")))
      .when(enabled && !recording, (el) => el.hover((s) => s.bg(t.hover).text_color(t.foreground)))
      .tooltip(recording ? "Send what you said" : "Talk to this agent")
      .on_click((_e, cx) => {
        cx.stop_propagation();
        this.pressButton(cx, terminal, button, recording ? "Send" : "Talk");
      })
      .child(svg(`mods/voice-pane/${recording ? "send" : "mic"}.svg`).size(14));
  }

  endCallButton(t, pane, terminal) {
    return div()
      .id(`ph-stop-${pane}`)
      .flex_none()
      .p(3)
      .rounded(4)
      .text_color(t.blocked)
      .hover((s) => s.bg(t.hover).text_color(t.foreground))
      .tooltip("End call")
      .on_click((_e, cx) => {
        cx.stop_propagation();
        this.pressButton(cx, terminal, "stop", "End call");
      })
      .child(svg("mods/voice-pane/stop.svg").size(14));
  }

  voiceButton(t, pane, terminal, name) {
    const on = this.voice === terminal;
    return div()
      .id(`ph-voice-${pane}`)
      .flex_none()
      .p(3)
      .rounded(4)
      .text_color(on ? t.accent : t.dim)
      .hover((s) => s.bg(t.hover))
      .tooltip(on ? "Stop reading replies aloud" : "Read replies aloud")
      .on_click((_e, cx) => {
        cx.stop_propagation();
        this.toggleVoice(cx, terminal, name);
      })
      .child(svg("mods/voice-pane/speaker.svg").size(14));
  }

  button(t, id, icon, command, args) {
    return div()
      .id(id)
      .p(3)
      .rounded(4)
      .text_color(t.dim)
      .hover((s) => s.bg(t.hover).text_color(t.foreground))
      .on_click((_e, cx) => {
        cx.stop_propagation();
        run(command, args);
      })
      .child(svg(`mods/pane/${icon}.svg`).size(14));
  }

  render() {
    const pane = props()?.pane;
    const all = panes();
    const p = all.find(p => p.pane === pane);
    if (!p) return div();
    const base = theme();
    const background = p.program_background;
    const t = background ? programInk(base, background) : base;
    // A program that sets no title leaves the terminal's address ("t16"): that isn't a name.
    const title = p.title && p.title !== p.terminal && !/^t\d+$/.test(p.title) ? p.title : null;
    const name = p.name || ((p.program?.agent || p.program?.shell) && p.program.name) || title || p.program?.name || "terminal";
    const pic = icon(p.program, 14, p.focused ? t.foreground : t.dim);
    const st = p.status;
    const voice = voiceTerminal(p);
    const reading = voice !== null && this.voice === voice;
    return h_flex()
      .id(`pane-head-${pane}`)
      .size_full()
      .px(14)
      .gap(8)
      .items_center()
      .when(!background, el => el.bg(t.background))
      .text_size(12.5)
      .on_hover((hovered, cx) => { this.hovered = hovered; cx.notify(); })
      .on_click(() => run("pane.focus", { pane }))
      .when(Boolean(pic), (el) => el.child(div().flex_none().opacity(p.focused || background ? 1 : 0.6).child(pic)))
      .child((reading ? div().min_w(0) : div().flex_none()).truncate().max_w(260).font_medium().text_color(p.focused ? t.foreground : t.muted).child(name))
      .when(p.zoomed, el => el.child(h_flex().id(`ph-zoomed-${pane}`).flex_none().h(20).px(7).gap(5).items_center().rounded(6)
        .bg(t.accent + "24").text_size(11).font_medium().text_color(t.accent).cursor_pointer()
        .hover(s => s.bg(t.accent + "38")).tooltip("Show all panes")
        .on_click((_e, cx) => { cx.stop_propagation(); run("pane.zoom", { pane }); })
        .child(svg("mods/pane/unzoom.svg").size(12))
        .child(`Zoomed · ${all.filter(o => o.tab === p.tab).length} panes`)))
      .child(div().flex_1().truncate().text_color(t.dim).child(p.branch ? `${folder(p.cwd)} · ${p.branch}` : folder(p.cwd)))
      .when(st === "working", el => el.child(svg("mods/workspace-chrome/spinner.svg").size(12).flex_none().text_color(t.working).spin(900)))
      .when(st === "blocked", el => el.child(div().flex_none().px(6).h(18).flex().items_center().rounded(5).bg(t.blocked + "26").text_size(10.5).font_semibold().text_color(t.blocked).child("Needs you")))
      .when(st === "done", el => el.child(div().size(7).flex_none().rounded(4).bg(t.done)))
      .when(reading, el => el.child(h_flex().flex_none().gap(2).items_center()
        .child(this.talkButton(t, pane, voice, background ? sendChip(base, background) : null))
        .children(CALL_BUTTONS.map(([button, label]) => this.callButton(t, pane, voice, button, label)))))
      .when(Boolean(voice) && this.callActive, el => el.child(this.endCallButton(t, pane, voice)))
      .when(Boolean(voice), el => el.child(this.voiceButton(t, pane, voice, name)))
      .when(this.hovered, el => el
        .child(this.button(t, `ph-r-${pane}`, "split-right", "pane.split", { direction: "right", pane }))
        .child(this.button(t, `ph-d-${pane}`, "split-down", "pane.split", { direction: "down", pane }))
        .child(this.button(t, `ph-z-${pane}`, p.zoomed ? "unzoom" : "zoom", "pane.zoom", { pane }))
        .child(this.button(t, `ph-x-${pane}`, "close", "pane.close", { pane })));
  }
}
