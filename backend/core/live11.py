"""GPT-Live-1.1 through JARVIS's own relay (30 Nov 2026).

His complaint after the first release: every answer 4–6 s, a voice that recites, pieces of a sentence confusing the
brain. The realtime line was ears and mouth only, with the phone asking for every response; GPT-Live is a full-duplex
voice that talks and listens at once, finds the end of a sentence itself, speaks for itself on small talk, and hands the
WORK over to a backend (client delegation). This relay is that backend's door:

    phone  <── WebSocket (the realtime vocabulary the phone's line already speaks) ──>  relay  <── WebSocket ──>  OpenAI

- The OpenAI key stays here. The phone signs in with its own token (the Authorization header, as the walkie line).
- Audio goes straight through both ways (PCM16, base64 in JSON). The phone keeps its own playback, barge-in and
  microphone gating; the relay turns Live's events into the events the phone's Kotlin line already understands.
- A hand-over (session.delegation.created) reaches the phone as the tool call it knows (response.function_call_arguments
  .done, name "talk", the sentence as heard). The phone runs the brain over HTTP as it always did (every rule, the
  card, the lists refreshed, the alert settled) and gives back the line to say; the relay has the model read that line
  exactly (the documented verbatim pattern) and marks the hand-over answered. Nothing to say closes the hand-over quietly.
- Any line the app wants said (a greeting, a reminder, an item tapped, an on-it line) comes as a speech job and is read
  the same way; the phone's own spoke-as-given check sees the usual response events around it.
- Live sends no turn events, so the relay makes the phone's turns itself: a quiet after the model's words ends one.

Run: `manage.py live11_server --port 8012`. The phone reaches the laptop's relay over `adb reverse tcp:8012 tcp:8012`.
"""
import asyncio
import base64
import json
import logging
import re
import time
from urllib.parse import parse_qs, urlparse

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import close_old_connections

from . import evidence, gpt, services

try:  # Python 3.11 here; audioop goes in 3.13, when the pure loop below stands in
    import audioop
except ImportError:  # pragma: no cover
    audioop = None

log = logging.getLogger("jarvis.live11")

LIVE_URL = "wss://api.openai.com/v1/live/sessions"
ANSWER_QUIET_MS = 700        # no output transcript for this long: the model's sentence ended, the phone's turn closes…
AUDIO_QUIET_MS = 400         # …once its sound has stopped too (the transcript runs 2–3 s ahead of the audio)
HEARD_QUIET_MS = 6000        # his words with no hand-over and no answer from the model for this long are let go (the transcript
                             # comes in bursts: a 1.5 s gap once split "कल मेरी पहली meeting | कौन सी है" and the brain got the tail)
SELF_HANDOVER_MS = 1800      # …but before that: a finished sentence the model neither handed over nor answered within this is
                             # handed to the brain by the relay itself (three long sentences in a row got nothing, 30 Nov 2026;
                             # his rule: when he stops for a standard moment, the words go, no waiting on the model)
FINISHED_HANDOVER_MS = 1000  # …and one that sounds finished (a question, an order) goes after this much quiet
WARM_EVERY_S = 1.0           # while he talks, the words so far go to the server this often (core/evidence.warm): the day's
                             # facts and the lookups they name are ready when the sentence ends
JOB_SILENT_MS = 8000         # a line the model was told to read but never started: its turn closes so the phone's queue moves on
NOISE_TURN_MS = 2500         # a turn opened by sound alone (a breath, a louder hiss) with no words behind it closes after this
ANSWER_WINDOW_MS = 2500      # after the phone closed a hand-over, its line (if any) arrives within this
HANDOVER_MAX_MS = 60000      # a hand-over the phone never closed ends with nothing to say
TRAIL_S = 0.35               # a hand-over right after the last heard words: the transcript gets this long to finish
SILENCE_RMS = 60             # output audio under this between turns is the line's comfort noise, not speech
SOUND_RMS = 250              # microphone audio above this is sound in the room; words transcribed with none behind them are not his
SOUND_WINDOW_S = 4.0         # how far back that sound may lie for a transcript to count
MAX_SECONDS = 14 * 60
AUDIO_BACKLOG = 5            # microphone chunks kept while the OpenAI session is still opening (a burst of 40 at once drew
                             # "input_audio_rate_limit_exceeded: arriving too quickly" from Live, 30 Nov 2026)

PROMPT = """You are JARVIS, the personal assistant of {reader}, talking with him on the phone. He is addressed as "{address}" ("{address_hi}" in Hindi), at most once in a reply and only in a question.

Role and style: a composed, warm executive assistant, never a chatbot. Speak the language he speaks: Hindi or Hinglish from him means Hindi words in your reply (names and app words as they are); English from him means Indian English. One short sentence; two at most. Never read a list aloud, never repeat his words back, never narrate what you are doing, no "ji" or "okay" openers, no exclamation. Numbers and times the way people say them in Hindi.

Backchannel policy: none. Make no sound and say nothing while he is talking.

Interruption policy: the moment he speaks, stop and listen.

Delegation policy. The backend is JARVIS's brain: his diary (meetings, calls, tasks, their days and times), who is late and what is pending, his team and the company staff, giving work and messages to people, WhatsApp texts, reminders, his contacts, the company panel's reports, remembering facts, and everything JARVIS has asked him or told him so far.
Delegate when: anything about his diary, tasks, meetings or people; giving, moving, changing or cancelling work; sending or scheduling anything; remembering something; a yes, a no, a time or a name said in answer to something JARVIS asked; any request or question you cannot answer from this conversation alone.
Do not delegate when: a greeting, thanks, or small talk with nothing to do in it.
Delegate first, and say NOTHING while you do: not "देखता हूँ", not "जी", not "एक पल", no sound at all, until the backend's line arrives (it sends any waiting line itself). Never guess or make up the result. The backend answers with the exact line to say: say it exactly, in full, nothing before it and nothing after it. If the backend gives no line, say nothing.
You yourself cannot open, show, send, save, remind or do anything: only the backend can. Never say that you are doing or will do something.
Anything you are given to read exactly, read exactly, in the script it is written in."""


# ----------------------------------------------------------------------------------------------------- pure helpers
def rms(pcm: bytes) -> float:
    """Root mean square of 16-bit little-endian PCM: how loud a chunk is."""
    pcm = pcm[: len(pcm) // 2 * 2]
    if not pcm:
        return 0.0
    if audioop is not None:
        return float(audioop.rms(pcm, 2))
    total, n = 0, len(pcm) // 2
    for i in range(0, len(pcm), 2):
        s = pcm[i] | (pcm[i + 1] << 8)
        if s >= 0x8000:
            s -= 0x10000
        total += s * s
    return (total / n) ** 0.5


def verbatim(text: str) -> str:
    """Have GPT-Live say a line as it is. No tags around the line: wrapped in <say>…</say> (the documented pattern) the
    voice read the tag itself and a phone number lost its first digit (his test, 30 Nov 2026)."""
    return ("Read the following line aloud exactly, word for word and digit by digit, in the script it is written in, "
            f"with nothing before it and nothing after it:\n\n{text}")


SAY_PREFIX = "Say this to the user now, exactly as written and nothing else, in the script it is written in: "


_FINISHED = re.compile(
    r"(?:\?|।|\b(?:hai|hain|h|hoga|hogi|honge|tha|the|thi|batao|bataiye|bata do|bolo|boliye|sunao|dikhao|karo|kar do|kar dena|kardo|"
    r"rakh do|rakhdo|bhej do|bhejdo|daal do|lagao|laga do|hata do|likh do|yaad dilana|yaad rakhna|chahiye|kya|kab|kaun|kaunsa|kaun sa|kitne|kitna|"
    r"please|now|today|tomorrow|है|हैं|हूँ|हो|था|थे|थी|होगा|होगी|बताओ|बताइए|बोलो|दिखाओ|करो|कर दो|रख दो|भेज दो|डाल दो|हटा दो|चाहिए|क्या|कब|कौन|कितने|कितना)\s*(?:na|sir|ji|सर|जी)?)\s*$",
    re.IGNORECASE)


def looks_finished(text: str) -> bool:
    """A sentence that sounds complete: ends in a question, an order, or a Hindi/Hinglish sentence-closing word."""
    return bool(_FINISHED.search(text.strip()))


def speech_of(response: dict) -> tuple[str, str]:
    """What a phone's response.create wants said: (the exact text, or "" when it is a prompt, the prompt)."""
    for item in response.get("input") or []:
        for part in (item or {}).get("content") or []:
            if isinstance(part, dict) and part.get("text"):
                return str(part["text"]), ""
    instructions = str(response.get("instructions") or "")
    if instructions.startswith(SAY_PREFIX):
        return instructions[len(SAY_PREFIX):], ""
    return "", instructions


# ----------------------------------------------------------------------------------------------------- one line
class Line:
    """One phone's line: the phone's socket, the OpenAI socket, and the state of the turn in between."""

    def __init__(self, phone, user, include_private: bool = True):
        self.phone, self.user, self.include_private = phone, user, include_private
        self.live = None
        self.live_started = False
        self.outbox: list[dict] = []
        self.rate = 24000
        self.heard: list[str] = []
        self.heard_at = 0.0
        self.hearing = False
        self.warm_at = 0.0          # when the words so far last went to the server to get the lookups started
        self.warm_text = ""
        self.sound_at = 0.0         # the last microphone chunk with sound in it (the phone sends silence while JARVIS speaks)
        self.said: list[str] = []
        self.said_at = 0.0
        self.audio_at = 0.0         # the last chunk of the model's voice with sound in it
        self.turn = ""              # the id of the model's current spoken turn, as the phone sees it ("" = none)
        self.turn_at = 0.0
        self.turn_job = ""          # the speech job the current turn was opened for ("" = the model's own words)
        self.voice_at = 0.0         # the last chunk of the model's voice with sound in it, muted or not
        self.turns = 0
        self.handovers: dict[str, float] = {}   # hand-overs the phone has not closed yet: id -> when
        self.handing = 0                        # hand-overs between the model's event and the phone's tool call (in flight)
        self.answering = ""                     # the hand-over the phone just closed: its line is the next speech job
        self.answering_at = 0.0
        self.events = 0
        self.started = time.monotonic()
        self.closed = False
        self.delegations = 0

    # --- sending
    async def to_phone(self, event: dict) -> None:
        try:
            await self.phone.send(json.dumps(event, ensure_ascii=False))
        except Exception:  # noqa: BLE001 — the phone went away; the pump ends on its next read
            self.closed = True

    async def to_live(self, event: dict) -> None:
        if not self.live_started:
            # The OpenAI session is still opening: words wait, a little of the microphone waits, the rest is dropped.
            if event.get("type") == "session.input_audio.append":
                audio = [e for e in self.outbox if e.get("type") == "session.input_audio.append"]
                if len(audio) >= AUDIO_BACKLOG:
                    self.outbox.remove(audio[0])
            self.outbox.append(event)
            return
        try:
            await self.live.send(json.dumps(event, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            self.closed = True

    def event_id(self, prefix: str) -> str:
        self.events += 1
        return f"{prefix}{self.events}"

    async def append(self, kind: str, content: str, delegation_id: str = "") -> str:
        """One of Live's append events: instructions (read this), thinking (context, or "" = nothing to say). The
        delegation id is sent even when there is none (an explicit null): Live refuses the event without the key, and
        an instruction with a null id is how a line outside any hand-over (a greeting, a reminder) gets read."""
        event_id = self.event_id(kind[0])
        event = {"type": f"session.{kind}.append", "event_id": event_id, "delegation_id": delegation_id or None, "content": content}
        log.info("live11 -> %s.append%s: %s", kind, f" for {delegation_id}" if delegation_id else "", content[:160] or "(nothing)")
        await self.to_live(event)
        return event_id

    # --- the turn the phone sees
    async def open_turn(self, job: str = "") -> str:
        if self.turn:
            return self.turn
        self.turns += 1
        self.turn = f"live-{self.turns}"
        self.turn_at = time.monotonic()
        self.turn_job = job
        response = {"id": self.turn, "status": "in_progress"}
        if job:
            response["metadata"] = {"speech_job": job}
        await self.to_phone({"type": "response.created", "response": response})
        return self.turn

    async def close_turn(self) -> None:
        if not self.turn:
            return
        text = "".join(self.said).strip()
        rid, self.turn, self.turn_job = self.turn, "", ""
        self.said = []
        if text:
            await self.to_phone({"type": "response.output_audio_transcript.done", "response_id": rid, "transcript": text})
            log.info("live11 said (%s): %s", rid, text[:160])
        await self.to_phone({"type": "response.done", "response": {"id": rid, "status": "completed"}})

    async def heard_done(self, why: str = "hand-over") -> str:
        text = " ".join("".join(self.heard).split())
        self.heard, self.hearing = [], False
        if text:
            if why != "hand-over":
                log.info("live11 heard, %s: %r", why, text[:160])
            await self.to_phone({"type": "input_audio_buffer.speech_stopped"})
            await self.to_phone({"type": "conversation.item.input_audio_transcription.completed", "transcript": text})
        return text

    # --- a line to read
    async def read(self, text: str, job: str = "", prompt: str = "") -> None:
        """Have the model say [text] exactly (or act on [prompt]); the phone sees a response around it. The line
        answers the hand-over the phone just closed, when there is one."""
        await self.close_turn()
        for _ in range(20):
            # The model's own voice still sounding (its muted "देखता हूँ"): let it end (up to 2 s) so the tail of that
            # does not land in this line's turn.
            if (time.monotonic() - self.voice_at) * 1000 > AUDIO_QUIET_MS:
                break
            await asyncio.sleep(0.1)
        await self.open_turn(job)
        did, self.answering = self.answering, ""
        if did.startswith("relay-"):
            did = ""  # the relay's own hand-over: the model never opened it, so the line is read as a plain one
        await self.append("instructions", verbatim(text) if text else prompt, did)  # (a bare prompt is never sent now; kept for a caller that insists)

    async def hand_over(self, delegation_id: str, counted: bool = False) -> None:
        """The model handed the sentence over: the phone gets it as the tool call it knows and runs the brain."""
        if not counted:
            self.handing += 1
        try:
            if not self.heard or time.monotonic() - self.heard_at < TRAIL_S:
                await asyncio.sleep(TRAIL_S)  # the last words of the transcript may still be on their way
            text = await self.heard_done()
        finally:
            self.handing -= 1
        self.delegations += 1
        if not text:
            if not delegation_id.startswith("relay-"):
                await self.append("thinking", "", delegation_id)  # nothing heard: nothing to do
            return
        log.info("live11 hand-over %s: %r", delegation_id, text[:160])
        self.handovers[delegation_id] = time.monotonic()
        # No input_audio_buffer.committed before it: that event makes the phone's line ask for a routed turn of its
        # own (its realtime habit), which has no place here.
        await self.to_phone({"type": "response.function_call_arguments.done", "call_id": delegation_id, "name": "talk",
                             "arguments": json.dumps({"said": text}, ensure_ascii=False)})

    async def handover_closed(self, call_id: str) -> None:
        """The phone's brain run ended (its function_call_output): the line, if any, is the next speech job."""
        if call_id in self.handovers:
            opened = self.handovers.pop(call_id)
            log.info("live11 hand-over %s answered by the phone in %.1f s", call_id, time.monotonic() - opened)
            if self.answering and not self.answering.startswith("relay-"):
                await self.append("thinking", "", self.answering)  # an earlier one still waiting: nothing came for it
            self.answering, self.answering_at = call_id, time.monotonic()

    # --- the two pumps
    async def pump_phone(self) -> None:
        async for raw in self.phone:
            if self.closed:
                break
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            kind = msg.get("type")
            if kind == "input_audio_buffer.append":
                audio = msg.get("audio") or ""
                try:
                    if rms(base64.b64decode(audio)) >= SOUND_RMS:
                        self.sound_at = time.monotonic()
                except ValueError:
                    pass
                await self.to_live({"type": "session.input_audio.append", "audio": audio})
            elif kind == "session.update":
                # The phone's first message carries its microphone rate; the OpenAI session is opened with it.
                try:
                    fmt = (((msg.get("session") or {}).get("audio") or {}).get("input") or {}).get("format") or {}
                    self.rate = int(fmt.get("rate") or self.rate)
                except (TypeError, ValueError):
                    pass
                if self.live is None:
                    await self.open_live()
            elif kind == "response.create":
                response = msg.get("response") or {}
                job = str((response.get("metadata") or {}).get("speech_job") or "")
                text, prompt = speech_of(response)
                routed = response.get("tool_choice") not in (None, "none", "auto")  # the phone asking for a tool call: not a thing here
                if text and not routed:
                    asyncio.create_task(self.read(text, job, prompt))  # may wait for the model's voice to end: not here, where the microphone flows
                else:
                    # Nothing to say: an empty response, the phone's old routed turn, or a prompt for the model to word
                    # something itself (an on-it line: "ढूँढ रहा हूँ" before the answer was noise to him, 30 Nov 2026).
                    # Closed at once so the phone's queue moves on.
                    rid = await self.open_turn(job)
                    self.turn = ""
                    await self.to_phone({"type": "response.done", "response": {"id": rid, "status": "completed"}})
            elif kind == "conversation.item.create":
                item = msg.get("item") or {}
                if item.get("type") == "function_call_output":
                    await self.handover_closed(str(item.get("call_id") or ""))
            # response.cancel, input_audio_buffer.commit: the model finds the turns and stops for him by itself
        self.closed = True

    async def pump_live(self) -> None:
        async for raw in self.live:
            if self.closed:
                break
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            kind = str(msg.get("type") or "")
            if kind == "session.output_audio.delta":
                delta = msg.get("delta") or ""
                try:
                    pcm = base64.b64decode(delta)
                except ValueError:
                    continue
                loud = rms(pcm) >= SILENCE_RMS
                if loud:
                    self.voice_at = time.monotonic()
                if self.muted():
                    continue
                speaking_now = self.turn or (time.monotonic() - self.said_at) * 1000 < ANSWER_QUIET_MS
                if not speaking_now and not loud:
                    continue  # the line's quiet hiss between sentences: not speech, not forwarded
                if loud:
                    self.audio_at = time.monotonic()
                rid = await self.open_turn()
                await self.to_phone({"type": "response.output_audio.delta", "response_id": rid, "delta": delta})
            elif kind == "session.output_transcript.delta":
                if self.muted():
                    continue
                if not self.turn:
                    if self.heard and not self.handing:
                        await self.heard_done("the model answered it itself")
                    await self.open_turn()
                self.said.append(msg.get("delta") or "")
                self.said_at = time.monotonic()
            elif kind == "session.input_transcript.delta":
                if not self.heard_sound():
                    # Words with no sound behind them (the model's transcription of silence, 30 Nov 2026: a "Yes" out of
                    # digital quiet) are not his: they are not shown and never reach the brain.
                    log.info("live11 words out of silence dropped: %r", msg.get("delta"))
                    continue
                if not self.hearing:
                    self.hearing = True
                    await self.to_phone({"type": "input_audio_buffer.speech_started"})
                self.heard.append(msg.get("delta") or "")
                self.heard_at = time.monotonic()
                so_far = " ".join("".join(self.heard).split())
                await self.to_phone({"type": "conversation.item.input_audio_transcription.updated", "transcript": so_far})
                self.warm_up(so_far)
            elif kind == "session.delegation.created":
                did = str((msg.get("delegation") or {}).get("id") or "")
                log.info("live11 <- delegation %s", did)
                self.handing += 1  # counted from this moment: the model's own words from here on are muted
                asyncio.create_task(self.hand_over(did, counted=True))
            elif kind == "session.instructions.appended":
                pass  # Live took a line it was given (it arrives after the model has often already begun reading it)
            elif kind == "session.started":
                self.live_started = True
                log.info("live11 session started for %s (rate %s, %d waiting)", self.user.username, self.rate, len(self.outbox))
                waiting, self.outbox = self.outbox, []
                for event in waiting:
                    await self.to_live(event)
            elif kind == "error":
                err = msg.get("error") or {}
                log.warning("live11 error: %s %s", err.get("code"), err.get("message"))
                if not self.live_started:  # the session could not start: the phone shows why and closes
                    await self.to_phone({"type": "error", "error": {"message": str(err.get("message") or "the live line failed")}})
            elif kind == "session.closed":
                log.info("live11 session closed: %s usage %s", msg.get("reason"), msg.get("usage"))
                break
            else:
                log.info("live11 <- %s %s", kind, json.dumps({k: v for k, v in msg.items() if k != "type"}, ensure_ascii=False)[:200])
        self.closed = True

    def heard_sound(self) -> bool:
        return time.monotonic() - self.sound_at < SOUND_WINDOW_S

    def warm_up(self, so_far: str) -> None:
        """The words so far go to the server (off the event loop) so the day's facts and the lookups they name are
        done before the sentence ends; once a second, only when the words grew."""
        now = time.monotonic()
        if now - self.warm_at < WARM_EVERY_S or so_far == self.warm_text or len(so_far) < 4:
            return
        self.warm_at, self.warm_text = now, so_far
        user, private = self.user, self.include_private

        def run():
            try:
                evidence.warm(user, so_far, private)
            except Exception:  # noqa: BLE001 — a warm-up that fails costs nothing but the head start
                log.exception("live11 warm-up failed")
            finally:
                close_old_connections()

        asyncio.create_task(sync_to_async(run, thread_sensitive=False)())

    def muted(self) -> bool:
        """The model's own words while a hand-over is open ("अच्छा", "देखता हूँ" before the brain's line, which the prompt
        forbids and the model says anyway, 30 Nov 2026) are not forwarded; the line it is given to read is."""
        # …and through the moment between the phone closing the hand-over and its line arriving (`answering`).
        return bool(self.handovers or self.handing or self.answering) and not self.turn_job

    async def tick(self) -> None:
        """The boundaries Live does not send: a quiet after the model's words ends its turn; a quiet after his words
        with no hand-over means the model answered by itself; a hand-over closed with no line gets nothing to say."""
        now = time.monotonic()
        if self.turn and self.said and (now - self.said_at) * 1000 > ANSWER_QUIET_MS and (now - self.audio_at) * 1000 > AUDIO_QUIET_MS:
            await self.close_turn()
        elif self.turn and not self.said and (now - self.turn_at) * 1000 > (JOB_SILENT_MS if self.turn_job else NOISE_TURN_MS):
            if self.turn_job:
                log.warning("live11 turn %s: nothing was said for it", self.turn)
            await self.close_turn()
        so_far = " ".join("".join(self.heard).split()) if self.hearing else ""
        quiet_for = FINISHED_HANDOVER_MS if so_far and looks_finished(so_far) else SELF_HANDOVER_MS
        if self.hearing and (now - self.heard_at) * 1000 > quiet_for and not self.turn and not self.handovers and not self.handing \
                and not self.answering and len(so_far) >= 8:
            # The model sat on a finished sentence: the relay hands it over itself (the brain's line is then read with
            # no delegation attached, as a greeting is); a late hand-over from the model finds nothing left to send.
            self.delegations += 1
            await self.hand_over(f"relay-{self.delegations}", counted=False)
        elif self.hearing and (now - self.heard_at) * 1000 > HEARD_QUIET_MS:
            await self.heard_done("no hand-over and no answer from the model")
        if self.answering and (now - self.answering_at) * 1000 > ANSWER_WINDOW_MS:
            did, self.answering = self.answering, ""
            if not did.startswith("relay-"):
                await self.append("thinking", "", did)  # the phone had nothing to say for it
        for did, opened in list(self.handovers.items()):
            if (now - opened) * 1000 > HANDOVER_MAX_MS:
                log.warning("live11 hand-over %s was never closed by the phone", did)
                self.handovers.pop(did, None)
                if not did.startswith("relay-"):
                    await self.append("thinking", "", did)
        if now - self.started > MAX_SECONDS:
            await self.to_live({"type": "session.close"})
            self.closed = True

    async def ticker(self) -> None:
        while not self.closed:
            await asyncio.sleep(0.1)
            await self.tick()

    # --- the OpenAI side
    def brief(self) -> tuple[str, str]:
        """The voice and the persona (database reads: called off the event loop)."""
        voice = services.voice_of(self.user)
        voice = voice if voice in ("cedar", "marin", "nira") else settings.OPENAI_LIVE11_VOICE
        prompt = PROMPT.format(reader=services.role_label(self.user), address=services.address_of(self.user),
                               address_hi=services.address_hi_of(self.user))
        return voice, prompt

    async def open_live(self) -> None:
        from websockets.asyncio.client import connect  # noqa: PLC0415

        voice, prompt = await sync_to_async(self.brief)()
        self.live = await connect(LIVE_URL, additional_headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
                                  open_timeout=15, max_size=None, ping_interval=20, ping_timeout=20)
        session = {"model": settings.OPENAI_LIVE11_MODEL, "instructions": prompt,
                   "audio": {"format": {"type": "audio/pcm", "rate": self.rate}, "output": {"voice": voice}},
                   "delegation": {"type": "client"}}
        await self.live.send(json.dumps({"type": "session.start", "event_id": "start", "session": session}, ensure_ascii=False))
        log.info("live11 opening for %s: voice %s, rate %s", self.user.username, voice, self.rate)

    async def run(self) -> None:
        tasks = [asyncio.create_task(self.pump_phone()), asyncio.create_task(self.ticker())]
        try:
            # The OpenAI side opens once the phone has said its microphone rate (its first message), within a second.
            for _ in range(10):
                if self.live is not None or self.closed:
                    break
                await asyncio.sleep(0.1)
            if self.live is None and not self.closed:
                await self.open_live()
            if self.live is not None:
                tasks.append(asyncio.create_task(self.pump_live()))
            while not self.closed and any(not t.done() for t in tasks):
                await asyncio.sleep(0.1)
        except Exception as err:  # noqa: BLE001 — the OpenAI side would not open: the phone is told and falls back
            log.exception("live11 line failed")
            await self.to_phone({"type": "error", "error": {"message": f"the live line failed: {err}"}})
        finally:
            self.closed = True
            for t in tasks:
                t.cancel()
            if self.live is not None:
                try:
                    if self.live_started:
                        await self.live.send(json.dumps({"type": "session.close"}))
                    await self.live.close()
                except Exception:  # noqa: BLE001
                    pass
            try:
                await self.phone.close(1000, "done")
            except Exception:  # noqa: BLE001
                pass
            log.info("live11 line closed for %s after %d s, %d hand-overs", self.user.username, int(time.monotonic() - self.started),
                     self.delegations)


async def serve(port: int) -> None:
    """Run the relay until stopped."""
    import websockets  # noqa: PLC0415

    from .walkie import user_for_token  # noqa: PLC0415

    if not gpt.configured():
        raise SystemExit("OPENAI_API_KEY is not set: the GPT-Live line needs it")

    async def handler(ws):
        request = getattr(ws, "request", None)
        raw_path = request.path if request is not None else getattr(ws, "path", "")
        query = parse_qs(urlparse(raw_path).query)
        token = (query.get("token") or [""])[0]
        if not token and request is not None:
            auth = request.headers.get("Authorization", "")
            token = auth[7:] if auth.startswith("Bearer ") else ""
        user = await user_for_token(token) if token else None
        if user is None:
            await ws.close(4401, "sign in again")
            return
        include_private = (query.get("private_ok") or ["1"])[0] != "0"
        await Line(ws, user, include_private).run()

    log.info("GPT-Live relay on port %s (model %s, voice %s)", port, settings.OPENAI_LIVE11_MODEL, settings.OPENAI_LIVE11_VOICE)
    async with websockets.serve(handler, "0.0.0.0", port, ping_interval=20, ping_timeout=20, max_size=4 * 1024 * 1024, compression=None):
        await asyncio.Future()
