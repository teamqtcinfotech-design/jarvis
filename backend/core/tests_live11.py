"""The GPT-Live relay (core/live11.py), with both sockets faked: what the phone is told, what OpenAI is told.

No database and no network: a Line over two scripted sockets. The phone speaks the realtime vocabulary its Kotlin line
already knows; the relay must keep every promise that line relies on (a response.created for every speech job and a
response.done after it, the tool call for a hand-over, the hand-over answered by the phone's next line).
"""
import asyncio
import base64
import json
import time
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from . import live11


class FakeSocket:
    """Messages the other side sends arrive from `inbox`; what the relay sends lands in `sent`."""

    def __init__(self, inbox=()):
        self.inbox = list(inbox)
        self.sent: list[dict] = []
        self.closed = None

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    async def close(self, code=1000, reason=""):
        self.closed = (code, reason)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.inbox:
            raise StopAsyncIteration
        item = self.inbox.pop(0)
        await asyncio.sleep(0)
        return json.dumps(item)

    def types(self):
        # (the phase notes the relay sends the phone on every change of state are bookkeeping, not part of a test's story)
        return [m.get("type") for m in self.sent if not (m.get("type") == "jarvis.note" and m.get("kind") == "phase")]

    def notes(self, kind: str):
        return [m for m in self.sent if m.get("type") == "jarvis.note" and m.get("kind") == kind]


def line(phone=None, live=None) -> live11.Line:
    user = SimpleNamespace(username="md", is_md=True)
    ln = live11.Line(phone or FakeSocket(), user)
    ln.mode = "client"  # whatever the developer's .env says (the laptop runs responses mode); ResponsesModeTests set their own
    ln.live = live or FakeSocket()
    ln.live_started = True
    ln.sound_at = time.monotonic()  # the room has sound in it unless a test says otherwise
    ln.warm_at = 10.0 ** 12         # no warm-up runs against the (fake) server unless a test asks for it
    return ln


LOUD = base64.b64encode(b"".join((3000).to_bytes(2, "little", signed=True) for _ in range(480))).decode()
QUIET = base64.b64encode(b"\x00\x00" * 480).decode()


def run(coro):
    return asyncio.run(coro)


def speech_job(text: str, job: str = "sp_1") -> dict:
    """The phone's speechCreate: a line to read, out of band, with its job id."""
    return {"type": "response.create", "response": {
        "conversation": "none", "output_modalities": ["audio"], "tool_choice": "none",
        "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}],
        "metadata": {"speech_job": job}}}


class HelperTests(SimpleTestCase):
    def test_loudness_of_silence_and_of_sound(self):
        self.assertEqual(live11.rms(b"\x00\x00" * 100), 0.0)
        loud = b"".join((2000).to_bytes(2, "little", signed=True) for _ in range(100))
        self.assertGreater(live11.rms(loud), live11.SILENCE_RMS)
        self.assertEqual(live11.rms(b""), 0.0)
        self.assertEqual(live11.rms(b"\x01"), 0.0)  # an odd byte is not a sample

    def test_verbatim_carries_the_line_without_tags(self):
        line = live11.verbatim("7 0 5 6 9, 0 3 5 7 7।")
        self.assertTrue(line.endswith("\n\n7 0 5 6 9, 0 3 5 7 7।"))
        self.assertNotIn("<say>", line)  # the voice once read the tag aloud and lost the first digit

    def test_speech_of_both_phone_forms(self):
        text, prompt = live11.speech_of(speech_job("ठीक है, पाँच बजे कर दिया।")["response"])
        self.assertEqual((text, prompt), ("ठीक है, पाँच बजे कर दिया।", ""))
        text, prompt = live11.speech_of({"instructions": live11.SAY_PREFIX + "Ji Sir?"})
        self.assertEqual((text, prompt), ("Ji Sir?", ""))
        text, prompt = live11.speech_of({"instructions": "Say ONE short natural sentence that you are on it."})
        self.assertEqual(text, "")
        self.assertTrue(prompt.startswith("Say ONE"))
        self.assertEqual(live11.speech_of({}), ("", ""))


class SpeechJobTests(SimpleTestCase):
    def test_a_speech_job_is_read_exactly_inside_a_response(self):
        phone, live = FakeSocket([speech_job("Ji Sir?")]), FakeSocket()
        ln = line(phone, live)
        run(ln.pump_phone())
        # the phone sees its response open, carrying the job id for its spoke-as-given check
        created = phone.sent[0]
        self.assertEqual(created["type"], "response.created")
        self.assertEqual(created["response"]["metadata"]["speech_job"], "sp_1")
        # OpenAI is told to read the line exactly, with no hand-over attached
        self.assertEqual(live.types(), ["session.instructions.append"])
        self.assertTrue(live.sent[0]["content"].endswith("\n\nJi Sir?"))
        self.assertIsNone(live.sent[0]["delegation_id"])  # the key must be there (Live refuses the event without it), empty

    def test_the_turn_closes_with_the_transcript_after_a_quiet(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)

        async def go():
            await ln.read("Ji Sir?", "sp_1")
            ln.said = ["जी ", "सर?"]
            ln.said_at = 0.0  # long ago
            await ln.tick()

        run(go())
        self.assertEqual(phone.types(), ["response.created", "response.output_audio_transcript.done", "response.done"])
        msgs = [m for m in phone.sent if m["type"] != "jarvis.note"]
        self.assertEqual(msgs[1]["transcript"], "जी सर?")
        self.assertEqual(msgs[1]["response_id"], msgs[0]["response"]["id"])
        self.assertEqual(msgs[2]["response"]["id"], msgs[0]["response"]["id"])

    def test_the_turn_stays_open_while_its_sound_is_still_coming(self):
        phone = FakeSocket()
        ln = line(phone)

        async def go():
            await ln.read("Ji Sir?", "sp_1")
            ln.said = ["जी सर?"]
            ln.said_at = 0.0                  # the words ended long ago (the transcript runs ahead of the voice)
            ln.audio_at = time.monotonic()    # the voice is still arriving
            await ln.tick()
            self.assertEqual(phone.types(), ["response.created"])
            ln.audio_at = 0.0
            await ln.tick()

        run(go())
        self.assertEqual(phone.types(), ["response.created", "response.output_audio_transcript.done", "response.done"])

    def test_a_job_the_model_never_speaks_still_ends(self):
        phone = FakeSocket()
        ln = line(phone)

        async def go():
            await ln.read("Ji Sir?", "sp_1")
            ln.turn_at = 0.0  # opened long ago, nothing said
            await ln.tick()

        run(go())
        self.assertEqual(phone.types(), ["response.created", "response.done"])

    def test_a_line_waits_for_the_models_own_voice_to_end(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.handovers["dlg_1"] = time.monotonic()

        async def go():
            # the model's muted "देखता हूँ" is still sounding when the phone's line arrives
            live.inbox = [{"type": "session.output_audio.delta", "delta": LOUD}]
            await ln.pump_live()
            ln.closed = False
            self.assertEqual(phone.sent, [])  # muted
            await ln.handover_closed("dlg_1")
            started = time.monotonic()
            await ln.read("कल सुबह साढ़े दस बजे।", "sp_2")
            self.assertGreater(time.monotonic() - started, live11.AUDIO_QUIET_MS / 1000 - 0.15)  # it let the voice end first

        run(go())
        self.assertEqual(phone.types(), ["response.created"])
        self.assertEqual(live.sent[-1]["delegation_id"], "dlg_1")

    def test_the_mute_holds_between_the_closing_and_the_line(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.handovers["dlg_1"] = time.monotonic()

        async def go():
            await ln.handover_closed("dlg_1")  # the phone's brain run is over; its line comes in a moment
            live.inbox = [{"type": "session.output_audio.delta", "delta": LOUD}, {"type": "session.output_transcript.delta", "delta": "हूँ, सर।"}]
            await ln.pump_live()

        run(go())
        self.assertEqual(phone.sent, [])
        self.assertEqual(ln.said, [])

    def test_a_closed_job_turn_no_longer_lifts_the_mute(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)

        async def go():
            await ln.read("Ji Sir?", "sp_1")
            ln.said, ln.said_at = ["जी सर?"], 0.0
            await ln.tick()  # the greeting's turn is over
            ln.handovers["dlg_1"] = time.monotonic()
            live.inbox = [{"type": "session.output_audio.delta", "delta": LOUD}, {"type": "session.output_transcript.delta", "delta": "सर"}]
            await ln.pump_live()

        run(go())
        self.assertEqual(phone.types(), ["response.created", "response.output_audio_transcript.done", "response.done"])  # nothing after the greeting
        self.assertEqual(ln.said, [])

    def test_a_turn_opened_by_sound_alone_closes_sooner(self):
        phone = FakeSocket()
        ln = line(phone)

        async def go():
            await ln.open_turn()  # loud audio with no words behind it
            ln.turn_at = time.monotonic() - (live11.NOISE_TURN_MS + 100) / 1000
            await ln.tick()

        run(go())
        self.assertEqual(phone.types(), ["response.created", "response.done"])

    def test_a_prompt_for_the_model_to_word_a_filler_is_dropped(self):
        phone, live = FakeSocket([{"type": "response.create", "response": {"instructions": "Say ONE short line that you are on it."}}]), FakeSocket()
        ln = line(phone, live)
        run(ln.pump_phone())
        self.assertEqual(live.sent, [])  # nothing for the model: no "ढूँढ रहा हूँ" before the answer
        self.assertEqual(phone.types(), ["response.created", "response.done"])

    def test_the_phones_routed_turn_is_closed_without_the_model(self):
        routed = {"type": "response.create", "response": {"instructions": "Call the tool now with the speaker's words exactly as heard.",
                                                           "output_modalities": ["text"], "tool_choice": "required"}}
        phone, live = FakeSocket([routed]), FakeSocket()
        ln = line(phone, live)
        run(ln.pump_phone())
        self.assertEqual(phone.types(), ["response.created", "response.done"])
        self.assertEqual(live.sent, [])

    def test_an_empty_response_is_closed_at_once(self):
        phone, live = FakeSocket([{"type": "response.create", "response": {}}]), FakeSocket()
        ln = line(phone, live)
        run(ln.pump_phone())
        self.assertEqual(phone.types(), ["response.created", "response.done"])
        self.assertEqual(live.sent, [])


class HandOverTests(SimpleTestCase):
    def test_a_hand_over_reaches_the_phone_as_the_talk_tool_with_the_sentence(self):
        phone = FakeSocket()
        ln = line(phone)

        async def go():
            ln.heard = ["कल मेरी ", "पहली मीटिंग कौन सी है?"]
            ln.heard_at = 0.0
            ln.hearing = True
            with mock.patch.object(live11, "TRAIL_S", 0):
                await ln.hand_over("dlg_1")

        run(go())
        self.assertEqual(phone.types(), ["input_audio_buffer.speech_stopped", "conversation.item.input_audio_transcription.completed",
                                         "response.function_call_arguments.done"])
        call = phone.sent[2]
        self.assertEqual((call["call_id"], call["name"]), ("dlg_1", "talk"))
        self.assertEqual(json.loads(call["arguments"]), {"said": "कल मेरी पहली मीटिंग कौन सी है?"})
        self.assertIn("dlg_1", ln.handovers)

    def test_a_hand_over_with_nothing_heard_ends_quietly(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        with mock.patch.object(live11, "TRAIL_S", 0):
            run(ln.hand_over("dlg_1"))
        self.assertEqual(phone.sent, [])
        self.assertEqual(live.sent, [{"type": "session.thinking.append", "event_id": "t1", "delegation_id": "dlg_1", "content": ""}])

    def test_the_phones_line_after_closing_the_hand_over_answers_it(self):
        closing = {"type": "conversation.item.create", "item": {"type": "function_call_output", "call_id": "dlg_1", "output": "{\"ok\": true}"}}
        phone, live = FakeSocket([closing, speech_job("कल सुबह दस बजे शर्मा जी के साथ।")]), FakeSocket()
        ln = line(phone, live)
        ln.handovers["dlg_1"] = 0.0
        run(ln.pump_phone())
        self.assertEqual(live.types(), ["session.instructions.append"])
        self.assertEqual(live.sent[0]["delegation_id"], "dlg_1")
        self.assertTrue(live.sent[0]["content"].endswith("\n\nकल सुबह दस बजे शर्मा जी के साथ।"))
        self.assertEqual(ln.answering, "")
        self.assertEqual(ln.handovers, {})

    def test_a_closed_hand_over_with_no_line_gets_nothing_to_say(self):
        closing = {"type": "conversation.item.create", "item": {"type": "function_call_output", "call_id": "dlg_1", "output": "{\"ok\": true}"}}
        phone, live = FakeSocket([closing]), FakeSocket()
        ln = line(phone, live)
        ln.handovers["dlg_1"] = 0.0
        run(ln.pump_phone())
        self.assertEqual(live.sent, [])
        ln.answering_at = 0.0  # the window has passed
        run(ln.tick())
        self.assertEqual(live.sent, [{"type": "session.thinking.append", "event_id": "t1", "delegation_id": "dlg_1", "content": ""}])
        self.assertEqual(ln.answering, "")

    def test_an_on_it_line_before_the_closing_is_not_the_answer(self):
        phone, live = FakeSocket([speech_job("देखता हूँ।", "sp_1")]), FakeSocket()
        ln = line(phone, live)
        ln.handovers["dlg_1"] = 0.0
        run(ln.pump_phone())
        self.assertIsNone(live.sent[0]["delegation_id"])  # the hand-over stays open for the real line
        self.assertIn("dlg_1", ln.handovers)

    def test_a_hand_over_the_phone_never_closes_ends_after_the_limit(self):
        live = FakeSocket()
        ln = line(FakeSocket(), live)
        ln.handovers["dlg_1"] = 0.0
        run(ln.tick())
        self.assertEqual(live.sent[0]["type"], "session.thinking.append")
        self.assertEqual(ln.handovers, {})


class LiveEventTests(SimpleTestCase):
    def live_events(self, events):
        phone, live = FakeSocket(), FakeSocket(events)
        ln = line(phone, live)
        run(ln.pump_live())
        return phone, live, ln

    def test_his_words_stream_to_the_phone_as_the_transcript(self):
        phone, _, ln = self.live_events([
            {"type": "session.input_transcript.delta", "delta": "कल "},
            {"type": "session.input_transcript.delta", "delta": "मीटिंग"},
        ])
        self.assertEqual(phone.types(), ["input_audio_buffer.speech_started", "conversation.item.input_audio_transcription.updated",
                                         "conversation.item.input_audio_transcription.updated"])
        self.assertEqual(phone.sent[-1]["transcript"], "कल मीटिंग")
        self.assertTrue(ln.hearing)

    def test_words_out_of_silence_are_dropped(self):
        phone, live = FakeSocket([{"type": "input_audio_buffer.append", "audio": QUIET}] * 5), FakeSocket([
            {"type": "session.input_transcript.delta", "delta": "Yes"},
        ])
        ln = line(phone, live)
        ln.sound_at = 0.0  # nothing but digital quiet has come from the microphone

        async def go():
            await ln.pump_phone()
            ln.closed = False  # (the scripted phone ran out of messages; the line is still up)
            await ln.pump_live()

        run(go())
        self.assertEqual(phone.sent, [])
        self.assertFalse(ln.hearing)
        self.assertEqual(ln.heard, [])
        # the microphone chunks still went through to the model
        self.assertEqual([m["type"] for m in live.sent], ["session.input_audio.append"] * 5)

    def test_sound_from_the_microphone_lets_words_through(self):
        phone, live = FakeSocket([{"type": "input_audio_buffer.append", "audio": LOUD}]), FakeSocket([
            {"type": "session.input_transcript.delta", "delta": "haan"},
        ])
        ln = line(phone, live)
        ln.sound_at = 0.0

        async def go():
            await ln.pump_phone()
            ln.closed = False
            await ln.pump_live()

        run(go())
        self.assertTrue(ln.hearing)
        self.assertEqual(phone.types(), ["input_audio_buffer.speech_started", "conversation.item.input_audio_transcription.updated"])

    def test_quiet_audio_between_turns_is_not_forwarded_but_speech_opens_a_turn(self):
        quiet, loud = QUIET, LOUD
        phone, _, ln = self.live_events([
            {"type": "session.output_audio.delta", "delta": quiet},
            {"type": "session.output_audio.delta", "delta": loud},
            {"type": "session.output_audio.delta", "delta": quiet},  # inside a turn everything goes through
        ])
        self.assertEqual(phone.types(), ["response.created", "response.output_audio.delta", "response.output_audio.delta"])
        self.assertEqual(phone.sent[1]["response_id"], ln.turn)

    def test_words_waiting_for_the_session_go_once_it_starts(self):
        live = FakeSocket([{"type": "session.started"}])
        ln = line(FakeSocket(), live)
        ln.live_started = False

        async def go():
            for i in range(live11.AUDIO_BACKLOG + 5):
                # quiet at first, then his voice for the last 10 chunks
                await ln.to_live({"type": "session.input_audio.append", "audio": "AA=="}, loud=i >= live11.AUDIO_BACKLOG - 5)
            await ln.to_live({"type": "session.instructions.append", "content": "x"})
            self.assertEqual(live.sent, [])
            await ln.pump_live()
            ln.closed = False
            await ln.flush_task

        run(go())
        self.assertTrue(ln.live_started)
        # the oldest chunks were dropped, the quiet before his voice cut to a few, his voice and the words kept, in order
        self.assertEqual(len(live.sent), live11.PRE_ROLL + 10 + 1)
        self.assertEqual(live.sent[-1]["type"], "session.instructions.append")
        self.assertTrue(all("_loud" not in e for e in live.sent))

    def test_the_openai_side_is_opened_once_however_many_ask(self):
        ln = line(FakeSocket(), None)
        ln.live = None
        opened = []

        async def fake_open():
            opened.append(1)
            await asyncio.sleep(0.05)
            ln.live = FakeSocket()

        async def go():
            with mock.patch.object(ln, "open_live", fake_open):
                first = ln.ensure_live()   # the phone's first message
                await asyncio.sleep(0.01)
                second = ln.ensure_live()  # the start-up wait, while the first is still opening
                await asyncio.gather(first, second)

        run(go())
        self.assertEqual(opened, [1])

    def test_the_on_it_line_is_said_at_once_while_the_brain_works(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.handovers["dlg_1"] = time.monotonic()
        run(ln.read("एक सेकंड, देख रहा हूँ।", "sp_9"))
        self.assertEqual(ln.on_it_job, "sp_9")
        self.assertEqual(live.sent[-1]["type"], "session.instructions.append")
        self.assertIsNone(live.sent[-1]["delegation_id"])
        self.assertIn("एक सेकंड, देख रहा हूँ।", live.sent[-1]["content"])

    def test_every_wording_of_the_on_it_line_is_known_as_one(self):
        # 12 Dec 2026, his "more natural": several wordings; each must be said now or dropped, never held for later.
        from .livevoice import LIVE11_ON_IT
        for lines in LIVE11_ON_IT.values():
            for text in lines:
                self.assertTrue(live11.is_on_it(text), text)
        self.assertFalse(live11.is_on_it("सर, आपके 5 काम late हैं।"))

    def test_the_on_it_line_is_dropped_once_the_answer_is_here(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.answering, ln.answering_at = "dlg_1", time.monotonic()  # the phone has just closed the hand-over
        started = time.monotonic()
        run(ln.read("एक सेकंड, देख रहा हूँ।", "sp_9"))
        self.assertLess(time.monotonic() - started, 0.5)  # not held for later
        self.assertEqual(live.sent, [])  # never read
        self.assertEqual(phone.types(), ["response.created", "response.done"])  # the phone's queue still moves on
        self.assertEqual(phone.sent[0]["response"]["metadata"]["speech_job"], "sp_9")
        self.assertEqual(ln.answering, "dlg_1")  # the answer it would have covered is untouched

    def test_the_answer_waits_for_the_on_it_line_being_said(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.handovers["dlg_1"] = time.monotonic()

        async def go():
            await ln.read("एक सेकंड, देख रहा हूँ।", "sp_9")
            ln.handovers.pop("dlg_1")
            ln.answering, ln.answering_at = "dlg_1", time.monotonic()
            answer = asyncio.create_task(ln.read("आपके स्टाफ में 17 लोग हैं।", "sp_10"))
            await asyncio.sleep(0.3)
            self.assertFalse(answer.done())  # the on-it line is still being said
            self.assertEqual(sum("17 लोग" in str(e.get("content")) for e in live.sent), 0)
            ln.said = ["एक सेकंड, देख रहा हूँ।"]
            await ln.close_turn()  # …and now it has been said
            await asyncio.wait_for(answer, 2)

        run(go())
        self.assertEqual(ln.on_it_job, "")
        contents = [str(e.get("content")) for e in live.sent if e.get("type") == "session.instructions.append"]
        self.assertIn("एक सेकंड", contents[0])
        self.assertIn("17 लोग", contents[1])
        self.assertEqual(live.sent[-1]["delegation_id"], "dlg_1")

    def test_the_voice_knows_the_time_of_day_for_its_greeting(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        ist = ZoneInfo("Asia/Kolkata")
        self.assertEqual(live11.time_of_day(datetime(2026, 12, 12, 19, 42, tzinfo=ist))[1], "evening")
        self.assertEqual(live11.time_of_day(datetime(2026, 12, 12, 8, 5, tzinfo=ist))[1], "morning")
        self.assertEqual(live11.time_of_day(datetime(2026, 12, 12, 2, 0, tzinfo=ist))[1], "night")
        self.assertEqual(live11.time_of_day(datetime(2026, 12, 12, 13, 0, tzinfo=ist))[1], "afternoon")
        now, _ = live11.time_of_day(datetime(2026, 12, 12, 19, 42, tzinfo=ist))
        self.assertEqual(now, "Saturday 12 December 2026, 7:42 PM")
        prompt = live11.PROMPT.format(reader="Sir", address="Sir", address_hi="सर", now=now, part="evening")
        self.assertIn("7:42 PM in India, evening", prompt)

    def test_his_words_across_a_pause_in_the_transcript_stay_one_sentence(self):
        phone, live = FakeSocket(), FakeSocket([
            {"type": "session.input_transcript.delta", "delta": "कल मेरी पहली meeting"},
        ])
        ln = line(phone, live)
        run(ln.pump_live())
        ln.closed = False
        ln.heard_at = time.monotonic() - 1.0  # a one-second gap in the transcript, no hand-over, no answer
        run(ln.tick())
        self.assertEqual(ln.heard, ["कल मेरी पहली meeting"])  # still waiting for the rest
        live.inbox = [{"type": "session.input_transcript.delta", "delta": " कौन सी है"},
                      {"type": "session.delegation.created", "delegation": {"id": "dlg_2"}}]

        async def go():
            await ln.pump_live()
            await asyncio.sleep(0.05)

        with mock.patch.object(live11, "TRAIL_S", 0.0):
            run(go())
        self.assertEqual(json.loads(phone.sent[-1]["arguments"]), {"said": "कल मेरी पहली meeting कौन सी है"})

    def test_a_sentence_waits_while_he_can_still_be_heard(self):
        # 1 Dec 2026: the quiet counted from the last transcribed word alone, and the transcript lags the voice, so a
        # sentence went to the brain while he was still speaking. Now the room must be quiet too.
        phone, live = FakeSocket(), FakeSocket([{"type": "session.input_transcript.delta", "delta": "स्टाफ में कितने लोग हैं"}])
        ln = line(phone, live)
        run(ln.pump_live())
        ln.closed = False
        ln.heard_at = time.monotonic() - (live11.FINISHED_HANDOVER_MS + 200) / 1000  # the words stopped a moment ago
        ln.sound_at = time.monotonic()                                                # but he can still be heard
        with mock.patch.object(live11, "TRAIL_S", 0.0):
            run(ln.tick())
            self.assertNotIn("response.function_call_arguments.done", phone.types())
            ln.sound_at = time.monotonic() - (live11.FINISHED_HANDOVER_MS + 200) / 1000  # now the room is quiet too
            run(ln.tick())
        self.assertIn("response.function_call_arguments.done", phone.types())
        # Sound alone (a fan, the street) never holds a sentence for good.
        phone2, live2 = FakeSocket(), FakeSocket([{"type": "session.input_transcript.delta", "delta": "स्टाफ में कितने लोग हैं"}])
        ln2 = line(phone2, live2)
        run(ln2.pump_live())
        ln2.closed = False
        ln2.heard_at = time.monotonic() - (live11.SOUND_QUIET_MAX_MS + 200) / 1000
        ln2.sound_at = time.monotonic()
        with mock.patch.object(live11, "TRAIL_S", 0.0):
            run(ln2.tick())
        self.assertIn("response.function_call_arguments.done", phone2.types())

    def test_a_short_answer_goes_to_the_brain_too(self):
        phone, live = FakeSocket(), FakeSocket([{"type": "session.input_transcript.delta", "delta": "हाँ"}])
        ln = line(phone, live)
        run(ln.pump_live())
        ln.closed = False
        ln.heard_at = ln.sound_at = time.monotonic() - (live11.SELF_HANDOVER_MS + 200) / 1000
        with mock.patch.object(live11, "TRAIL_S", 0.0):
            run(ln.tick())
        call = next(m for m in phone.sent if m["type"] == "response.function_call_arguments.done")
        self.assertEqual(json.loads(call["arguments"]), {"said": "हाँ"})

    def test_words_right_after_a_hand_over_take_it_back_and_the_whole_sentence_goes(self):
        # His rule (1 Dec 2026): "if it starts thinking and I go on, take those words too." The brain run for the half
        # is withdrawn (the phone is told), its line is never read, and the whole sentence goes as one.
        phone, live = FakeSocket(), FakeSocket([{"type": "session.input_transcript.delta", "delta": "आकाश का नंबर बताओ"}])
        ln = line(phone, live)
        run(ln.pump_live())
        ln.closed = False
        ln.heard_at = ln.sound_at = time.monotonic() - (live11.FINISHED_HANDOVER_MS + 200) / 1000
        with mock.patch.object(live11, "TRAIL_S", 0.0):
            run(ln.tick())  # the half goes to the brain
        self.assertEqual(json.loads(phone.sent[-1]["arguments"]), {"said": "आकाश का नंबर बताओ"})
        self.assertIn("relay-1", ln.handovers)
        # …and he goes on
        live.inbox = [{"type": "session.input_transcript.delta", "delta": "मेरी कॉन्टैक्ट लिस्ट से"}]
        run(ln.pump_live())
        ln.closed = False
        note = phone.notes("superseded")[0]
        self.assertEqual((note["kind"], note["call_id"]), ("superseded", "relay-1"))
        self.assertEqual(phone.sent[-1]["transcript"], "आकाश का नंबर बताओ मेरी कॉन्टैक्ट लिस्ट से")  # the words shown together
        # the phone closes the withdrawn run (it has nothing to say for it); the line it would have said is not read
        closing = {"type": "conversation.item.create", "item": {"type": "function_call_output", "call_id": "relay-1", "output": "{\"ok\": true}"}}
        phone.inbox = [closing]
        run(ln.pump_phone())
        ln.closed = False
        self.assertEqual((ln.handovers, ln.answering, live.sent), ({}, "", []))
        # he stops: the whole sentence goes as one hand-over (it now ends on "से", a connector: the longer wait of 3 Dec 2026)
        ln.heard_at = ln.sound_at = time.monotonic() - (live11.DANGLING_HANDOVER_MS + 200) / 1000
        with mock.patch.object(live11, "TRAIL_S", 0.0):
            run(ln.tick())
        call = phone.sent[-1]
        self.assertEqual(call["type"], "response.function_call_arguments.done")
        self.assertTrue(call["call_id"].startswith("relay-") and call["call_id"] != "relay-1", call["call_id"])  # a hand-over of its own
        self.assertEqual(json.loads(call["arguments"]), {"said": "आकाश का नंबर बताओ मेरी कॉन्टैक्ट लिस्ट से"})

    def test_a_models_own_hand_over_taken_back_is_closed_quietly_for_it(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)

        async def go():
            ln.heard, ln.heard_at, ln.hearing = ["कल की मीटिंग"], time.monotonic(), True
            with mock.patch.object(live11, "TRAIL_S", 0):
                await ln.hand_over("dlg_1")              # the model handed the half over
            live.inbox = [{"type": "session.input_transcript.delta", "delta": " कितने बजे है"}]
            await ln.pump_live()                          # he went on
            ln.closed = False
            await ln.handover_closed("dlg_1")             # the phone closes the withdrawn run

        run(go())
        self.assertIn("dlg_1", [m.get("call_id") for m in phone.sent if m["type"] == "jarvis.note"])
        self.assertEqual(live.sent[-1], {"type": "session.thinking.append", "event_id": "t1", "delegation_id": "dlg_1", "content": ""})
        self.assertEqual((ln.answering, ln.handovers, ln.superseded), ("", {}, set()))
        self.assertEqual(" ".join("".join(ln.heard).split()), "कल की मीटिंग कितने बजे है")

    def test_words_long_after_a_hand_over_are_a_new_sentence(self):
        phone, live = FakeSocket(), FakeSocket([{"type": "session.input_transcript.delta", "delta": "और कल?"}])
        ln = line(phone, live)
        ln.handovers["dlg_1"] = time.monotonic() - (live11.CONTINUE_MS + 500) / 1000
        ln.handover_text["dlg_1"] = "आज क्या है"
        run(ln.pump_live())
        self.assertNotIn("jarvis.note", phone.types())
        self.assertEqual(ln.heard, ["और कल?"])

    def test_a_line_of_the_apps_own_waits_while_he_talks_or_the_brain_works(self):
        # His rule (1 Dec 2026): no reminder, no count, no "no new update" cuts into a conversation.
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.hearing, ln.heard, ln.heard_at = True, ["आकाश"], time.monotonic()

        async def go():
            with mock.patch.object(live11, "HOLD_LINE_MAX_MS", 3000):  # (a wide margin: the hold must not run out while the test looks)
                task = asyncio.create_task(ln.read("सर, एक रिमाइंडर है।", "sp_9"))
                await asyncio.sleep(0.25)
                self.assertEqual(live.sent, [])            # held: he is talking
                ln.hearing, ln.heard = False, []
                ln.handovers["relay-1"] = time.monotonic()
                await asyncio.sleep(0.2)
                self.assertEqual(live.sent, [])            # held: his sentence is with the brain
                ln.handovers.clear()
                ln.sound_at = 0.0
                await task
            self.assertEqual(live.types(), ["session.instructions.append"])
            self.assertIsNone(live.sent[0]["delegation_id"])
            # …but never for good: with him talking on and on, the line comes after HOLD_LINE_MAX_MS
            ln.hearing, ln.heard, ln.heard_at = True, ["…"], time.monotonic()
            with mock.patch.object(live11, "HOLD_LINE_MAX_MS", 200):
                await ln.read("सर, एक और।", "sp_10")
            self.assertEqual(len(live.sent), 2)

        run(go())

    def test_a_line_of_the_apps_own_never_goes_in_while_jarvis_is_speaking(self):
        # 12 Dec 2026, his test: the count of reminders went in 0.1 s after the answer's line; the voice read the two
        # into each other ("நான்") and the answer was lost.
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.sound_at = 0.0

        async def go():
            await ln.open_turn("sp_answer")                               # the answer is being read
            ln.voice_at = time.monotonic()
            task = asyncio.create_task(ln.read("सर, जब आप दूर थे: 3 रिमाइंडर आए हैं।", "sp_held"))
            await asyncio.sleep(0.25)
            self.assertEqual(live.sent, [])
            await ln.close_turn()
            ln.voice_at = time.monotonic() - live11.LINE_GAP_MS / 1000 - 0.1
            await asyncio.wait_for(task, 2)
            self.assertEqual(live.types(), ["session.instructions.append"])

        run(go())

    def test_the_brains_own_line_is_never_held(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.hearing, ln.heard, ln.heard_at = True, ["और"], time.monotonic()  # he is already saying the next thing
        ln.handovers["dlg_1"] = time.monotonic()

        async def go():
            await ln.handover_closed("dlg_1")
            started = time.monotonic()
            await ln.read("सत्रह लोग हैं।", "sp_3")
            self.assertLess(time.monotonic() - started, 0.5)

        run(go())
        self.assertEqual(live.sent[-1]["delegation_id"], "dlg_1")

    def test_mid_sentence_words_no_longer_count_as_an_ending(self):
        for text in ("today ki meeting", "wo log aaye the", "abhi now", "meeting h"):
            self.assertFalse(live11.looks_finished(text), text)
        for text in ("aaj kya hai", "number batao", "कल क्या है", "meeting rakh do please", "kitne baje?",
                     "Nikki ko kal subah office aane ka task do", "काजल को कल सुबह ऑफिस आने का टास्क दो", "Sharma ji ko call kar"):
            self.assertTrue(live11.looks_finished(text), text)

    def test_a_finished_sentence_the_model_sits_on_goes_to_the_brain_anyway(self):
        phone, live = FakeSocket(), FakeSocket([{"type": "session.input_transcript.delta", "delta": "स्टाफ में कितने लोग हैं"}])
        ln = line(phone, live)
        run(ln.pump_live())
        ln.closed = False
        ln.heard_at = ln.sound_at = time.monotonic() - (live11.SELF_HANDOVER_MS + 100) / 1000  # he stopped; the model did nothing

        async def go():
            with mock.patch.object(live11, "TRAIL_S", 0.0):
                await ln.tick()
            # the phone runs the brain and sends its line back, as for any hand-over
            closing = {"type": "conversation.item.create", "item": {"type": "function_call_output", "call_id": "relay-1", "output": "{}"}}
            phone.inbox = [closing, speech_job("सत्रह लोग हैं।", "sp_3")]
            await ln.pump_phone()

        run(go())
        call = next(m for m in phone.sent if m["type"] == "response.function_call_arguments.done")
        self.assertEqual(call["call_id"], "relay-1")
        self.assertEqual(json.loads(call["arguments"]), {"said": "स्टाफ में कितने लोग हैं"})
        self.assertEqual(live.types(), ["session.instructions.append"])
        self.assertIsNone(live.sent[0]["delegation_id"])  # the model never opened a hand-over: read as a plain line
        self.assertTrue(live.sent[0]["content"].endswith("\n\nसत्रह लोग हैं।"))

    def test_the_words_so_far_warm_the_server_while_he_talks(self):
        phone, live = FakeSocket(), FakeSocket([
            {"type": "session.input_transcript.delta", "delta": "kal meri "},
            {"type": "session.input_transcript.delta", "delta": "pehli meeting"},
        ])
        ln = line(phone, live)
        ln.warm_at = 0.0
        calls = []

        async def go():
            with mock.patch.object(live11.evidence, "warm", side_effect=lambda u, t, p: calls.append(t) or {}):
                await ln.pump_live()
                await asyncio.sleep(0.3)  # the warm-up runs off the loop

        run(go())
        self.assertEqual(calls, ["kal meri"])  # once a second: the first words went, the rest wait for the next tick
        self.assertEqual(ln.warm_text, "kal meri")

    def test_a_finished_sounding_sentence_goes_after_a_second_of_quiet(self):
        self.assertTrue(live11.looks_finished("aaj meri pehli meeting kaunsi hai"))
        self.assertTrue(live11.looks_finished("Sharma ji ko call karo"))
        self.assertTrue(live11.looks_finished("आज क्या है?"))
        self.assertFalse(live11.looks_finished("aaj meri pehli"))
        self.assertFalse(live11.looks_finished("Sharma ji ko"))
        phone, live = FakeSocket(), FakeSocket([{"type": "session.input_transcript.delta", "delta": "aaj meri pehli meeting kaunsi hai"}])
        ln = line(phone, live)
        run(ln.pump_live())
        ln.closed = False
        ln.heard_at = ln.sound_at = time.monotonic() - (live11.FINISHED_HANDOVER_MS + 100) / 1000  # the words stopped, the room is quiet

        async def go():
            with mock.patch.object(live11, "TRAIL_S", 0.0):
                await ln.tick()

        run(go())
        self.assertEqual(phone.types()[-1], "response.function_call_arguments.done")
        # an unfinished one waits the longer standard moment
        phone2, live2 = FakeSocket(), FakeSocket([{"type": "session.input_transcript.delta", "delta": "aaj meri pehli"}])
        ln2 = line(phone2, live2)
        run(ln2.pump_live())
        ln2.closed = False
        ln2.heard_at = ln2.sound_at = time.monotonic() - (live11.FINISHED_HANDOVER_MS + 100) / 1000
        run(ln2.tick())
        self.assertNotIn("response.function_call_arguments.done", phone2.types())

    def test_the_models_own_words_are_muted_while_a_hand_over_is_open(self):
        phone, live = FakeSocket(), FakeSocket([
            {"type": "session.output_audio.delta", "delta": LOUD},
            {"type": "session.output_transcript.delta", "delta": "अच्छा।"},
        ])
        ln = line(phone, live)
        ln.handovers["dlg_1"] = time.monotonic()
        run(ln.pump_live())
        self.assertEqual(phone.sent, [])
        self.assertEqual(ln.said, [])
        # the line it is given to read goes through, once Live says it has it
        ln.closed = False

        async def go():
            await ln.read("कल सुबह साढ़े दस बजे।", "sp_2")
            live.inbox = [{"type": "session.instructions.appended", "client_event_id": live.sent[-1]["event_id"]},
                          {"type": "session.output_audio.delta", "delta": LOUD}, {"type": "session.output_transcript.delta", "delta": "कल सुबह"}]
            await ln.pump_live()

        run(go())
        self.assertEqual(phone.types(), ["response.created", "response.output_audio.delta"])
        self.assertEqual(ln.said, ["कल सुबह"])

    def test_the_model_answering_by_itself_settles_his_words(self):
        phone, live = FakeSocket(), FakeSocket([
            {"type": "session.input_transcript.delta", "delta": "hello"},
            {"type": "session.output_transcript.delta", "delta": "जी सर,"},
        ])
        ln = line(phone, live)
        run(ln.pump_live())
        self.assertEqual(ln.heard, [])
        self.assertEqual(phone.types(), ["input_audio_buffer.speech_started", "conversation.item.input_audio_transcription.updated",
                                         "input_audio_buffer.speech_stopped", "conversation.item.input_audio_transcription.completed",
                                         "response.created"])

    def test_a_delegation_becomes_a_hand_over(self):
        phone, live = FakeSocket(), FakeSocket([
            {"type": "session.input_transcript.delta", "delta": "आज क्या है?"},
            {"type": "session.delegation.created", "delegation": {"id": "dlg_9"}},
        ])
        ln = line(phone, live)

        async def go():
            await ln.pump_live()
            await asyncio.sleep(0.05)  # the hand-over runs as its own task

        with mock.patch.object(live11, "TRAIL_S", 0.0):
            run(go())
        self.assertEqual(phone.types()[-1], "response.function_call_arguments.done")
        self.assertNotIn("input_audio_buffer.committed", phone.types())  # that would start the phone's own routed turn
        self.assertEqual(json.loads(phone.sent[-1]["arguments"]), {"said": "आज क्या है?"})
        self.assertEqual(phone.sent[-1]["call_id"], "dlg_9")

    def test_the_sessions_close_ends_the_pump(self):
        phone, _, ln = self.live_events([{"type": "session.started"}, {"type": "session.closed", "reason": "client"}])
        self.assertTrue(ln.closed)
        self.assertEqual(phone.sent, [])


class PhaseTests(SimpleTestCase):
    """The conversation's phases (3 Dec 2026): the adaptive pause, the closed microphone, the ack, the tap."""

    def test_the_pause_depends_on_how_the_sentence_ends(self):
        self.assertEqual(live11.settle_ms("kal 10 baje meeting rakh do"), live11.FINISHED_HANDOVER_MS)
        self.assertEqual(live11.settle_ms("आज क्या है?"), live11.FINISHED_HANDOVER_MS)
        self.assertEqual(live11.settle_ms("kal subah Sharma ji ke"), live11.DANGLING_HANDOVER_MS)       # …ke: the rest is coming
        self.assertEqual(live11.settle_ms("Nikki ko bol do ki"), live11.DANGLING_HANDOVER_MS)
        self.assertEqual(live11.settle_ms("कल सुबह मीटिंग के बाद"), live11.DANGLING_HANDOVER_MS)
        self.assertEqual(live11.settle_ms("kal subah soch raha hoon"), live11.HOLD_HANDOVER_MS)    # he asked for time (11 Dec 2026)
        self.assertEqual(live11.settle_ms("meeting rakh do ek minute"), live11.HOLD_HANDOVER_MS)
        self.assertEqual(live11.settle_ms("kal meri pehli"), live11.SELF_HANDOVER_MS)                  # unfinished, no sign of what
        self.assertEqual(live11.settle_ms(""), live11.SELF_HANDOVER_MS)

    def test_the_ack_is_in_his_own_verb_and_only_for_an_order(self):
        self.assertEqual(live11.ack_for("meri kal 10 baje ki meeting rakh do"), "ठीक है, रख देता हूँ।")
        self.assertEqual(live11.ack_for("कल सुबह दस बजे शर्मा जी के साथ मीटिंग रख दो"), "ठीक है, रख देता हूँ।")
        self.assertEqual(live11.ack_for("Sharma ji ko kal call karne ka reminder laga do"), "ठीक है, लगा देता हूँ।")
        self.assertEqual(live11.ack_for("mujhe 5 baje yaad dilana"), "ठीक है, याद दिला दूँगा।")
        self.assertEqual(live11.ack_for("Nikki ko WhatsApp bhej do ki file ready hai"), "ठीक है, भेज देता हूँ।")
        self.assertEqual(live11.ack_for("kal ki meeting hata do"), "ठीक है, हटा देता हूँ।")
        self.assertEqual(live11.ack_for("Mehta ji wali meeting 4 baje shift kar do"), "ठीक है, कर देता हूँ।")
        self.assertEqual(live11.ack_for("Set a meeting with Sharma ji tomorrow at 10"), "Sure, on it.")
        # his additions (3 Dec 2026): a contact saved, a scheduled message, a thing remembered, any other do-word
        self.assertEqual(live11.ack_for("ye number Aakash ke naam se save kar do"), "ठीक है, save कर रहा हूँ।")
        self.assertEqual(live11.ack_for("Mehta ji ka contact add kar do 98765 43210"), "ठीक है, save कर रहा हूँ।")
        self.assertEqual(live11.ack_for("Nikki ko kal subah 9 baje message bhej dena ki report chahiye"), "ठीक है, schedule कर रहा हूँ।")
        self.assertEqual(live11.ack_for("Sharma ji ko 6 baje WhatsApp karo ki aa jao"), "ठीक है, schedule कर रहा हूँ।")
        self.assertEqual(live11.ack_for("Nikki ko schedule kar do shaam ko call"), "ठीक है, schedule कर रहा हूँ।")
        self.assertEqual(live11.ack_for("yaad rakhna Mehta ji ka office Noida mein hai"), "ठीक है, याद रख लूँगा।")
        self.assertEqual(live11.ack_for("Aakash ko ye file forward karo"), "ठीक है, कर रहा हूँ।")
        self.assertEqual(live11.ack_for("Nikki ko bolo ki report aaj hi chahiye"), "ठीक है, बोल देता हूँ।")
        self.assertEqual(live11.ack_for("Gauri ko GST wala kaam de do"), "ठीक है, दे देता हूँ।")
        self.assertEqual(live11.ack_for("Nikki, Gauri, Mansi, और काजल को, कल सुबह मेरे ऑफिस आने का task do"), "ठीक है, दे देता हूँ।")
        # a lead-in before the order is not an answer (his habit, 3 Dec 2026)
        self.assertEqual(live11.ack_for("ठीक है, Mansi को task भेजो कि मेरे office में आए अभी"), "ठीक है, भेज देता हूँ।")
        self.assertEqual(live11.ack_for("haan, kal 10 baje rakh do Sharma ji ke saath"), "ठीक है, रख देता हूँ।")
        self.assertEqual(live11.ack_for("theek hai rakh do"), "")  # the lead-in and two words: an answer
        # no ack: a question, a correction, an answer, a bare order of two words
        for text in ("aaj kya hai", "Aakash ka number batao", "nahi 12 baje rakh do", "galat, kal rakh do", "haan", "12 baje",
                     "kal meri pehli meeting kaunsi hai?", "rakh do", "kar do", "theek hai rakh do", "mujhe dikhao", "Sharma ji ki file",
                     "staff mein kitne log hain", "kal ki meetings sunao"):
            self.assertEqual(live11.ack_for(text), "", text)

    def test_silence_of_the_same_length(self):
        quiet = live11.silence_like(LOUD)
        self.assertEqual(len(base64.b64decode(quiet)), len(base64.b64decode(LOUD)))
        self.assertEqual(live11.rms(base64.b64decode(quiet)), 0.0)
        self.assertEqual(live11.silence_like("not base64!"), "")

    def test_the_names_line_for_the_ears(self):
        line_ = live11.names_line(["Sharma ji", "Aakash", "sharma ji", "", "Mansi"])
        self.assertIn("Sharma ji, Aakash, Mansi.", line_)
        self.assertNotIn("sharma ji", line_)  # once, whatever the case
        self.assertEqual(live11.names_line([]), "")
        self.assertEqual(live11.names_line([f"N{i}" for i in range(200)]).count(","), live11.NAMES_MAX - 1)

    def test_the_microphone_is_closed_while_his_sentence_is_with_the_brain_past_the_window(self):
        phone, live = FakeSocket([{"type": "input_audio_buffer.append", "audio": LOUD}] * 3), FakeSocket()
        ln = line(phone, live)
        ln.handovers["dlg_1"] = time.monotonic()
        ln.handover_window["dlg_1"] = time.monotonic() - 0.1  # the window has passed
        ln.sound_at = 0.0
        run(ln.pump_phone())
        self.assertEqual(len(live.sent), 3)                       # the line's clock keeps running…
        for m in live.sent:
            self.assertEqual(live11.rms(base64.b64decode(m["audio"])), 0.0)  # …on digital silence
        self.assertEqual(ln.sound_at, 0.0)                        # nothing in the room counted as him
        self.assertEqual(ln.blocked, 3)
        self.assertFalse(ln.mic_open())
        self.assertEqual(ln.phase(), "committed")

    def test_the_microphone_opens_again_when_the_brain_takes_too_long(self):
        ln = line()
        ln.handovers["dlg_1"] = time.monotonic() - (live11.MIC_CLOSED_MAX_MS + 500) / 1000  # with the brain for a long while
        ln.handover_window["dlg_1"] = 0.0
        ln.voice_at = 0.0
        self.assertTrue(ln.mic_open())
        ln.handovers["dlg_1"] = time.monotonic() - 5
        self.assertFalse(ln.mic_open())
        # the ack goes on a delegation even when the words do not sound finished (the model found the end itself)
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.heard, ln.heard_at, ln.hearing = ["Nikki ko kal subah office aane ka task bhejo aur"], 0.0, True  # ends on "aur": not finished-sounding
        self.assertFalse(live11.looks_finished("Nikki ko kal subah office aane ka task bhejo aur"))
        with mock.patch.object(live11, "TRAIL_S", 0):
            run(ln.hand_over("dlg_2"))
        self.assertIn("acked", [m.get("kind") for m in phone.sent if m["type"] == "jarvis.note"])

    def test_the_microphone_is_open_within_the_window_after_a_hand_over(self):
        phone, live = FakeSocket([{"type": "input_audio_buffer.append", "audio": LOUD}]), FakeSocket()
        ln = line(phone, live)
        ln.handovers["dlg_1"] = time.monotonic()
        ln.handover_window["dlg_1"] = time.monotonic() + 1.5  # his own continuation still belongs to the sentence
        run(ln.pump_phone())
        self.assertEqual(live.sent[0]["audio"], LOUD)
        self.assertTrue(ln.mic_open())

    def test_the_microphone_is_closed_while_jarvis_speaks_and_opens_after_its_sound(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)

        async def go():
            await ln.read("Ji Sir?", "sp_1")        # a turn is open: the voice is on its way
            self.assertFalse(ln.mic_open())
            self.assertEqual(ln.phase(), "speaking")
            phone.inbox = [{"type": "input_audio_buffer.append", "audio": LOUD}]
            await ln.pump_phone()
            self.assertEqual(live11.rms(base64.b64decode(live.sent[-1]["audio"])), 0.0)  # a colleague's words: silence goes up
            ln.closed = False
            ln.said, ln.said_at, ln.audio_at = ["जी सर?"], 0.0, 0.0
            await ln.tick()                          # the turn closed; its last sound was long ago
            ln.voice_at = 0.0
            self.assertTrue(ln.mic_open())
            self.assertEqual(ln.phase(), "idle")

        run(go())

    def test_a_clear_order_gets_its_ack_at_once_and_the_phone_is_told(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)

        async def go():
            ln.heard, ln.heard_at, ln.hearing = ["meri kal 10 baje ki meeting rakh do"], 0.0, True
            with mock.patch.object(live11, "TRAIL_S", 0):
                await ln.hand_over("dlg_1")
            await asyncio.sleep(0.05)  # the ack is read as its own task

        run(go())
        note = phone.notes("acked")[0]
        self.assertEqual((note["kind"], note["call_id"], note["text"]), ("acked", "dlg_1", "ठीक है, रख देता हूँ।"))
        self.assertEqual(ln.acked, {"dlg_1": "ठीक है, रख देता हूँ।"})
        # the ack is read now, with no hand-over attached, in a job turn the phone sees (the mute lets a job through)
        self.assertEqual(live.types(), ["session.instructions.append"])
        self.assertIsNone(live.sent[0]["delegation_id"])
        self.assertTrue(live.sent[0]["content"].endswith("\n\nठीक है, रख देता हूँ।"))
        created = next(m for m in phone.sent if m["type"] == "response.created")
        self.assertEqual(created["response"]["metadata"]["speech_job"], "ack-dlg_1")
        self.assertIn("dlg_1", ln.handovers)          # the brain's line is still to come
        self.assertTrue(ln.mic_open())                 # …and his next words, within the window, still belong to the sentence
        # the brain's done comes back: the hand-over closes; the phone sends no line for it (it shows the done instead)
        run(ln.handover_closed("dlg_1"))
        self.assertEqual(ln.acked, {})

    def test_a_question_gets_no_ack(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.heard, ln.heard_at, ln.hearing = ["कल मेरी पहली मीटिंग कौन सी है?"], 0.0, True
        with mock.patch.object(live11, "TRAIL_S", 0):
            run(ln.hand_over("dlg_1"))
        self.assertNotIn("jarvis.note", phone.types())
        self.assertEqual(live.sent, [])

    def test_the_ack_is_never_held_behind_his_talking(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.handovers["dlg_1"] = time.monotonic()
        ln.sound_at = time.monotonic()  # the room still has his voice in it

        async def go():
            started = time.monotonic()
            await ln.read("ठीक है, रख देता हूँ।", "ack-dlg_1", now=True)
            self.assertLess(time.monotonic() - started, 0.5)

        run(go())
        self.assertEqual(live.types(), ["session.instructions.append"])

    def test_going_on_over_the_ack_cuts_it_and_takes_the_half_back(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)

        async def go():
            ln.heard, ln.heard_at, ln.hearing = ["kal 10 baje meeting rakh do"], 0.0, True
            with mock.patch.object(live11, "TRAIL_S", 0):
                await ln.hand_over("dlg_1")
            await asyncio.sleep(0.05)
            self.assertTrue(ln.turn)                  # the ack's turn is open
            live.inbox = [{"type": "session.input_transcript.delta", "delta": " Sharma ji ke saath"}]
            await ln.pump_live()                      # he went on (within the window)

        run(go())
        self.assertEqual(ln.acked, {})
        self.assertIn("dlg_1", ln.superseded)
        self.assertEqual(ln.turn, "")                 # the ack was cut
        self.assertGreater(ln.muted_until, time.monotonic())
        self.assertEqual(" ".join("".join(ln.heard).split()), "kal 10 baje meeting rakh do Sharma ji ke saath")

    def test_a_tap_cuts_the_line_and_opens_the_microphone(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)

        async def go():
            await ln.read("सर, आज चार मीटिंग हैं, पहली दस बजे…", "sp_1")
            ln.said = ["सर, आज चार"]
            ln.voice_at = time.monotonic()
            phone.inbox = [{"type": "response.cancel", "response_id": ln.turn}]
            await ln.pump_phone()
            ln.closed = False
            self.assertEqual(ln.turn, "")
            self.assertEqual(phone.sent[-1]["type"], "response.done")       # the phone's queue moves on
            self.assertNotIn("response.output_audio_transcript.done", phone.types())  # a cut line is not shown as said
            self.assertTrue(ln.mic_open())                                  # the microphone is his
            # the rest of that line's sound still streams from the model: dropped
            live.inbox = [{"type": "session.output_audio.delta", "delta": LOUD}, {"type": "session.output_transcript.delta", "delta": " मीटिंग"}]
            await ln.pump_live()
            self.assertEqual(ln.turn, "")
            self.assertEqual(ln.said, [])
            # a new line is heard as usual
            ln.closed = False
            await ln.read("जी?", "sp_2")
            self.assertEqual(ln.muted_until, 0.0)

        run(go())

    def test_words_after_a_tap_take_the_running_sentence_back(self):
        phone, live = FakeSocket(), FakeSocket([{"type": "session.input_transcript.delta", "delta": "nahi 12 baje"}])
        ln = line(phone, live)
        ln.handovers["dlg_1"] = time.monotonic() - 10   # with the brain for a while: its window is long gone
        ln.handover_text["dlg_1"] = "kal 10 baje meeting rakh do"
        ln.handover_window["dlg_1"] = time.monotonic() - 8
        ln.window_until = time.monotonic() + 2          # he tapped
        run(ln.pump_live())
        self.assertIn("dlg_1", ln.superseded)
        self.assertEqual(" ".join("".join(ln.heard).split()), "kal 10 baje meeting rakh do nahi 12 baje")

    def test_small_talk_and_fillers_never_reach_the_brain(self):
        for text in ("Hello JARVIS", "hello", "namaste sir", "hi jarvis", "good morning", "kaise ho"):
            self.assertTrue(live11.small_talk(text), text)
        for text in ("बढ़िया।", "theek hai", "ok", "thank you sir", "achha", "hmm", "great"):
            self.assertTrue(live11.filler(text), text)
        for text in ("haan", "nahi", "12 baje", "hello Sharma ji ko call karo", "theek hai rakh do", "ok bhej do"):
            self.assertFalse(live11.small_talk(text) or live11.filler(text), text)
        # a greeting the model stays quiet on: no tool call for the phone, the relay's own "जी सर?" / "Yes, Sir?"
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)

        async def go():
            ln.heard, ln.heard_at, ln.hearing, ln.hearing_since = ["Hello JARVIS"], 0.0, True, time.monotonic()
            ln.said_at = 0.0  # the model said nothing to it
            with mock.patch.object(live11, "TRAIL_S", 0):
                await ln.hand_over("dlg_1")
            await asyncio.sleep(0.05)

        run(go())
        self.assertNotIn("response.function_call_arguments.done", phone.types())
        self.assertEqual(live.sent[0], {"type": "session.thinking.append", "event_id": "t1", "delegation_id": "dlg_1", "content": ""})
        self.assertTrue(live.sent[1]["content"].endswith("\n\nYes, Sir?"))
        self.assertEqual(ln.handovers, {})
        # a filler after a plain line: settled, nothing said, no brain; after a question it is the brain's (a yes in other words)
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.heard, ln.heard_at, ln.hearing = ["बढ़िया।"], 0.0, True
        with mock.patch.object(live11, "TRAIL_S", 0):
            run(ln.hand_over("relay-1"))
        self.assertEqual((ln.handovers, live.sent, [m["type"] for m in phone.sent if m["type"].startswith("response")]), ({}, [], []))
        ln.asked_question = True
        ln.heard, ln.heard_at, ln.hearing = ["theek hai"], 0.0, True
        with mock.patch.object(live11, "TRAIL_S", 0):
            run(ln.hand_over("relay-2"))
        self.assertIn("relay-2", ln.handovers)

    def test_the_phones_barge_in_cancel_is_not_a_tap(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)

        async def go():
            await ln.read("Yes, Sir.", "sp_1")               # the model is answering his greeting over his words
            ln.hearing, ln.hearing_since = True, time.monotonic()  # his words just began: the relay sent speech_started
            phone.inbox = [{"type": "response.cancel", "response_id": ln.turn}]
            await ln.pump_phone()
            self.assertTrue(ln.turn)                         # not cut
            self.assertEqual(ln.muted_until, 0.0)
            ln.closed = False
            ln.hearing_since = time.monotonic() - live11.BARGE_ECHO_S - 1  # his words began a while ago: a real tap now
            phone.inbox = [{"type": "response.cancel", "response_id": ln.turn}]
            await ln.pump_phone()
            self.assertEqual(ln.turn, "")

        run(go())

    def test_a_question_line_makes_the_next_short_answer_the_brains(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        run(ln.read("11 बजे Sharma ji से clash है, फिर भी रखूँ?", "sp_1"))
        self.assertTrue(ln.asked_question)
        run(ln.read("ठीक है, रख देता हूँ।", "sp_2", now=True))
        self.assertFalse(ln.asked_question)

    def test_the_line_to_say_has_only_a_few_plain_words_before_it(self):
        # 12 Dec 2026, his test: the voice said "same language" out loud, the tail of a long instruction read out
        # ahead of the line. The instruction is short now; how to say it lives in the session's brief.
        text = live11.verbatim("कल सुबह दस बजे।")
        self.assertTrue(text.endswith("\n\nकल सुबह दस बजे।"))
        lead = text[: -len("कल सुबह दस बजे।")]
        self.assertLessEqual(len(lead.split()), 8)
        self.assertNotIn("language", lead)
        self.assertNotRegex(lead, r"[ऀ-ॿ]")  # no Hindi in the lead: nothing in it sounds like part of the line

    def test_the_cadence_and_the_digits_rule_are_in_the_brief(self):
        brief = live11.PROMPT
        self.assertIn("no gap between them", brief)
        self.assertIn("word for word", brief)
        # a phone number is said in the line's own language (3 Dec 2026: Hindi lines got English digit words)
        self.assertIn("digit by digit in the line's own language", brief)
        self.assertIn("never say any of the words that introduce it", brief)


def backend_event(did: str, event: dict) -> dict:
    return {"type": "response.event", "event_id": "e1", "delegation_id": did, "event": event}


def function_call(call_id: str, name: str, args: dict) -> dict:
    return {"type": "response.output_item.done", "item": {"type": "function_call", "call_id": call_id, "name": name, "arguments": json.dumps(args)}}


class ResponsesModeTests(SimpleTestCase):
    """The session's own forms (JARVIS_LIVE11_DELEGATION=responses, 3 Dec 2026): the backend model's calls, run here;
    hand_over through the phone; the voice says the backend's words."""

    def make(self, phone=None, live=None):
        ln = line(phone, live)
        ln.mode = "responses"
        return ln

    def test_the_backend_taking_a_sentence_is_a_hand_over_with_its_ack(self):
        phone, live = FakeSocket(), FakeSocket([{"type": "session.input_transcript.delta", "delta": "Nikki ko kal subah office aane ka task do"},
                                                {"type": "session.delegation.created", "delegation": {"id": "dlg_r1", "target": "responses"}}])
        ln = self.make(phone, live)

        async def go():
            with mock.patch.object(live11, "TRAIL_S", 0):
                await ln.pump_live()
                await asyncio.sleep(0.05)

        run(go())
        self.assertNotIn("response.function_call_arguments.done", phone.types())  # the backend has it, not the phone
        self.assertIn("dlg_r1", ln.handovers)
        self.assertEqual(ln.backend["dlg_r1"]["text"], "Nikki ko kal subah office aane ka task do")
        self.assertEqual(phone.notes("acked")[0]["text"], "ठीक है, दे देता हूँ।")
        self.assertFalse(ln.mic_open() and not ln.handover_window)  # the window first, then closed, as in client mode

    def test_a_form_the_backend_filled_is_done_here_and_answered_back(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = self.make(phone, live)
        ln.backend["dlg_r1"] = {"text": "Nikki ko kal subah office aane ka task do", "calls": [], "line": "", "wait": None, "at": time.monotonic()}
        ln.handovers["dlg_r1"] = time.monotonic()
        draft = {"speak_text": "Nikki को कल सुबह का काम भेज दिया।", "spoken_reply": "Sent to Nikki.", "booked": True}

        async def go():
            with mock.patch.object(live11, "_run_form", return_value=draft) as ran:
                live.inbox = [backend_event("dlg_r1", function_call("call_1", "give_work", {"items": [{"to": "Nikki", "what": "office aana", "when_words": "kal subah"}]})),
                              backend_event("dlg_r1", {"type": "response.completed", "response": {"output": []}})]
                await ln.pump_live()
                await asyncio.sleep(0.1)
            self.assertEqual(ran.call_args.args[2:4], ("give_work", {"items": [{"to": "Nikki", "what": "office aana", "when_words": "kal subah"}]}))

        run(go())
        self.assertEqual(live.types(), ["response.item.create", "response.create"])
        item = live.sent[0]["item"]
        self.assertEqual((item["type"], item["call_id"], json.loads(item["output"])), ("function_call_output", "call_1", {"done": True, "say": "Nikki को कल सुबह का काम भेज दिया।"}))
        done = phone.notes("done")[0]
        self.assertEqual((done["call_id"], done["text"], done["ok"], done["booked"]), ("dlg_r1", "Nikki को कल सुबह का काम भेज दिया।", True, True))

    def test_hand_over_goes_through_the_phone_and_its_line_comes_back_as_the_answer(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = self.make(phone, live)
        ln.backend["dlg_r2"] = {"text": "usko 4 baje kar do", "calls": [], "line": "", "wait": None, "at": time.monotonic()}
        ln.handovers["dlg_r2"] = time.monotonic()

        async def go():
            live.inbox = [backend_event("dlg_r2", function_call("call_2", "hand_over", {"said": "usko 4 baje kar do"})),
                          backend_event("dlg_r2", {"type": "response.completed", "response": {"output": []}})]
            await ln.pump_live()
            await asyncio.sleep(0.05)
            call = next(m for m in phone.sent if m["type"] == "response.function_call_arguments.done")
            self.assertEqual((call["call_id"], json.loads(call["arguments"])), ("dlg_r2", {"said": "usko 4 baje kar do"}))
            self.assertEqual(live.sent, [])  # the backend waits for the brain
            # the phone's brain run ends: the closing, then its line as a speech job
            closing = {"type": "conversation.item.create", "item": {"type": "function_call_output", "call_id": "dlg_r2", "output": "{\"ok\": true}"}}
            phone.inbox = [closing, speech_job("Sharma ji वाली meeting 4 बजे कर दी।", "sp_4")]
            ln.closed = False
            await ln.pump_phone()
            ln.closed = False
            await asyncio.sleep(0.1)

        run(go())
        self.assertEqual(live.types(), ["response.item.create", "response.create"])  # not read as a line of its own: the backend says it
        self.assertEqual(json.loads(live.sent[0]["item"]["output"]), {"say": "Sharma ji वाली meeting 4 बजे कर दी।"})
        self.assertIn("response.done", phone.types())  # the phone's job turn closed, its queue moves on

    def test_the_backend_answering_in_words_lifts_the_mute_for_the_voice(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = self.make(phone, live)
        ln.backend["dlg_r3"] = {"text": "aaj kya hai", "calls": [], "line": "", "wait": None, "at": time.monotonic()}
        ln.handovers["dlg_r3"] = time.monotonic()
        self.assertTrue(ln.muted())
        run(ln.pump_live_events([backend_event("dlg_r3", {"type": "response.completed", "response": {"output": []}})]) if hasattr(ln, "pump_live_events") else ln.backend_event("dlg_r3", {"type": "response.completed"}))
        self.assertFalse(ln.muted())
        self.assertEqual(ln.handovers, {})

    def test_the_backends_answer_is_said_even_when_another_hand_over_opens_as_it_begins(self):
        # 12 Dec 2026, his test: the backend finished, the relay handed over "और मुझे बताओ" 0.04 s later, and the mute
        # for that hand-over swallowed the whole answer; the screen had it, the voice never said it.
        phone, live = FakeSocket(), FakeSocket()
        ln = self.make(phone, live)
        ln.backend["dlg_r4"] = {"text": "mere kitne kaam late hain", "calls": [], "line": "", "wait": None, "at": time.monotonic()}
        ln.handovers["dlg_r4"] = time.monotonic()
        run(ln.backend_event("dlg_r4", {"type": "response.completed"}))
        ln.handovers["relay-3"] = time.monotonic()
        self.assertTrue(ln.reply_due())
        self.assertFalse(ln.muted())
        live.inbox = [{"type": "session.output_audio.delta", "delta": LOUD},
                      {"type": "session.output_transcript.delta", "delta": "सर, आपके 5 काम late हैं।"}]
        run(ln.pump_live())
        self.assertIn("response.output_audio.delta", phone.types())
        self.assertTrue(ln.reply_turn)                     # the answer's own turn: due until it ends
        run(ln.close_turn())
        self.assertFalse(ln.reply_due())

    def test_a_reminder_waits_until_the_backends_answer_is_said(self):
        # 12 Dec 2026, his test: "अभी शुरू हो रही है" went in the moment the backend finished, and the voice said the
        # reminder in place of the answer he had asked for.
        phone, live = FakeSocket(), FakeSocket()
        ln = self.make(phone, live)
        ln.sound_at = 0.0
        ln.backend["dlg_r5"] = {"text": "monday ko meeting rakho", "calls": [], "line": "", "wait": None, "at": time.monotonic()}
        ln.handovers["dlg_r5"] = time.monotonic()

        async def go():
            await ln.backend_event("dlg_r5", {"type": "response.completed"})
            task = asyncio.create_task(ln.read("सर, आपकी मीटिंग अभी शुरू हो रही है।", "sp_9"))
            await asyncio.sleep(0.25)
            self.assertNotIn("session.instructions.append", live.types())   # held: the answer is about to be said
            await ln.open_turn()                                             # the voice begins the answer…
            ln.voice_at = time.monotonic()
            await asyncio.sleep(0.25)
            self.assertNotIn("session.instructions.append", live.types())   # …held while it is being said
            await ln.close_turn()                                            # …and has said it
            ln.voice_at = time.monotonic() - live11.LINE_GAP_MS / 1000 - 0.1
            await asyncio.wait_for(task, 2)
            self.assertEqual(live.types().count("session.instructions.append"), 1)

        run(go())

    def test_the_next_answer_follows_the_backends_answer_and_is_never_read_into_it(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = self.make(phone, live)
        ln.reply_due_at = time.monotonic()
        ln.handovers["relay-3"] = time.monotonic()

        async def go():
            await ln.handover_closed("relay-3")
            task = asyncio.create_task(ln.read("और भी 2 काम हैं।", "sp_3"))
            await asyncio.sleep(0.2)
            self.assertNotIn("session.instructions.append", live.types())
            ln.reply_due_at = 0.0                                            # the answer before it is said
            await asyncio.wait_for(task, 1)
            self.assertIn("session.instructions.append", live.types())

        run(go())

    def test_a_reply_that_never_begins_is_not_waited_on(self):
        ln = self.make()
        ln.reply_due_at = time.monotonic() - live11.REPLY_START_MS / 1000 - 0.1
        self.assertFalse(ln.reply_due())
        self.assertEqual(ln.reply_due_at, 0.0)

    def test_his_words_added_while_the_backend_worked_are_not_a_new_sentence_while_its_answer_is_due(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = self.make(phone, live)
        ln.reply_due_at = time.monotonic()
        ln.hearing, ln.heard = True, ["और मुझे बताओ"]
        ln.heard_at = ln.sound_at = time.monotonic() - 10
        run(ln.tick())
        self.assertFalse(any(k.startswith("relay-") for k in ln.handovers))
        self.assertNotIn("response.function_call_arguments.done", phone.types())

    def test_the_session_opens_with_the_backend_and_its_forms(self):
        ln = self.make()
        ln.live = None
        sent = []

        class _Live:
            async def send(self, raw):
                sent.append(json.loads(raw))

        async def connect(*_a, **_k):
            return _Live()

        backend = {"model": "gpt-6.2-sol", "instructions": "x", "tools": live11.backend_tools(), "tool_choice": "auto",
                   "reasoning": {"effort": "low"}, "text": {"verbosity": "low"}, "max_output_tokens": 400}
        with mock.patch("websockets.asyncio.client.connect", connect), mock.patch.object(ln, "brief", return_value=("cedar", "persona", backend)):
            run(ln.open_live())
        session = sent[0]["session"]
        self.assertEqual(session["delegation"]["type"], "responses")
        self.assertEqual([t["name"] for t in session["delegation"]["responses"]["tools"]],
                         ["give_work", "set_meeting", "remind_me", "send_whatsapp", "save_contact", "hand_over"])
        self.assertEqual(session["delegation"]["responses"]["model"], "gpt-6.2-sol")

    def test_the_relays_own_hand_over_and_the_backends_are_one_sentence(self):
        # 3 Dec 2026, 23:11: the relay's rescue timer and the backend both took "Aakash ka number batao"; said twice.
        phone, live = FakeSocket(), FakeSocket()
        ln = self.make(phone, live)

        async def go():
            ln.heard, ln.heard_at, ln.hearing = ["ठीक है, मुझे आकाश का नंबर बताओ"], 0.0, True
            with mock.patch.object(live11, "TRAIL_S", 0):
                await ln.hand_over("relay-1")               # the relay's rescue went first
                self.assertEqual(ln.last_rescue["id"], "relay-1")
                live.inbox = [{"type": "session.delegation.created", "delegation": {"id": "dlg_r9", "target": "responses"}},
                              backend_event("dlg_r9", function_call("call_9", "hand_over", {"said": "ठीक है, मुझे आकाश का नंबर बताओ"})),
                              backend_event("dlg_r9", {"type": "response.completed", "response": {"output": []}})]
                await ln.pump_live()
                await asyncio.sleep(0.1)  # backend_started runs as a task of its own (with no trail to wait for here)

        run(go())
        calls = [m for m in phone.sent if m["type"] == "response.function_call_arguments.done"]
        self.assertEqual([c["call_id"] for c in calls], ["relay-1"])  # the phone was asked once
        out = json.loads(next(m for m in live.sent if m["type"] == "response.item.create")["item"]["output"])
        self.assertEqual(out["say"], "")
        # and the voice's own "..." while the backend works is cancelled (an empty thinking note with no delegation id)
        self.assertIn({"type": "session.thinking.append", "event_id": "t1", "delegation_id": None, "content": ""}, live.sent)

    def test_dots_while_the_backend_thinks_are_not_an_answer(self):
        phone, live = FakeSocket(), FakeSocket([{"type": "session.input_transcript.delta", "delta": "mere partners kitne hain"},
                                                {"type": "session.output_transcript.delta", "delta": "..."}])
        ln = self.make(phone, live)
        run(ln.pump_live())
        self.assertEqual(ln.heard, ["mere partners kitne hain"])  # still his, not settled by the dots
        self.assertEqual(ln.turn, "")
        self.assertNotIn("response.created", phone.types())

    def test_in_responses_mode_the_relays_rescue_waits_longer(self):
        ln = self.make()
        ln.heard, ln.hearing = ["aaj kya hai"], True
        quiet = live11.settle_ms("aaj kya hai")
        ln.heard_at = ln.sound_at = time.monotonic() - (quiet + 300) / 1000  # enough in client mode…
        run(ln.tick())
        self.assertEqual(ln.handovers, {})                   # …not here: the backend gets its moment
        ln.heard_at = ln.sound_at = time.monotonic() - (quiet + live11.RESCUE_EXTRA_MS + 300) / 1000
        with mock.patch.object(live11, "TRAIL_S", 0):
            run(ln.tick())
        self.assertIn("relay-1", ln.handovers)

    def test_in_client_mode_the_session_opens_as_before(self):
        ln = line()
        ln.live = None
        sent = []

        class _Live:
            async def send(self, raw):
                sent.append(json.loads(raw))

        async def connect(*_a, **_k):
            return _Live()

        with mock.patch("websockets.asyncio.client.connect", connect), mock.patch.object(ln, "brief", return_value=("cedar", "persona", None)):
            run(ln.open_live())
        self.assertEqual(sent[0]["session"]["delegation"], {"type": "client"})


def mic(audio: str) -> dict:
    return {"type": "input_audio_buffer.append", "audio": audio}


class PatientLineTests(SimpleTestCase):
    """11 Dec 2026, his asks for the live line: wait while he thinks, send when he closes the sentence, stop for "बस,
    सुनो" but not for "हम्म", close by itself after a quiet half minute (no cost while closed), and a daily limit."""

    def test_he_asks_for_time_or_closes_the_sentence_himself(self):
        self.assertEqual(live11.settle_ms("Nikki ko GST ka kaam do, aur ek minute"), live11.HOLD_HANDOVER_MS)
        self.assertEqual(live11.settle_ms("ruko soch raha hoon"), live11.HOLD_HANDOVER_MS)
        self.assertEqual(live11.settle_ms("रुको, सोच रहा हूँ"), live11.HOLD_HANDOVER_MS)
        self.assertEqual(live11.settle_ms("Nikki ko GST ka kaam do aur Aakash ko brochure bas"), live11.SEND_NOW_MS)
        self.assertEqual(live11.settle_ms("कल 4 बजे की मीटिंग रख दो, बस इतना ही"), live11.SEND_NOW_MS)
        self.assertEqual(live11.settle_ms("bas"), live11.settle_ms("ok"))  # a bare "bas" is not a sentence closed
        self.assertLess(live11.HOLD_HANDOVER_MS + live11.RESCUE_EXTRA_MS, live11.HEARD_QUIET_MS)  # held words are never dropped

    def speaking(self, phone, live):
        ln = line(phone, live)
        ln.turn, ln.turn_at, ln.voice_at = "resp_1", time.monotonic(), time.monotonic()
        ln.said, ln.said_at = ["कल 2 मीटिंग हैं"], time.monotonic()
        return ln

    def test_a_backchannel_over_the_voice_is_left_out(self):
        phone, live = FakeSocket([mic(LOUD)] * 20 + [mic(QUIET)] * 20), FakeSocket()  # "हम्म": 0.4 s
        ln = self.speaking(phone, live)
        run(ln.pump_phone())
        self.assertEqual(phone.notes("barge"), [])
        self.assertTrue(all(m["audio"] == live11.silence_like(LOUD) or m["audio"] == live11.silence_like(QUIET)
                            for m in live.sent if m["type"] == "session.input_audio.append"))
        self.assertEqual(ln.turn, "resp_1")  # JARVIS goes on

    def test_his_voice_over_the_voice_cuts_it_and_his_words_go_through(self):
        phone, live = FakeSocket([mic(LOUD)] * 40), FakeSocket()  # "बस, सुनो…": 0.8 s and more
        ln = self.speaking(phone, live)
        run(ln.pump_phone())
        self.assertEqual(len(phone.notes("barge")), 1)
        self.assertEqual(ln.turn, "")  # JARVIS's turn closed
        real = [m for m in live.sent if m["type"] == "session.input_audio.append" and m["audio"] == LOUD]
        self.assertGreaterEqual(len(real), 5)  # from the cut on, his own audio reaches the model

    def test_his_voice_while_the_brain_works_is_no_barge_in(self):
        phone, live = FakeSocket([mic(LOUD)] * 40), FakeSocket()
        ln = line(phone, live)
        ln.handovers["relay-1"] = time.monotonic()  # his sentence is with the brain; JARVIS is not speaking
        ln.handover_window["relay-1"] = 0.0
        run(ln.pump_phone())
        self.assertEqual(phone.notes("barge"), [])

    def test_a_quiet_line_closes_by_itself_and_tells_the_phone_why(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.started = time.monotonic() - live11.LINE_IDLE_S - 5
        run(ln.tick())
        self.assertEqual([n["why"] for n in phone.notes("line_end")], ["idle"])
        self.assertIn("session.close", live.types())
        self.assertTrue(ln.closed)

    def test_a_line_with_anything_going_on_stays_open(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.started = time.monotonic() - 120
        ln.handovers["relay-1"] = time.monotonic() - 40  # the brain is still on his sentence
        run(ln.tick())
        self.assertEqual(phone.notes("line_end"), [])
        self.assertFalse(ln.closed)

    def test_the_days_limit_ends_the_line_between_sentences(self):
        phone, live = FakeSocket(), FakeSocket()
        ln = line(phone, live)
        ln.cap_s = 10
        ln.started = time.monotonic() - 20
        ln.heard_at = time.monotonic() - 1  # he spoke a moment ago, nothing pending: idle, under the 30 s quiet
        run(ln.tick())
        self.assertEqual([n["why"] for n in phone.notes("line_end")], ["cap"])
