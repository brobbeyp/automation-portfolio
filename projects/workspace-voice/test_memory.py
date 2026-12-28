"""Offline memory checks. Run with python -B -m unittest test_memory."""

import asyncio
from datetime import date
import json
from pathlib import Path
import queue
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import memory
from memory import (FACT_LIMIT, MEMORY_LIMIT, MemoryProblem, MemoryStore, describe_memory, entry,
                    run_memory_tool)
from voice import INSTRUCTIONS, MAX_TOOL_ROUNDS, TOOLS_SKIPPED, VoiceSession


TODAY = date.today().isoformat()


def reference(line):
    return entry(line)[0]


def listed(store):
    """The references the model is shown, by memory text."""
    lines = [line for line in describe_memory(store)[0].split("\n") if line.startswith("[")]
    return {line.split("] ", 1)[1]: line[1:].split("] ")[0] for line in lines}


def run_tool(store, name, **arguments):
    worked, *rest = run_memory_tool(store, name, json.dumps(arguments))
    return worked, rest[-1]


class ReferenceTests(unittest.TestCase):
    """The model reuses references from its own earlier calls, so they must survive the app's updates."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "memories.md"
        self.store = MemoryStore(self.path)
        run_tool(self.store, "save_memory", fact="Nora lives in Halifax")
        self.nora = listed(self.store)[f"{TODAY}: Nora lives in Halifax"]

    def update(self, reference, fact):
        worked, result = run_tool(self.store, "update_memory", reference=reference, fact=fact)
        self.assertTrue(worked, result)

    def facts(self):
        return [entry(line)[2] for line in self.path.read_text(encoding="utf-8").split("\n") if entry(line)]

    def test_first_reference_still_works_after_a_chain_of_updates(self):
        self.update(self.nora, "Nora lives in Toronto")
        self.update(self.nora, "Nora lives in Oslo")
        self.assertEqual(self.facts(), ["Nora lives in Oslo"])
        self.assertTrue(run_tool(self.store, "forget_memory", reference=self.nora)[0])
        self.assertEqual(self.facts(), [])

    def test_listed_reference_works_after_an_update(self):
        self.update(self.nora, "Nora lives in Toronto")
        self.update(listed(self.store)[f"{TODAY}: Nora lives in Toronto"], "Nora lives in Oslo")
        self.update(self.nora, "Nora lives in Rome")
        self.assertEqual(self.facts(), ["Nora lives in Rome"])

    def test_change_and_change_back(self):
        self.update(self.nora, "Nora lives in Toronto")
        self.update(self.nora, "Nora lives in Halifax")
        self.update(self.nora, "Nora lives in Oslo")
        self.assertEqual(self.facts(), ["Nora lives in Oslo"])

    def test_reference_never_moves_to_a_new_entry_with_the_old_text(self):
        self.update(self.nora, "Nora lives in Toronto")
        run_tool(self.store, "save_memory", fact="Nora lives in Halifax")
        run_tool(self.store, "forget_memory", reference=self.nora)
        self.assertEqual(self.facts(), ["Nora lives in Halifax"])
        self.assertFalse(run_tool(self.store, "forget_memory", reference=self.nora)[0])
        self.assertEqual(self.facts(), ["Nora lives in Halifax"])

    def test_forgotten_reference_does_not_return_with_the_same_fact(self):
        run_tool(self.store, "forget_memory", reference=self.nora)
        run_tool(self.store, "save_memory", fact="Nora lives in Halifax")
        self.assertFalse(run_tool(self.store, "forget_memory", reference=self.nora)[0])
        self.assertEqual(self.facts(), ["Nora lives in Halifax"])

    def test_hand_edit_after_an_update_is_refused(self):
        self.update(self.nora, "Nora lives in Toronto")
        self.path.write_text("- Nora lives in Toronto, Ohio\n- Other\n", encoding="utf-8")
        for name, extra in (("forget_memory", {}), ("update_memory", {"fact": "x"})):
            self.assertFalse(run_tool(self.store, name, reference=self.nora, **extra)[0])
        self.assertEqual(self.facts(), ["Nora lives in Toronto, Ohio", "Other"])

    def test_results_give_the_model_what_it_needs_to_continue(self):
        for name, extra in (("save_memory", {}), ("update_memory", {"reference": self.nora})):
            result = run_tool(self.store, name, fact="Nora has a dog", **extra)[1]
            self.assertIn(listed(self.store)[f"{TODAY}: Nora has a dog"], json.dumps(result))
        result = json.dumps(run_tool(self.store, "forget_memory", reference="0000")[1])
        self.assertIn("Nora has a dog", result)
        self.assertIn(listed(self.store)[f"{TODAY}: Nora has a dog"], result)

    def test_update_to_an_existing_fact_merges(self):
        self.path.write_text("- 2020-01-01: likes tea\n- likes coffee\n- other\n", encoding="utf-8")
        old = listed(self.store)["likes coffee"]
        self.update(old, "Likes tea")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "- 2020-01-01: likes tea\n- other\n")
        self.assertTrue(run_tool(self.store, "forget_memory", reference=old)[0])
        self.assertEqual(self.facts(), ["other"])


class StoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "new folder" / "memories.md"
        self.store = MemoryStore(self.path)

    def write(self, text):
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_bytes(text if isinstance(text, bytes) else text.encode())

    def text(self):
        return self.path.read_bytes().decode()

    def test_save_update_and_forget(self):
        self.assertEqual(self.store.save("Sam plays\n the  cello.")[0], "Remembered: Sam plays the cello.")
        line = f"- {TODAY}: Sam plays the cello."
        self.assertEqual(self.text(), f"{memory.HEADING}\n\n{line}\n")
        self.store.update(reference(line), "Sam plays the viola.")
        self.assertEqual(self.text(), f"{memory.HEADING}\n\n- {TODAY}: Sam plays the viola.\n")
        self.assertEqual(self.store.forget(f"[{reference(line)}]")[0],
                         "Forgot: Sam plays the viola.")
        self.assertEqual(self.text(), f"{memory.HEADING}\n\n")
        self.assertEqual(len(list(self.path.parent.iterdir())), 1)

    def test_hand_edited_file_is_understood_and_other_lines_are_untouched(self):
        original = ("\ufeff# My notes\r\n\r\n* 2025-01-02:   Likes  tea\r\nno bullet or date\r\n"
                    "---\r\n  - indented\n+ unix line\r\n- caf\u00e9 last line without an ending")
        self.write(original)
        text, notice = describe_memory(self.store)
        listed = [line.split("] ", 1)[1] for line in text.split("\n") if line.startswith("[")]
        self.assertEqual(listed, ["2025-01-02: Likes tea", "no bullet or date", "indented", "unix line",
                                  "caf\u00e9 last line without an ending"])
        self.assertEqual(notice, "")
        self.store.save("New fact")
        self.assertEqual(self.text(), f"{original}\r\n- {TODAY}: New fact\r\n")
        self.store.update(reference("no bullet or date"), "Changed")
        self.store.forget(reference("- indented"))
        self.assertEqual(self.text(), f"{original}\r\n- {TODAY}: New fact\r\n"
                         .replace("no bullet or date", f"- {TODAY}: Changed").replace("  - indented\n", ""))

    def test_every_kind_of_line_ending_separates_memories(self):
        for original in ("- a\r- b\r- c\r", "- a\n- b\n- c\n", "- a\r\n- b\r\n- c\r\n", "- a\r- b\r\n\n- c"):
            with self.subTest(original=original):
                self.write(original)
                self.assertEqual(list(listed(self.store)), ["a", "b", "c"])
                self.store.forget(listed(self.store)["b"])
                left = self.text()
                self.assertEqual(left, original.replace("- b\r\n", "").replace("- b\r", "").replace("- b\n", ""))
                self.store.save("d")
                self.assertTrue(self.text().startswith(left))
                self.assertEqual(list(listed(self.store)), ["a", "c", f"{TODAY}: d"])

    def test_reference_never_hits_a_line_edited_since(self):
        self.write("- a fact\n- b fact\n")
        old = reference("- a fact")
        self.write("- inserted\n- a fact changed\n- b fact\n")
        for change in (lambda: self.store.forget(old), lambda: self.store.update(old, "x")):
            with self.assertRaisesRegex(MemoryProblem, "not found"):
                change()
        self.assertEqual(self.text(), "- inserted\n- a fact changed\n- b fact\n")
        self.store.forget(reference("- b fact"))
        self.assertEqual(self.text(), "- inserted\n- a fact changed\n")

    def test_edit_made_during_a_change_is_kept(self):
        self.write("- first\n")
        read, reads = self.store.read, []

        def edited_meanwhile():
            reads.append(None)
            if len(reads) == 2:
                self.write("- first\n- typed by hand\n")
            return read()

        with patch.object(self.store, "read", edited_meanwhile):
            self.store.save("second")
        self.assertEqual(self.text(), f"- first\n- typed by hand\n- {TODAY}: second\n")

    def test_simultaneous_saves_all_survive(self):
        threads = [threading.Thread(target=self.store.save, args=(f"fact {n}",)) for n in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(entry(line) is not None for line in self.text().split("\n")), 20)

    def test_repeated_fact_is_not_saved_twice(self):
        self.write("- 2020-01-01: Likes tea\n")
        self.assertEqual(self.store.save("likes tea"), ("", reference("- 2020-01-01: Likes tea")))
        self.assertEqual(self.text(), "- 2020-01-01: Likes tea\n")

    def test_limit_refuses_saves_without_changing_the_file(self):
        room = MEMORY_LIMIT - len(f"- {TODAY}: ") - 1 - 5
        self.write("# Headings are free\n" + "- " + "x" * (room - 3) + "\n")
        before = self.text()
        with self.assertRaisesRegex(MemoryProblem, "full"):
            self.store.save("123456")
        self.assertEqual(self.text(), before)
        self.store.save("12345")
        self.assertEqual(memory.size(self.text().split("\n")), MEMORY_LIMIT)
        with self.assertRaisesRegex(MemoryProblem, "full"):
            self.store.update(reference(f"- {TODAY}: 12345"), "123456")
        self.store.update(reference(f"- {TODAY}: 12345"), "1234")

    def test_file_over_the_limit_can_still_shrink(self):
        big = "- " + "x" * MEMORY_LIMIT
        self.write(f"{big}\n- 2020-01-01: something fairly long\n")
        with self.assertRaisesRegex(MemoryProblem, "full"):
            self.store.save("more")
        self.store.update(reference("- 2020-01-01: something fairly long"), "short")
        self.store.forget(reference(big))
        self.assertEqual(self.text(), f"- {TODAY}: short\n")

    def test_warning_starts_at_eighty_percent(self):
        for used, expected in ((MEMORY_LIMIT * 8 // 10 - 1, ""), (MEMORY_LIMIT * 8 // 10, "80% full")):
            self.write("- " + "x" * (used - 3) + "\n")
            self.assertIn(expected, describe_memory(self.store)[1])
            self.assertEqual(bool(describe_memory(self.store)[1]), bool(expected))

    def test_over_limit_file_loads_whole_entries_and_reports_the_rest(self):
        lines = [f"- {n:03} " + "x" * 993 for n in range(10)]
        self.write("\n".join(lines) + "\n- small\n")
        text, notice = describe_memory(self.store)
        listed = [line for line in text.split("\n") if line.startswith("[")]
        self.assertEqual(len(listed), 8)
        self.assertTrue(all(line.endswith("x" * 993) or line.endswith("small") for line in listed))
        self.assertIn("3 of 11 memories are left out", notice)
        self.assertIn("3 more did not fit", text)

    def test_unreadable_file_is_reported_and_never_overwritten(self):
        for damaged in (b"\xff\xfe-\x00 \x00a\x00", b"- caf\xe9\n", b"-\x00 \x00a\x00"):
            self.write(damaged)
            text, notice = describe_memory(self.store)
            self.assertIn("Memory is unavailable", text)
            self.assertIn("could not be read" if damaged[0] != 45 or b"\xe9" in damaged else "not plain", notice)
            for change in (lambda: self.store.save("x"), lambda: self.store.update("a", "x"),
                           lambda: self.store.forget("a"), self.store.create):
                try:
                    change()
                except MemoryProblem:
                    pass
            self.assertEqual(self.path.read_bytes(), damaged)
        with patch.object(Path, "read_bytes", side_effect=PermissionError):
            self.assertIn("unavailable", describe_memory(self.store)[1])

    def test_failed_write_leaves_the_file_and_no_leftovers(self):
        self.write("- kept\n")
        for method in ("replace", "write_bytes"):
            with patch.object(Path, method, side_effect=PermissionError):
                with self.assertRaisesRegex(MemoryProblem, "could not be written"):
                    self.store.save("new")
        self.assertEqual(self.text(), "- kept\n")
        self.assertEqual(len(list(self.path.parent.iterdir())), 1)

    def test_long_empty_and_secret_facts_are_refused(self):
        self.store.save("x" * FACT_LIMIT)
        for fact, expected in (("x" * (FACT_LIMIT + 1), "301 characters"), (" \n", "no fact"),
                               ("Key is sk-proj-abcdefghijklmnop", "looks like"),
                               ("Card 4111 1111 1111 1111", "looks like"), ("SSN 123-45-6789", "looks like"),
                               ("bad \ud800 text", "damaged")):
            with self.subTest(fact=fact), self.assertRaisesRegex(MemoryProblem, expected):
                self.store.save(fact)
        self.store.save("Trip is 2027-03-04 2027-03-09, call 518-555-0100")

    def test_secrets_are_refused_and_ordinary_facts_are_not(self):
        for fact in ("Card 4111.1111.1111.1111", "Card 4111-1111-1111-1111 12/27", "Amex 378282246310005",
                     "AWS key AKIAIOSFODNN7EXAMPLE", "Key AIzaSyA1234567890abcdefghijklmnopqrstu",
                     "Token github_pat_11ABCDEFG0abcdefghij", "IBAN DE89370400440532013000",
                     "IBAN GB82 WEST 1234 5698 7654 32 for rent", "Password is hunter2",
                     "The wifi password for the cabin is blue42", "His password is swordfish.", "Bank PIN is 4821",
                     "The wifi password is Tulip-Harbor and the network is Lamp",
                     'The email password is "blue tulip harbor" for now', "Wifi pass is hunter2",
                     "The door code is 4821", "Alarm code for the shop: 99 31", "The gate access code is 7734#"):
            with self.subTest(fact=fact), self.assertRaises(MemoryProblem):
                self.store.save(fact)
        self.assertFalse(self.path.exists())
        for fact in ("Call 001 44 20 7946 0958 12", "Call +44 20 7946 0958 or +1 518 555 0100 4242",
                     "Lived there in 2021 2022 2023 2024", "Trip is 2027-03-04 to 2027-03-09",
                     "Saving $1,250,000.00 by 2040", "The user wants to start using a password manager",
                     "The user's password is too weak to keep", "The bowling pin is 15 inches tall",
                     "Flight BA2490 on 12.03.2027 at 10.45",
                     "The user forgot the password for the old laptop and it was reset",
                     "The email password was changed", "Her bus pass is 40 dollars", "The mountain pass is closed",
                     "The area code is 518", "The dress code is casual", "The door code is changed every 3 months",
                     "The alarm code was changed in 2024", "The user learned to code at 14"):
            with self.subTest(fact=fact):
                self.store.save(fact)

    def test_tool_calls_report_success_and_bad_arguments(self):
        good = json.dumps({"fact": "Likes tea"})
        self.assertEqual(run_memory_tool(self.store, "save_memory", good), (True, "Remembered: Likes tea", {
            "ok": True, "result": "Remembered: Likes tea", "reference": reference(f"- {TODAY}: Likes tea")}))
        for name, arguments in (("save_memory", "{"), ("save_memory", None), ("save_memory", "[]"),
                                ("save_memory", '{"fact": 5}'), ("other", good),
                                ("update_memory", good), ("forget_memory", good), (None, good)):
            with self.subTest(name=name, arguments=arguments):
                worked, message, _ = run_memory_tool(self.store, name, arguments)
                self.assertFalse(worked)
                self.assertIn("nothing was changed", message)

    def test_instructions_have_the_date_and_say_when_empty(self):
        text, notice = describe_memory(self.store)
        self.assertIn(str(date.today().year), text)
        self.assertIn("none yet", text)
        self.assertEqual(notice, "")
        self.assertFalse(self.path.exists())


def call(name="save_memory", call_id="c1", **arguments):
    return {"type": "function_call", "name": name, "call_id": call_id,
            "arguments": json.dumps(arguments)}


INTERIM = {"type": "message", "phase": "commentary"}
ACTIVE = "conversation_already_has_active_response"


def started(name="r1"):
    return json.dumps({"type": "response.created", "response": {"id": name}})


def finished(*output, name="r1", status="completed"):
    return json.dumps({"type": "response.done", "response": {"id": name, "status": status, "output": output}})


def words(text, name="r1", item="m1", phase=None):
    """One message as the API streams it: the item, with any phase, comes before its text."""
    message = {"id": item, "type": "message", **({"phase": phase} if phase else {})}
    return [json.dumps({"type": "response.output_item.added", "response_id": name, "item": message}),
            json.dumps({"type": "response.output_text.delta", "response_id": name, "item_id": item, "delta": text})]


def refused(request, code=ACTIVE):
    return json.dumps({"type": "error", "error": {
        "type": "invalid_request_error", "code": code, "event_id": request}})


class ToolTurnTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "memories.md"
        self.events = queue.SimpleQueue()
        self.commands = queue.SimpleQueue()
        self.stop = threading.Event()
        self.session = VoiceSession({"input": None, "memory": MemoryStore(self.path)},
                                    self.events, self.stop, self.commands, lambda: "voice")
        self.sent = []
        self.spoken = []
        self.speaking = asyncio.Event()
        self.speaking.set()

        async def send(kind, **payload):
            self.sent.append((kind, payload))

        async def speak(text, voice, generation, user_stopped):
            words = ""
            while (delta := await text.get()) is not None:
                words += delta
            await self.speaking.wait()
            self.spoken.append(words)

        self.send = send
        self.session.speak = speak

    def kinds(self):
        return [kind for kind, _ in self.sent]

    def results(self):
        return [json.loads(payload["item"]["output"]) for kind, payload in self.sent
                if kind == "conversation.item.create"]

    def requests(self):
        return [payload["event_id"] for kind, payload in self.sent if kind == "response.create"]

    def shown(self, wanted):
        """Every value of one kind of event so far."""
        found = []
        while not self.events.empty():
            name, value = self.events.get()
            if name == wanted:
                found.append(value)
        return found

    async def play(self, *events):
        """Feed raw events. A callable runs at that point, such as for a user turn."""
        async def source():
            for event in events:
                if callable(event):
                    await event()
                else:
                    yield event

        await self.feed(source())

    def notices(self):
        found = []
        while not self.events.empty():
            name, value = self.events.get()
            if name == "memory":
                found.append(value)
        return found

    async def reply(self, *calls, text="", status="completed", name="r1"):
        """Feed one whole response through the receiver."""
        async def events():
            yield json.dumps({"type": "response.created", "response": {"id": name}})
            if text:
                yield json.dumps({"type": "response.output_text.delta", "response_id": name, "delta": text})
            yield json.dumps({"type": "response.done", "response": {"id": name, "status": status, "output": calls}})

        await self.feed(events())

    async def feed(self, events):
        self.stop.set()  # Lets receive return at the end instead of reporting a disconnect
        await self.session.receive(events, self.send)
        self.stop.clear()

    async def tick(self):
        """Run the control loop briefly, as during a call."""
        audio = SimpleNamespace(
            RawInputStream=lambda **options: SimpleNamespace(start=lambda: None, close=lambda: None, active=True),
            PortAudioError=OSError, query_devices=lambda index, kind: {"name": "mic"})
        task = asyncio.create_task(self.session.controls(self.send, audio, None))
        await asyncio.sleep(0.1)
        self.stop.set()
        await task
        self.stop.clear()

    def take_turn(self, transcript, item="u"):
        self.session.pending_turns[item] = (False, None)
        return self.session.resolve_turn(item, transcript, self.send)

    async def test_interrupt_before_an_ordinary_reply_starts_stops_only_that_reply(self):
        await self.take_turn("Tell me a story")
        self.commands.put(("interrupt", None))
        await self.tick()
        await self.reply(text="Once upon a time.")
        self.assertIn(("response.cancel", {"response_id": "r1"}), self.sent)
        await self.take_turn("What time is it?")
        self.assertEqual(self.kinds().count("response.create"), 2)
        await self.reply(text="Noon.", name="r2")
        await self.tick()
        self.assertEqual(self.spoken, ["Noon."])
        self.assertNotIn(("response.cancel", {"response_id": "r2"}), self.sent)

    async def test_interrupt_before_a_follow_up_starts_stops_it(self):
        await self.reply(call(fact="One"))
        self.commands.put(("interrupt", None))
        await self.tick()
        self.assertEqual(self.kinds().count("response.create"), 1)
        await self.reply(text="Saved.", name="r2")
        await self.tick()
        self.assertEqual(self.spoken, [])

    async def test_result_of_an_overtaken_save_is_sent_before_the_next_reply_is_requested(self):
        async def events():
            yield json.dumps({"type": "response.created", "response": {"id": "r1"}})
            await self.take_turn("And what is two plus two?")
            yield json.dumps({"type": "response.done", "response": {
                "id": "r1", "status": "completed", "output": [call(fact="No")]}})

        await self.feed(events())
        await self.tick()
        self.assertEqual(self.kinds(), ["response.cancel", "conversation.item.create", "response.create"])

    async def test_next_reply_is_requested_even_if_the_old_one_never_ends(self):
        async def events():
            yield json.dumps({"type": "response.created", "response": {"id": "r1"}})

        await self.feed(events())
        await self.take_turn("And what is two plus two?")
        with patch("voice.CANCEL_TIMEOUT", 0, create=True):
            self.session.turn_hold = 0
            await self.tick()
        self.assertEqual(self.kinds(), ["response.cancel", "response.create"])

    async def test_new_session_waits_for_a_save_the_old_one_left_running(self):
        started = threading.Event()
        real = memory.run_memory_tool

        def slow(*args):
            started.set()
            time.sleep(0.4)
            return real(*args)

        self.path.write_text("- " + "x" * (MEMORY_LIMIT * 8 // 10) + "\n", encoding="utf-8")
        with patch("voice.run_memory_tool", slow):
            task = asyncio.create_task(self.reply(call(fact="Sam plays the cello.")))
            await asyncio.to_thread(started.wait, 5)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.session.config.update(model="test", openai_key="fake")  # Shared across a reconnect, as in App.run
            session = VoiceSession(self.session.config, self.events, self.stop, self.commands,
                                   lambda: "voice")
            with patch("websockets.asyncio.client.connect", side_effect=OSError), self.assertRaises(OSError):
                await session.run()
        self.assertIn("Sam plays the cello.", session.instructions)
        self.assertRegex(self.notices()[-1], "Remembered: Sam plays the cello.\n.*% full")

    async def test_silent_save_with_speech_needs_no_second_reply(self):
        await self.reply(call(fact="Sam plays the cello."), text="Lovely.")
        await self.tick()
        self.assertEqual(self.spoken, ["Lovely."])
        self.assertEqual([result["result"] for result in self.results()], ["Remembered: Sam plays the cello."])
        self.assertNotIn("response.create", self.kinds())
        self.assertEqual(self.notices(), ["Remembered: Sam plays the cello."])
        update = next(payload for kind, payload in self.sent if kind == "session.update")
        self.assertIn("Sam plays the cello.", update["session"]["instructions"])
        self.assertTrue(self.session.instructions.startswith(INSTRUCTIONS))

    async def test_follow_up_waits_for_speech_then_replies_once(self):
        self.speaking.clear()
        await self.reply(call("forget_memory", reference="missing"), text="Sure.")
        await self.tick()
        self.assertNotIn("response.create", self.kinds())
        self.speaking.set()
        await self.tick()
        self.assertEqual(self.kinds()[-1], "response.create")
        await self.reply(text="I could not find that.", name="r2")
        await self.tick()
        self.assertEqual(self.spoken, ["Sure.", "I could not find that."])
        self.assertEqual(self.kinds().count("response.create"), 1)

    async def test_words_before_a_tool_call_are_never_spoken_shown_or_replayed(self):
        await self.reply(text="Earlier reply.", name="r0")
        await self.tick()
        self.shown("text")
        await self.play(started(), *words("I'll note that.", phase="commentary"),
                        finished(INTERIM, call("forget_memory", reference="missing")))
        self.assertEqual(self.session.completed_reply, "Earlier reply.")
        await self.tick()
        self.assertEqual(self.shown("text"), [])
        self.assertEqual(self.spoken, ["Earlier reply."])
        await self.play(started("r2"), *words("I could not save it.", "r2", phase="final_answer"),
                        finished(name="r2"))
        await self.tick()
        self.assertEqual(self.spoken, ["Earlier reply.", "I could not save it."])
        self.assertEqual(self.session.completed_reply, "I could not save it.")
        self.assertEqual(len(self.requests()), 1)

    async def test_answer_after_commentary_is_spoken_at_once_and_needs_no_second_reply(self):
        final = {"type": "message", "phase": "final_answer"}

        async def check():
            await asyncio.sleep(0)
            self.assertEqual(self.shown("text"), ["Noon."])  # Before the response ends
            self.assertIsNotNone(self.session.synthesis)

        await self.play(started(), *words("Let me think.", phase="commentary"),
                        *words("Noon.", item="m2", phase="final_answer"), check,
                        finished(INTERIM, final, call(fact="One")))
        await self.tick()
        self.assertEqual(self.spoken, ["Noon."])
        self.assertEqual(self.requests(), [])

    async def test_commentary_alone_still_gets_one_answer(self):
        await self.play(started(), *words("Let me think.", phase="commentary"), finished(INTERIM))
        await self.tick()
        self.assertEqual(len(self.requests()), 1)
        await self.play(started("r2"), *words("Noon.", "r2"), finished({"type": "message"}, name="r2"))
        await self.tick()
        self.assertEqual(self.spoken, ["Noon."])
        self.assertEqual(len(self.requests()), 1)

    async def test_commentary_named_only_at_the_end_still_gets_an_answer(self):
        await self.play(started(), *words("Let me think."), finished(INTERIM))
        await self.tick()
        self.assertEqual(self.spoken, ["Let me think."])
        self.assertEqual(len(self.requests()), 1)

    async def test_replies_without_an_answer_are_bounded_and_end_with_a_status(self):
        for number in range(MAX_TOOL_ROUNDS + 3):
            name = f"r{number}"
            await self.play(started(name), *words("Hmm.", name, phase="commentary"), finished(INTERIM, name=name))
            await self.tick()
        self.assertEqual(len(self.requests()), MAX_TOOL_ROUNDS)
        self.assertIn("did not give an answer", self.shown("status")[-1])
        self.assertIsNone(self.session.reply_deadline)

    async def overtake(self):
        """A new turn whose reply is requested while the reply it interrupted is still active."""
        await self.play(started(), *words("A long story"))
        await self.take_turn("What is two plus two?")
        self.session.turn_hold = 0
        await self.tick()
        self.assertEqual(self.requests(), ["reply-1"])

    async def test_turn_refused_while_the_old_reply_ends_is_asked_again_once(self):
        await self.overtake()
        await self.play(refused("reply-1"))
        self.assertEqual(self.requests(), ["reply-1"])
        self.assertEqual(self.shown("status")[-1], "Thinking")
        await self.play(finished(status="cancelled"))
        self.assertEqual(self.requests(), ["reply-1", "reply-2"])
        self.assertIn("was interrupted", self.sent[-1][1]["response"]["instructions"])
        await self.reply(text="Four.", name="r2")
        await self.tick()
        self.assertEqual(self.spoken, ["Four."])
        self.assertEqual(len(self.requests()), 2)

    async def test_turn_is_asked_again_when_the_old_reply_ended_just_before_the_refusal(self):
        await self.overtake()
        with patch("voice.CANCEL_TIMEOUT", 0.02):
            await self.play(finished(status="cancelled"), refused("reply-1"))
            await self.tick()
        self.assertEqual(self.requests(), ["reply-1", "reply-2"])

    async def test_turn_refused_every_time_gives_up_with_a_status_and_the_call_goes_on(self):
        await self.overtake()
        with patch("voice.CANCEL_TIMEOUT", 0), patch("voice.MAX_REFUSALS", 3, create=True):
            for _ in range(4):
                await self.play(refused(self.requests()[-1]))
                await self.tick()
            await self.tick()
        self.assertEqual(len(self.requests()), 4)
        self.assertIn("Please say that again", self.shown("status")[-1])
        await self.play(finished(status="cancelled"))
        self.assertIsNone(self.session.reply_deadline)
        self.assertEqual(len(self.requests()), 4)
        await self.take_turn("Two plus two?", "u2")
        await self.reply(text="Four.", name="r2")
        await self.tick()
        self.assertEqual(self.spoken, ["Four."])

    async def test_interrupt_drops_a_refused_turn_that_is_waiting(self):
        await self.overtake()
        await self.play(refused("reply-1"))
        self.assertIsNotNone(self.session.turn_hold)
        self.commands.put(("interrupt", None))
        await self.tick()
        await self.play(finished(status="cancelled"))
        await self.tick()
        self.assertEqual(self.requests(), ["reply-1"])
        self.assertEqual(self.shown("status")[-1], "Ready")

    async def test_interrupt_before_the_refusal_arrives_means_no_retry(self):
        await self.overtake()
        self.commands.put(("interrupt", None))
        await self.tick()
        await self.play(refused("reply-1"), finished(status="cancelled"))
        await self.tick()
        self.assertEqual(self.requests(), ["reply-1"])
        self.assertEqual(self.shown("status")[-1], "Ready")
        self.assertIsNone(self.session.reply_deadline)

    async def test_new_turn_while_a_refused_one_waits_gets_one_reply(self):
        await self.overtake()
        await self.play(refused("reply-1"), lambda: self.take_turn("I mean three plus three", "u2"),
                        finished(status="cancelled"))
        await self.tick()
        self.assertEqual(self.requests(), ["reply-1", "reply-2"])

    async def test_refused_reply_does_not_end_the_call_later(self):
        for code, status in (("rate_limit_exceeded", "limiting requests"), ("server_error", "refused the reply")):
            with self.subTest(code=code):
                await self.take_turn("What time is it?")
                await self.play(refused(self.requests()[-1], code))
                self.assertIsNone(self.session.reply_deadline)
                self.assertIn(status, self.shown("status")[-1])
        await self.tick()
        self.assertEqual(len(self.requests()), 2)
        await self.take_turn("What time is it?")
        await self.reply(text="Noon.")
        await self.tick()
        self.assertEqual(self.spoken, ["Noon."])

    async def test_tool_only_reply_gets_an_answer_and_keeps_the_last_reply_for_replay(self):
        await self.reply(text="Earlier reply.", name="r0")
        await self.tick()
        await self.reply(call(fact="Sam plays the cello."))
        self.assertEqual(self.session.completed_reply, "Earlier reply.")
        self.commands.put(("replay", None))
        await self.tick()
        self.assertEqual(self.kinds()[-1], "response.create")
        self.assertEqual(self.spoken, ["Earlier reply."])
        self.commands.put(("interrupt", None))
        await self.tick()
        await self.reply(name="r2")
        self.commands.put(("replay", None))
        await self.tick()
        self.assertEqual(self.spoken, ["Earlier reply.", "Earlier reply."])

    async def test_several_calls_each_get_a_result_and_failure_gets_a_reply(self):
        await self.reply(call(fact="One"), call("forget_memory", "c2", reference="missing"),
                         {**call(call_id="c3"), "arguments": "{broken"}, text="Sure.")
        await self.tick()
        self.assertEqual([result["ok"] for result in self.results()], [True, False, False])
        self.assertEqual([payload["item"]["call_id"] for kind, payload in self.sent
                          if kind == "conversation.item.create"], ["c1", "c2", "c3"])
        self.assertEqual(self.kinds().count("response.create"), 1)
        self.assertIn("One", self.path.read_text())

    async def test_reply_that_did_not_complete_runs_nothing(self):
        for status in ("cancelled", "failed", "incomplete"):
            await self.reply(call(fact="No"), text="Well", status=status)
            await self.tick()
        self.assertEqual(self.sent, [])
        self.assertFalse(self.path.exists())
        self.assertEqual(self.notices(), [TOOLS_SKIPPED] * 3)

    async def test_reply_superseded_by_the_user_runs_nothing_but_says_so(self):
        async def events():
            yield json.dumps({"type": "response.created", "response": {"id": "r1"}})
            yield json.dumps({"type": "input_audio_buffer.speech_started", "item_id": "u"})
            yield json.dumps({"type": "input_audio_buffer.speech_stopped", "item_id": "u"})
            yield json.dumps({"type": "conversation.item.input_audio_transcription.completed",
                              "item_id": "u", "transcript": "No, don't save that"})
            yield json.dumps({"type": "response.done", "response": {
                "id": "r1", "status": "completed", "output": [call(fact="No")]}})

        await self.feed(events())
        await self.tick()
        self.assertFalse(self.path.exists())
        self.assertFalse(self.results()[0]["ok"])
        self.assertIn(TOOLS_SKIPPED, self.results()[0]["result"])
        self.assertEqual(self.kinds().count("response.create"), 1)

    async def test_user_speaking_during_a_tool_gets_one_reply_after_its_result(self):
        started, release = threading.Event(), threading.Event()
        real = memory.run_memory_tool

        def slow(*args):
            started.set()
            release.wait(5)
            return real(*args)

        with patch("voice.run_memory_tool", slow):
            task = asyncio.create_task(self.reply(call(fact="One")))
            await asyncio.to_thread(started.wait, 5)
            self.session.pending_turns["u"] = (False, None)
            turn = asyncio.create_task(self.session.resolve_turn("u", "And another thing", self.send))
            await asyncio.sleep(0.05)
            self.assertEqual(self.sent, [])
            release.set()
            await asyncio.gather(task, turn)
        await self.tick()
        self.assertEqual(self.kinds(), ["conversation.item.create", "session.update", "response.create"])

    async def test_noise_while_a_follow_up_waits_does_not_lose_it(self):
        await self.reply(call(fact="One"))
        self.session.pending_turns["u"] = (False, None)
        await self.tick()
        self.assertNotIn("response.create", self.kinds())
        await self.session.resolve_turn("u", "[cough]", self.send)
        await self.tick()
        self.assertEqual(self.kinds().count("response.create"), 1)

    async def test_interrupt_button_drops_the_waiting_reply(self):
        self.speaking.clear()
        await self.reply(call(fact="One"), call("forget_memory", "c2", reference="missing"), text="Sure.")
        self.assertTrue(self.session.follow_up)
        self.commands.put(("interrupt", None))
        await self.tick()
        self.assertNotIn("response.create", self.kinds())
        self.assertIn("One", self.path.read_text())

    async def test_repeated_tool_replies_are_bounded(self):
        for number in range(MAX_TOOL_ROUNDS):
            await self.reply(call("forget_memory", reference="missing"), name=f"r{number}")
            await self.tick()
        choices = [payload.get("response") for kind, payload in self.sent if kind == "response.create"]
        self.assertEqual(choices, [None] * (MAX_TOOL_ROUNDS - 1) + [{"tool_choice": "none"}])

    async def test_unreadable_memory_is_told_to_the_model_and_the_user(self):
        self.path.write_bytes(b"\xff\xff")
        await self.reply(call(fact="One"), text="Nice.")
        await self.tick()
        self.assertFalse(self.results()[0]["ok"])
        self.assertIn("could not be read", self.notices()[-1])
        self.assertEqual(self.kinds()[-1], "response.create")
        self.assertEqual(self.path.read_bytes(), b"\xff\xff")

    async def test_memory_text_never_reaches_the_log(self):
        with self.assertLogs("workspace_voice", "INFO") as logs:
            await self.reply(call(fact="Secret cello"), call("forget_memory", "c2", reference="nope"), text="Ok.")
            await self.tick()
        self.assertNotIn("cello", "\n".join(logs.output))


class StopTests(unittest.TestCase):
    def test_stopping_during_a_slow_save_is_quick_and_still_reports_it(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        events, started = queue.SimpleQueue(), threading.Event()
        session = VoiceSession({"input": None, "memory": MemoryStore(Path(folder.name) / "memories.md")},
                               events, threading.Event(), queue.SimpleQueue(), lambda: "voice")
        real = memory.run_memory_tool

        def slow(*args):
            started.set()
            time.sleep(1)
            return real(*args)

        async def stopped_call():
            session.response_id = "r1"
            task = asyncio.create_task(session.finish_response(
                {"id": "r1", "status": "completed", "output": [call(fact="One")]}, AsyncMock()))
            while not started.is_set():
                await asyncio.sleep(0.01)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        with patch("voice.run_memory_tool", slow):
            begun = time.monotonic()
            asyncio.run(stopped_call())
            self.assertLess(time.monotonic() - begun, 0.6)
            self.assertEqual(events.get(timeout=5), ("memory", "Remembered: One"))


if __name__ == "__main__":
    unittest.main()
