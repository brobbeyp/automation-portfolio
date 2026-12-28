"""Checks of the page in web/ in a headless browser, with a stand-in for window.py.

Needs playwright, and is skipped without it. Run with python -B -m unittest test_page.
"""

import base64
import io
import json
from pathlib import Path
import struct
import unittest
import wave

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


PAGE = Path(__file__).resolve().parent / "web" / "index.html"
WORDS = "private-words"

# Stands in for pywebview: records every call and answers changes() with what the test sends
BRIDGE = """
window.calls = [];
window.results = {};
window.holds = {};
const queue = [];
let waiting = null;
window.send = (answer) => {
  if (waiting) { const resolve = waiting; waiting = null; resolve(answer); } else queue.push(answer);
};
const api = {};
for (const name of ["choose_voice", "clear", "interrupt", "list_microphones", "open_log", "open_memory", "press",
    "preview", "preview_failed", "preview_play", "preview_sample", "reconnect_microphone", "refresh_voices",
    "replay", "save", "show_conversation", "stop_preview", "talk", "test_key"]) {
  api[name] = (...args) => {
    window.calls.push([name, ...args]);
    if (window.holds[name]) return new Promise((resolve) => { window.holds[name] = resolve; });
    return Promise.resolve(name in window.results ? window.results[name] : null);
  };
}
api.changes = (since) => {
  window.since = since;
  return new Promise((resolve) => { if (queue.length) resolve(queue.shift()); else waiting = resolve; });
};
window.pywebview = { api };
"""

STATE = {
    "status": "Ready to start", "phase": "ready", "settings_status": "", "mic_status": "Mic idle",
    "speaker_status": "Speaker idle", "meter": 0, "voice": "one", "voice_choice": "Ann",
    "voice_options": [{"id": "one", "label": "Ann"}, {"id": "two", "label": "Bob"}], "voice_note": "",
    "memory_changes": "", "memory_warnings": "", "spoken_voice": "No audio played yet", "model": "model",
    "speech_model": "speech", "mic_name": "Mic", "speaker_name": "Speakers", "agent_name": "Off", "agent_on": False,
    "talk_label": "Talk to agent", "start_enabled": True, "stop_enabled": False, "interrupt_enabled": False,
    "replay_enabled": False, "talk_enabled": False, "reconnect_enabled": False, "refresh_enabled": True,
    "input_options": ["Windows default", "USB mic"], "input_selected": "Windows default",
    "output_options": ["Windows default", "USB speakers"], "output_selected": "Windows default", "device_notice": "",
    "keys": {"openai": {"set": True, "source": "saved", "note": "Using the key saved here"},
             "eleven": {"set": True, "source": "windows", "note": "Using the key set in Windows"}},
    "saved_keys": {"openai": True, "eleven": False}, "openai_test": "", "eleven_test": "", "unsent": "",
    "has_unsent": False, "unsent_reason": "", "mic_lost": False, "speaker_lost": False,
    "preview": {"number": 0, "stage": "idle"}, "preview_note": "", "preview_enabled": True, "setup": False,
    "chat_note": "",
}


def entry(number, who, text, name=""):
    return {"number": number, "who": who, "name": name, "text": text}


@unittest.skipIf(sync_playwright is None, "playwright is not installed")
class PageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 900, "height": 700})
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(5000)
        self.problems = []
        self.dialogs = []
        self.page.on("pageerror", lambda error: self.problems.append(str(error)))
        self.page.on("console", lambda message: message.type == "error" and self.problems.append(message.text))
        self.page.on("dialog", lambda dialog: (self.dialogs.append(dialog.type), dialog.dismiss()))
        self.page.add_init_script(BRIDGE)
        self.page.goto(PAGE.as_uri())
        self.number = 0
        self.addCleanup(lambda: self.assertEqual((self.problems, self.dialogs), ([], [])))

    def send(self, state=None, entries=(), full=False, shown=True, chat=0, first=1, wait=True):
        self.number += 1
        self.page.evaluate("answer => window.send(answer)", {
            "number": self.number, "full": full, "chat": chat, "shown": shown, "state": state or {},
            "entries": list(entries), "first": first, "gone": False, "closed": False})
        if wait:  # Until the page has used it and asked for the next
            self.page.wait_for_function("number => window.since === number || window.since === null", arg=self.number)

    def open(self, state=None, entries=(), **options):
        self.send({**STATE, **(state or {})}, entries, full=True, **options)

    def calls(self, name=None):
        calls = self.page.evaluate("window.calls")
        return calls if name is None else [call[1:] for call in calls if call[0] == name]

    def held(self):
        """Everything the page holds: the whole document, what is typed in it and the script's own variables."""
        return self.page.evaluate("""() => document.documentElement.outerHTML + JSON.stringify(state)
            + [...entries.values()].map((element) => element.textContent).join()
            + [...document.querySelectorAll("input, textarea, select")].map((element) => element.value).join()""")


class ConversationTests(PageTest):
    PRIVATE = {"unsent": f"{WORDS} unsent", "has_unsent": True, "memory_changes": f"Remembered: {WORDS}"}
    ENTRIES = [entry(1, "you", f"{WORDS} question"), entry(2, "assistant", f"{WORDS} answer")]

    def test_nothing_is_drawn_before_the_choice_is_known(self):
        expect(self.page.locator("#chat")).to_be_hidden()
        expect(self.page.locator(".entry")).to_have_count(0)
        expect(self.page.locator("#main")).to_be_disabled()
        self.open(entries=self.ENTRIES, shown=False)
        self.assertNotIn(WORDS, self.held())
        expect(self.page.locator("#toggle-chat")).to_have_text("Show conversation")

    def test_hidden_text_leaves_the_document_and_the_variables(self):
        self.open(self.PRIVATE, self.ENTRIES)
        self.assertIn(WORDS, self.held())
        self.page.evaluate("window.results.show_conversation = {chat: 1, shown: false}")
        self.page.locator("#toggle-chat").focus()
        self.page.keyboard.press("Enter")
        self.assertEqual(self.calls("show_conversation"), [[False, 1]])
        self.assertNotIn(WORDS, self.held())
        expect(self.page.locator("#unsent-label")).to_have_text(
            "A message was not sent. Show the conversation to copy it.")
        expect(self.page.locator("#memory-changes")).to_have_text("Memory changed.")
        expect(self.page.locator("#main")).to_be_visible()
        expect(self.page.locator("#state-word")).to_have_text("Ready")
        expect(self.page.locator("#toggle-chat")).to_have_text("Show conversation")

    def test_an_answer_already_on_its_way_cannot_bring_text_back(self):
        self.open()
        self.page.evaluate("window.holds.show_conversation = true")
        self.page.locator("#toggle-chat").click()
        self.send(self.PRIVATE, self.ENTRIES, wait=False)  # Made before the choice changed
        self.page.wait_for_function("() => window.since !== 1")
        self.assertNotIn(WORDS, self.held())
        self.page.evaluate("window.holds.show_conversation({chat: 1, shown: false})")
        self.send(self.PRIVATE, self.ENTRIES, wait=False)
        self.send({"meter": 0.5}, chat=1, shown=False, wait=False)
        expect(self.page.locator("#meter-level")).to_have_attribute("style", "transform: scaleX(0.707107);")
        self.assertNotIn(WORDS, self.held())

    def test_no_order_of_quick_clicks_and_answers_brings_text_back(self):
        self.open(self.PRIVATE, self.ENTRIES)
        self.page.evaluate('''() => {
            window.clicks = [];
            window.pywebview.api.show_conversation = (shown, click) => {
                window.calls.push(["show_conversation", shown, click]);
                return new Promise((resolve, reject) => window.clicks.push({ resolve, reject }));
            };
        }''')
        toggle = self.page.locator("#toggle-chat")
        for _ in range(3):  # Hide, Show, Hide, each before Python has answered the one before
            toggle.click()
        self.assertEqual(self.calls("show_conversation"), [[False, 1], [True, 2], [False, 3]])
        self.assertNotIn(WORDS, self.held())
        # What was made before, between and after the first two clicks arrives late, as do their results
        for chat, result in ((0, 1), (2, 0), (2, None)):
            if result is not None:
                self.page.evaluate("([index, shown]) => window.clicks[index].resolve({chat: index + 1, shown})",
                                   [result, result == 1])
            self.send(self.PRIVATE, self.ENTRIES, full=True, chat=chat)
            self.assertNotIn(WORDS, self.held())
            expect(toggle).to_have_text("Show conversation")
        self.page.evaluate("window.clicks[2].resolve({chat: 3, shown: false})")
        self.send({"meter": 0.5, "has_unsent": True}, full=True, chat=3, shown=False)
        self.assertNotIn(WORDS, self.held())
        toggle.click()  # Only this brings it back
        self.assertEqual(self.calls("show_conversation")[-1], [True, 4])
        self.send(self.PRIVATE, self.ENTRIES, full=True, chat=3, shown=False)
        self.assertNotIn(WORDS, self.held())
        expect(self.page.locator("#empty")).to_be_hidden()  # Not "nothing said" while it is on its way
        self.send(self.PRIVATE, self.ENTRIES, full=True, chat=4)
        expect(self.page.locator(".entry")).to_have_count(2)

    def test_a_failed_toggle_stays_hidden_and_is_asked_again(self):
        self.open(self.PRIVATE, self.ENTRIES)
        self.page.evaluate('''() => {
            const results = [() => null, () => { throw new Error("bridge"); }, () => ({ chat: 1, shown: false })];
            window.pywebview.api.show_conversation = async (...click) => {
                window.calls.push(["show_conversation", ...click]);
                return results.shift()();
            };
        }''')
        self.page.locator("#toggle-chat").click()
        self.send(self.PRIVATE, self.ENTRIES, full=True)  # Python has not heard of the click yet
        self.assertNotIn(WORDS, self.held())
        self.page.wait_for_function("() => window.calls.length === 3")
        self.page.wait_for_timeout(700)
        self.assertEqual(self.calls("show_conversation"), [[False, 1]] * 3)  # And not again once it worked
        self.send({"meter": 0.5}, full=True, chat=1, shown=False)
        self.assertNotIn(WORDS, self.held())
        expect(self.page.locator("#toggle-chat")).to_have_text("Show conversation")

    def test_unsent_words_come_with_the_reason(self):
        reason = "Your words may or may not have reached Lead. Look at its pane before sending them again."
        self.open({**self.PRIVATE, "unsent_reason": reason, "status": "Reading the agent's reply…"})
        label = self.page.locator("#unsent-label")
        expect(label).to_have_text(reason)
        self.send({"unsent_reason": ""})
        expect(label).to_have_text("Not sent. You can copy your words:")
        self.send({"unsent_reason": reason})
        self.page.evaluate("window.results.show_conversation = {chat: 1, shown: false}")
        self.page.locator("#toggle-chat").click()
        expect(label).to_have_text("A message was not sent. Show the conversation to copy it.")

    def test_text_comes_back_when_shown(self):
        self.open(self.PRIVATE, self.ENTRIES)
        self.page.locator("#toggle-chat").click()
        self.page.evaluate("window.results.show_conversation = {chat: 2, shown: true}")
        self.page.locator("#toggle-chat").click()
        self.send(self.PRIVATE, self.ENTRIES, full=True, chat=2, wait=False)
        expect(self.page.locator(".entry")).to_have_count(2)
        expect(self.page.locator("#unsent-text")).to_have_text(f"{WORDS} unsent")

    def test_text_with_html_is_shown_as_text(self):
        markup = '<img src=x onerror="window.broken=1"><b>bold</b>'
        self.open({"status": markup, "unsent": markup, "has_unsent": True, "agent_on": True, "agent_name": markup,
                   "voice_options": [{"id": "one", "label": markup}]},
                  [entry(1, "you", markup), entry(2, "agent", markup, markup)])
        for selector in ("#status", "#unsent-text", ".entry.you .said", ".entry.agent .who", ".entry.agent .said"):
            expect(self.page.locator(selector)).to_have_text(markup)
        expect(self.page.locator("img, b")).to_have_count(0)

    def test_entries_grow_drop_off_and_scroll_only_from_the_bottom(self):
        self.open(entries=[entry(number, "you", f"line {number}") for number in range(1, 41)])
        at_end = "() => { const list = document.getElementById('entries'); " \
                 "return list.scrollHeight - list.scrollTop - list.clientHeight < 2; }"
        self.page.wait_for_function(at_end)
        self.send(entries=[entry(41, "assistant", "new")])
        self.page.wait_for_function(at_end)
        self.page.evaluate("document.getElementById('entries').scrollTop = 0")
        self.page.wait_for_timeout(100)
        self.send(entries=[entry(41, "assistant", "new and longer"), entry(42, "you", "later")])
        self.assertEqual(self.page.evaluate("document.getElementById('entries').scrollTop"), 0)
        expect(self.page.locator(".entry")).to_have_count(42)
        self.send(first=3)
        expect(self.page.locator(".entry")).to_have_count(40)
        self.send(full=True, first=43)
        expect(self.page.locator(".entry")).to_have_count(0)


class StartingTests(PageTest):
    def tell(self, **answer):
        self.page.evaluate("answer => window.send(answer)", {"starting": True, "gone": False, "closed": False, **answer})

    def enabled(self):
        return self.page.evaluate("[...document.querySelectorAll('button, select, input')]"
                                  ".filter((element) => !element.disabled && element.offsetParent).map((element) => element.id)")

    def test_nothing_is_filled_in_until_the_engine_is_there(self):
        self.page.locator("summary").click()
        self.assertEqual(self.enabled(), [])
        self.tell()
        expect(self.page.locator("#status")).to_contain_text("Still starting.")
        expect(self.page.locator("#state-word")).to_have_text("Opening")
        expect(self.page.locator("#chat")).to_be_hidden()
        self.assertEqual(self.enabled(), [])
        self.assertIsNone(self.page.evaluate("window.since"))
        self.open({"setup": True})
        expect(self.page.locator("#settings-title")).to_have_text("Set up Workspace Voice")
        expect(self.page.locator("#open-memory")).to_be_enabled()

    def test_an_engine_that_could_not_start_is_said(self):
        self.page.locator("summary").click()
        self.tell(gone=True)
        expect(self.page.locator("#gone")).to_have_text(
            "The app could not start. Close the window and open it again.")
        expect(self.page.locator("#state-word")).to_have_text("Problem")
        expect(self.page.locator("#chat")).to_be_hidden()
        self.assertEqual(self.enabled(), [])

    def test_an_engine_that_ended_does_not_leave_a_call_on_the_screen(self):
        self.open({"status": "Listening", "phase": "listening", "stop_enabled": True, "meter": 0.5})
        self.page.locator("#voice").focus()
        self.page.evaluate("answer => window.send(answer)", {
            "number": 9, "full": True, "chat": 0, "shown": True, "state": STATE, "entries": [], "first": 1,
            "gone": True, "closed": False})
        expect(self.page.locator("#gone")).to_have_text(
            "The app stopped working. Close the window and open it again.")
        expect(self.page.locator("#state-word")).to_have_text("Problem")
        expect(self.page.locator("#status")).to_have_text("")
        self.page.locator("#call").click(position={"x": 5, "y": 5})  # Takes the focus from the list
        self.assertEqual(self.enabled(), [])


class ControlTests(PageTest):
    def test_a_status_that_repeats_the_state_is_said_once(self):
        self.open()
        status, word = self.page.locator("#status"), self.page.locator("#state-word")
        look = "element => getComputedStyle(element).opacity"
        places = []
        for state, repeats in (({"status": "Listening", "phase": "listening"}, True),
                               ({"status": "Connected"}, False),
                               ({"status": "Connecting…", "phase": "connecting"}, True),
                               ({"status": "Turning on the microphone…"}, False)):
            self.send(state)
            with self.subTest(state=state):
                expect(status).to_have_text(state["status"])  # Still there for a screen reader, which reads this one
                self.assertEqual(status.evaluate(look), "0" if repeats else "1")
                self.assertEqual(word.get_attribute("aria-hidden"), str(repeats).lower())
                expect(word).to_be_visible()
                places.append((status.bounding_box()["height"], self.page.locator("#main").bounding_box()["y"]))
        self.assertEqual(len(set(places)), 1, places)

    def test_the_main_button_says_what_it_meant(self):
        self.open()
        main = self.page.locator("#main")
        for state, label, intent in (({}, "Start call", "start"),
                                     ({"start_enabled": False, "stop_enabled": True}, "End call", "end"),
                                     ({"stop_enabled": False, "talk_label": "Send"}, "Send", "send")):
            self.send(state)
            expect(main).to_have_text(label)
            main.click()
            self.assertEqual(self.calls("press")[-1], [intent])
        main.dblclick()  # A second click still means Send, which then does nothing
        self.assertEqual(self.calls("press")[-2:], [["send"], ["send"]])
        self.assertEqual(self.calls("talk"), [])

    def test_escape_interrupts_when_allowed_and_keys_press_only_the_focused_button(self):
        self.open()
        self.page.keyboard.press("Escape")
        self.page.keyboard.press("Space")
        self.page.keyboard.press("Enter")
        self.assertEqual(self.calls(), [])
        self.send({"interrupt_enabled": True, "replay_enabled": True})
        self.page.keyboard.press("Escape")
        self.page.locator("#replay").focus()
        self.page.keyboard.press("Space")
        self.page.keyboard.press("Enter")
        self.assertEqual(self.calls(), [["interrupt"], ["replay"], ["replay"]])

    def test_tab_reaches_every_control(self):
        self.open({"interrupt_enabled": True, "replay_enabled": True, "agent_on": True, "talk_enabled": True},
                  [entry(1, "you", "Hello")])
        reached = set()
        for _ in range(20):
            self.page.keyboard.press("Tab")
            reached.add(self.page.evaluate("document.activeElement.id || document.activeElement.tagName"))
        self.assertLessEqual({"open-settings", "voice", "refresh", "toggle-chat", "clear", "entries", "main",
                              "interrupt", "replay", "talk", "SUMMARY"}, reached)

    def test_agent_controls_and_device_problems(self):
        self.open()
        expect(self.page.locator("#talk")).to_be_hidden()
        self.send({"agent_on": True, "agent_name": "Lead (t4)", "talk_enabled": True, "mic_lost": True,
                   "speaker_lost": True, "reconnect_enabled": True, "memory_warnings": "Memory is 90% full."})
        expect(self.page.locator("#talk")).to_be_visible()
        expect(self.page.locator("#agent")).to_have_text("Agent voice: Lead (t4)")
        for selector in ("#mic-alert", "#speaker-alert", "#memory-warnings"):
            expect(self.page.locator(selector)).to_be_visible()
        self.page.locator("#mic-alert-reconnect").click()
        self.send({"microphones": {"request": 1, "labels": ["Windows default", "USB mic (2)"], "problem": ""}})
        self.page.locator("#mic-choice").select_option("USB mic (2)")
        self.page.locator("#mic-connect").click()
        self.assertEqual(self.calls("reconnect_microphone"), [[1, "USB mic (2)"]])
        expect(self.page.locator("#mic-panel")).to_be_hidden()

    def test_an_open_voice_list_stays_put(self):
        self.open()
        picker = self.page.locator("#voice")
        picker.focus()
        options = [{"id": "three", "label": "Cam"}, {"id": "one", "label": "Ann"}]
        self.send({"voice_options": options})
        self.assertEqual(picker.locator("option").all_text_contents(), ["Ann", "Bob"])
        self.page.locator("#refresh").focus()
        self.assertEqual(picker.locator("option").all_text_contents(), ["Cam", "Ann"])
        self.assertEqual(picker.input_value(), "one")
        picker.select_option("three")
        self.assertEqual(self.calls("choose_voice"), [["three"]])
        self.send({"meter": 0.2})
        self.assertEqual(picker.input_value(), "three")  # Not put back before Python answers
        self.send({"voice_note": "Could not save that voice, so the previous one is still in use."})
        self.assertEqual(picker.input_value(), "one")


class SettingsTests(PageTest):
    def test_key_fields_send_untouched_typed_or_removed(self):
        self.open()
        self.page.locator("#open-settings").click()
        for field in ("#openai-key", "#eleven-key"):
            self.assertEqual(self.page.locator(field).input_value(), "")
            self.assertEqual(self.page.locator(field).get_attribute("type"), "password")
        openai = self.page.locator('.key[data-service="openai"]')
        eleven = self.page.locator('.key[data-service="eleven"]')
        expect(eleven.locator(".remove")).to_be_hidden()  # Nothing is saved here to remove
        openai.locator(".remove").click()
        expect(openai.locator(".removal")).to_be_visible()
        openai.locator(".test").click()
        openai.locator(".remove").click()  # Undo
        openai.locator(".test").click()
        openai.locator(".remove").click()
        self.page.locator("#eleven-key").fill("typed-secret")
        eleven.locator(".reveal").click()
        self.assertEqual(self.page.locator("#eleven-key").get_attribute("type"), "text")
        eleven.locator(".test").click()
        self.assertEqual(self.calls("test_key"), [["openai", ""], ["openai", None], ["eleven", "typed-secret"]])
        self.page.evaluate("window.results.save = 1")
        self.page.locator("#save").click()
        self.assertEqual(self.calls("save"), [[{"openai": "", "eleven": "typed-secret", "voice": "one",
                                                "input": "Windows default", "output": "Windows default"}]])
        self.assertEqual(self.page.locator("#eleven-key").input_value(), "typed-secret")
        self.send({"saved": {"number": 1, "ok": True}})
        self.assertEqual(self.page.locator("#eleven-key").input_value(), "")
        expect(openai.locator(".removal")).to_be_hidden()

    def test_a_failed_save_keeps_what_was_typed(self):
        self.open()
        self.page.locator("#open-settings").click()
        self.page.locator("#openai-key").fill("typed-secret")
        self.page.evaluate("window.results.save = 1")
        self.page.locator("#save").click()
        self.send({"saved": {"number": 1, "ok": False}, "settings_status": "Could not save."})
        self.assertEqual(self.page.locator("#openai-key").input_value(), "typed-secret")
        expect(self.page.locator("#settings-status")).to_have_text("Could not save.")

    def test_leaving_with_unsaved_changes_asks_in_the_page(self):
        self.open()
        self.page.locator("#open-settings").click()
        self.page.locator("#back").click()  # Nothing changed
        expect(self.page.locator("#call")).to_be_visible()
        self.page.locator("#open-settings").click()
        self.page.locator("#output").select_option("USB speakers")
        self.page.locator("#back").click()
        expect(self.page.locator("#confirm")).to_be_visible()
        expect(self.page.locator("#confirm-keep")).to_be_focused()
        self.page.locator("#confirm-keep").click()
        expect(self.page.locator("#settings")).to_be_visible()
        self.page.locator("#back").click()
        self.page.locator("#confirm-discard").click()
        expect(self.page.locator("#call")).to_be_visible()
        expect(self.page.locator("#open-settings")).to_be_focused()
        self.page.locator("#open-settings").click()
        self.assertEqual(self.page.locator("#output").input_value(), "Windows default")
        self.assertEqual(self.calls("save"), [])

    def test_a_missing_key_starts_the_setup_which_saves_keys_before_the_voice(self):
        self.open({"setup": True})
        expect(self.page.locator("#settings-title")).to_have_text("Set up Workspace Voice")
        expect(self.page.locator("#voice-section")).to_be_hidden()
        self.page.locator("#openai-key").fill("typed-secret")
        self.page.evaluate("window.results.save = 1")
        self.page.locator("#save").click()
        self.send({"saved": {"number": 1, "ok": True}})
        expect(self.page.locator("#voice-section")).to_be_visible()
        expect(self.page.locator("#devices-section")).to_be_visible()
        expect(self.page.locator("#keys-section")).to_be_hidden()
        self.page.evaluate("window.results.save = 2")
        self.page.locator("#save").click()
        self.send({"saved": {"number": 2, "ok": True}})
        expect(self.page.locator("#call")).to_be_visible()

    def test_the_engine_can_ask_for_the_settings(self):
        self.open()
        self.send({"settings_wanted": 1, "settings_status": "Enter both API keys and click Save settings."})
        expect(self.page.locator("#settings")).to_be_visible()

    def test_an_unsaved_choice_survives_new_lists(self):
        self.open()
        self.page.locator("#open-settings").click()
        self.page.evaluate("window.results.save = 1")
        voice = self.page.locator("#settings-voice")
        voice.select_option("two")
        self.page.locator("#input").select_option("USB mic")
        self.page.locator("#output").select_option("USB speakers")
        self.page.locator("#save").focus()
        shown = "select => select.selectedOptions[0].text"
        ann, bob, cam = ({"id": "one", "label": "Ann"}, {"id": "two", "label": "Bob"}, {"id": "three", "label": "Cam"})
        for options, label in (([cam, ann, bob], "Bob"),
                               ([cam, ann], "Bob (not in your voice list)"),
                               ([ann], "Bob (not in your voice list)"),  # Not said twice
                               ([ann, {"id": "two", "label": "Bobby"}], "Bobby")):
            self.send({"voice_options": options, "input_options": ["Windows default", "New mic"],
                       "output_options": ["New speakers", "Windows default", "USB speakers"]})
            self.assertEqual((voice.input_value(), voice.evaluate(shown)), ("two", label))
            self.assertEqual(self.page.locator("#input").evaluate(shown), "USB mic (unavailable)")
            self.assertEqual(self.page.locator("#output").evaluate(shown), "USB speakers")
            self.page.locator("#save").click()
            self.assertEqual(self.calls("save")[-1], [{"openai": None, "eleven": None, "voice": "two",
                                                       "input": "USB mic", "output": "USB speakers"}])
            self.send({"saved": {"number": 1, "ok": False}})
        self.page.locator("#back").click()
        self.page.locator("#confirm-discard").click()
        self.page.locator("#open-settings").click()
        self.assertEqual(voice.input_value(), "one")
        self.assertEqual(self.page.locator("#input").input_value(), "Windows default")

    def test_a_sample_without_sound_is_reported(self):
        self.open()
        self.page.locator("#open-settings").click()
        self.page.evaluate('''() => {
            window.decoded = { length: 0, numberOfChannels: 1, getChannelData: () => new Float32Array(0) };
            OfflineAudioContext.prototype.decodeAudioData = async () => window.decoded;
        }''')
        self.send({"preview": {"number": 1, "stage": "sample"}})  # Python has nothing to decode
        self.page.wait_for_function("() => window.calls.filter((call) => call[0] === 'preview_failed').length === 1")
        self.page.evaluate("window.results.preview_sample = 'AAAA'")
        self.send({"preview": {"number": 2, "stage": "sample"}})
        self.page.wait_for_function("() => window.calls.filter((call) => call[0] === 'preview_failed').length === 2")
        self.page.evaluate("window.decoded.length = 10; window.decoded.numberOfChannels = 0")
        self.send({"preview": {"number": 3, "stage": "sample"}})
        self.page.wait_for_function("() => window.calls.filter((call) => call[0] === 'preview_failed').length === 3")
        self.assertEqual(self.calls("preview_failed"), [[1], [2], [3]])
        self.assertEqual(self.calls("preview_play"), [])

    def test_preview_decodes_to_mono_24_khz_and_stops(self):
        sound = io.BytesIO()
        with wave.open(sound, "wb") as output:
            output.setnchannels(2)
            output.setsampwidth(2)
            output.setframerate(24000)
            output.writeframes(struct.pack("<hh", 16000, 8000) * 2400)
        self.open()
        self.page.locator("#open-settings").click()
        self.page.locator("#output").select_option("USB speakers")
        self.page.locator("#use-id").click()
        self.page.locator("#voice-id").fill(" other ")
        self.page.locator("#preview").click()
        self.assertEqual(self.calls("preview"), [["other", None, "USB speakers"]])
        self.page.evaluate("data => window.results.preview_sample = data", base64.b64encode(sound.getvalue()).decode())
        self.send({"preview": {"number": 1, "stage": "sample"}})
        self.page.wait_for_function("() => window.calls.some((call) => call[0] === 'preview_play')")
        [[number, data]] = self.calls("preview_play")
        samples = struct.unpack(f"<{len(base64.b64decode(data)) // 2}h", base64.b64decode(data))
        self.assertEqual((number, len(samples)), (1, 2400))
        self.assertTrue(all(abs(sample - 12000) <= 2 for sample in samples), samples[:5])
        self.send({"preview": {"number": 1, "stage": "playing"}, "preview_enabled": True})
        expect(self.page.locator("#preview")).to_have_text("Stop preview")
        self.page.locator("#preview").click()
        self.assertEqual(self.calls("stop_preview"), [[]])

    def test_a_sample_that_cannot_be_read_is_reported(self):
        self.open()
        self.page.locator("#open-settings").click()
        self.page.evaluate("data => window.results.preview_sample = data", base64.b64encode(b"no sound").decode())
        self.send({"preview": {"number": 3, "stage": "sample"}})
        self.page.wait_for_function("() => window.calls.some((call) => call[0] === 'preview_failed')")
        self.assertEqual(self.calls("preview_failed"), [[3]])
        self.problems.clear()  # The browser may report the failed decoding itself


if __name__ == "__main__":
    unittest.main()
