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

The conversation's phases (3 Dec 2026, his rules: no interruption of any kind, a colleague's words never taken, send
when I stop, say "rakh deta hoon" at once and tell me when it is done):

    idle ──his words──> hearing ──quiet (adaptive)──> committed ──the line──> speaking ──its sound ends──> idle
                                                      │ mic open for a short window (his own continuation merges)
                                                      │ then CLOSED: silence goes up until JARVIS has finished speaking
                                                      └ a clear order gets a two-word ack at once; the brain works meanwhile

- The quiet that ends his sentence depends on how it ends: a question or an order goes quickly; a sentence cut on a
  connector ("…aur", "…ko") or a thinking filler ("…soch raha hoon") waits longer (settle_ms).
- While his sentence is with the brain and while JARVIS speaks, the microphone is closed at the relay: the phone's
  audio is replaced by digital silence of the same length (the line's clock keeps running, the model hears nothing),
  so nobody in the room can change or cut the conversation. His own continuation within the window after a hand-over
  still merges (going_on), and a tap on the orb (response.cancel) cuts the voice and opens the microphone for him.
- A clear order (a do-word with a time, a day, a person or a thing) gets a two-word ack built from his own verb
  ("ठीक है, रख देता हूँ।") the moment it goes to the brain; the phone is told (jarvis.note acked) and, when the
  brain comes back with it done, shows it as a notification with a chime instead of a second spoken line. A clash, a
  question or a failure is still spoken.

The session's own forms (3 Dec 2026, JARVIS_LIVE11_DELEGATION=responses): OpenAI runs a small backend model inside the
session (gpt-6.2-sol) with JARVIS's forms, give_work / set_meeting / remind_me / send_whatsapp / save_contact, and a
hand_over form for everything else. A clear order is then a form filled as the sentence ends, done by the engine here
(core/orders.run_form), and spoken 2–3 s after he stops; no brain round. The backend's function calls arrive wrapped in
response.event; the relay runs them and answers with response.item.create + response.create. hand_over (and any form a
check refuses) goes to the full brain through the phone as before, and the brain's line comes back as the form's answer
for the voice to say. The microphone rule, the ack and the phases work the same in both modes.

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

from . import evidence, gpt, lang, services

try:  # Python 3.11 here; audioop goes in 3.13, when the pure loop below stands in
    import audioop
except ImportError:  # pragma: no cover
    audioop = None

log = logging.getLogger("jarvis.live11")

LIVE_URL = "wss://api.openai.com/v1/live/sessions"
ANSWER_QUIET_MS = 700        # no output transcript for this long: the model's sentence ended, the phone's turn closes…
AUDIO_QUIET_MS = 400         # …once its sound has stopped too (the transcript runs 2–3 s ahead of the audio)
HEARD_QUIET_MS = 30000       # his words are let go only when nothing has happened to them for this long (the relay hands them over
                             # itself long before that; 6 s once threw away words said while an answer was being read, 1 Dec 2026)
SELF_HANDOVER_MS = 1700      # a sentence the model neither handed over nor answered within this quiet is handed to the brain by the
                             # relay itself (three long sentences in a row got nothing, 30 Nov 2026; his rule: when he stops for a
                             # standard moment, the words go, no waiting on the model)
FINISHED_HANDOVER_MS = 900   # …one that sounds finished (a question, an order) goes after this much quiet…
DANGLING_HANDOVER_MS = 2600  # …one cut on a connector ("…aur", "…ko", "…ke baad") waits this long for the rest (3 Dec 2026)…
THINKING_HANDOVER_MS = 3200  # …and one ending in a thinking filler ("…umm", "…matlab") waits this long
HOLD_HANDOVER_MS = 25000     # (under HEARD_QUIET_MS, which lets unsent words go) …one where he asked for time ("…ek minute", "ruko, soch raha hoon") waits up to this (11 Dec 2026, his
                             # "I'm thinking some task, and you send the text immediately")
SEND_NOW_MS = 300            # …and one he closed himself ("…bas", "…bhej do", "itna hi") goes at once
SOUND_QUIET_MAX_MS = 3500    # the quiet is counted from his last word AND from the last sound in the room (1 Dec 2026: the transcript
                             # lagged, the sentence went while he could still be heard); sound alone (a fan, the street) never holds a
                             # sentence longer than this after its last word
CONTINUE_MS = 3000           # words within this of a hand-over are the same sentence (his rule, 1 Dec 2026: "it starts thinking, then
                             # also take those words"): that brain run is taken back and the whole sentence goes again. This is the
                             # window after a sentence that sounded unfinished; a finished one gets CONTINUE_FINISHED_MS. Past the
                             # window the microphone is closed until JARVIS has spoken (3 Dec 2026: a colleague's words changed the
                             # conversation while he waited; 6 s let too much in)
CONTINUE_FINISHED_MS = 2000
SPEAK_TAIL_MS = 600          # the microphone stays closed this long after the last sound of JARVIS's voice
CUT_MUTE_MS = 2500           # after a tap cut the line, the rest of that line's sound (still streaming) is dropped for this long
TAP_WINDOW_MS = 3000         # a tap opens the microphone for him for this long even while the brain works: his words then take
                             # the running sentence back and go with it (a correction mid-way)
MIC_CLOSED_MAX_MS = 15000    # the brain taking longer than this: the microphone opens again (his next words wait their turn as a
                             # new sentence; 3 Dec 2026: a 34 s brain run left him talking to a closed line)
RESCUE_EXTRA_MS = 2000       # responses mode: the session's backend takes a sentence by itself; the relay's own rescue hand-over waits
                             # this much longer, so the two never race (3 Dec 2026, 23:11: both took "Aakash ka number" and it was said twice)
SAME_SENTENCE_S = 25         # a hand_over from the backend for words the relay handed over this recently is the same sentence
HOLD_LINE_MAX_MS = 25000     # a line of the app's own (a reminder, the count of what came) waits while he talks or his sentence is with
                             # the brain (his rule, 1 Dec 2026: no interruption of any kind mid-conversation), at most this long
LINE_GAP_MS = 1500           # …and while JARVIS is speaking, and this long after its voice was last heard (12 Dec 2026, his test:
                             # the count of reminders went in 0.1 s after an answer's line and the two were read into each other)
REPLY_START_MS = 4000        # responses mode: the backend's worded answer starts being said within this of its end, or there is none…
REPLY_MAX_MS = 30000         # …and is never waited on longer than this (12 Dec 2026, his test: a reminder went in the moment the backend
                             # finished, and the answer he had asked for was never said)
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
LINE_IDLE_S = 30             # nothing said either way for this long: the line closes by itself (it costs only while open; the
                             # wake word or a tap opens it again), 11 Dec 2026, his "no cost, only while listening and speaking"
BARGE_RMS = 900              # his voice over JARVIS's: louder than the echo the phone leaves in…
BARGE_MS = 700               # …for this long without a break: "बस, सुनो" cuts the voice; "हम्म", "ठीक है" (shorter) do not
BARGE_GAP_MS = 250           # a quiet gap longer than this starts the count again
AUDIO_BACKLOG = 40           # microphone chunks (100 ms each) kept while the OpenAI session is still opening: his first words are
                             # heard, not dropped (12 Dec 2026, his test: "I have to say it two times"; 5 kept only half a second)…
FLUSH_PACE = 4.0             # …and sent up at this many times their own speed once it has started (a burst of 40 at once drew
                             # "input_audio_rate_limit_exceeded: arriving too quickly" from Live, 30 Nov 2026)
PRE_ROLL = 3                 # quiet chunks kept just before his first sound in that backlog (the rest of the quiet is not sent)
ON_IT_MAX_S = 4.0            # the brain's answer waits at most this long for the on-it line being said to end

PROMPT = """You are JARVIS, the personal assistant of {reader}, talking with him on the phone. He is addressed as "{address}" ("{address_hi}" in Hindi), at most once in a reply and only in a question.

Now: {now} in India, {part}. A greeting from him ("hello", "hi", "kaise ho") is answered with a greeting only, right for this time of day ("नमस्ते" always fits; never "good morning" after noon), in Hindi unless he spoke a whole English sentence. Never ask about his day or his plans yourself.

Role and style: a composed, warm executive assistant, never a chatbot. Speak the language he speaks: Hindi or Hinglish from him means Hindi words in your reply (names and app words as they are); English from him means Indian English. One short sentence; two at most. Never read a list aloud, never repeat his words back, never narrate what you are doing, no "ji" or "okay" openers, no exclamation. Numbers and times the way people say them in Hindi.

Backchannel policy: none. Make no sound and say nothing while he is talking. A short sound of his while you speak ("हम्म", "हाँ", "ठीक है", "अच्छा") is him listening: carry on.

Interruption policy: when he really speaks over you ("बस", "सुनो", "रुको", a new question), stop at once and listen.

Turn policy: he often thinks aloud and pauses between tasks. Wait for him to finish; never answer half a sentence. When he says "ek minute", "ruko", "soch raha hoon", wait quietly however long he takes. When you cannot tell whether he has finished (he stopped mid-thought, or there was noise), ask once, softly: "कुछ और भी बताना है, सर?" ("Anything else, Sir?" in English), then wait. "नहीं", "बस", "यही", "itna hi" means he has finished: delegate everything he said before it as one request.

Delegation policy. The backend is JARVIS's brain: his diary (meetings, calls, tasks, their days and times), who is late and what is pending, his team and the company staff, giving work and messages to people, WhatsApp texts, reminders, his contacts, the company panel's reports, remembering facts, and everything JARVIS has asked him or told him so far.
Delegate when: anything about his diary, tasks, meetings or people; giving, moving, changing or cancelling work; sending or scheduling anything; remembering something; a yes, a no, a time or a name said in answer to something JARVIS asked; any request or question you cannot answer from this conversation alone.
Do not delegate when: a greeting, thanks, or small talk with nothing to do in it.
Delegate first, and say NOTHING while you do: not "देखता हूँ", not "जी", not "एक पल", no sound at all, until the backend's line arrives (it sends any waiting line itself). Never guess or make up the result. The backend answers with the exact line to say: say it exactly, in full, nothing before it and nothing after it. If the backend gives no line, say nothing.
You yourself cannot open, show, send, save, remind or do anything: only the backend can. Never say that you are doing or will do something.
A line you are given to say ("Say this line exactly…"): say only the line itself, word for word, in the script and language it is written in, with nothing before it and nothing after it; never say any of the words that introduce it. Say it the way a composed assistant talks, not the way text is read: everyday spoken rhythm, the words of a phrase flowing into each other with no gap between them, a short breath only at a comma. Numbers and times the way people say them in the line's language; a phone number digit by digit in the line's own language (Hindi digits for a Hindi line), never switching to English."""

# The backend model's own brief (JARVIS_LIVE11_DELEGATION=responses): the forms, when to hand over, how to word a reply.
BACKEND_PROMPT = """You are the backend of JARVIS, the personal assistant of {reader}, on his live voice line. You read the transcript of what he just said; the voice says whatever you reply, so reply only with words meant for him. He is addressed as "{address}" ("{address_hi}" in Hindi), at most once, only in a question.

Decide fast, one of three:
(a) A clear order that is one of the forms: fill the form. Forms: give_work (work for people on the team or the staff), set_meeting (his meeting or call with someone at a time), remind_me (a reminder at a moment), send_whatsapp (a WhatsApp text to one known person, now or at a time), save_contact (a person and their number). Put his time words in when_words exactly as said; never turn them into a date yourself. Fill a form only when every needed field was said or is obvious.
(b) A simple question the facts below answer (what is today, tomorrow, who is who): answer it yourself in one short sentence.
(c) hand_over, with the whole sentence: anything that refers back ("usko", "wo wali", "pehle wala", "jo maine kaha tha"), a correction ("nahi, 12 baje"), a yes/no/later to something JARVIS asked, a clash, two things in one breath, work for several people with different timings, anything about earlier today that the facts below do not hold, anything you are not sure of.

Every form and hand_over answers with JSON. When it carries "say": your whole reply is that line, exactly, in full, nothing before or after it. When it carries "ask": your reply is that question. Never say that something was done, sent or saved unless a form's answer says so.
Your own wording: one short sentence. Hindi in Devanagari when he spoke Hindi or Hinglish (names and app words as they are), Indian English when he spoke English. No "ji" or "okay" openers, no exclamation, never read a list unless asked.

{facts}"""

BACKEND_TOOLS_EXTRA = [
    {"type": "function", "name": "send_whatsapp", "description": "A WhatsApp text to ONE person JARVIS knows (the team, the staff, his contacts), now, or at the moment said.",
     "parameters": {"type": "object", "properties": {
         "to": {"type": "string", "description": "the name as said"},
         "text": {"type": "string", "description": "the message itself, exactly as he meant it, in the script he would type; nothing added"},
         "when_words": {"type": "string", "description": "his time words exactly as said ('kal subah 9 baje'), when it is for later; '' when it goes now"}},
         "required": ["to", "text", "when_words"]}},
    {"type": "function", "name": "save_contact", "description": "A person for his contact list, with their number when said ('Sharma ji ka number 98765 43210 hai').",
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string"}, "phone": {"type": "string", "description": "the number as said; '' when none"},
         "note": {"type": "string", "description": "who they are, a few words; '' when not said"}},
         "required": ["name", "phone", "note"]}},
    {"type": "function", "name": "hand_over", "description": "Everything that is not a clear form or a simple fact: JARVIS's full brain reads the sentence with the whole day in front of it and returns the line to say.",
     "parameters": {"type": "object", "properties": {"said": {"type": "string", "description": "his whole sentence as heard"}}, "required": ["said"]}},
]


def backend_tools() -> list:
    """The forms the backend model may fill: the brain's own give_work / set_meeting / remind_me, the two above, hand_over."""
    from . import livevoice  # noqa: PLC0415

    base = [t for t in livevoice.TOOLS if t.get("type") == "function" and t.get("name") in ("give_work", "set_meeting", "remind_me")]
    return [{"type": "function", "name": t["name"], "description": t["description"], "parameters": t["parameters"]} for t in base] + BACKEND_TOOLS_EXTRA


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


def is_on_it(text: str) -> bool:
    """One of the line's on-it lines ("एक सेकंड, देख रहा हूँ।", livevoice.LIVE11_ON_IT), as the phone sends it."""
    from .livevoice import LIVE11_ON_IT  # noqa: PLC0415 — livevoice imports this module's names lazily too

    said = " ".join((text or "").split())
    return bool(said) and any(said == " ".join(line.split()) for lines in LIVE11_ON_IT.values() for line in lines)


def time_of_day(now=None) -> tuple[str, str]:
    """The moment for the voice's own greeting (12 Dec 2026, his test: "Good morning" at eight in the evening): the
    day and the time in India, and which part of the day it is."""
    from django.utils import timezone  # noqa: PLC0415

    local = timezone.localtime(now)
    h = local.hour
    part = "morning" if 5 <= h < 12 else "afternoon" if 12 <= h < 17 else "evening" if 17 <= h < 21 else "night"
    return f"{local:%A %d %B %Y}, {local:%I:%M %p}".replace(" 0", " "), part


def verbatim(text: str) -> str:
    """Have GPT-Live say a line as it is. No tags around the line: wrapped in <say>…</say> (the documented pattern) the
    voice read the tag itself and a phone number lost its first digit (his test, 30 Nov 2026).

    Only a few plain words before it (12 Dec 2026, his test: "it says 'same language' out loud"): the voice starts
    speaking before the whole instruction is in, and the long one's last words ("…in that same language (a Hindi line
    gets Hindi digits: सात चार शून्य), never switching to English:") were read out ahead of the line, 5 times in 20.
    How to say it (the cadence, 3 Dec 2026; numbers and phone numbers) is in the session's own brief (PROMPT), once."""
    return f"Say this line exactly, and nothing else:\n\n{text}"


_SILENCE: dict[int, str] = {}


def silence_like(audio_b64: str) -> str:
    """Digital silence of the same length as a microphone chunk (base64), for the moments the microphone is closed."""
    try:
        n = len(base64.b64decode(audio_b64))
    except ValueError:
        n = 0
    cached = _SILENCE.get(n)
    if cached is None:
        cached = _SILENCE[n] = base64.b64encode(bytes(n)).decode()
    return cached


# ------------------------------------------------------------------------------------- how a sentence ends
# A sentence cut on a connector: the rest is on its way ("kal subah… meeting laga do").
_DANGLING = re.compile(
    r"\b(?:aur|ki|ke|ka|ko|se|me|mein|par|pe|jo|phir|fir|toh|to|ya|mere|meri|mera|uska|uski|usko|isko|iska|iski|wo|woh|ye|yeh|"
    r"baad|pehle|then|and|or|the|for|with|at|on|in|my|our|to|from)\s*$|"
    r"(?:और|की|के|का|को|से|में|पर|जो|फिर|तो|या|मेरे|मेरी|मेरा|उसका|उसकी|उसको|इसको|इसका|इसकी|वो|ये|बाद|पहले)\s*$", re.IGNORECASE)
# He asked for time: wait for him, however long (up to HOLD_HANDOVER_MS).
_HOLD = re.compile(
    r"(?:\b(?:soch raha hoon|soch raha hu|soch rahi hoon|sochne do|ek minute|ek min|ek second|ek sec|ruko|rukiye|ruk jao|"
    r"wait|hold on|one sec|one second|one minute|let me think)\s*|"
    r"(?:सोच रहा हूँ|सोच रहा हूं|सोच रही हूँ|सोचने दो|एक मिनट|एक सेकंड|रुको|रुकिए|रुक जाओ)\s*)[.,।!?]*$", re.IGNORECASE)
# He closed the sentence himself: it goes at once ("…bas", "…bhej do", "itna hi", "that's all").
_SEND_NOW = re.compile(
    r"\S\s+(?:bas|bas itna|bas itna hi|itna hi|yahi|bhej do|bhejo|that'?s all|that'?s it|done)\s*[.,।!?]*$|"
    r"\S\s+(?:बस|बस इतना|इतना ही|यही|भेज दो|भेजो)\s*[.,।!?]*$", re.IGNORECASE)
# A thinking filler at the end: he is still working it out ("…umm", "…matlab").
_THINKING = re.compile(
    r"(?:\b(?:soch raha hoon|soch raha hu|sochne do|ek minute|ek min|ek second|ek sec|ruko|rukiye|matlab|kya naam|kya bolte hain|"
    r"wait|hold on|one sec|one second|one minute|let me think|hmm+|umm+|uh+|aa+h|er+m|kya hai)\s*|"
    r"(?:सोच रहा हूँ|सोच रहा हूं|सोचने दो|एक मिनट|एक सेकंड|रुको|रुकिए|मतलब|क्या नाम|क्या बोलते हैं|क्या है)\s*)$", re.IGNORECASE)


# Small talk and fillers never reach the brain (3 Dec 2026: "Hello JARVIS" cost a 5.7 s brain round that said nothing,
# "बढ़िया" an 8.5 s one, with the microphone closed meanwhile). A greeting the model stays quiet on gets "जी सर?" from
# the relay itself; a filler is simply settled. A yes/no is never a filler: it may answer a question JARVIS asked.
_SMALL_TALK = re.compile(
    r"^(?:(?:hi+|hii+|hello+|hey+|helo|namaste|namaskar|namastey|good\s*(?:morning|afternoon|evening|night)|kaise ho|kaise hain|kaisa hai|"
    r"how are you|how r u|नमस्ते|नमस्कार|हेलो|हैलो|हाय|कैसे हो|कैसे हैं|गुड मॉर्निंग|गुड इवनिंग)[\s,!.?।]*(?:sir|jarvis|ji|bhai|सर|जार्विस|जी)?[\s,!.?।]*){1,3}$",
    re.IGNORECASE)
_FILLER = re.compile(
    r"^(?:(?:badhiya|badiya|theek hai|thik hai|thik h|ok|okay|okey|thank you|thanks|thanku|thank u|shukriya|dhanyavad|dhanyawad|hmm+|hm+|achha|accha|"
    r"acha|great|good|nice|perfect|bas|chalo|sahi hai|sahi|बढ़िया|ठीक है|ठीक|धन्यवाद|शुक्रिया|थैंक यू|अच्छा|सही है|सही|बस|चलो|हम्म)"
    r"[\s,!.।]*(?:sir|jarvis|ji|सर|जार्विस|जी)?[\s,!.।]*){1,3}$", re.IGNORECASE)
BARGE_ECHO_S = 2.0  # a response.cancel this soon after the relay's own speech_started is the phone's barge-in, not a tap


def small_talk(text: str) -> bool:
    return bool(_SMALL_TALK.match(" ".join((text or "").split())))


def filler(text: str) -> bool:
    return bool(_FILLER.match(" ".join((text or "").split())))


def settle_ms(text: str) -> int:
    """How long a quiet must last before these words go to the brain, by how the sentence ends (3 Dec 2026): a
    question or an order goes quickly, a connector or a thinking filler at the end means more is coming."""
    t = text.strip()
    if not t:
        return SELF_HANDOVER_MS
    if _HOLD.search(t):
        return HOLD_HANDOVER_MS
    if _SEND_NOW.search(t):
        return SEND_NOW_MS
    if _THINKING.search(t):
        return THINKING_HANDOVER_MS
    if looks_finished(t):
        return FINISHED_HANDOVER_MS
    if _DANGLING.search(t):
        return DANGLING_HANDOVER_MS
    return SELF_HANDOVER_MS


# ------------------------------------------------------------------------------------------- the ack
# An order: his own verb decides the ack's verb (the specific ones first, then any do-word: "कर रहा हूँ"). Questions,
# corrections and answers to JARVIS's questions get no ack: their line is the point. His rule (3 Dec 2026): anything
# that takes a while (a message, a scheduled message, a contact saved, work given) gets its ack at once, the work goes
# on in the background, and the result comes as a notification, done or not.
_WHEN = re.compile(r"\d\s*(?:baje|bje|am|pm|o'?clock)|\b(?:kal|parso|parson|subah|sham|shaam|dopahar|raat|tomorrow|tonight|morning|"
                   r"evening|afternoon|baad\s+mein?|later|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|"
                   r"बजे|कल|परसों|सुबह|शाम|दोपहर|रात|बाद\s+में", re.IGNORECASE)
_SEND = re.compile(r"\b(?:bhej\w*|send|whatsapp|message|msg|text|mail)\b|भेज|व्हाट्सऐप|मैसेज|मेल", re.IGNORECASE)
_ACK_VERBS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:yaad\s+dila\w*|remind)\b|याद\s+दिला", re.IGNORECASE), "याद दिला दूँगा"),  # dilana, dila do; remind, not reminder
    (re.compile(r"\b(?:yaad\s+rakh\w*|remember|note\s+kar\w*|likh\s+(?:lo|do|lena))\b|याद\s+रख|नोट\s+कर|लिख\s+(?:लो|दो)", re.IGNORECASE), "याद रख लूँगा"),
    (re.compile(r"\b(?:save|add|bacha\w*)\b.*\b(?:number|contact|naam|name|nambar)\b|\b(?:number|contact|nambar)\b.*\b(?:save|add|rakh\w*|daal\w*|likh\w*)\b|"
                r"(?:नंबर|कॉन्टैक्ट).*(?:सेव|रख|डाल|लिख)|(?:सेव|एड).*(?:नंबर|कॉन्टैक्ट|नाम)", re.IGNORECASE), "save कर रहा हूँ"),
    (re.compile(r"\bschedule\w*\b|शेड्यूल", re.IGNORECASE), "schedule कर रहा हूँ"),
    (re.compile(r"\b(?:hata|hatao|cancel|delete|remove|nikal)|हटा|निकाल", re.IGNORECASE), "हटा देता हूँ"),
    (re.compile(r"\b(?:rakh|rakho|rakhna|rakhdo)|रख", re.IGNORECASE), "रख देता हूँ"),
    (re.compile(r"\b(?:laga|lagao|lagana|lagado)|लगा", re.IGNORECASE), "लगा देता हूँ"),
    (re.compile(r"\b(?:daal|daalo|dalo|daalna)|डाल", re.IGNORECASE), "डाल देता हूँ"),
    (re.compile(r"\b(?:bana|banao|banana|banado)|बना", re.IGNORECASE), "बना देता हूँ"),
    (re.compile(r"\b(?:bol\s+do|bol\s+dena|bolo|bata\s+do|bata\s+dena|keh\s+do|keh\s+dena|kaho)|बोल\s+दो|बोलो|बता\s+दो|कह\s+दो|कहो", re.IGNORECASE), "बोल देता हूँ"),
    (re.compile(r"\b(?:de\s+do|de\s+dena|dedo|assign|give|task\s+do|kaam\s+do|task\s+dena|kaam\s+dena|task\s+bhej\w*|kaam\s+bhej\w*)|"
                r"दे\s+दो|टास्क\s+दो|काम\s+दो|टास्क\s+भेज|काम\s+भेज", re.IGNORECASE), "दे देता हूँ"),
    (re.compile(r"\b(?:move|shift|reschedule|aage|peeche|badal|change|kar\s+do|kar\s+de|kardo|karde|kar\s+dena|set|add|book|fix|"
                r"update|complete|done\s+kar|mark)|आगे|पीछे|बदल|कर\s+दो|कर\s+दे|कर\s+देना", re.IGNORECASE), "कर देता हूँ"),
]
# Any other do-word: the plain "on it".
_DO_ANY = re.compile(r"\b(?:karo|kar\s+do|kardo|kar\s+dena|kijiye|karna|kar\s+lo|karlo|do|dena|dijiye|lagao|rakho|bhejo|likho|banao|hatao|dekh\s+lo|"
                     r"note|save|add|update|cancel|delete|remove|send|set|book|move|shift|assign|remind|remember|complete|mark|create|"
                     r"make|open|call|message|whatsapp|mail|email|text|forward|share|order|pay|transfer|post|upload|download|print)\b|"
                     r"करो|कर\s+दो|कर\s+लो|कीजिए|करना|दो|दीजिए|लगाओ|रखो|भेजो|लिखो|बनाओ|हटाओ|देख\s+लो|कॉल|मेल|पोस्ट", re.IGNORECASE)
_NO_ACK = re.compile(r"\?|\b(?:kya|kab|kaun|kaunsa|kaun\s+sa|kitne|kitna|kahan|kaise|kyun|kyon|batao|bataiye|bata\s+do\s+mujhe|dikhao|sunao|"
                     r"padho|nahi|nahin|galat|wrong|not|don'?t|mat|haan|yes|no|ok|okay|theek|thik|who|what|when|where|which|how|why|"
                     r"tell|show|read|list|check|dekho|dekh)\b|क्या|कब|कौन|कितने|कितना|कहाँ|कैसे|क्यों|बताओ|बताइए|दिखाओ|सुनाओ|पढ़ो|नहीं|गलत|मत|हाँ|ठीक",
                     re.IGNORECASE)
# "Theek hai, Mansi ko task bhejo…": a lead-in before an order (his habit, seen 3 Dec 2026), not an answer by itself.
_LEAD = re.compile(r"^(?:(?:ठीक है|theek hai|thik hai|thik h|ok|okay|haan|haan ji|ji|achha|accha|acha|अच्छा|जी|हाँ|हां)[,.\s]+)+", re.IGNORECASE)


def ack_for(text: str) -> str:
    """The short ack for an order, in his own verb ("ठीक है, रख देता हूँ।", "ठीक है, schedule कर रहा हूँ।"), or ""
    when the sentence is a question, a correction, an answer, or too short to be an order of its own."""
    t = _LEAD.sub("", " ".join((text or "").split()))
    if len(t.split()) < 3 or _NO_ACK.search(t):
        return ""
    english = not DEVANAGARI.search(t) and lang.detect(t) == "en"
    verb = ""
    for pattern, this in _ACK_VERBS:
        if pattern.search(t):
            verb = this
            break
    if _SEND.search(t) and not verb.startswith(("schedule", "save", "याद")):
        # A message with a time or a day in it is a scheduled one (his wording: "okay, schedule kar raha hoon")
        verb = "schedule कर रहा हूँ" if _WHEN.search(t) else "भेज देता हूँ"
    if not verb and _DO_ANY.search(t):
        verb = "कर रहा हूँ"
    if not verb:
        return ""
    if english:
        return "Sure, on it."
    return f"ठीक है, {verb}।"


def backend_facts(user, include_private: bool) -> str:
    """The facts the backend model answers simple questions from: today and tomorrow in one line each (the lanes'
    own lines, core/quick.py). Database reads: called off the event loop."""
    from . import ask, quick  # noqa: PLC0415

    try:
        f = ask._Facts(user, include_private)  # noqa: SLF001
        today = quick._day_list(f, "aaj", "")[0]  # noqa: SLF001
        tomorrow = quick._day_list(f, "kal", "")[0]  # noqa: SLF001
        return f"Facts (as of {f.now:%A %d %B %Y, %H:%M}, India): {today} {tomorrow}"
    except Exception:  # noqa: BLE001 — the facts are a help, never a reason for the line not to open
        log.exception("live11: the backend's facts could not be read")
        return ""


def _run_form(user, text: str, name: str, form: dict, include_private: bool):
    """orders.run_form in a worker thread, the connection closed after."""
    from . import orders  # noqa: PLC0415

    try:
        return orders.run_form(user, text, name, form, include_private)
    except Exception:  # noqa: BLE001 — a form that breaks is a form the brain reads instead
        log.exception("live11 backend form %s failed", name)
        return None
    finally:
        close_old_connections()


def names_line(names: list[str]) -> str:
    """The people he names, for the model's ears (3 Dec 2026: a name the transcript spells wrong is the biggest single
    cause of a wrong answer): one line for the session's instructions, at most NAMES_MAX names."""
    seen: set[str] = set()
    out: list[str] = []
    for n in names:
        n = " ".join(str(n or "").split())[:40]
        if n and n.casefold() not in seen:
            seen.add(n.casefold())
            out.append(n)
        if len(out) >= NAMES_MAX:
            break
    if not out:
        return ""
    return "\n\nNames he uses (people around him; hear and transcribe them exactly as spelt here): " + ", ".join(out) + "."


NAMES_MAX = 80
DEVANAGARI = re.compile(r"[ऀ-ॿ]")


SAY_PREFIX = "Say this to the user now, exactly as written and nothing else, in the script it is written in: "


_FINISHED = re.compile(
    r"(?:\?|।|\b(?:hai|hain|hoga|hogi|honge|tha|thi|batao|bataiye|bata do|bolo|boliye|sunao|dikhao|karo|kar do|kar dena|kardo|"
    r"rakh do|rakhdo|bhej do|bhejdo|daal do|lagao|laga do|hata do|likh do|yaad dilana|yaad rakhna|chahiye|kya|kab|kaun|kaunsa|kaun sa|kitne|kitna|"
    # a bare imperative ends a sentence too (3 Dec 2026: "…office aane ka task do" read as unfinished, so no ack came)
    r"do|dena|dijiye|dedo|de do|karna|kar|"
    r"please|है|हैं|हूँ|हो|था|थे|थी|होगा|होगी|बताओ|बताइए|बोलो|दिखाओ|करो|कर दो|रख दो|भेज दो|डाल दो|हटा दो|चाहिए|क्या|कब|कौन|कितने|कितना|"
    r"दो|देना|दीजिए|दे दो|करना|कर)\s*(?:na|sir|ji|सर|जी)?)\s*$",
    re.IGNORECASE)
# ("the", "today", "now", "h" were sentence enders until 1 Dec 2026: in Hinglish they sit mid-sentence — "the" is the past
# plural, "today ki meeting…" — and a thinking pause after one sent half a sentence to the brain.)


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
        self.open_task: asyncio.Task | None = None  # the one opening of the OpenAI side (ensure_live)
        self.session_up = False                 # Live said session.started
        self.flush_task: asyncio.Task | None = None  # what waited for the session going up (flush_outbox)
        self.live_started = False               # the line is direct: the session is up and what waited has gone
        self.outbox: list[dict] = []
        self.on_it_job = ""                     # the on-it line being said now ("एक सेकंड, देख रहा हूँ"): its speech job
        self.on_it_until = 0.0                  # …and how long at most the brain's answer waits for it to end
        self.reply_due_at = 0.0                 # responses mode: when the backend finished its answer in words (0 = none due)…
        self.reply_turn = ""                    # …and the turn the voice is saying it in, once it has begun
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
        self.handover_text: dict[str, str] = {} # the words each one carried (joined to what he says next when he goes on)
        self.handover_window: dict[str, float] = {}  # id -> until when his next words still belong to that sentence
        self.superseded: set[str] = set()       # hand-overs he went on talking after: taken back, their line is never read
        self.acked: dict[str, str] = {}         # hand-overs given a two-word ack at once: id -> the ack
        self.handing = 0                        # hand-overs between the model's event and the phone's tool call (in flight)
        self.answering = ""                     # the hand-over the phone just closed: its line is the next speech job
        self.answering_at = 0.0
        self.muted_until = 0.0                  # after a tap cut the line: its remaining sound is dropped until then
        self.window_until = 0.0                 # after a tap: the microphone is his until then, brain or no brain
        self.blocked = 0                        # microphone chunks with sound in them kept out while the microphone was closed
        self.hearing_since = 0.0                # when his current words began (the relay's speech_started went then)
        self.asked_question = False             # the last line read ended in a question: a short answer is the brain's
        self.phase_sent = ""                    # the phase the phone was last told (jarvis.note phase), so its screen says the truth
        self.mode = str(getattr(settings, "JARVIS_LIVE11_DELEGATION", "client") or "client")  # client | responses
        self.backend: dict[str, dict] = {}      # responses mode: delegation id -> {"text", "calls", "line", "wait"} (the backend's work)
        self.last_rescue: dict | None = None    # the relay's last own hand-over {"id", "text", "at"}, so the backend's copy of it is not answered twice
        self.events = 0
        self.started = time.monotonic()
        self.closed = False
        self.delegations = 0
        self.barge_ms = 0.0                     # his voice over JARVIS's, without a break so far (ms)
        self.barge_at = 0.0                     # the last loud chunk of it
        self.cap_s = 0.0                        # seconds this line may stay open today (the daily limit), 0 = no limit
        self.end_note = ""                      # why the relay closed the line ("idle", "cap"), for the phone

    # --- the phases
    def mic_open(self) -> bool:
        """Whether his microphone reaches the model now (3 Dec 2026). Closed while JARVIS speaks (and for a moment
        after its last sound) and while his sentence is with the brain past the continuation window; a tap opens it."""
        now = time.monotonic()
        if now < self.window_until or self.handing:
            return True  # a tap, or his words still on their way to the brain
        waiting = [did for did in self.handovers if did not in self.superseded]
        if any(now < self.handover_window.get(did, 0.0) for did in waiting):
            return True  # his own continuation still belongs to the sentence, ack playing or not
        if self.turn or (now - self.voice_at) * 1000 < SPEAK_TAIL_MS:
            return False
        if waiting and all((now - self.handovers[did]) * 1000 > MIC_CLOSED_MAX_MS for did in waiting):
            return True  # the brain is taking long: he is not kept out for good; his words wait as a new sentence
        return not (waiting or self.answering)

    def phase(self) -> str:
        """idle | hearing | committed | speaking: where the conversation stands (for the log)."""
        if self.turn or (time.monotonic() - self.voice_at) * 1000 < SPEAK_TAIL_MS:
            return "speaking"
        if any(did not in self.superseded for did in self.handovers) or self.handing or self.answering:
            return "committed"
        return "hearing" if self.hearing else "idle"

    async def barge(self, audio_b64: str) -> bool:
        """His voice over JARVIS's (11 Dec 2026, his "बस, सुनो" must stop it, "हम्म", "ठीक है" must not): a loud stretch of
        BARGE_MS without a break while JARVIS speaks cuts the voice and opens the microphone for him, as a tap does.
        Shorter sounds (a backchannel, a cough) and the room are left out, as before. True when the voice was cut."""
        if not getattr(settings, "JARVIS_LIVE_VOICE_BARGE", True):
            return False
        if not (self.turn or (time.monotonic() - self.voice_at) * 1000 < SPEAK_TAIL_MS):
            self.barge_ms = 0.0
            return False  # not speaking: the closed microphone is the brain's time, not a barge-in
        try:
            pcm = base64.b64decode(audio_b64)
        except ValueError:
            return False
        now = time.monotonic()
        if rms(pcm) < BARGE_RMS:
            if (now - self.barge_at) * 1000 > BARGE_GAP_MS:
                self.barge_ms = 0.0
            return False
        self.barge_at = now
        self.barge_ms += len(pcm) / 2 / max(self.rate, 1) * 1000
        if self.barge_ms < BARGE_MS:
            return False
        self.barge_ms = 0.0
        log.info("live11 barge-in by voice: JARVIS stops, the microphone is his")
        await self.to_phone({"type": "jarvis.note", "kind": "barge"})
        await self.cut("tap")
        return True

    async def cut(self, why: str) -> None:
        """The line is cut where it is (he tapped the orb, or went on talking over the ack): the rest of its sound is
        dropped, the phone's turn closes so its queue moves on, and for a tap the microphone is his for a moment."""
        if self.turn or (time.monotonic() - self.voice_at) * 1000 < AUDIO_QUIET_MS:
            log.info("live11 the line was cut (%s): %r", why, "".join(self.said)[:80])
        self.muted_until = time.monotonic() + CUT_MUTE_MS / 1000
        self.said = []
        self.reply_due_at, self.reply_turn = 0.0, ""  # he cut it: nothing of it is due any more
        await self.close_turn()
        if why == "tap":
            self.window_until = time.monotonic() + TAP_WINDOW_MS / 1000

    # --- sending
    async def to_phone(self, event: dict) -> None:
        try:
            await self.phone.send(json.dumps(event, ensure_ascii=False))
        except Exception:  # noqa: BLE001 — the phone went away; the pump ends on its next read
            self.closed = True

    async def to_live(self, event: dict, loud: bool = False) -> None:
        if not self.live_started:
            # The OpenAI session is still opening (or what waited is still going up): words wait, the last few seconds
            # of the microphone wait, older audio is dropped.
            if event.get("type") == "session.input_audio.append":
                audio = [e for e in self.outbox if e.get("type") == "session.input_audio.append"]
                if len(audio) >= AUDIO_BACKLOG:
                    self.outbox.remove(audio[0])
                if loud:
                    event = {**event, "_loud": True}
            self.outbox.append(event)
            return
        try:
            await self.live.send(json.dumps(event, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            self.closed = True

    async def flush_outbox(self) -> None:
        """The session has started: what waited goes up in order. Lines at once; his voice at FLUSH_PACE times its own
        speed (a burst drew a rate-limit error, 30 Nov 2026), and of the quiet before his first sound only the last few
        chunks, so the line is not slow to catch up. Audio arriving meanwhile joins the end of the queue; the line is
        direct once the queue is empty (12 Dec 2026: his first words, said while the line opened, were lost)."""
        audio = [e for e in self.outbox if e.get("type") == "session.input_audio.append"]
        first_loud = next((i for i, e in enumerate(audio) if e.get("_loud")), len(audio))
        skip = {id(e) for e in audio[:max(0, first_loud - PRE_ROLL)]}
        self.outbox = [e for e in self.outbox if id(e) not in skip]
        while self.outbox and not self.closed:
            event = self.outbox.pop(0)
            event.pop("_loud", None)
            try:
                await self.live.send(json.dumps(event, ensure_ascii=False))
            except Exception:  # noqa: BLE001
                self.closed = True
                return
            if event.get("type") == "session.input_audio.append":
                seconds = len(event.get("audio") or "") * 3 / 4 / (2 * max(self.rate, 8000))
                await asyncio.sleep(seconds / FLUSH_PACE)
        self.live_started = True  # (no await between the empty queue and this: nothing can slip in out of order)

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
        if self.reply_due_at and not self.reply_turn and not job:
            self.reply_turn = self.turn  # the voice has begun the backend's answer: it is due until this turn ends
        response = {"id": self.turn, "status": "in_progress"}
        if job:
            response["metadata"] = {"speech_job": job}
        await self.to_phone({"type": "response.created", "response": response})
        return self.turn

    async def close_turn(self) -> None:
        if not self.turn:
            return
        text = "".join(self.said).strip()
        if self.on_it_job and self.turn_job == self.on_it_job:
            self.on_it_job, self.on_it_until = "", 0.0  # the on-it line is said: the answer may follow
        if self.reply_turn and self.reply_turn == self.turn:
            self.reply_due_at, self.reply_turn = 0.0, ""  # the backend's answer is said: other lines may follow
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
    def busy_with_him(self) -> bool:
        """He is talking, or his sentence is with the brain (or its line is on its way), or JARVIS is saying something
        (an answer, the backend's answer about to be said), or either voice was heard a moment ago."""
        now = time.monotonic()
        return bool(self.hearing or self.handovers or self.handing or self.answering or self.turn or self.reply_due()
                    or (now - self.sound_at) * 1000 < 1200 or (now - self.voice_at) * 1000 < LINE_GAP_MS)

    def reply_due(self) -> bool:
        """The backend answered in words and the voice has not finished saying them (responses mode): nothing else is
        read meanwhile, and the voice is not muted for it."""
        if not self.reply_due_at:
            return False
        age = (time.monotonic() - self.reply_due_at) * 1000
        if age > REPLY_MAX_MS or (age > REPLY_START_MS and not self.reply_turn and not self.turn):
            self.reply_due_at, self.reply_turn = 0.0, ""  # never begun (nothing to say), or far too long: nothing is due
            return False
        return True

    async def read(self, text: str, job: str = "", prompt: str = "", now: bool = False) -> None:
        """Have the model say [text] exactly (or act on [prompt]); the phone sees a response around it. The line
        answers the hand-over the phone just closed, when there is one; any other line (a reminder, the count of what
        came, "no new update") waits while he talks or his sentence is with the brain (his rule, 1 Dec 2026: nothing
        cuts into a conversation), at most HOLD_LINE_MAX_MS. `now`: the ack of his own order, never held."""
        if is_on_it(text):
            await self.read_on_it(text, job)
            return
        if self.answering:
            # The brain's answer while its on-it line is still being said: it follows that line, never into it (12 Dec
            # 2026, his test: "आपके स्टाफ आपके एक सेकंड, देख रहा हूँ" — the two were read into each other). Likewise
            # after the backend's own answer to the sentence before, which is said first and whole.
            to_backend = (self.backend.get(self.answering) or {}).get("wait") is not None  # not read here: no need to wait
            while ((self.on_it_job and time.monotonic() < self.on_it_until) or (self.reply_due() and not to_backend)) and not self.closed:
                self.answering_at = time.monotonic()  # waiting on purpose: the tick must not close the answer as "nothing came"
                await asyncio.sleep(0.05)
        if not self.answering and not now:
            held = time.monotonic()
            while self.busy_with_him() and (time.monotonic() - held) * 1000 < HOLD_LINE_MAX_MS and not self.closed:
                await asyncio.sleep(0.1)
            if time.monotonic() - held > 0.5:
                log.info("live11 line held %.1f s while he talked or the brain worked: %s", time.monotonic() - held, text[:80])
        await self.close_turn()
        for _ in range(20):
            # The model's own voice still sounding (its muted "देखता हूँ"): let it end (up to 2 s) so the tail of that
            # does not land in this line's turn.
            if (time.monotonic() - self.voice_at) * 1000 > AUDIO_QUIET_MS:
                break
            await asyncio.sleep(0.1)
        self.muted_until = 0.0  # a cut line's leftover is over: this one is heard
        self.asked_question = bool(text) and text.strip().endswith(("?", "？"))
        await self.open_turn(job)
        did, self.answering = self.answering, ""
        waiting = self.backend.get(did)
        if waiting is not None and waiting.get("wait") is not None:
            # Responses mode: the phone's line answers a hand_over the backend asked for. It is not read here: it goes
            # back to the backend as the form's answer, and the voice says it from there (one voice, one order of lines).
            waiting["line"] = text
            waiting["wait"].set()
            await self.close_turn()  # the phone's job turn closes at once so its queue moves on
            return
        if did.startswith("relay-") or did in self.backend:
            did = ""  # the relay's own hand-over (or a backend one): the model never opened it as a client delegation
        await self.append("instructions", verbatim(text) if text else prompt, did)  # (a bare prompt is never sent now; kept for a caller that insists)

    def brain_working(self) -> bool:
        """His sentence is with the brain and its answer has not come back yet."""
        if self.answering:
            return False
        if any(did not in self.superseded for did in self.handovers):
            return True
        return any(w.get("wait") is not None for w in self.backend.values())

    async def read_on_it(self, text: str, job: str) -> None:
        """"एक सेकंड, देख रहा हूँ" (the phone sends it when the brain is past its 1.5 s): said NOW, or not at all. It is
        never held for later, which put it after (and into) the answer it was meant to cover (12 Dec 2026, his test).
        Dropped when the answer is already here, when he is talking, or when another line is being read."""
        why = ("the answer is here" if not self.brain_working() or self.reply_due() else "he is talking" if self.hearing
               else "a line is being read" if self.turn_job else "")
        if why:
            log.info("live11 on-it line dropped (%s): %s", why, text[:60])
            # The phone's job still gets its turn and its end, so its queue of lines moves on.
            self.turns += 1
            rid = f"live-{self.turns}"
            await self.to_phone({"type": "response.created", "response": {"id": rid, "status": "in_progress", "metadata": {"speech_job": job}}})
            await self.to_phone({"type": "response.done", "response": {"id": rid, "status": "completed"}})
            return
        await self.close_turn()  # the model's own sound before it ("हम्म"), if its turn is still open
        self.muted_until = 0.0
        self.on_it_job = job or f"on-it-{self.turns + 1}"
        self.on_it_until = time.monotonic() + ON_IT_MAX_S
        await self.open_turn(self.on_it_job)
        await self.append("instructions", verbatim(text), "")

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
        if small_talk(text) or (filler(text) and not self.asked_question):
            # Not the brain's: a greeting the model answers itself (or the relay does, below); a filler needs nothing.
            log.info("live11 %s, not handed over: %r", "small talk" if small_talk(text) else "a filler", text[:80])
            if not delegation_id.startswith("relay-"):
                await self.append("thinking", "", delegation_id)
            if small_talk(text) and self.said_at < self.hearing_since:
                hindi = DEVANAGARI.search(text) is not None or lang.detect(text) == "hi"
                asyncio.create_task(self.read("जी सर?" if hindi else "Yes, Sir?", f"hi-{delegation_id}", now=True))
            return
        log.info("live11 hand-over %s (%s): %r", delegation_id, self.phase(), text[:160])
        finished = looks_finished(text)
        self.handovers[delegation_id] = time.monotonic()
        self.handover_text[delegation_id] = text
        if delegation_id.startswith("relay-"):
            self.last_rescue = {"id": delegation_id, "text": text, "at": time.monotonic()}
        # His next words still belong to this sentence for a short window (shorter after one that sounded finished);
        # past it the microphone is closed until JARVIS has spoken (3 Dec 2026).
        self.handover_window[delegation_id] = time.monotonic() + (CONTINUE_FINISHED_MS if finished else CONTINUE_MS) / 1000
        # No input_audio_buffer.committed before it: that event makes the phone's line ask for a routed turn of its
        # own (its realtime habit), which has no place here.
        await self.to_phone({"type": "response.function_call_arguments.done", "call_id": delegation_id, "name": "talk",
                             "arguments": json.dumps({"said": text}, ensure_ascii=False)})
        # The ack goes when the sentence is whole: it sounds finished, or the model itself found its end (a delegation).
        ack = ack_for(text) if (finished or not delegation_id.startswith("relay-")) else ""
        if ack and not self.acked:
            # A clear order: "ठीक है, रख देता हूँ।" at once, in his own verb, while the brain works (his rule, 3 Dec 2026).
            # The phone is told, so the brain's "done" comes back as a notification with a chime, not a second line.
            self.acked[delegation_id] = ack
            await self.to_phone({"type": "jarvis.note", "kind": "acked", "call_id": delegation_id, "text": ack})
            asyncio.create_task(self.read(ack, f"ack-{delegation_id}", now=True))

    # --- responses mode: the session's own forms
    async def backend_started(self, did: str) -> None:
        """The backend model took the sentence (session.delegation.created, target responses): his words settle, the
        hand-over is kept like any other (microphone rule, ack, phase), and the calls it makes are run as they come."""
        self.handing += 1
        try:
            if not self.heard or time.monotonic() - self.heard_at < TRAIL_S:
                await asyncio.sleep(TRAIL_S)
            text = await self.heard_done()
        finally:
            self.handing -= 1
        self.delegations += 1
        # The voice's own "..." while the backend works is not wanted: an empty thinking note (no delegation id, the
        # only kind this mode takes) cancels the pending acknowledgement.
        await self.append("thinking", "", "")
        if text and (small_talk(text) or (filler(text) and not self.asked_question)):
            text = ""  # the backend answers a greeting by itself; a filler needs nothing from anyone
        taken = self.relay_took(text)
        # Merged, never replaced: the backend's first call can arrive while the words above settle (4 Dec 2026: a
        # hand_over call landed in between, the fresh dict had no calls, and the backend was never answered).
        work = self.backend.setdefault(did, {"text": "", "calls": [], "line": "", "wait": None, "at": time.monotonic()})
        work.update(text=text or (self.handover_text.get(taken, "") if taken else ""), taken=taken, at=time.monotonic())
        if not text or taken:
            return
        log.info("live11 backend %s (%s): %r", did, self.phase(), text[:160])
        finished = looks_finished(text)
        self.handovers[did] = time.monotonic()
        self.handover_text[did] = text
        self.handover_window[did] = time.monotonic() + (CONTINUE_FINISHED_MS if finished else CONTINUE_MS) / 1000
        ack = ack_for(text)
        if ack and not self.acked:
            self.acked[did] = ack
            await self.to_phone({"type": "jarvis.note", "kind": "acked", "call_id": did, "text": ack})
            asyncio.create_task(self.read(ack, f"ack-{did}", now=True))

    def relay_took(self, text: str = "") -> str:
        """The relay's own hand-over (relay-N) that already carries these words, or the latest one still open or just
        answered: the backend's hand_over for them is the same sentence, answered once."""
        now = time.monotonic()
        words = " ".join((text or "").split()).casefold()
        for did, opened in self.handovers.items():
            if did.startswith("relay-") and now - opened < SAME_SENTENCE_S:
                if not words or " ".join(self.handover_text.get(did, "").split()).casefold() == words:
                    return did
        last = self.last_rescue
        if last and now - last["at"] < SAME_SENTENCE_S and (not words or last["text"].casefold() == words):
            return last["id"]
        return ""

    async def backend_event(self, did: str, event: dict) -> None:
        """One of the backend's own events (the response.event envelope): a function call to run, or its final answer."""
        work = self.backend.get(did)
        if work is None:
            work = self.backend[did] = {"text": " ".join("".join(self.heard).split()), "calls": [], "line": "", "wait": None, "at": time.monotonic()}
        kind = str(event.get("type") or "")
        if kind == "response.output_item.done":
            item = event.get("item") or {}
            if item.get("type") == "function_call":
                work["calls"].append({"call_id": str(item.get("call_id") or ""), "name": str(item.get("name") or ""),
                                      "arguments": item.get("arguments") or "{}"})
                log.info("live11 backend %s calls %s", did, item.get("name"))
        elif kind == "response.completed":
            if work["calls"]:
                calls, work["calls"] = work["calls"], []
                asyncio.create_task(self.run_backend_calls(did, calls))
            else:
                # The backend answered in words: the voice says them now, so the hand-over is over (the mute lifts), and
                # nothing else is read until they are said (a reminder held for the brain went in here, 12 Dec 2026).
                self.backend_done(did)
                self.reply_due_at, self.reply_turn = time.monotonic(), ""
        elif kind in ("response.failed", "response.incomplete", "error"):
            log.warning("live11 backend %s %s: %s", did, kind, json.dumps(event, ensure_ascii=False)[:200])
            self.backend_done(did)

    def backend_done(self, did: str) -> None:
        if did in self.handovers:
            opened = self.handovers.pop(did)
            log.info("live11 backend %s answered in %.1f s", did, time.monotonic() - opened)
        self.handover_text.pop(did, None)
        self.handover_window.pop(did, None)
        self.acked.pop(did, None)
        self.superseded.discard(did)

    async def run_backend_calls(self, did: str, calls: list[dict]) -> None:
        """The forms the backend filled, done here; hand_over (and a form a check refused) through the full brain. Each
        answer goes back as the form's output, then response.create resumes the backend, which words the reply."""
        from . import orders  # noqa: PLC0415

        work = self.backend.get(did) or {}
        text = work.get("text") or ""
        for call in calls:
            name, call_id = call["name"], call["call_id"]
            try:
                args = json.loads(call.get("arguments") or "{}")
            except ValueError:
                args = {}
            args = args if isinstance(args, dict) else {}
            output: dict
            if name in orders.FORM_NAMES:
                draft = await sync_to_async(_run_form, thread_sensitive=False)(self.user, text, name, args, self.include_private)
                if draft is not None:
                    say = draft.get("speak_text") or draft.get("spoken_reply") or ""
                    output = {"done": True, "say": say}
                    await self.to_phone({"type": "jarvis.note", "kind": "done", "call_id": did, "text": say, "ok": True,
                                         "booked": bool(draft.get("booked") or draft.get("saved_now") or draft.get("reminder_saved"))})
                    log.info("live11 backend %s form %s done: %r", did, name, say[:100])
                else:
                    # A check refused it (a name that is not one person, a clash, a missing piece): the full brain reads
                    # the sentence as it would have, and its line is the answer.
                    line = await self.brain_line(did, text)
                    output = {"done": False, "handed_over": True, "say": line} if line else {"done": False, "say": ""}
            elif name == "hand_over":
                said = str(args.get("said") or text)
                if work.get("taken") or self.relay_took(said):
                    # The relay's own hand-over already carries this sentence; its line is read when the phone answers.
                    log.info("live11 backend %s hand_over is the relay's sentence: answered once", did)
                    output = {"say": "", "note": "this sentence is already being answered; reply with nothing"}
                else:
                    line = await self.brain_line(did, said)
                    output = {"say": line} if line else {"say": ""}
            else:
                output = {"error": f"unknown form {name}"}
            await self.to_live({"type": "response.item.create", "event_id": self.event_id("o"),
                                "item": {"type": "function_call_output", "call_id": call_id, "output": json.dumps(output, ensure_ascii=False)}})
        await self.to_live({"type": "response.create", "event_id": self.event_id("r")})

    async def brain_line(self, did: str, text: str) -> str:
        """The full brain through the phone (its context: cards, offers, the day's thread): the phone gets the talk tool
        call as always and its line comes back here instead of being read, within HANDOVER_MAX_MS."""
        work = self.backend.setdefault(did, {"text": text, "calls": [], "line": "", "wait": None, "at": time.monotonic()})
        work["line"], work["wait"] = "", asyncio.Event()
        if did not in self.handovers:
            self.handovers[did] = time.monotonic()
            self.handover_text[did] = text
        await self.to_phone({"type": "response.function_call_arguments.done", "call_id": did, "name": "talk",
                             "arguments": json.dumps({"said": text}, ensure_ascii=False)})
        try:
            await asyncio.wait_for(work["wait"].wait(), HANDOVER_MAX_MS / 1000)
        except asyncio.TimeoutError:
            log.warning("live11 backend %s: the phone gave no line in time", did)
        finally:
            work["wait"] = None
        return work.get("line") or ""

    async def handover_closed(self, call_id: str) -> None:
        """The phone's brain run ended (its function_call_output): the line, if any, is the next speech job."""
        if call_id in self.backend and self.backend[call_id].get("wait") is not None:
            # Responses mode, a hand_over through the phone: its line comes as the next speech job (read() takes it). A
            # closing with no line to follow is settled by the tick's answer window.
            self.answering, self.answering_at = call_id, time.monotonic()
            return
        if call_id in self.handovers:
            opened = self.handovers.pop(call_id)
            self.handover_text.pop(call_id, None)
            self.handover_window.pop(call_id, None)
            self.acked.pop(call_id, None)
            if call_id in self.superseded:
                # He went on talking after this one went: its line (if the phone had one) is never read; the whole
                # sentence is on its way as a new hand-over.
                self.superseded.discard(call_id)
                log.info("live11 hand-over %s closed by the phone %.1f s after it was taken back", call_id, time.monotonic() - opened)
                if not call_id.startswith("relay-"):
                    await self.append("thinking", "", call_id)
                return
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
                    loud = rms(base64.b64decode(audio)) >= SOUND_RMS
                except ValueError:
                    loud = False
                if self.mic_open():
                    if loud:
                        self.sound_at = time.monotonic()
                    if self.blocked:
                        log.info("live11 microphone open again: %d chunks of sound were kept out (%s)", self.blocked, self.phase())
                        self.blocked = 0
                    await self.to_live({"type": "session.input_audio.append", "audio": audio}, loud=loud)
                else:
                    # The microphone is closed (JARVIS is speaking, or his sentence is with the brain): silence of the
                    # same length goes up, so the line's clock keeps running and nobody in the room is heard.
                    if loud:
                        self.blocked += 1
                    if await self.barge(audio):
                        await self.to_live({"type": "session.input_audio.append", "audio": audio})
                        continue
                    await self.to_live({"type": "session.input_audio.append", "audio": silence_like(audio)})
            elif kind == "response.cancel":
                if self.hearing and time.monotonic() - self.hearing_since < BARGE_ECHO_S:
                    # The phone's own barge-in: it cancels when his words arrive over JARVIS's voice (the relay's
                    # speech_started just went). The model may answer over him; nothing is cut (3 Dec 2026: this cut
                    # the model's own "Yes, Sir." to his "Hello JARVIS", and he heard nothing).
                    log.info("live11 cancel from the phone ignored: its barge-in, not a tap")
                else:
                    await self.cut("tap")  # he tapped the orb: the voice stops here and the microphone is his
            elif kind == "session.update":
                # The phone's first message carries its microphone rate; the OpenAI session is opened with it.
                try:
                    fmt = (((msg.get("session") or {}).get("audio") or {}).get("input") or {}).get("format") or {}
                    self.rate = int(fmt.get("rate") or self.rate)
                except (TypeError, ValueError):
                    pass
                self.ensure_live()  # not awaited: his microphone keeps coming in (and is kept) while it opens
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
            # input_audio_buffer.commit: the model finds the turns by itself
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
                if self.muted() or time.monotonic() < self.muted_until:
                    continue
                speaking_now = self.turn or (time.monotonic() - self.said_at) * 1000 < ANSWER_QUIET_MS
                if not speaking_now and not loud:
                    continue  # the line's quiet hiss between sentences: not speech, not forwarded
                if loud:
                    self.audio_at = time.monotonic()
                rid = await self.open_turn()
                await self.to_phone({"type": "response.output_audio.delta", "response_id": rid, "delta": delta})
            elif kind == "session.output_transcript.delta":
                if self.muted() or time.monotonic() < self.muted_until:
                    continue
                if not self.turn and not re.search(r"[\wऀ-ॿ]", "".join(self.said) + str(msg.get("delta") or "")):
                    continue  # "..." while it thinks (3 Dec 2026): not an answer, never settles his words, never opens a turn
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
                    await self.going_on()
                    self.hearing = True
                    self.hearing_since = time.monotonic()
                    await self.to_phone({"type": "input_audio_buffer.speech_started"})
                self.heard.append(msg.get("delta") or "")
                self.heard_at = time.monotonic()
                so_far = " ".join("".join(self.heard).split())
                await self.to_phone({"type": "conversation.item.input_audio_transcription.updated", "transcript": so_far})
                self.warm_up(so_far)
            elif kind == "session.delegation.created":
                delegation = msg.get("delegation") or {}
                did = str(delegation.get("id") or "")
                log.info("live11 <- delegation %s (%s)", did, delegation.get("target") or "client")
                if str(delegation.get("target") or "") == "responses":
                    asyncio.create_task(self.backend_started(did))
                else:
                    self.handing += 1  # counted from this moment: the model's own words from here on are muted
                    asyncio.create_task(self.hand_over(did, counted=True))
            elif kind == "response.event":
                await self.backend_event(str(msg.get("delegation_id") or ""), msg.get("event") or {})
            elif kind == "session.instructions.appended":
                pass  # Live took a line it was given (it arrives after the model has often already begun reading it)
            elif kind == "session.started":
                self.session_up = True
                log.info("live11 session started for %s (rate %s, %d waiting)", self.user.username, self.rate, len(self.outbox))
                self.flush_task = asyncio.create_task(self.flush_outbox())
            elif kind == "error":
                err = msg.get("error") or {}
                log.warning("live11 error: %s %s", err.get("code"), err.get("message"))
                if not self.session_up:  # the session could not start: the phone shows why and closes
                    await self.to_phone({"type": "error", "error": {"message": str(err.get("message") or "the live line failed")}})
            elif kind == "session.closed":
                log.info("live11 session closed: %s usage %s", msg.get("reason"), msg.get("usage"))
                break
            else:
                log.info("live11 <- %s %s", kind, json.dumps({k: v for k, v in msg.items() if k != "type"}, ensure_ascii=False)[:200])
        self.closed = True

    def heard_sound(self) -> bool:
        return time.monotonic() - self.sound_at < SOUND_WINDOW_S

    async def going_on(self) -> None:
        """New words right after a hand-over went (within CONTINUE_MS, the phone not yet back with its line): he was
        not finished. That hand-over is taken back — the phone is told (jarvis.note superseded: it withdraws the brain
        run), its line is never read — and the words it carried come first in what he says now, so the whole sentence
        reaches the brain as one (his rule, 1 Dec 2026)."""
        now = time.monotonic()
        tapped = now < self.window_until  # a tap mid-way: whatever is with the brain is his to change
        earlier = [did for did, opened in self.handovers.items() if did not in self.superseded
                   and (tapped or now < self.handover_window.get(did, opened + CONTINUE_MS / 1000))]
        if not earlier:
            return
        words = " ".join(self.handover_text.get(did, "") for did in earlier).strip()
        if any(did in self.acked for did in earlier):
            await self.cut("he went on")  # the ack of the half is not finished for a sentence that is not
        for did in earlier:
            self.superseded.add(did)
            self.acked.pop(did, None)
            log.info("live11 hand-over %s taken back: he went on talking", did)
            await self.to_phone({"type": "jarvis.note", "kind": "superseded", "call_id": did})
        if words:
            self.heard = [words, " "]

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
        # …and through the moment between the phone closing the hand-over and its line arriving (`answering`). The
        # backend's answer is never muted: another hand-over opening as it began swallowed it whole (12 Dec 2026).
        return bool(self.handovers or self.handing or self.answering) and not self.turn_job and not self.reply_due()

    async def tick(self) -> None:
        """The boundaries Live does not send: a quiet after the model's words ends its turn; a quiet after his words
        with no hand-over means the model answered by itself; a hand-over closed with no line gets nothing to say."""
        now = time.monotonic()
        phase = self.phase()
        if phase != self.phase_sent:
            # The phone's screen follows the relay's own state (3 Dec 2026: it said "Listening" through a 34 s brain run).
            self.phase_sent = phase
            await self.to_phone({"type": "jarvis.note", "kind": "phase", "phase": phase, "mic": self.mic_open()})
        if self.turn and self.said and (now - self.said_at) * 1000 > ANSWER_QUIET_MS and (now - self.audio_at) * 1000 > AUDIO_QUIET_MS:
            await self.close_turn()
        elif self.turn and not self.said and (now - self.turn_at) * 1000 > (JOB_SILENT_MS if self.turn_job else NOISE_TURN_MS):
            if self.turn_job:
                log.warning("live11 turn %s: nothing was said for it", self.turn)
            await self.close_turn()
        so_far = " ".join("".join(self.heard).split()) if self.hearing else ""
        quiet_for = settle_ms(so_far) + (RESCUE_EXTRA_MS if self.mode == "responses" else 0)
        quiet_words, quiet_sound = (now - self.heard_at) * 1000, (now - self.sound_at) * 1000
        # He has stopped: no new words for the quiet, and no sound from him either (the transcript can lag the voice);
        # sound alone never holds the sentence past SOUND_QUIET_MAX_MS.
        stopped = quiet_words > quiet_for and (quiet_sound > quiet_for or quiet_words > SOUND_QUIET_MAX_MS)
        waiting_on = [did for did in self.handovers if did not in self.superseded]
        # Not while the backend's answer is about to be said: words he added while it worked ("और मुझे बताओ", 12 Dec
        # 2026) belong to the sentence it answers, and their own hand-over muted that answer and was answered twice.
        if self.hearing and stopped and not self.turn and not waiting_on and not self.handing and not self.answering \
                and not self.reply_due() and len(so_far) >= 2:
            # The model sat on a finished sentence: the relay hands it over itself (the brain's line is then read with
            # no delegation attached, as a greeting is); a late hand-over from the model finds nothing left to send.
            self.delegations += 1
            await self.hand_over(f"relay-{self.delegations}", counted=False)
        elif self.hearing and quiet_words > HEARD_QUIET_MS:
            await self.heard_done("no hand-over and no answer from the model")
        if self.answering and (now - self.answering_at) * 1000 > ANSWER_WINDOW_MS:
            did, self.answering = self.answering, ""
            waiting = self.backend.get(did)
            if waiting is not None and waiting.get("wait") is not None:
                waiting["wait"].set()  # the phone closed the hand_over with no line: the backend is told so
            elif not did.startswith("relay-"):
                await self.append("thinking", "", did)  # the phone had nothing to say for it
        for did, opened in list(self.handovers.items()):
            if (now - opened) * 1000 > HANDOVER_MAX_MS:
                log.warning("live11 hand-over %s was never closed by the phone", did)
                self.handovers.pop(did, None)
                self.handover_text.pop(did, None)
                self.handover_window.pop(did, None)
                self.acked.pop(did, None)
                self.superseded.discard(did)
                if not did.startswith("relay-") and did not in self.backend:
                    await self.append("thinking", "", did)
        for did, work in list(self.backend.items()):
            if (now - work.get("at", now)) * 1000 > 2 * HANDOVER_MAX_MS and work.get("wait") is None:
                self.backend.pop(did, None)  # long done: nothing more comes for it
        if now - self.started > MAX_SECONDS:
            await self.to_live({"type": "session.close"})
            self.closed = True
        elif self.cap_s and now - self.started > self.cap_s and self.phase() == "idle":
            await self.end("cap")  # the day's limit: the phone goes on with its own listener (never mid-sentence)
        elif self.quiet_s(now) > LINE_IDLE_S:
            await self.end("idle")

    def quiet_s(self, now: float) -> float:
        """How long nothing has been said either way and nothing is waiting (0 while anything is going on)."""
        if self.phase() != "idle" or self.turn_job or self.backend and any(w.get("wait") is not None for w in self.backend.values()):
            return 0.0
        last = max(self.started, self.heard_at, self.voice_at, self.said_at, self.turn_at, self.window_until,
                   max(self.handovers.values(), default=0.0))
        return now - last

    async def end(self, why: str) -> None:
        """The relay closes the line itself: "idle" (quiet for LINE_IDLE_S: the wake word or a tap opens it again, and
        it costs nothing meanwhile) or "cap" (the day's limit: the phone's own listener takes over). The phone is told
        first, so it rests instead of treating the close as a failure."""
        if self.closed:
            return
        log.info("live11 the line closes by itself: %s after %.0f s", why, time.monotonic() - self.started)
        self.end_note = why
        await self.to_phone({"type": "jarvis.note", "kind": "line_end", "why": why})
        await self.to_live({"type": "session.close"})
        self.closed = True

    async def ticker(self) -> None:
        while not self.closed:
            await asyncio.sleep(0.1)
            await self.tick()

    # --- the OpenAI side
    def brief(self) -> tuple[str, str, dict | None]:
        """The voice, the persona and (responses mode) the backend's own config (database reads: called off the event loop)."""
        from . import livevoice  # noqa: PLC0415 — the line's briefing (the people around him), cached there for a short while

        from . import ai_usage  # noqa: PLC0415

        # The day's limit (11 Dec 2026): what is left of it is this line's most; the phone's own listener after that.
        limit = int(getattr(settings, "JARVIS_LIVE_DAILY_MINUTES", 0) or 0) * 60
        self.cap_s = max(limit - ai_usage.live_seconds_today(self.user), 1) if limit else 0.0
        voice = services.voice_of(self.user)
        voice = voice if voice in ("cedar", "marin", "nira") else settings.OPENAI_LIVE11_VOICE
        reader, address, address_hi = services.role_label(self.user), services.address_of(self.user), services.address_hi_of(self.user)
        now, part = time_of_day()
        prompt = PROMPT.format(reader=reader, address=address, address_hi=address_hi, now=now, part=part)
        names = ""
        try:
            names = names_line(livevoice.people_for_ears(self.user, self.include_private))
            prompt += names
        except Exception:  # noqa: BLE001 — the names are a help to the ears, never a reason for the line not to open
            log.exception("live11: the names for the ears could not be read")
        if self.mode != "responses":
            return voice, prompt, None
        facts = backend_facts(self.user, self.include_private) + names
        backend = {"model": settings.JARVIS_LIVE11_BACKEND_MODEL,
                   "instructions": BACKEND_PROMPT.format(reader=reader, address=address, address_hi=address_hi, facts=facts),
                   "tools": backend_tools(), "tool_choice": "auto", "reasoning": {"effort": "low"}, "text": {"verbosity": "low"},
                   "max_output_tokens": 400}
        if getattr(settings, "OPENAI_SERVICE_TIER", "") in ("fast", "priority"):
            backend["service_tier"] = "priority"
        return voice, prompt, backend

    def ensure_live(self) -> asyncio.Task:
        """The OpenAI side, opened ONCE per line (12 Dec 2026, his test: "it says listening but gives no response").
        The phone's first message and the start-up wait each opened a session when the briefing was slow; the phone's
        voice then went to one session while the relay read the other, and he was never heard."""
        if self.open_task is None:
            self.open_task = asyncio.create_task(self.open_live())
        return self.open_task

    async def open_live(self) -> None:
        from websockets.asyncio.client import connect  # noqa: PLC0415

        # The briefing (database reads) and the connection go side by side: the line is ready that much sooner.
        brief = asyncio.ensure_future(sync_to_async(self.brief)())
        try:
            self.live = await connect(LIVE_URL, additional_headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
                                      open_timeout=15, max_size=None, ping_interval=20, ping_timeout=20)
        except BaseException:
            brief.cancel()
            raise
        voice, prompt, backend = await brief
        session = {"model": settings.OPENAI_LIVE11_MODEL, "instructions": prompt,
                   "audio": {"format": {"type": "audio/pcm", "rate": self.rate}, "output": {"voice": voice}},
                   "delegation": {"type": "responses", "responses": backend} if backend else {"type": "client"}}
        await self.live.send(json.dumps({"type": "session.start", "event_id": "start", "session": session}, ensure_ascii=False))
        log.info("live11 opening for %s: voice %s, rate %s, %s delegation%s", self.user.username, voice, self.rate, self.mode,
                 f" ({backend['model']}, {len(backend['tools'])} forms)" if backend else "")

    async def run(self) -> None:
        tasks = [asyncio.create_task(self.pump_phone()), asyncio.create_task(self.ticker())]
        try:
            # The OpenAI side opens once the phone has said its microphone rate (its first message), within a second;
            # either way there is one opening, and this waits for it.
            for _ in range(10):
                if self.open_task is not None or self.closed:
                    break
                await asyncio.sleep(0.1)
            if not self.closed:
                await self.ensure_live()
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
                    if self.session_up:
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
