"""The OpenAI Realtime conversation: turns, replies, tools and the session that ties them together."""

import asyncio
import base64
import json
import os
import queue
import re
import time
from urllib.parse import urlencode

from audio import RATE, EnhancedAudioBuffer, Microphone, Speakers
from diagnostics import LOG
from memory import MEMORY_TOOLS, describe_memory, run_memory_tool
from net import connect_without_redirects, safe_identifier, saved_keys
from speech import Speech


TRANSCRIPTION_TIMEOUT = 2.0
LONG_TRANSCRIPTION_TIMEOUT = 10.0  # A long turn's words take longer to arrive after speech stops
OPEN_TURN_TIMEOUT = 300.0  # Longest a single turn may last before its audio is committed
REPLY_TIMEOUT = 30.0
CANCEL_TIMEOUT = 0.5  # Longest a new turn waits for the reply it interrupted to end
MAX_REFUSALS = 20  # Times in a row a turn is asked again, CANCEL_TIMEOUT apart, while OpenAI ends the old reply
MAX_TOOL_ROUNDS = 3  # Follow-up replies in a row; the last may not call tools
BACKCHANNELS = {"mm", "mhm", "mm hmm", "uh huh"}
NOISE_CAPTIONS = {"[noise]", "[background noise]", "[music]", "[silence]", "[cough]", "[coughing]"}
INSTRUCTIONS = (
    "Have a natural spoken conversation. Be concise and warm. "
    "Your words are read aloud, so write the way a calm, unhurried person talks: "
    "relaxed, flowing sentences with gentle pauses, and no exclamation marks or upbeat openers. "
    "Let the user finish and avoid routine follow-up questions."
)
TOOLS_SKIPPED = "The reply was interrupted, so memory was not changed."


class ConversationDisconnected(ConnectionError):
    """OpenAI closed the conversation transport."""


def session_error(details):
    """Display structured startup diagnostics without echoing provider message text."""
    if not isinstance(details, dict):
        details = {}

    code = safe_identifier(details.get("code"))
    parameter = safe_identifier(details.get("param"))
    hints = {
        "invalid_api_key": "Check the OpenAI key in the app and whether it has expired.",
        "insufficient_permissions": "Check Model capabilities → Request on the OpenAI key.",
        "model_not_found": "Check whether the key's project can use the configured Realtime model.",
        "insufficient_quota": "Check the OpenAI project's API billing and usage limits.",
    }
    summary = "OpenAI could not start Realtime."
    if code or parameter:
        fields = ", ".join(part for part in (code, parameter) if part)
        summary += f" Details: {fields}."
    hint = hints.get(code.rsplit(".", 1)[-1])
    if hint:
        summary += " " + hint
    return summary


def conversation_model():
    """The OpenAI model used for calls and shown on the Call tab."""
    return os.getenv("WORKSPACE_VOICE_OPENAI_MODEL", "gpt-realtime-2.1")


class VoiceSession:
    def __init__(self, config, events, stop, commands, voice):
        self.config = config
        self.events = events
        self.stop = stop
        self.commands = commands
        self.voice = voice
        self.playback = EnhancedAudioBuffer()
        self.microphone = Microphone(config, stop, self.emit)
        self.speakers = Speakers(config, stop, self.emit)
        self.synthesis = None
        self.text = None
        self.response_id = None
        self.suppressed = False
        self.listening = False
        self.user_stopped = None
        self.reply_parts = []
        self.completed_reply = config.get("completed_reply", "")
        self.pending_turns = {}
        self.speech_item = None
        self.turn_started = None  # When the open turn began, to tell a long turn from a short one
        self.committed_item = None  # The item whose commit is awaited, or None when not awaiting one
        self.accepted_turn = False
        self.interrupted_audio = False
        self.turn_lock = asyncio.Lock()
        self.instructions = INSTRUCTIONS
        self.follow_up = False  # The assistant still owes an answer, such as after a tool result
        self.tool_rounds = 0
        self.requests = {}  # Replies requested but not started, and whether each is still wanted
        self.request_count = 0
        self.refusals = 0
        self.commentary = set()  # Messages in this reply that are remarks before the answer
        self.turn_hold = None  # When to stop waiting for the interrupted reply to end
        self.reply_deadline = None
        self.first_text_received = False
        self.speech = Speech(config, self.playback, self.emit, self.report,
                             lambda: self.response_id is not None)

        self.spoken_order = []  # Turns in the order they were spoken, until their words are passed on
        self.heard = {}  # The words of accepted turns that wait for an earlier one

    def emit(self, name, value=None):
        self.events.put((name, value))

    def report(self, phase, status):
        """Say what the session is doing, both as a sentence and as one of the window's phases."""
        self.emit("status", status)
        self.emit("phase", phase)

    def emit_heard(self, everything=False):
        """Pass on the user's words in the order spoken, holding any behind a turn still being transcribed."""
        while self.spoken_order and (everything or self.spoken_order[0] not in self.pending_turns):
            item = self.spoken_order.pop(0)
            if item in self.heard:
                self.emit("said", self.heard.pop(item))

    async def run(self):
        import sounddevice as sd

        loop = asyncio.get_running_loop()
        self.report("reconnecting" if self.config.get("reconnected") else "connecting", "Connecting to OpenAI…")
        memory, notice = await self.in_memory_order(describe_memory, self.config["memory"])
        self.instructions = f"{INSTRUCTIONS}\n\n{memory}"
        if notice:
            # After a reconnect, keep showing what was just saved
            self.emit("memory", "\n".join(filter(None, [self.config.get("memory_notice"), notice])))
        url = "wss://api.openai.com/v1/realtime?" + urlencode({"model": self.config["model"]})
        async with connect_without_redirects(url, additional_headers={
            "Authorization": "Bearer " + self.config["openai_key"],
        }, open_timeout=10, close_timeout=2, max_size=2**22) as socket:
            async def send(kind, **payload):
                await socket.send(json.dumps({"type": kind, **payload}))

            await send("session.update", session={
                "type": "realtime",
                "output_modalities": ["text"],
                "instructions": self.instructions,
                "tools": MEMORY_TOOLS,
                "tool_choice": "auto",
                "audio": {"input": {
                    "format": {"type": "audio/pcm", "rate": RATE},
                    "transcription": {"model": "gpt-4o-mini-transcribe"},
                    "turn_detection": {
                        "type": "semantic_vad",
                        "eagerness": "medium",
                        "create_response": False,
                        "interrupt_response": False,
                    },
                }},
            })
            async with asyncio.timeout(10):
                while True:
                    event = json.loads(await socket.recv())
                    if event["type"] == "session.updated":
                        break
                    if event["type"] == "error":
                        LOG.warning("OpenAI rejected session setup")
                        raise RuntimeError(session_error(event.get("error")))

            def input_callback(indata, frames, timing, status):
                loop.call_soon_threadsafe(self.microphone.capture, bytes(indata))

            def output_callback(outdata, frames, timing, status):
                outdata[:] = self.playback.read(frames * 2)

            LOG.info("Conversation connected")
            self.report("listening", "Connected · fresh conversation" if self.config.get("reconnected") else "Connected")
            if self.completed_reply:
                self.emit("reply_complete")
            tasks = [
                asyncio.create_task(self.send_microphone(send)),
                asyncio.create_task(self.receive(socket, send)),
                asyncio.create_task(self.controls(send, sd, input_callback)),
                asyncio.create_task(self.speakers.monitor(sd, output_callback)),
            ]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                self.emit_heard(everything=True)
                synthesis = self.synthesis
                self.cut("shutdown")
                await asyncio.gather(*tasks, *([synthesis] if synthesis else []), return_exceptions=True)

    async def send_microphone(self, send):
        while True:
            audio = base64.b64encode(await self.microphone.queue.get()).decode("ascii")
            await send("input_audio_buffer.append", audio=audio)

    def cut(self, reason):
        if self.playback.pending(self.playback.generation) or (
            self.synthesis is not None and not self.synthesis.done()
        ):
            LOG.info("Speech cut: %s", reason)
        self.playback.cut()
        self.suppressed = True
        self.text = None
        if self.synthesis is not None:
            self.synthesis.cancel()
            self.synthesis = None

    async def controls(self, send, sd, callback):
        try:
            self.microphone.open(sd, callback)
            while not self.stop.is_set():
                if self.reply_deadline is not None and time.monotonic() >= self.reply_deadline:
                    LOG.warning("OpenAI reply stalled")
                    raise RuntimeError("The reply stalled. Press Start to begin a fresh call.")
                for item_id, (overlaps_reply, deadline) in list(self.pending_turns.items()):
                    if deadline is not None and time.monotonic() >= deadline:
                        if item_id == self.speech_item:
                            LOG.warning("Turn reached its time limit and was committed")
                            self.speech_item = None
                            self.listening = False
                            self.user_stopped = time.monotonic()
                            self.pending_turns[item_id] = (
                                overlaps_reply, time.monotonic() + LONG_TRANSCRIPTION_TIMEOUT,
                            )
                            self.committed_item = item_id
                            await send("input_audio_buffer.commit")
                        else:
                            LOG.warning("Turn transcription timed out")
                            await self.resolve_turn(item_id, None, send)
                reason = self.microphone.failure(sd)
                if reason:
                    self.microphone.drop(sd, reason)
                    self.microphone.clear()
                    await send("input_audio_buffer.clear")
                    async with self.turn_lock:
                        self.reset_microphone_turn()
                        if self.accepted_turn:
                            await self.finish_pending_turn(send)
                if self.microphone.due():
                    self.microphone.open(sd, callback)
                if self.turn_hold is not None and time.monotonic() >= self.turn_hold:
                    await self.resume_turn(send)
                if self.follow_up:
                    async with self.turn_lock:
                        await self.send_follow_up(send)
                try:
                    command, value = self.commands.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(0.02)
                    continue
                if command == "microphone":
                    self.microphone.close(sd)
                    self.microphone.clear()
                    await send("input_audio_buffer.clear")
                    async with self.turn_lock:
                        self.reset_microphone_turn()
                        if self.accepted_turn:
                            await self.finish_pending_turn(send)
                    device, identity = value if isinstance(value, tuple) else (value, None)
                    self.config.update(input=device, input_identity=identity)
                    self.microphone.open(sd, callback)
                elif command == "replay":
                    if (self.listening or self.pending_turns or self.response_id or not self.completed_reply
                            or self.reply_deadline is not None or self.follow_up or self.turn_hold is not None
                            or self.turn_lock.locked()):
                        continue
                    self.cut("microphone or replay command")
                    replay = asyncio.Queue()
                    replay.put_nowait(self.completed_reply)
                    replay.put_nowait(None)
                    self.synthesis = asyncio.create_task(self.speak(
                        replay, self.voice(), self.playback.generation, None,
                    ))
                elif command == "interrupt":
                    self.cut("interrupt button")
                    self.follow_up = False
                    if self.turn_hold is not None:
                        self.turn_hold = None
                        self.accepted_turn = False
                    await self.cancel_reply(send)
                    self.report("ready", "Ready")
        finally:
            self.microphone.close(sd)

    def reset_microphone_turn(self):
        self.listening = False
        self.committed_item = None
        if self.speech_item is not None:
            self.pending_turns.pop(self.speech_item, None)
            self.speech_item = None
        if not self.pending_turns:
            self.playback.set_paused(False)

    async def resolve_turn(self, item_id, transcript, send):
        async with self.turn_lock:
            await self.apply_turn(item_id, transcript, send)

    async def apply_turn(self, item_id, transcript, send):
        turn = self.pending_turns.pop(item_id, None)
        if turn is None:
            return
        overlaps_reply, _ = turn
        words = " ".join(re.findall(r"\w+", transcript.casefold())) if transcript is not None else None
        if words == "" or (transcript or "").strip().casefold() in NOISE_CAPTIONS or (
            overlaps_reply and words in BACKCHANNELS
        ):
            await send("conversation.item.delete", item_id=item_id)
        else:
            if not self.accepted_turn:
                self.interrupted_audio = self.reply_in_progress()
                self.cut("user turn")
                self.refusals = 0
                await self.cancel_reply(send)
            self.accepted_turn = True
            self.heard[item_id] = transcript.strip() if transcript and transcript.strip() else None
        await self.finish_pending_turn(send)

    async def finish_pending_turn(self, send):
        self.emit_heard()  # Before any reply to them is asked for
        if self.pending_turns or self.listening:
            return
        self.playback.set_paused(False)
        if not self.accepted_turn:
            if self.reply_in_progress():
                self.report("speaking", "Speaking")
            else:
                self.report("ready", "Ready")
            return
        if self.response_id or self.requests:
            # Already cancelled. Let it end first, so any tool results reach OpenAI before this turn's reply starts
            if self.turn_hold is None:
                self.turn_hold = time.monotonic() + CANCEL_TIMEOUT
            if time.monotonic() < self.turn_hold:
                self.report("thinking", "Thinking")
                return
        self.turn_hold = None
        self.accepted_turn = False
        self.follow_up = False  # The reply to this turn will see any tool results
        self.tool_rounds = 0
        self.report("thinking", "Thinking")
        if self.interrupted_audio:
            await self.request_reply(send, response={
                "instructions": self.instructions + "\nThe previous spoken reply was interrupted. "
                "Do not assume the user heard all of it. Respond to their latest turn.",
            })
        else:
            await self.request_reply(send)

    async def resume_turn(self, send):
        """Ask for the reply to a turn that was waiting for the interrupted one to end."""
        async with self.turn_lock:
            if self.turn_hold is not None:
                await self.finish_pending_turn(send)

    async def request_reply(self, send, **payload):
        self.request_count += 1
        name = f"reply-{self.request_count}"
        self.requests[name] = True
        self.reply_deadline = time.monotonic() + REPLY_TIMEOUT
        await send("response.create", event_id=name, **payload)

    async def reply_refused(self, error, send):
        """Handle OpenAI turning down a requested reply. Return False if the error is about something else."""
        async with self.turn_lock:
            name = error.get("event_id")
            if name not in self.requests:
                return False
            wanted = self.requests.pop(name)
            if not self.requests and self.response_id is None:
                self.reply_deadline = None
            if not wanted:
                if self.turn_hold is not None:
                    await self.finish_pending_turn(send)
                return True
            code = error.get("code")
            self.log_openai_error("OpenAI refused a reply", error)
            if code == "conversation_already_has_active_response" and self.refusals < MAX_REFUSALS:
                # The interrupted reply is still ending. Keep the turn; resume_turn asks again when it has
                self.refusals += 1
                self.accepted_turn = True
                self.turn_hold = time.monotonic() + CANCEL_TIMEOUT
            elif code == "rate_limit_exceeded":
                self.report("problem", "OpenAI is limiting requests. Wait a moment, then say that again.")
            else:
                self.report("problem", "OpenAI refused the reply. Please say that again.")
            return True

    def log_openai_error(self, what, error):
        """Log an error's codes, never its message, which can quote the conversation."""
        LOG.warning("%s (type=%s code=%s)", what, safe_identifier(error.get("type"), saved_keys(self.config)),
                    safe_identifier(error.get("code"), saved_keys(self.config)))

    async def cancel_reply(self, send):
        """Cancel the current reply, or one that was requested and has not started yet."""
        if self.requests:
            self.requests = dict.fromkeys(self.requests, False)
            await send("response.cancel")
        elif self.response_id:
            await send("response.cancel", response_id=self.response_id)

    async def in_memory_order(self, function, *args):
        """Run memory work off the audio loop, one piece at a time. It finishes even if this call stops first."""
        return await asyncio.get_running_loop().run_in_executor(self.config["memory"].worker, function, *args)

    def reply_in_progress(self):
        return bool(
            self.response_id or self.playback.pending(self.playback.generation)
            or (self.synthesis is not None and not self.synthesis.done())
        ) and not self.suppressed

    async def receive(self, socket, send):
        async for message in socket:
            event = json.loads(message)
            kind = event["type"]
            if kind == "input_audio_buffer.speech_started":
                self.listening = True
                self.speech_item = event["item_id"]
                self.spoken_order.append(self.speech_item)
                self.turn_started = time.monotonic()
                self.pending_turns[self.speech_item] = (
                    self.reply_in_progress(), time.monotonic() + OPEN_TURN_TIMEOUT,
                )
                self.playback.set_paused(True)
                self.report("listening", "Listening")
            elif kind == "input_audio_buffer.speech_stopped":
                self.listening = False
                self.speech_item = None
                self.user_stopped = time.monotonic()
                LOG.info("Speech end detected")
                item_id = event["item_id"]
                if item_id in self.pending_turns:
                    overlaps_reply, _ = self.pending_turns[item_id]
                    # A turn that lasted more than 30 seconds needs longer to be transcribed
                    if self.turn_started is not None and self.user_stopped - self.turn_started > 30:
                        timeout = LONG_TRANSCRIPTION_TIMEOUT
                    else:
                        timeout = TRANSCRIPTION_TIMEOUT
                    self.pending_turns[item_id] = (overlaps_reply, self.user_stopped + timeout)
            elif kind == "input_audio_buffer.committed":
                # Only a commit this app sent can carry a new item ID; an ordinary turn sends this too
                if self.committed_item is not None:
                    item_id = event["item_id"]
                    if item_id != self.committed_item and self.committed_item in self.pending_turns:
                        self.pending_turns[item_id] = self.pending_turns.pop(self.committed_item)
                        self.spoken_order = [
                            item_id if item == self.committed_item else item for item in self.spoken_order
                        ]
                    self.committed_item = None
            elif kind == "conversation.item.input_audio_transcription.completed":
                await self.resolve_turn(event["item_id"], event["transcript"], send)
            elif kind == "conversation.item.input_audio_transcription.failed":
                LOG.warning("Turn transcription failed")
                error = event.get("error") or {}
                transcript = "" if error.get("code") == "audio_unintelligible" else None
                await self.resolve_turn(event["item_id"], transcript, send)
            elif kind == "response.created":
                self.cut("new reply")
                self.reply_deadline = time.monotonic() + REPLY_TIMEOUT
                self.first_text_received = False
                self.refusals = 0
                self.commentary.clear()
                self.playback.set_paused(bool(self.pending_turns))
                self.response_id = event["response"]["id"]
                # Replies start in the order they were requested
                wanted = self.requests.pop(next(iter(self.requests), None), True)
                self.suppressed = not wanted
                if not wanted:
                    await send("response.cancel", response_id=self.response_id)
            elif kind == "response.output_item.added":
                # Arrives before the item's text, so ordinary replies are not held back to find this out
                if event["item"].get("phase") == "commentary":
                    self.commentary.add(event["item"]["id"])
            elif (kind == "response.output_text.delta" and not self.suppressed
                  and event["response_id"] == self.response_id):
                delta = event["delta"]
                self.reply_deadline = time.monotonic() + REPLY_TIMEOUT
                if event.get("item_id") in self.commentary:
                    continue  # Never shown or spoken: it may promise a save that is then refused
                if not self.first_text_received:
                    self.first_text_received = True
                    LOG.info("First reply text received")
                    # Not at response.created: a reply that only calls a tool leaves the last one to replay
                    self.reply_parts = []
                    self.completed_reply = ""
                    self.emit("reply_start")
                self.reply_parts.append(delta)
                self.emit("text", delta)
                if self.text is None:
                    self.text = asyncio.Queue()
                    self.synthesis = asyncio.create_task(self.speak(
                        self.text, self.voice(), self.playback.generation, self.user_stopped
                    ))
                # Implement better chunked text processing to prevent TTS overload
                await self.process_text_chunk(delta)
            elif kind == "response.done":
                await self.finish_response(event["response"], send)
                await self.resume_turn(send)
            elif kind == "error":
                error = event.get("error", {})
                code = error.get("code")
                if code == "input_audio_buffer_commit_empty":
                    # Nothing was committed, so there is nothing to show; the turn ends by its deadline
                    self.committed_item = None
                elif not await self.reply_refused(error, send) and code != "response_cancel_not_active":
                    self.log_openai_error("OpenAI sent a session error", error)
                    self.report("problem", "OpenAI reported a voice session error.")
        if not self.stop.is_set():
            raise ConversationDisconnected()

    async def process_text_chunk(self, delta):
        """Process text chunks more efficiently to prevent TTS cutoffs."""
        self.text.put_nowait(delta)

    async def finish_response(self, response, send):
        if response["id"] != self.response_id:
            return
        self.response_id = None
        self.reply_deadline = time.monotonic() + REPLY_TIMEOUT if self.requests else None
        calls = [item for item in response.get("output") or [] if item.get("type") == "function_call"]
        if self.suppressed:
            if response["status"] == "completed":
                if calls:
                    await self.run_tools(calls, False, send)
            elif calls:
                self.emit("memory", TOOLS_SKIPPED)
            return
        if response["status"] != "completed":
            if calls:
                self.emit("memory", TOOLS_SKIPPED)
            self.cut("incomplete reply")
            LOG.warning("OpenAI reply did not complete")
            self.report("problem", "OpenAI did not complete the reply.")
            return
        # "Commentary" is a remark such as "one moment", so with nothing else the answer is still to come
        messages = [item for item in response.get("output") or [] if item.get("type") == "message"]
        answered = self.text is not None and (
            not messages or any(item.get("phase") != "commentary" for item in messages))
        if self.text is not None:
            self.text.put_nowait(None)
            self.text = None
            self.completed_reply = "".join(self.reply_parts).strip()
            if self.completed_reply:
                self.emit("reply_complete")
        if calls:
            await self.run_tools(calls, answered, send)
        elif not answered:
            if self.tool_rounds < MAX_TOOL_ROUNDS:
                self.follow_up = True
            else:
                LOG.warning("OpenAI gave no answer")
                self.report("problem", "OpenAI did not give an answer. Please say that again.")

    async def run_tools(self, calls, answered, send):
        """Run a finished reply's tool calls. The lock keeps a new turn from starting before their results."""
        async with self.turn_lock:
            if self.suppressed:
                # The user has moved on, perhaps to say no, so record that these did not happen
                self.emit("memory", TOOLS_SKIPPED)
                for call in calls:
                    await self.send_tool_result(call, {
                        "ok": False, "result": f"{TOOLS_SKIPPED} If the user still wants this, call the tool again.",
                    }, send)
                return
            self.reply_deadline = time.monotonic() + REPLY_TIMEOUT
            store = self.config["memory"]
            respond = not answered
            all_worked = True
            notices = []

            def run_tool(call):
                worked, notice, result = run_memory_tool(store, call.get("name"), call.get("arguments"))
                LOG.info("Memory tool %s", "finished" if worked else "refused")
                if notice:  # Shown from here, so it appears even if the call stops during the write
                    notices.append(notice)
                    self.config["memory_notice"] = "\n".join(notices)
                    self.emit("memory", self.config["memory_notice"])
                return worked, result

            for call in calls:
                worked, result = await self.in_memory_order(run_tool, call)
                all_worked = all_worked and worked
                respond = respond or not worked
                await self.send_tool_result(call, result, send)
            memory, notice = await self.in_memory_order(describe_memory, store)
            if notice and all_worked:
                self.emit("memory", "\n".join([*notices, notice]))
            instructions = f"{INSTRUCTIONS}\n\n{memory}"
            if instructions != self.instructions:
                self.instructions = instructions
                await send("session.update", session={"type": "realtime", "instructions": instructions})
            self.reply_deadline = None
            self.follow_up = respond and not self.suppressed

    async def send_tool_result(self, call, result, send):
        await send("conversation.item.create", item={
            "type": "function_call_output", "call_id": call["call_id"],
            "output": json.dumps(result),
        })

    async def send_follow_up(self, send):
        """Ask for the answer still owed once nobody is speaking, so it cuts nothing off."""
        if (not self.follow_up or self.pending_turns or self.listening or self.response_id
                or self.playback.pending(self.playback.generation)
                or (self.synthesis is not None and not self.synthesis.done())):
            return
        self.follow_up = False
        self.tool_rounds += 1
        self.report("thinking", "Thinking")
        if self.tool_rounds >= MAX_TOOL_ROUNDS:
            await self.request_reply(send, response={"tool_choice": "none"})
        else:
            await self.request_reply(send)

    async def speak(self, text, voice, generation, user_stopped):
        return await self.speech.speak(text, voice, generation, user_stopped)
