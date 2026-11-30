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
        return [m.get("type") for m in self.sent]


def line(phone=None, live=None) -> live11.Line:
    user = SimpleNamespace(username="md", is_md=True)
    ln = live11.Line(phone or FakeSocket(), user)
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
        self.assertEqual(phone.sent[1]["transcript"], "जी सर?")
        self.assertEqual(phone.sent[1]["response_id"], phone.sent[0]["response"]["id"])
        self.assertEqual(phone.sent[2]["response"]["id"], phone.sent[0]["response"]["id"])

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
            for _ in range(live11.AUDIO_BACKLOG + 5):
                await ln.to_live({"type": "session.input_audio.append", "audio": "AA=="})
            await ln.to_live({"type": "session.instructions.append", "content": "x"})
            self.assertEqual(live.sent, [])
            await ln.pump_live()

        run(go())
        self.assertTrue(ln.live_started)
        self.assertEqual(len(live.sent), live11.AUDIO_BACKLOG + 1)  # the oldest microphone chunks were dropped, the words kept
        self.assertEqual(live.sent[-1]["type"], "session.instructions.append")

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

    def test_a_finished_sentence_the_model_sits_on_goes_to_the_brain_anyway(self):
        phone, live = FakeSocket(), FakeSocket([{"type": "session.input_transcript.delta", "delta": "स्टाफ में कितने लोग हैं"}])
        ln = line(phone, live)
        run(ln.pump_live())
        ln.closed = False
        ln.heard_at = time.monotonic() - (live11.SELF_HANDOVER_MS + 100) / 1000  # he stopped; the model did nothing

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
        ln.heard_at = time.monotonic() - (live11.FINISHED_HANDOVER_MS + 100) / 1000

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
        ln2.heard_at = time.monotonic() - (live11.FINISHED_HANDOVER_MS + 100) / 1000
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
