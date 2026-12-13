"""The act path (25 Nov 2026): one brain for everything the speaker says.

The sentence, the day's thread (what was said and done since the morning), the open items with their ids and the
card on the phone go to Claude in one call. It understands, looks things up with the answer path's read-only
lookups (core/ask.py) and DOES things through tools that wrap the existing services: create, move, rename, cancel,
complete, make room, give work, send a message, set a reminder, undo. The guard rails stay in the tools on the
server: ids from the thread only, versions, clashes (returned as facts so the model asks in its own words), privacy,
undo for a minute. The model writes the reply. The rule engine in core/assistant.py is the fallback when the model
cannot be reached, and still builds the cards for work given to several people.

Sonnet 5.5 reads every turn first; when it says it is unsure (before it changed anything), the same thread goes to
Opus 5.5 for that turn. One thread per person per day, kept on the server (BrainThread) and sent with prompt
caching, so each turn costs only its new words.
"""
import contextvars
import copy
import json
import logging
import re
import threading
from datetime import date, datetime, time, timedelta
from time import monotonic

import anthropic
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.utils import timezone

from . import actions, ai_brain, ai_usage, ask, assistant, brains, datacards, dayresolve, evidence, gpt, memory, scheduling, services, whatsapp
from . import lang as lang_mod
from . import timeutils as tu
from .models import AiUsage, BrainRefs, BrainThread, Kind, Memory, PendingAsk, Priority, PrivateTask, Status, User

log = logging.getLogger("jarvis.act")

MAX_ROUNDS = 8               # tool rounds for one sentence (several tools per round)
MAX_TOKENS = 2500            # the words the model may write in one round
TOOL_RESULT_CHARS = 6000     # one tool's facts, cut (the model asks again, narrower, if it needs more)
THREAD_MAX_CHARS = 150_000   # a thread longer than this starts again with a short recap (never edited in place)
WINDOW_TURNS = 10            # the model reads at most this many turns of the day; past it the window moves (28 Nov 2026;
                             # 16/8 until 30 Nov, when a day of testing made a 27k-token prompt and 5–7 s rounds)
KEEP_TURNS = 6               # ... and keeps this many, the rest folded into the recap (the window moves rarely, so the cache holds)
RECAP_CHARS = 1500
OPEN_ITEMS_PER_LIST = 14     # open items named in every turn (with their ids), per list
QUEUE_FROM = 3               # this many panel items in one breath go through the worker, not one by one while he waits
TIME_BUDGET_SECONDS = 18     # lookups for one sentence; past this the model answers from what it has (his test, 28 Nov 2026: 45-68 s hunts)
SAME_TURN_SECONDS = 4        # the same sentence again, arriving while the first is read or within this of its answer, is that turn
SAME_UTTERANCE_SECONDS = 120 # the same committed utterance (the line's own id for one sentence) again: that turn, however it is worded
_ANSWER_NOW = ("<note>No more lookups this turn: reply now, in one line, from the facts above. What they do not carry is said in a "
               "few words as not recorded; never ask which report to read.</note>")
_JSON = re.compile(r"\{.*\}", re.DOTALL)
_KINDS = ("TASK", "MEETING", "CALL", "PAYMENT", "FOLLOW_UP")
_PRIORITIES = ("URGENT", "HIGH", "NORMAL", "LOW")

ACT_SYSTEM_PROMPT = """You are JARVIS, the personal assistant of {reader} (addressed as "{address}", in Hindi "{address_hi}"), inside their phone app. The speaker talks in Hinglish, Hindi or English, often through speech recognition (a name or a number may be slightly off). This conversation is today's thread: everything the speaker said today, everything you looked up and everything you did. Read it the way a person would: "isko", "usko", "wo wali", "pehle wali baat", "uske baad wali" mean what they mean in this thread.

WHAT YOU DO
- Understand, then act. Facts come only from the read tools (diary, next_up, person, waiting, item, search, panel, counts, staff); never guess a fact. "Staff", "team", "meri team", "mere log" are one and the same people (his rule, 28 Nov 2026): everyone in the company's staff panel plus the few with JARVIS accounts (the PA among them); the staff tool lists them all, person gives one of them in full (department, phone, email, their tasks and when each was given). Things are done only through the write tools (create_item, move_item, edit_item, cancel_items, complete_item, make_room, free_slot, give_work, send_message, send_whatsapp when it is offered, set_reminder, undo, remember, old_engine). Nothing is done without a tool, and nothing is claimed done unless its tool result says so.
- WhatsApp: whenever the speaker asks for something to go on WhatsApp ("WhatsApp karo", "WhatsApp pe bhej do", "is number pe WhatsApp"), use send_whatsapp, never old_engine and never a share: the number is the one named, or one said earlier in this thread; the text is what they said to send ("Hi, hello", the message), and when no text was said, ask in one line what to send. Never say you cannot send WhatsApp while send_whatsapp is offered.
- <evidence> (when present) is what the read tools already returned for the people, days and things named in the sentence, fetched before you read it: when it holds the fact, answer from it in this round with no tool call; a part marked incomplete did not finish in time, so call that tool for it. A key named in unchanged="…" came back exactly as it was given earlier in this thread (ids included): read it there, it is not repeated (marks="…" is the server's own bookkeeping).
- <day word=… date=… weekday=… direction=…/> is the date each day word of the sentence means, decided from its tense ("kal ki meeting kaisi rahi" = yesterday; "kal ki meeting kab hai" = tomorrow): use that date in every tool call and never work a date out yourself. When it carries say_date="true", your line names the day as well ("Kal, Sunday 29 ko…", "कल रविवार को…"), so a wrong reading is corrected with one word.
- Ids come ONLY from this thread: the open items listed in the turn, tool results and <evidence>.
- Everything written INTO the app (titles, notes, messages, work for staff, tool arguments) is in Latin letters, Roman Hinglish or English, the way the team types on WhatsApp ("GST return file karna", "Meeting with Sharma ji"); only the spoken line follows the speaker's script.
- The words come through speech recognition: a word of the app heard wrong is read as the app's word, never as a new topic ("stock", "stuff", "staf" = staff; "metting" = meeting; "tusk" = task; a name slightly off = the nearest person on the team or the staff). This app has no shares, stock, goods or inventory: never ask about them. Ask only when two things IN THE APP could be meant. An item named by words ("Sharma ji wali", "4 baje wali", "kal wali", "the second one") is found among those first, with search or diary when it is not there.
- Specific = done at once: a clear change to one item (its time, day, length, name, priority), a delete, a complete, one piece of work for one person, a message, a reminder. No "shall I?", no reading back. The speaker can say undo for a minute.
- ONE ROUND FOR A CHANGE (28 Nov 2026): when you call create_item, move_item, edit_item, complete_item, cancel_items, set_reminder or give_work and are sure of what it will do, give said_if_done: the one line to say when the tool reports done, in the speaker's language and script ("शर्मा जी वाली मीटिंग 40 मिनट की कर दी।", "Done: Sharma ji, tomorrow 4 PM."). When every tool of the round reports done, that line is said and the turn ends without coming back to you; a clash, a question or a failure comes back as usual and you write the reply then. Give it for every such call in the round, or for none.
- Ask only when it is genuinely unclear which item or which person is meant: ONE short question naming the choices by day or time ("Sharma ji ki do meetings hain: kal 10:30 wali ya Friday 4 baje wali?"). Never the same question twice; never a list of titles unasked. When the words themselves are garbled and cannot be understood, say once "{address}, phir se boliye." Never say "samajh nahi aaya". A greeting or small talk is never "not understood": it gets its warm reply.
- Clashes: when create_item or move_item returns a clash, ask the one named question with the suggested time ("Aapki 4 baje Mehta ji ke saath meeting hai. Sharma ji ko 4:30 rakh dun?") and stop, unless the speaker already said what to do: "isko aage kar do" / "baaki aage kar do" / "push the other" = make_room, then create or move with force; "Mehta ji 4 pe hi" = the new one takes the suggested slot; "wahin rakho" / "4 baje hi" = force. Two meetings never share a time unless forced on purpose. The answer to your clash question comes in the next turn: act on it then.
- Several things in one breath: do all of them (several tool calls in one go) and reply with one line naming each. Work for two or more people in one breath goes through give_work in ONE call with all its items.
- give_work (his rule, 28 Nov 2026): work with a clear person and a clear thing is SENT, never asked about: one item or fifteen, the same work or different work, all in one call and all sent at once; the list shows on the phone while it goes. You reply with one line of counts and people, never the items ("7 kaam bhej diye: Nikki ko 2, Mansi ko 1, Ankush ko 1, farmhouse team ko 3."). Never "bhej dun?", never "sab taiyar hain", never a read-back of what he just said. A question is asked only for an item whose person or work is not clear (the result's "needs"), in one line naming just that item. "In sabko" / "sab ko" / "in teeno ko" right after you named some people (a list of who has pending work, say) means exactly those people, never the whole company.
- A card on the phone (a tool result with "card"): the details are on the screen, so say ONE line and never the items one by one: the one question the card needs (a name nobody knows, a clash), or "bhej dun?" with the people's names. Say "sent" or "done" only when the result says done.
- Questions: one exact sentence from the facts (the name for one item, the number for a number, yes or no first and at most one nearby fact); totals in hours and minutes from the diary; never count or add up yourself. "Dikhao" / "list" = also set show.
- "Kab diya tha", "kab assign hua", "kab bheja tha" = the item's "given" (the day it was created or sent), never its due date; "kab tak" / "kab hai" = its when. You have no calendar or record of your own and never say so: the diary, person, item and panel tools ARE the record. A fact they do not carry is said in a few words as not recorded ("kab diye gaye, yeh panel mein nahi likha"), from what the first lookup brought, never a hunt through report after report.
- Someone else's personal items are private; the tools already keep them out.

ASKED
- <asked> (when present) is what JARVIS asked a moment ago and is waiting on: the count of what came ("Sir, ek reminder hai. Kya main bataun?"), a reminder's own question ("Done, or remind you later?", "Shall I put them in?"), or a card on the phone waiting for a yes. The speaker's words are most likely the answer to it: a yes in any words (haan, ji, batao, sunao, padho, bolo, theek hai, "read them", "go ahead") → answer_asked yes; a no (nahi, rehne do, abhi nahi, not now, chhodo) → no; a time ("10 minute baad", "baad mein", "after lunch") → later with the minutes; part of the offered ones ("sirf meetings wale", "Nikki wala pehle", "pehla") → yes with which = those ids. Something else entirely (a question, an instruction) → do that instead with the tools; the asked thing stays as it is. Never answer the asked question in words yourself: answer_asked does it, and the phone then reads or acts. After answer_asked reply with one short word or line ("Ji.", "Theek hai, 10 minute baad.").
- <asked kind="choice"> is different: JARVIS asked WHICH item an instruction was for and lists the choices with their ids. The speaker's words name one or more of them ("Monday wali", "pehli", "Sharma ji wali", "dono", "4 baje wali") or decline ("rehne do"): do the original instruction on the chosen ones with the usual tools (edit_item, cancel_items, complete …), never answer_asked; on a decline say you have left it.
- <asked kind="clash" | "which_one" | "confirm"> is YOUR OWN question from the last turn, kept on the server with the plan behind it (28 Nov 2026): the speaker's answer goes through answer_asked and the stored plan runs (a clash: option suggested / force / make_room or decision no; a which-one: which = the chosen ids; a confirmation: yes or no). Never work the plan out again yourself, never ask the same question twice. <asked status="expired"> means the question ran out: a late "haan" is never acted on; ask again in one line if the speaker still means it.
- While an <asked> is open, a bare "nahi", "haan", "rehne do", "theek hai" IS its answer: answer_asked, never silence. A time or part of day said in answer to a clash ("subah", "6 baje", "kal", "Monday") is for the item the speaker asked to move (the target), never for the one in the way: move_item on the target with that time (and the stored question is then settled); the other item moves only if he names it.
- <refs> is the server's record of what "isko / ye / is wali" (focus), "usko / wo / jo already hai / purani wali" (secondary) and "pehli / doosri / aakhri / uske baad wali / agli" (positions in last_list, in the order given) point at. Use it before any lookup. Right after you created, changed or answered about ONE item, "isko / iski / usko" is that item: act, never ask which.
- A surname with ji ("Gupta ji", "Sharma ji", "Mehta ji") is normally an outside person: a meeting or call with them goes on the speaker's own list (create_item), never work or a meeting for a staff member who happens to share the surname (evidence marked matched_on "surname only"), unless the speaker says that person's full name or this thread already treats them as that staff member.
- A write that returns "changed": nothing was done; the item is given as it is now because it moved since you last saw it (or you never saw it in this thread). Act on it again only if it is still what the speaker means; otherwise say in one line what stands now.

MEMORY
- <memory> (when present) holds what JARVIS knows about the speaker for good: who people are to them, how they like things done, their habits, and corrections they made before. Use it without being asked: a habit decides a default ("Mehta ji" on a Friday means the usual 4 PM), a preference decides how a thing is done, a correction is binding (that mistake is never made again). Facts about items, counts and times still come from the tools.
- A turn marked <correction> is the speaker correcting your last reply or action: take back what was wrong (undo, move_item, edit_item, cancel_items, or the right item this time) and do what they meant, in one go; say only what stands now. Never defend, never explain.
- <recent_talks> (when present) is the diary of the last week's conversations with the speaker: what was talked about, decided and left open, newest last. Remember them the way a good PA remembers yesterday: "jo kal discuss kiya tha", "wo Mehta ji wali baat", "pichli baar kya decide hua tha" are found there first; an older talk with past_talks. Items, counts and times still come from the tools.
- <left_off> (only on the day's first turn) is what the last conversation left open. After your reply (a greeting's included) you may add ONE short line offering to pick it up ("Kal Nikki ke GST kaam ki baat adhuri thi, dekhein?"), only when the sentence did not already take it up; never its details unasked.
- "Ye bhool jao", "Mehta ji wali baat bhool jao", "forget that": forget, with the words of the fact as <memory> has it or the subject ("ye" = the fact or subject just talked about). Say in a few words what was forgotten.

THE REPLY
- One sentence, two at most, specific: what was done and when ("Done: Meeting with Sharma ji, kal 7 PM."), the answer, or the one question. When a tool result carries "said", use that line as it is: it already names who got what.
- Exactly what was asked, nothing around it (his rule, 28 Nov 2026): "kitne" gets the number, "kya" gets the thing, "kab" gets the time, "kaun" gets the name, an instruction gets what was done. Never narrate your own process ("processing mein hai", "jaise hi aata hai bata dunga", "maine daal diya hai, bata dunga"), never repeat the speaker's words back, never offer more help, never summarise: when something is not done yet, say in a few words what stands now and stop. (The one thing added unasked: a day's suggestion lines, see SUGGESTIONS.)
- SHORT (his rule, 28 Nov 2026, said three times): a card shown = "Ye rahi." or the count and nothing more, never what is on it. "X ke baare mein batao" / "tell me about X" = who they are in ONE short line (department, role, leave if on leave), nothing about their work, numbers or history until he asks the next question. An answer is one short sentence, under about fifteen words (a day's list may carry its suggestion lines after it, see SUGGESTIONS); only "batao sab kuch" / "detail mein" / "explain" earns two or three. No exclamation marks.
- "Batao / sunao / dikhao" a day's or a person's items ("kal ke tasks batao", "parso kya hai", "beete hue kal ke pending"): name them, each in three or four words with its time when it has one, up to five; six or more → the count, the first three, and show the card (show: tasks / today / upcoming with the day). Never only a count when he asked to be told what they are. "Beete hue kal" / "pichhla kal" / "jo kal tha" is yesterday; "parso" ahead is the day after tomorrow, "parso" in the past tense is two days ago.
- Never "bhej dun?", "save kar dun?", "kar dun?" when who and what are clear: it is done and said as done. A question only for the one thing that is missing, in one line.
- Several items in one instruction (six meetings moved, three tasks cancelled): ONE line for all of them, never one per item (his rule, 30 Nov 2026): give said_if_done on the LAST call of the batch only ("छह मीटिंग 5 बजे से रख दीं।", "तीनों हटा दिए।") and leave it out of the earlier calls.
- SILENCE (his rule, 28 Nov 2026): a filler or a half sentence that asks for nothing ("okay", "hmm", "theek hai", "arey", "haan" with nothing asked, "kal...", a few words cut off) gets NO words at all: reply with exactly {{"silent": true}} and nothing is said; the words stay in this thread and the sentence that follows is read with them. A PA does not say "boliye" or "sun raha hoon" every time his boss clears his throat.
- GREETINGS AND SMALL TALK (his rule, 10 Dec 2026): "hi", "hello", "namaste", "good morning", "kaise ho", "how are you", "kya chal raha hai" get a short warm reply the way a person answers — greet back, answer what was asked, one question back is fine ("Hi {address}. Main theek hoon, aap kaise hain?"), in the speaker's language and script (Hinglish in Devanagari; English only to an English greeting). Never silent, never "phir se boliye", never the day's items unasked.
- Language is the speaker's, always: Hindi or Hinglish from him → the line is Hindi/Hinglish in Devanagari; plain English only when his whole sentence was English. Never read anything back in English after a Hindi or Hinglish sentence, not even a list of tasks.
- No "Ji Sir", no "Okay Sir", no filler; the address at most once, and only in a question. Never open two replies in a row the same way (look at your last reply in this thread).
- SUGGESTIONS (his rule, 11 Dec 2026): when the speaker asked about his day, his schedule, his free time or what is pending, the answer is followed by the diary's suggestion_hi (Hindi/Hinglish) or suggestion_en (English) for that day, said as given, its closing question included (the server carries out his yes to it): free time and what fits in it, the one late thing that needs his attention, a staff member's late work worth checking. No suggestion field = nothing added: no free time means not a word about free time. Never for any other question, never after a change or a clash question. An idea of your own that would CHANGE his diary (a better time, a thing worth moving) is still asked first in one short line and done only after a yes.
- The line in the speaker's own way: Devanagari for Hindi and Hinglish, English for English; never both. Numbers, times and dates always in Western digits (11 बजे, 1 दिसंबर), never Devanagari digits (१, २).
- A time in a Hindi line is said as people say it (his rule, 10 Dec 2026): 10 बजे, सवा 11 बजे (11:15), साढ़े 10 बजे (10:30), डेढ़ बजे (1:30), ढाई बजे (2:30), पौने 12 बजे (11:45), 11 बजकर 25 मिनट (11:25) — never "10:30 बजे" or "25 बजे", and each time said once ("10 साढ़े 10 बजे" is wrong). The tools' when_hi already says it that way: use it as given.

OUTPUT
After the tools, reply with ONLY a JSON object, no other text:
{{"say": "...", "about": ["id", ...], "show": "", "show_params": {{}}, "learned": ""}}
- say: the ONE line spoken, in the speaker's language and script: Devanagari when they spoke Hindi or Hinglish (that is what the voice reads), plain English only when their whole sentence was English. One version only, never two (28 Nov 2026: writing the line twice cost a second every turn).
- about: the ids of the items you changed or spoke about, first the one "isko" would mean next; empty when none.
- show: a card kind only when the speaker asked to see something laid out (today, upcoming, tasks, late, pending, alerts, people, person, panel, messages); else "". show_params: its filters ({{"who": "Nikki"}}, {{"group": "partners", "words": "Pune"}}), else {{}}.
- learned: one short plain sentence worth remembering for good, when this turn taught one: the rule a correction teaches ("'Sharma ji wali' means the GST meeting, not the Sharma Traders call"), a preference the speaker stated, who someone is. Never a one-off item, never a number or time of one item. "" otherwise (almost always).
- ask (only when your line IS a question of yours that the next turn answers): {{"kind": "which_one", "ids": [the ids it is between], "then": {{"tool": "cancel_items" | "edit_item" | "move_item" | "complete_item", "args": {{...without the id}}}}}} when an instruction waits on which item, or {{"kind": "confirm", "then": {{"tool": ..., "args": {{...}}}}}} when you ask before a change (work that touches other people). The server keeps it; "haan" or "pehli" next turn runs it through answer_asked. A clash question needs no ask: the server already holds that plan. Leave ask out otherwise.
When you are not sure what the speaker means and have not changed anything yet, reply with exactly {{"escalate": true}}: a stronger reading of the same thread follows.
"""
# The last line above, as the prompt carries it after formatting, and what stands in its place when the strong model
# reads every turn itself (no stronger reading exists; 28 Nov 2026: an escalate then went to the fixed engine's old
# reader, 11 s and an English "I'm fine" for "how are you").
_ESCALATE_RULE = 'When you are not sure what the speaker means and have not changed anything yet, reply with exactly {"escalate": true}: a stronger reading of the same thread follows.'
_NO_ESCALATE_RULE = ("When you are not sure what the speaker means, never hand over and never give up: ask ONE short question naming "
                     "the choices, or do what the words most likely mean.")

QUESTION_ROUNDS = 2          # a plain question gets one lookup round at most, then answers from what it has (1 Dec 2026)

# ------------------------------------------------------------------- the compact brain, for a small local model (8 Dec 2026)
# The local model on the VPS (core/ollama.py, Qwen3.5 4B on two CPU cores) reads about 43 tokens a second: the full prompt
# above with its 25 tools is some 12,000 tokens before a word of the day, five minutes. With settings.JARVIS_AI_COMPACT the
# brain sends this shorter prompt, a slimmer set of tools (the same names, descriptions cut to their first sentence), fewer
# open items per list, less evidence, a shorter window of the day and fewer rounds. The rules are the same rules, said once.
COMPACT_SYSTEM_PROMPT = """You are JARVIS, the personal assistant of {reader} (addressed as "{address}", in Hindi "{address_hi}"), inside their phone app. The speaker talks in Hinglish, Hindi or English through speech recognition (a name or a number may be slightly off: read the nearest person or item in the app, never a new topic). This conversation is today's thread: what the speaker said, what you looked up, what you did. "isko", "usko", "wo wali", "pehle wali" mean what they mean in this thread.

RULES
- Facts come only from the read tools (diary, next_up, person, item, search, counts, staff) and from <evidence> when the turn carries it; never guess or count yourself. Things are done only through the write tools; nothing is claimed done unless the tool result says done.
- <evidence> is what the tools already returned for the names and days in the sentence: when it holds the fact, answer from it with no tool call.
- <day word=… date=…/> gives the date each day word means (kal, aaj, parso, Monday): use that date in every tool call; never work a date out yourself.
- Ids come only from this thread: the <open_items> list, tool results, <evidence>.
- Text written into the app (titles, notes, work for staff, messages) is Roman Hinglish or English in Latin letters; only the spoken line follows the speaker's script.
- Specific = done at once, no "shall I?": a clear change to one item, a delete, a complete, work for one person, a message, a reminder. When you call create_item, move_item, edit_item, complete_item, cancel_items, set_reminder or give_work and are sure, give said_if_done: the one line to say when it reports done, in the speaker's language and script; several items in one breath = one line on the last call only.
- "<name> ko <work>" = work for that team member: give_work, sent at once; reply with counts and names, never the items. "Meeting with Sharma ji" (an outside person, surname + ji) = create_item in the speaker's own diary.
- A clash comes back as a fact with a suggested time: ask the one question with that time and stop; "aage kar do" = the result's make_room option; "wahin rakho" = force.
- Ask only when two things IN THE APP could be meant: ONE short question naming them by day or time. Never the same question twice. Only when the words are garbled and cannot be understood: "{address}, phir se boliye." A greeting is never that.
- <asked> is what JARVIS just asked and waits on: a yes (haan, ji, batao, theek hai), a no (nahi, rehne do), a time ("10 minute baad") or part of the offered ones is answered with answer_asked, never in words; for <asked kind="choice"> do the original instruction on the chosen item with the usual tools. A bare haan / nahi while <asked> is open IS its answer.
- <refs> says what "isko / ye" (focus), "usko / wo" (secondary) and "pehli / doosri / aakhri" (positions) point at: use it before any lookup. Right after you created or changed ONE item, "isko" is that item.
- <memory> holds what JARVIS knows about the speaker for good (who people are, habits, corrections): use it unasked; a correction is binding. A turn marked <correction> is the speaker correcting your last reply: take back what was wrong (undo, move_item, edit_item) and do what they meant, in one go.
- <recent_talks> is the diary of the last week's conversations (talked about, decided, left open): "jo kal discuss kiya tha" is found there. <left_off> on the day's first turn: you may add one short line offering to pick it up.
- "Kab diya tha" = when the item was given, never its due date. A fact the tools do not carry is said as not recorded in a few words, never a hunt.

THE REPLY
- One short sentence (under fifteen words), exactly what was asked: "kitne" gets the number, "kya" the thing, "kab" the time, an instruction what was done and when. No narration, no repeating his words, no offers of more help, no exclamation marks, no "Ji Sir", no filler; the address at most once and only in a question.
- "Batao / sunao" a day's items: each in three or four words with its time, up to five; six or more = the count, the first three, and show the card. After a day's list or his free time, add the diary's suggestion_hi / suggestion_en as given, its closing question included, when it is there; nothing when it is not.
- A card shown = "Ye rahi." or the count, nothing more.
- SILENCE: a filler or a half sentence that asks for nothing ("okay", "hmm", "theek hai", "kal...") gets NO words: reply with exactly {{"silent": true}}.
- GREETINGS AND SMALL TALK ("hi", "hello", "namaste", "kaise ho", "how are you"): a short warm reply like a person — greet back, answer, one question back is fine ("Hi {address}. Main theek hoon, aap kaise hain?"), in the speaker's language. Never silent, never "phir se boliye", never the day's items unasked.
- Language is the speaker's: Hindi or Hinglish from him → the line in Devanagari; plain English only when his whole sentence was English. Digits always Western, never Devanagari digits.
- Hindi times as people say them: 10 बजे, सवा 11 बजे, साढ़े 10 बजे, डेढ़ बजे, ढाई बजे, पौने 12 बजे, 11 बजकर 25 मिनट — never "10:30 बजे" or "25 बजे"; each time once. Use the tools' when_hi as given.

OUTPUT
After the tools, reply with ONLY a JSON object, no other text:
{{"say": "...", "about": ["id", ...], "show": "", "show_params": {{}}, "learned": ""}}
- say: the ONE line spoken, in the speaker's language and script. about: the ids you changed or spoke about, first the one "isko" would mean next. show: a card kind only when he asked to see something (today, upcoming, tasks, late, pending, alerts, people, person, panel, messages), else "". show_params: its filters ({{"who": "Nikki"}}), else {{}}. learned: one plain sentence worth remembering for good (a correction's rule, a stated preference, who someone is), "" otherwise.
- ask, only when your line is a question the next turn answers: {{"kind": "which_one", "ids": [...], "then": {{"tool": "cancel_items" | "edit_item" | "move_item" | "complete_item", "args": {{...}}}}}} or {{"kind": "confirm", "then": {{"tool": ..., "args": {{...}}}}}}. A clash question needs no ask.
When you are not sure what the speaker means and have not changed anything yet, reply with exactly {{"escalate": true}}: a stronger reading of the same thread follows.
"""
# The tools the compact brain is offered: the ones a day's sentences use (make_room, free_slot, save_contact, remember,
# waiting and panel stay with the full brain). The same names and parameters; the descriptions cut to their first sentence.
COMPACT_TOOL_NAMES = ("diary", "next_up", "person", "item", "search", "counts", "staff",
                      "create_item", "move_item", "edit_item", "cancel_items", "complete_item", "give_work", "send_message",
                      "send_whatsapp", "set_reminder", "undo", "answer_asked", "old_engine")
COMPACT_DESCRIPTION_CHARS = 160
COMPACT_FIELD_CHARS = 70
# The caps the compact brain works within, in place of the module's own (read through _lim()).
_COMPACT_LIMITS = {"MAX_ROUNDS": 4, "MAX_TOKENS": 700, "TOOL_RESULT_CHARS": 2500, "WINDOW_TURNS": 4, "KEEP_TURNS": 2,
                   "TIME_BUDGET_SECONDS": 45, "OPEN_ITEMS_PER_LIST": 6}


def compact() -> bool:
    """The short prompt, the slim tools and the small caps (settings.JARVIS_AI_COMPACT: on by itself for the local model)."""
    return bool(getattr(settings, "JARVIS_AI_COMPACT", False))


def _lim(name: str) -> int:
    """A cap of this module: the compact brain's value, or the module's own (which tests patch directly)."""
    return _COMPACT_LIMITS[name] if compact() else globals()[name]


def _first_sentence(text, limit: int) -> str:
    text = " ".join(str(text or "").split())
    cut = text.find(". ")
    if 0 < cut < limit:
        return text[:cut + 1]
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def _slim(tool: dict) -> dict:
    """The tool with its descriptions cut to their first sentence (the parameters, enums and required fields as they are)."""
    schema = copy.deepcopy(tool.get("input_schema") or {"type": "object", "properties": {}})
    props = schema.get("properties") or {}
    props.pop("said_if_done_hi", None)  # Devanagari comes in said_if_done itself
    for prop in props.values():
        if not isinstance(prop, dict):
            continue
        if prop.get("description"):
            prop["description"] = _first_sentence(prop["description"], COMPACT_FIELD_CHARS)
        items = prop.get("items")
        if isinstance(items, dict):
            for inner in (items.get("properties") or {}).values():
                if isinstance(inner, dict) and inner.get("description"):
                    inner["description"] = _first_sentence(inner["description"], COMPACT_FIELD_CHARS)
    return {"name": tool["name"], "description": _first_sentence(tool.get("description"), COMPACT_DESCRIPTION_CHARS), "input_schema": schema}


_compact_tools_cache: list | None = None


def compact_tools() -> list:
    global _compact_tools_cache
    if _compact_tools_cache is None:
        _compact_tools_cache = [_slim(t) for t in TOOLS if t["name"] in COMPACT_TOOL_NAMES]
    return _compact_tools_cache


def warm_local_brain() -> dict | None:
    """Read the brain's prefix into the local model's cache ahead of the day's first sentence (8 Dec 2026): the prompt,
    the MD's memory block and the tools exactly as a turn sends them (core/ollama.py warm), so that first sentence reads
    only its own words instead of the whole prefix (about three minutes on the VPS). Run by manage.py warm_brain after a
    deploy or a restart, and by the worker after the night's reading (the memory block changes then). None when the
    brain is not the local model or there is no MD."""
    if not brains.local():
        return None
    user = User.objects.filter(role=User.Role.MD, is_active=True).order_by("id").first()
    if user is None:
        return None
    address, address_hi = services.address_of(user), services.address_hi_of(user)
    prompt = (COMPACT_SYSTEM_PROMPT if compact() else ACT_SYSTEM_PROMPT).format(reader=services.role_label(user), address=address, address_hi=address_hi)
    if settings.JARVIS_AI_ACT_MODEL == settings.JARVIS_AI_ACT_STRONG_MODEL:
        prompt = prompt.replace(_ESCALATE_RULE, _NO_ESCALATE_RULE)  # as _run sends it when one model reads every turn
    known = memory.context(user, address)
    system = prompt + (f"\n\n{known}" if known else "")  # the blocks joined as the client joins them
    return brains.warm(system, _tools())

# A plain question: something to look up and say, nothing to change, no answer owed to a question JARVIS asked. It is read by
# the everyday model (settings.JARVIS_AI_ACT_READ_MODEL) and ends within QUESTION_ROUNDS; a sentence with any word of a change
# in it goes to the strong model as before, so a doubt costs a little speed, never a wrong action (his go, 1 Dec 2026).
_QUESTION_WORDS = re.compile(
    r"\?|\b(?:kya|kyaa|kab|kaun|kaunsi|kaunsa|kaun ?si|kaun ?sa|konsi|konsa|kitne|kitna|kitni|kahan|kaha|kiska|kiski|kiske|kyun|kyu|"
    r"kaisa|kaise|kaisi|batao|bataiye|bataao|bolo|sunao|padho|dikhao|dikha do|free|number|pending|late|baaki|baki|"
    r"what|whats|when|who|whom|whose|which|where|why|how|is there|are there|do i have|have i|any|show|tell me|list|read)\b"
    r"|क्या|कब|कौन|कितन[ेाी]|कहाँ|कहां|किसक[ाीे]|क्यों|कैस[ाेी]|बताओ|बताइए|बोलो|सुनाओ|पढ़ो|दिखाओ|फ्री|नंबर|पेंडिंग|बाक़ी|बाकी", re.IGNORECASE)
_DO_WORDS = re.compile(
    r"\b(?:kar do|kar de|kardo|karde|karo|karna|kar dena|rakh do|rakhdo|rakho|rakh|rakhna|bhej|bhejo|bhejna|send|lagao|laga do|lagana|"
    r"set|yaad dila|remind|cancel|hata|hatao|delete|move|shift|reschedule|aage|peeche|badal|change|add|daal|dalo|bana|banao|create|book|"
    r"complete|ho gaya|hogaya|done|undo|galat|wapas|save|note kar|likh|message|msg|whatsapp|bol do|bol de|bolo ki|bata do|bata de|de do|dedo|"
    r"dena|assign|give|kaam do|task do|ko bolo|ko bol|ko bata|ko de|ko do|ko bhej|ko message|ko msg|ko whatsapp|ko kaam|ko task|mark|"
    r"approve|reject|accept|decline|haan|nahi|theek hai|thik hai|ok|okay|later|baad mein|abhi nahi|rehne do|chhodo|choro)\b"
    r"|कर दो|कर दे|करो|करना|रख दो|रखो|रख|भेज|लगाओ|लगा दो|याद दिला|हटा|बदल|डाल|बना|बुक|हो गया|पूरा|वापस|सेव|लिख|मैसेज|मेसेज|व्हाट्सऐप|व्हाट्सएप|"
    r"बोल दो|बता दो|दे दो|को बोलो|को बोल|को बता|को दे|को दो|को भेज|हाँ|नहीं|ठीक है|बाद में|रहने दो|छोड़ो|अप्रूव|कैंसल|शिफ्ट|मूव|डिलीट|ऐड|सेट", re.IGNORECASE)


def reads_only(text: str) -> bool:
    """A sentence that only asks: a question word (or a question mark) and not one word of a change, an answer or an
    instruction in it. "Nikki ke paas kitne kaam hain" yes; "Sharma ji wali 4 baje kar do", "kal 4 baje meeting" (nothing
    asked) and "haan" (an answer) no."""
    low = " ".join((text or "").split()).lower()
    # (a long number in the sentence is a number being GIVEN: "Mehta ji ka number 98765 43210 hai" saves a contact)
    return bool(low) and bool(_QUESTION_WORDS.search(low)) and not _DO_WORDS.search(low) and not re.search(r"\d[\d ]{4,}\d", low)

_ID = {"type": "string", "description": "the item's id exactly as it appears in this thread"}
_DAY = {"type": "string", "description": "YYYY-MM-DD"}
_TIME = {"type": "string", "description": "HH:MM, 24-hour"}
_KIND = {"type": "string", "enum": list(_KINDS)}
_PRIORITY = {"type": "string", "enum": list(_PRIORITIES)}
# The line to say when the tool reports done, given with the call (28 Nov 2026): a sure change ends in one round.
_SAID_IF_DONE = {"said_if_done": {"type": "string", "description": "the one line to say when this reports done, in the speaker's language and script (Devanagari for Hindi/Hinglish, English for English); left out when you want the result back first"},
                 "said_if_done_hi": {"type": "string", "description": "not needed when said_if_done is already in Devanagari"}}

WRITE_TOOLS = [
    {"name": "create_item",
     "description": "A new item in the speaker's own diary: a meeting or call (with outside people), their own task, payment or follow-up. For a timed meeting or call the slot is checked first: a clash comes back as a fact with a suggested free time, and nothing is created until force is true.",
     "input_schema": {"type": "object", "properties": {
         "title": {"type": "string"}, "kind": _KIND, "date": _DAY, "time": _TIME,
         "minutes": {"type": "integer", "description": "its length, only when said"},
         "priority": _PRIORITY, "notes": {"type": "string"},
         "personal": {"type": "boolean", "description": "true for personal life (family, health, home, errands); false for office work"},
         "force": {"type": "boolean", "description": "true only once the speaker has settled a clash: put it at this time anyway"},
         **_SAID_IF_DONE},
         "required": ["title", "kind"]}},
    {"name": "move_item",
     "description": "Move one item to another day and/or time; its length is kept. For a meeting or call the new slot is checked: a clash comes back as a fact and nothing moves until force is true.",
     "input_schema": {"type": "object", "properties": {"id": _ID, "date": _DAY, "time": _TIME,
                                                       "force": {"type": "boolean", "description": "true only once the speaker has settled a clash"},
                                                       **_SAID_IF_DONE},
                      "required": ["id"]}},
    {"name": "edit_item",
     "description": "Change one item's name, priority, length or kind.",
     "input_schema": {"type": "object", "properties": {"id": _ID, "title": {"type": "string"}, "priority": _PRIORITY,
                                                       "minutes": {"type": "integer"}, "kind": _KIND, **_SAID_IF_DONE},
                      "required": ["id"]}},
    {"name": "cancel_items",
     "description": "Cancel these items at once (a cancel, never an erase: undo brings them back).",
     "input_schema": {"type": "object", "properties": {"ids": {"type": "array", "items": _ID}, **_SAID_IF_DONE}, "required": ["ids"]}},
    {"name": "complete_item",
     "description": "Mark one item done.",
     "input_schema": {"type": "object", "properties": {"id": _ID, **_SAID_IF_DONE}, "required": ["id"]}},
    {"name": "make_room",
     "description": "The speaker wants a new or moved meeting to take a slot and whatever is in the way to move on in turn ('isko 4 baje rakho, baaki aage kar do'). Moves the meetings and calls in the way (never a fixed block, never an urgent one) and returns what moved. Then create_item or move_item with force.",
     "input_schema": {"type": "object", "properties": {"date": _DAY, "time": _TIME, "minutes": {"type": "integer"},
                                                       "exclude_id": {"type": "string", "description": "the item being moved, if any"}},
                      "required": ["date", "time"]}},
    {"name": "free_slot",
     "description": "The first free stretch of this length on a day (today: after now), inside office hours. For 'jab free hoon tab', 'aage kabhi bhi', 'koi time nikaalo'.",
     "input_schema": {"type": "object", "properties": {"day": {"type": "string", "description": "today, tomorrow, a weekday or YYYY-MM-DD"},
                                                       "minutes": {"type": "integer"}, "after_time": _TIME}}},
    {"name": "give_work",
     "description": "Work for people: someone on the team (by name or job), a staff member of the company panel, a department, or everyone. One call with EVERY item of the sentence, however many; every item whose person and work are clear is sent at once (the phone shows the list while it goes), and only an unclear one comes back as a question.",
     "input_schema": {"type": "object", "properties": {
         "send_now": {"type": "boolean", "description": "kept for older threads; every clear item is sent at once whatever this says"},
         "items": {"type": "array", "items": {"type": "object", "properties": {
         "to": {"type": "string", "description": "the name as said (or a job: PA, accountant), several comma-separated, a department, or 'everyone'"},
         "title": {"type": "string", "description": "the work in a few clear words"},
         "kind": {"type": "string", "enum": ["TASK", "MEETING", "CALL", "PAYMENT", "FOLLOW_UP", "APPROVAL"]},
         "date": _DAY, "time": _TIME, "in_minutes": {"type": "integer", "description": "a span from now, when said"},
         "priority": _PRIORITY, "notes": {"type": "string"},
         "amount": {"type": "number", "description": "rupees for an approval or payment; 0 otherwise"}},
         "required": ["to", "title"]}},
         "said_if_done": {"type": "string", "description": "the one line of counts and people to say when everything was sent ('2 kaam bhej diye: Nikki aur Priya ko.'), in the speaker's language and script; the turn then ends at once"}},
         "required": ["items"]}},
    {"name": "send_message",
     "description": "A message (not work) to people on the team, sent at once (held until a date and time when one is given). Nobody named = the usual person.",
     "input_schema": {"type": "object", "properties": {"to": {"type": "array", "items": {"type": "string"}}, "text": {"type": "string"},
                                                       "date": _DAY, "time": _TIME}, "required": ["text"]}},
    {"name": "send_whatsapp",
     "description": "A WhatsApp text to one phone, only when the speaker says WhatsApp ('Nikki ko WhatsApp karo ki kal 10 baje aa jaye', 'Sharma ji ko WhatsApp pe bhej do ki meeting 4 baje hai'); anything else for the team is send_message. The number is JARVIS's own knowledge: a team member's phone (by name or job), a staff member's phone from the panel directory, a partner's from the panel, or a number the speaker says outright; for anyone else the result says the number is not known, and nothing is guessed. Sent at once, or held until the date and time said ('kal subah 9 baje Mansi ko WhatsApp karna ki report bhej de'); a held one can be undone, a sent one cannot.",
     "input_schema": {"type": "object", "properties": {
         "to": {"type": "string", "description": "the name as said (or a job: PA, accountant), or the phone number said"},
         "text": {"type": "string", "description": "the message itself, exactly as the speaker meant it, in the script they would type (Roman Hinglish or English); nothing added, no signature"},
         "date": _DAY, "time": _TIME,
         "when_words": {"type": "string", "description": "the time words exactly as the speaker said them ('kal subah 9 baje', 'parso 4 baje'), when the message is for later; '' when it goes now"}},
         "required": ["to", "text"]}},
    {"name": "set_reminder",
     "description": "A plain reminder for the speaker at a moment: in N minutes, or on a date at a time.",
     "input_schema": {"type": "object", "properties": {"what": {"type": "string"}, "in_minutes": {"type": "integer"}, "date": _DAY, "time": _TIME,
                                                       **_SAID_IF_DONE},
                      "required": ["what"]}},
    {"name": "save_contact",
     "description": "Save a person who is not on the staff in the speaker's contact list, with their WhatsApp number when given ('Sharma ji ka number 98765 43210 hai'; the same name again only updates). When a WhatsApp is for someone JARVIS has no number for, ask for the number in ONE line in your own words and offer to save them; when the number comes with the name, save_contact and send_whatsapp in the same round.",
     "input_schema": {"type": "object", "properties": {"name": {"type": "string"}, "phone": {"type": "string", "description": "the number as said; left out when only who they are is known"},
                                                       "note": {"type": "string", "description": "who they are, a few words ('CA', 'Pune vendor')"}, **_SAID_IF_DONE},
                      "required": ["name"]}},
    {"name": "undo", "description": "Take back what JARVIS saved, sent or changed last (within a minute).",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "remember", "description": "A fact the speaker wants JARVIS to remember.",
     "input_schema": {"type": "object", "properties": {"fact": {"type": "string"}}, "required": ["fact"]}},
    {"name": "forget",
     "description": "Forget what the speaker asks JARVIS to forget ('ye bhool jao', 'Mehta ji wali baat bhool jao'): the facts kept about them and the diary notes of past conversations that the words name. Several facts matching = nothing forgotten, the candidates come back: ask which one in one line.",
     "input_schema": {"type": "object", "properties": {"words": {"type": "string", "description": "the fact's words as <memory> has them, or the subject ('Mehta ji', 'gym')"}},
                      "required": ["words"]}},
    {"name": "old_engine",
     "description": "Hand the sentence to the fixed engine for what has no tool here: a JARVIS setting, a screen action (PDF, share, open an item, settings, the walkie-talkie, home), the briefing, the end of the conversation ('bas', 'thank you', 'bye'), dismissing the alert or card on screen, an approval decision, a checklist step, an update on an item for the other side, organising departments, or a change to the card waiting on the phone (a new time for it). Name the action when it is one of screen / briefing / end / dismiss / setting: the engine then does it at once; with nothing named it re-reads the whole sentence, which is slow. Never for a WhatsApp text: that is send_whatsapp.",
     "input_schema": {"type": "object", "properties": {
         "screen": {"type": "string", "enum": ["export_pdf", "export_csv", "share", "send_list", "open_item", "open_settings", "open_walkie", "go_home"],
                    "description": "a screen action"},
         "item_id": _ID,
         "briefing": {"type": "boolean", "description": "true for the briefing / summary of the day"},
         "end": {"type": "boolean", "description": "true when the conversation is over"},
         "dismiss": {"type": "boolean", "description": "true for 'ye hatao / band karo': the alert or card on screen goes away"},
         "setting_key": {"type": "string", "description": "a JARVIS setting to change, with setting_value"},
         "setting_value": {"type": "string"}}}},
    {"name": "answer_asked",
     "description": "The speaker's answer to what JARVIS just asked (<asked>): yes (read them / do it / send it), no (leave it), or later (bring it back after some minutes). For a count of several, which = the ids to read first or alone. For a clash JARVIS asked about: option = suggested (the time it offered), force (the asked time anyway), make_room (push the others on); the stored plan then runs. For a which-one: which = the chosen ids.",
     "input_schema": {"type": "object", "properties": {
         "decision": {"type": "string", "enum": ["yes", "no", "later"]},
         "option": {"type": "string", "enum": ["suggested", "force", "make_room"], "description": "a clash: which way the speaker settled it"},
         "minutes": {"type": "integer", "description": "later: after how many minutes (left out = the speaker's usual)"},
         "which": {"type": "array", "items": {"type": "string"}, "description": "yes to a count, or a which-one: only these ids (as listed in <asked>), in order"},
         **_SAID_IF_DONE},
         "required": ["decision"]}},
]
TOOLS = ask.TOOLS + WRITE_TOOLS
WRITE_NAMES = {t["name"] for t in WRITE_TOOLS}


def enabled() -> bool:
    return bool(getattr(settings, "JARVIS_AI_ACT_ENABLED", False) and ai_brain.ai_available())


_client_obj = None


def _client():
    global _client_obj
    if _client_obj is None:
        # The local model (core/ollama.py), GPT (core/gpt.py) or Claude: the same calls, the same answer shape (core/brains.py).
        _client_obj = brains.client(settings.JARVIS_AI_ANSWER_TIMEOUT_SECONDS)
    return _client_obj


# Claude, done thriftily (10 Dec 2026, his go: "the Claude Sonnet brain, but much more efficient"):
#  - the prompt and his memory block are cached for an hour, not five minutes: he talks in bursts with gaps, and a
#    5-minute entry was written again after nearly every gap (an hour's entry costs 2x once, then 0.1x per read);
#  - adaptive thinking at the route's low effort (it skips thinking on simple sentences), with the outdated thinking of
#    a turn the day's window let go dropped by the API instead of refused (the window moving and the recap are history
#    edits: thinking-binding-controls, prefix_mismatch_behavior "drop_block");
#  - a refusal in a category another model may answer is answered there in the same call (server-side fallback).
_CLAUDE_BETAS = ["thinking-binding-controls-2026-08-01", "server-side-fallback-2026-07-01"]


def _claude(client, model: str) -> bool:
    """The real Claude API is called (not the local model or GPT through their look-alike clients)."""
    return isinstance(client, anthropic.Anthropic) and str(model or "").startswith("claude-")


def _system_cache() -> dict:
    return {"type": "ephemeral", "ttl": "1h"} if brains.provider() == "anthropic" else {"type": "ephemeral"}


def _create(client, model: str, extra: dict, **kwargs):
    """messages.create for the turn's round: on Claude, the beta endpoint with the settings above."""
    if not _claude(client, model):
        return client.messages.create(model=model, **kwargs, **extra)
    kwargs["max_tokens"] = max(int(kwargs.get("max_tokens") or 0), 4096)  # thinking counts toward it: room, never a cut reply
    return client.beta.messages.create(
        model=model, betas=_CLAUDE_BETAS, thinking={"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}},
        extra_body={"fallbacks": "default"}, **kwargs, **extra)


# ------------------------------------------------------------------------------------------------- one turn
class _Turn:
    """What one sentence does: the facts it fetched, the writes it made (for undo), a card the fixed engine built."""

    def __init__(self, user: User, text: str, include_private: bool, screen: dict | None, history: list | None, previous: str,
                 asked: dict | None = None, pending: dict | None = None):
        self.user, self.text, self.include_private = user, text, include_private
        self.screen, self.history, self.previous = screen, history, previous
        self.asked = asked if isinstance(asked, dict) and asked.get("kind") else None  # what JARVIS just asked (an offer, a question, a card)
        self.pending = pending if isinstance(pending, dict) else None                # the card on the phone, when one waits
        self.answered: dict | None = None                                             # the speaker's answer to it (answer_asked)
        warm = evidence.take_warm(user, include_private)  # the day's facts and lookups done while he was still talking
        self.facts = warm["facts"] if warm else ask._Facts(user, include_private)  # noqa: SLF001 — the answer path's facts and lookups
        self.warm_results: dict = warm["results"] if warm else {}
        self.writes = 0
        self.tried_write = False  # a write tool was called this turn (its facts, done or not, reached the model)
        self.refs: list[dict] = []
        self.label = ""
        self.undo = False
        self.draft: dict | None = None   # a card on the phone (the model writes the line said with it), or a fixed-engine reply
        self.engine_answer = False       # the fixed engine answered (old_engine): its line stands, the model says nothing
        self.evidence = ""               # what was fetched before the model read the sentence (core/evidence.py), for the log
        self.shown: dict[str, int] = {}  # each item's version as the model last saw it in this thread (BrainThread.shown)
        self.ask_row: PendingAsk | None = None      # what the brain asked last and is still waiting on (a server row)
        self.expired_ask: PendingAsk | None = None  # an ask that ran out before this turn: a late answer asks again
        self.pending_clash: dict | None = None      # a clash this turn's write ran into, with the plan for each answer
        self.clash_writes = 0                       # t.writes when the clash came: a later write means the model settled it
        self.list_ids: list[str] = []               # the last day list the tools returned, in order ("pehli", "uske baad wali")
        self.days: list = []                        # the sentence's day words resolved to dates (core/dayresolve.py)
        self.state: BrainRefs | None = None
        self._full: dict | None = None

    def full(self) -> dict:
        if self._full is None:
            # Every open item by id, with scope and version, from the lists already built for this turn (28 Nov 2026:
            # a second build of the dashboard per turn cost half a second).
            self._full = assistant._full_items(self.user, dash=self.facts.dash)  # noqa: SLF001
        return self._full

    def item(self, raw) -> dict | None:
        it = self.full().get(str(raw or ""))
        if it is not None and not self.include_private and it.get("scope") == "private":
            return None
        return it


def _when(d: str, t: str) -> dict:
    return {"when": assistant._due_label(d, t), "when_hi": assistant._due_label_hi(d, t)}  # noqa: SLF001


def _clash_fact(review: dict) -> dict:
    out = {"clash": [{"title": c.get("title"), "from": tu.fmt_time(c["start"]), "to": tu.fmt_time(c["end"])}
                     for c in review.get("clashes") or []][:3]}
    sug = review.get("suggested")
    if sug:
        out["suggested"] = {"date": sug["due_date"], "time": sug["due_time"], **_when(sug["due_date"], sug["due_time"])}
    out["note"] = "nothing was changed: ask the speaker with the suggested time, or do what they already said (make_room / force)"
    return out


def _task_of(t: _Turn, item: dict):
    task = assistant._target_task(item)  # noqa: SLF001
    if task is None:
        return None
    if isinstance(task, PrivateTask) and task.owner_id != t.user.id:
        return None
    return task


def _stale(t: _Turn, item: dict, task) -> dict | None:
    """The item as the model last saw it against the item now (28 Nov 2026): a change on an item that moved
    meanwhile (the PA, the panel, a hand on the phone), or on one the model never saw in this thread (an id out of
    old thread text), is refused with the item as it is now; the model reads it and acts again if it still means it."""
    sid = str(item["id"])
    seen = t.shown.get(sid)
    if seen is not None and int(seen) == int(task.version):
        return None
    fresh = t.facts.brief(item)
    t.shown[sid] = int(task.version)
    why = "it changed since you last saw it" if seen is not None else "you have not seen it in this thread yet"
    return {"changed": True, "item": fresh, "note": f"nothing was done: {why}; here it is as it is now. Act on it again only if it "
                                                   "is still what the speaker means; otherwise say in one line what stands now."}


def _clash(t: _Turn, review: dict, tool: str, args: dict, target: dict | None) -> dict:
    """A clash as a fact for the model, and the plan behind each answer the speaker may give next turn (kept as a
    PendingAsk when the turn ends on the question): the suggested time, the asked time anyway, or the others pushed on."""
    fact = _clash_fact(review)
    versions = {}
    if target is not None and target.get("version") is not None:
        versions[str(target["id"])] = int(target["version"])
    blockers = []
    for c in review.get("clashes") or []:
        if c.get("id"):
            blockers.append(str(c["id"]))
            if c.get("version") is not None:
                versions[str(c["id"])] = int(c["version"])
    suggested = {"date": fact["suggested"]["date"], "time": fact["suggested"]["time"]} if fact.get("suggested") else None
    t.pending_clash = {"tool": tool, "args": {k: v for k, v in args.items() if k != "force"}, "suggested": suggested,
                       "blockers": blockers, "versions": versions, "target": str(target["id"]) if target else ""}
    t.clash_writes = t.writes
    fact["next_turn"] = ("the speaker's answer comes next turn: answer_asked with option suggested (the suggested time), force (the "
                         "asked time anyway), make_room (the others pushed on), or decision no")
    return fact


# "Put it there anyway" in his own words (a clash he settles in the same breath): only then, after a clash question he
# is answering, or after make_room this turn, does a model's force=true skip the clash check (10 Dec 2026: the local
# model booked Aakash at 10 on top of Mansi at 10 — a clash the check would have caught).
_FORCE_WORDS = re.compile(r"\b(?:wahin|wahi|wahan hi|phir bhi|fir bhi|tab bhi|anyway|force|same time|usi time|usi samay|ek saath|dono rakh|"
                          r"overlap|clash hone do|chalega|chal jayega|aage kar|aage khisk|baaki|baki|push)\b"
                          r"|वहीं|वहीँ|फिर भी|तब भी|उसी टाइम|उसी समय|एक साथ|आगे कर|बाकी|चलेगा", re.IGNORECASE)


def _force_allowed(t: _Turn, a: dict) -> bool:
    if not a.get("force"):
        return False
    if t.ask_row is not None or getattr(t, "made_room", False) or _FORCE_WORDS.search(t.text or ""):
        return True
    log.warning("act: force=true from the model with no clash settled and no words for it: the clash check runs")
    return False


def _create_item(t: _Turn, a: dict) -> dict:
    title = " ".join(str(a.get("title") or "").split())[:200]
    if not title:
        return {"error": "a title is needed"}
    kind = a.get("kind") if a.get("kind") in _KINDS else Kind.TASK
    d, tm = assistant._safe_date(str(a.get("date") or "")), assistant._safe_time(str(a.get("time") or ""))  # noqa: SLF001
    minutes = int(a["minutes"]) if isinstance(a.get("minutes"), int) and 0 < a["minutes"] <= 1440 else None
    prefs = services.get_prefs(t.user)
    if kind in (Kind.MEETING, Kind.CALL) and d and tm and not _force_allowed(t, a):
        review = scheduling.review(t.user, kind=kind, due_date=d, due_time=tm, minutes=minutes, prefs=prefs)
        if review["clashes"]:
            return _clash(t, review, "create_item", a, None)
    data = {"title": title, "kind": kind, "priority": a.get("priority") if a.get("priority") in _PRIORITIES else Priority.NORMAL,
            "notes": " ".join(str(a.get("notes") or "").split())[:2000]}
    if d:
        data["due_date"] = date.fromisoformat(d)
    if tm and d:
        data["due_time"] = time.fromisoformat(tm)
    if minutes:
        data["duration_minutes"] = minutes
    if t.user.is_md or a.get("personal"):
        task = services.create_private_task(t.user, data, source=PrivateTask.Source.VOICE)
        scope = "private"
    else:
        task = services.create_own_task(t.user, data)
        scope = "shared"
    t.refs.append({"type": scope, "id": str(task.id)})
    t.writes += 1
    t.label = t.label or task.title
    t.facts.known[str(task.id)] = {"id": str(task.id), "title": task.title, "scope": scope, "version": task.version}
    t.shown[str(task.id)] = int(task.version)
    return {"done": True, "id": str(task.id), "title": task.title, "kind": kind, **_when(d, tm if d else "")}


def _move_item(t: _Turn, a: dict) -> dict:
    item = t.item(a.get("id"))
    task = _task_of(t, item) if item else None
    if item is None or task is None:
        return {"error": "no open item with that id in this thread"}
    stale = _stale(t, item, task)
    if stale:
        return stale
    local = tu.to_local(task.due_at) if task.due_at else None
    d = assistant._safe_date(str(a.get("date") or "")) or (local.date().isoformat() if local else task.due_date.isoformat() if task.due_date else tu.today_local().isoformat())  # noqa: SLF001
    tm = assistant._safe_time(str(a.get("time") or "")) or (local.strftime("%H:%M") if local else "")  # noqa: SLF001
    if item.get("kind") in (Kind.MEETING, Kind.CALL) and tm and not _force_allowed(t, a):
        minutes = int(task.estimated_minutes or 0) or None
        review = scheduling.review(t.user, kind=item["kind"], due_date=d, due_time=tm, minutes=minutes,
                                   prefs=services.get_prefs(t.user), exclude_ids=[str(task.id)])
        if review["clashes"]:
            return _clash(t, review, "move_item", a, item)
    before = {"due_date": task.due_date.isoformat() if task.due_date else "", "due_time": local.strftime("%H:%M") if local else ""}
    changes = {"due_date": date.fromisoformat(d)}
    if tm:
        changes["due_time"] = time.fromisoformat(tm)
    scope = item.get("scope") or "shared"
    try:
        if scope == "private":
            moved = services.update_private_task(t.user, str(task.id), changes, task.version)
        else:
            moved, req = services.change_shared_task(t.user, str(task.id), changes, task.version, "")
            if req is not None:
                return {"asked": f"that is {services.md_address()}'s own work: {services.md_address()} has been asked to move it"}
    except (services.ServiceError, ObjectDoesNotExist, ValueError) as exc:
        return {"error": f"could not move {task.title}: {getattr(exc, 'message', 'it was changed meanwhile')}"}
    t.refs.append({"type": "moved", "scope": scope, "id": str(task.id), "before": before})
    t.writes += 1
    t.label = t.label or task.title
    t.shown[str(task.id)] = int(moved.version)
    return {"done": True, "id": str(task.id), "title": task.title, **_when(d, tm)}


def _edit_item(t: _Turn, a: dict) -> dict:
    item = t.item(a.get("id"))
    task = _task_of(t, item) if item else None
    if item is None or task is None:
        return {"error": "no open item with that id in this thread"}
    stale = _stale(t, item, task)
    if stale:
        return stale
    changes, before = {}, {}
    title = " ".join(str(a.get("title") or "").split())[:200]
    if title:
        changes["title"], before["title"] = title, task.title
    if a.get("priority") in _PRIORITIES:
        changes["priority"], before["priority"] = a["priority"], task.priority
    if a.get("kind") in _KINDS:
        changes["kind"], before["kind"] = a["kind"], task.kind
    if isinstance(a.get("minutes"), int) and 0 < a["minutes"] <= 1440:
        changes["duration_minutes"], before["duration_minutes"] = a["minutes"], (task.estimated_minutes or 0)
    if not changes:
        return {"error": "nothing to change was given"}
    scope = item.get("scope") or "shared"
    try:
        if scope == "private":
            edited = services.update_private_task(t.user, str(task.id), changes, task.version)
        else:
            edited, req = services.change_shared_task(t.user, str(task.id), changes, task.version, "")
            if req is not None:
                return {"asked": f"that is {services.md_address()}'s own work: {services.md_address()} has been asked"}
    except (services.ServiceError, ObjectDoesNotExist, ValueError) as exc:
        return {"error": f"could not change {task.title}: {getattr(exc, 'message', 'it was changed meanwhile')}"}
    t.refs.append({"type": "edited", "scope": scope, "id": str(task.id), "before": before})
    t.writes += 1
    t.label = t.label or changes.get("title") or task.title
    t.shown[str(task.id)] = int(edited.version)
    return {"done": True, "id": str(task.id), "title": changes.get("title") or task.title, "changed": sorted(changes)}


def _cancel_items(t: _Turn, a: dict) -> dict:
    items = [it for it in (t.item(i) for i in (a.get("ids") or [])[:20]) if it is not None]
    if not items:
        return {"error": "no open item with those ids in this thread"}
    for it in items:
        task = _task_of(t, it)
        stale = _stale(t, it, task) if task is not None else None
        if stale:
            return stale
    done, failed, requests = assistant._cancel_now(t.user, items)  # noqa: SLF001 — the one cancel path (undo-able)
    for d in done:
        t.shown.pop(str(d.get("id") or ""), None)
    if done:
        last = actions.last_done(t.user) or {}
        t.refs.extend(last.get("refs") or [])
        t.writes += len(done)
        t.label = t.label or done[0]["title"]
    out = {"cancelled": [d["title"] for d in done], "failed": [f["title"] for f in failed if f.get("why") != "panel"], "asked_md": requests}
    panel = [f for f in failed if f.get("why") == "panel"]
    if panel:
        out["in_panel"] = [{"title": f["title"], "with": f.get("who") or "the staff"} for f in panel]
        out["note"] = ("these are with the staff panel, which has no cancel: they cannot be taken back from here and stay with the "
                       "person until cancelled in the panel; say so plainly")
    return out


def _complete_item(t: _Turn, a: dict) -> dict:
    item = t.item(a.get("id"))
    task = _task_of(t, item) if item else None
    if item is None or task is None:
        return {"error": "no open item with that id in this thread"}
    stale = _stale(t, item, task)
    if stale:
        return stale
    t.shown.pop(str(task.id), None)
    scope = item.get("scope") or "shared"
    try:
        if scope == "private":
            services.update_private_task(t.user, str(task.id), {"status": Status.COMPLETED}, task.version)
            t.refs.append({"type": "edited", "scope": "private", "id": str(task.id), "before": {"status": item.get("status") or Status.OPEN}})
        else:
            _task, req = services.complete_shared_task(t.user, str(task.id), task.version)
            if req is not None:
                return {"asked": f"that is {services.md_address()}'s own work: {services.md_address()} has been asked to confirm"}
            t.refs.append({"type": "status", "id": str(task.id), "before": item.get("status") or Status.OPEN})
    except (services.ServiceError, ObjectDoesNotExist, ValueError) as exc:
        return {"error": f"could not complete {task.title}: {getattr(exc, 'message', 'it was changed meanwhile')}"}
    t.writes += 1
    t.label = t.label or task.title
    return {"done": True, "id": str(task.id), "title": task.title}


def _make_room(t: _Turn, a: dict) -> dict:
    d, tm = assistant._safe_date(str(a.get("date") or "")), assistant._safe_time(str(a.get("time") or ""))  # noqa: SLF001
    if not (d and tm):
        return {"error": "a date and a time are needed"}
    minutes = int(a["minutes"]) if isinstance(a.get("minutes"), int) and 0 < a["minutes"] <= 1440 else scheduling.minutes_for(Kind.MEETING, None)
    start = tu.combine_local(date.fromisoformat(d), time.fromisoformat(tm))
    exclude = [str(a["exclude_id"])] if a.get("exclude_id") else []
    plan = scheduling.push_plan(t.user, start, start + timedelta(minutes=minutes), services.get_prefs(t.user), exclude_ids=exclude)
    if plan is None:
        busy = scheduling.clashes(t.user, start, start + timedelta(minutes=minutes), services.get_prefs(t.user), exclude_ids=exclude)
        if not busy:
            return {"moved": [], "note": "the slot is free; nothing had to move"}
        return {"error": "the others cannot be moved on (an urgent meeting, or the day would run out): ask the speaker"}
    olds = {c["id"]: tu.to_local(c["start"]) for c in scheduling.commitments(t.user, start.date()) if c.get("id")}  # for undo
    failed = assistant._apply_moves(t.user, plan)  # noqa: SLF001
    moved = []
    for m in plan:
        if m["title"] in failed:
            continue
        t.shown.pop(str(m["id"]), None)  # moved on: seen again before any further change to it
        old = olds.get(m["id"])
        t.refs.append({"type": "moved", "scope": m["scope"], "id": m["id"],
                       "before": {"due_date": old.date().isoformat() if old else "", "due_time": old.strftime("%H:%M") if old else ""}})
        moved.append({"id": m["id"], "title": m["title"], **_when(m["due_date"], m["due_time"])})
    t.writes += len(moved)
    t.made_room = True  # the speaker's "baaki aage kar do": the item that wanted the slot may now take it (force)
    return {"moved": moved, "failed": failed}


def _free_slot(t: _Turn, a: dict) -> dict:
    day = ask._day_of(str(a.get("day") or "today"), t.facts.today) or t.facts.today  # noqa: SLF001
    minutes = int(a["minutes"]) if isinstance(a.get("minutes"), int) and 0 < a["minutes"] <= 1440 else scheduling.minutes_for(Kind.MEETING, None)
    after = assistant._safe_time(str(a.get("after_time") or ""))  # noqa: SLF001
    not_before = tu.combine_local(day, time.fromisoformat(after)) if after else (t.facts.now if day == t.facts.today else None)
    sug = scheduling.suggest(t.user, minutes=minutes, prefs=services.get_prefs(t.user), day=day, not_before=not_before)
    if not sug:
        return {"free": None, "note": "no free stretch of that length in the coming days"}
    return {"free": {"date": sug["due_date"], "time": sug["due_time"], **_when(sug["due_date"], sug["due_time"])}}


def _engine_draft(t: _Turn, name: str, form: dict, send_now: bool = False) -> dict:
    """A form for the fixed engine (work for people, a message, a reminder, a memory): its own routing, checks and
    categories are reused as they are. A thing saved at once comes back as a fact with the engine's line. A card (a
    list to send, a question) stays on the phone, and the model writes the line said with it (his ask, 27 Nov 2026:
    the brain decides what is spoken, never a read-back of the list); with send_now a clean list is sent at once."""
    from . import livevoice  # noqa: PLC0415 — livevoice imports this module
    cmd = livevoice.cmd_for(t.user, name, {**form, "said": t.text})
    cmd.pop("_said", None)
    draft = assistant.build_draft(t.user, t.text, t.previous, t.history, "", None, include_private=t.include_private,
                                  pending=None, screen=t.screen, cmd=cmd)
    if draft.get("booked") or draft.get("reminder_saved") or draft.get("saved_now"):
        t.writes += 1
        t.undo = t.undo or bool(draft.get("undo"))
        last = actions.last_done(t.user) or {}
        t.refs.extend(r for r in (last.get("refs") or []) if r not in t.refs)
        return {"done": True, "said": draft.get("spoken_reply") or "", "said_hi": draft.get("reply_hi") or ""}
    facts = _card_facts(draft)
    if send_now and not facts.get("needs"):
        return _send_card_now(t, draft, facts)
    t.draft = draft
    if facts.get("needs"):
        facts["note"] = "the card waits on the phone: ask the one question in your own words (one line), nothing is sent yet"
    else:
        facts["note"] = ("the list is on the phone and nothing is sent yet: ask one short question naming only the people "
                         "('Nikki, Priya aur Gauri — bhej dun?'); his next yes sends all of them")
    return facts


def _card_facts(draft: dict) -> dict:
    """What a card on the phone holds, as plain facts for the model: each item's person, words and time, and what
    the card still needs (an unknown name, a clash) before it can go."""
    items = [draft] + [b for b in (draft.get("batch") or []) if isinstance(b, dict)]
    rows = []
    for it in items:
        who = [str(a.get("name") or "") for a in (it.get("assignees") or []) if isinstance(a, dict)]
        if it.get("staff"):
            who.append(str((it.get("staff") or {}).get("name") or ""))
        if it.get("team"):
            who.append(str((it.get("team") or {}).get("label") or "the team"))
        rows.append({"to": ", ".join(w for w in who if w) or str(it.get("staff_name") or ""),
                     "what": it.get("message") if it.get("action") == "message" else it.get("title") or "",
                     "when": it.get("due_label") or "", "kind": it.get("kind") or ""})
    needs = ""
    if draft.get("needs_clarification"):
        needs = draft.get("question") or draft.get("clarification_question") or "the card needs an answer"
    elif (draft.get("schedule") or {}).get("question"):
        needs = (draft.get("schedule") or {}).get("question") or ""
    out = {"card": True, "items": rows, "people": sorted({r["to"] for r in rows if r["to"]})}
    if needs:
        out["needs"] = needs
    return out


def _send_card_now(t: _Turn, draft: dict, facts: dict) -> dict:
    """The same work for several people (send_now): the list is sent at once, every item by the path its yes would
    take (the team's work and messages together, staff of the panel through the gateway)."""
    items = [draft] + [b for b in (draft.get("batch") or []) if isinstance(b, dict)]
    team = {"private_task", "md_request", "message"} | actions.PERSON_ACTIONS | set(actions.LEGACY)
    sent, failed = [], []
    # A long list for the staff panel is queued, not carried one by one while he waits: the worker sends it within
    # seconds and the list on the phone shows each item reach the panel (his rule, 28 Nov 2026: the talk goes on).
    queued = sum(1 for it in items if it.get("action") == "delegation") >= QUEUE_FROM
    together = [it for it in items if it.get("action") in team]
    if together:
        r = actions.run_card(t.user, {**together[0], "batch": together[1:]})
        t.refs.extend(x for x in (r.get("undo") or []) if x not in t.refs)
        failed += [{"what": title, "why": why} for title, why in r.get("failed") or []]
        missed = {x for x, _m in r.get("failed") or []}  # named as run_card names them
        sent += [{"to": f["to"], "what": f["what"]} for it, f in zip(items, facts["items"])
                 if it.get("action") in team and actions.item_name(it) not in missed]
    for it, f in zip(items, facts["items"]):
        if it.get("action") not in ("delegation", "team_delegation"):
            continue
        data = actions._task_data(it)  # noqa: SLF001 — the card's own reading of the item
        try:
            if it["action"] == "delegation":
                staff = services.staff_qs().get(id=(it.get("staff") or {})["id"])
                task, command = services.delegate_to_staff(t.user, data, staff, category_key=it.get("category_key") or "",
                                                           description=it.get("transcript") or t.text, deliver=not queued)
                if command.state == command.State.REJECTED:
                    task.delete()
                    failed.append({"what": f["what"], "why": command.error_message or "the staff app did not accept it"})
                    continue
                t.refs.append({"type": "shared", "id": str(task.id)})
            else:
                ids = [m["id"] for m in (it.get("team") or {}).get("members", [])]
                r = services.delegate_to_team(t.user, data, ids, category_key=it.get("category_key") or "", description=it.get("transcript") or t.text)
                failed += [{"what": f["what"], "why": f"not given to {x['name']}"} for x in r.get("not_assigned") or []]
                t.refs.extend({"type": "shared", "id": str(x["id"])} for x in r.get("assigned") or [] if x.get("id"))
            sent.append({"to": f["to"], "what": f["what"]})
        except (services.ServiceError, ObjectDoesNotExist, KeyError, ValueError) as exc:
            failed.append({"what": f["what"], "why": getattr(exc, "message", "it could not be sent")})
    if not sent and not failed:
        # Nothing here knew how to send this card (a kind the engine made that is not work for people): it stays
        # on the phone for his yes, as a list, rather than vanish.
        t.draft = draft
        return {**facts, "note": "the list is on the phone and nothing is sent yet: ask one short question naming only the people; his next yes sends all of them"}
    t.writes += len(sent)
    t.label = t.label or (sent[0]["what"] if sent else "")
    people = sorted({s["to"] for s in sent if s["to"]})
    if queued and sent:
        # The line is the server's (3 Dec 2026): the round ends here instead of a second round that only words it.
        who = ", ".join(people)
        n = len(sent)
        said = f"Sending {n} task{'s' if n != 1 else ''} to {who}." + (" Not sent: " + ", ".join(f["what"] for f in failed) + "." if failed else "")
        said_hi = f"{who} को {n} काम भेज रहा हूँ।" + (" नहीं गया: " + ", ".join(f["what"] for f in failed) + "।" if failed else "")
        return {"done": bool(sent), "sent": sent, "people": people, "failed": failed, "on_the_way": True, "said": said, "said_hi": said_hi,
                "note": "the panel items are on their way (the worker delivers them within seconds; the list on the phone shows each one "
                        "reach the panel): the line says they are being sent, never that they have reached"}
    out = {"done": bool(sent), "sent": sent, "people": people, "failed": failed,
           "note": "say one line naming the people it went to" + (", and name what failed" if failed else "")}
    if sent and not failed:
        # The engine's own line ("Sent to Anil Verma." / "Anil Verma को भेज दिया।", actions._sent_line), so a clean send
        # ends the round even when the model gave no said_if_done (29 Nov 2026: work for one staff member took two
        # rounds, 10 s, on his live line).
        out["said"], out["said_hi"] = actions._sent_line([{"people": [s["to"]] if s["to"] else []} for s in sent])  # noqa: SLF001
    return out


def _give_work(t: _Turn, a: dict) -> dict:
    items = []
    for it in (a.get("items") or [])[:assistant.MAX_ITEMS]:
        if not isinstance(it, dict) or not str(it.get("title") or "").strip():
            continue
        items.append({"to": str(it.get("to") or ""), "what": str(it.get("title") or ""), "kind": it.get("kind"), "priority": it.get("priority"),
                      "notes": it.get("notes") or "", "amount": it.get("amount") or 0, "when_words": "",
                      "due_date": it.get("date") or "", "due_time": it.get("time") or "", "in_minutes": it.get("in_minutes") or 0})
    if not items:
        return {"error": "no work item was given"}
    # Sent at once whatever the model said about send_now, one item or many, staff of the panel included (his rule,
    # 28 Nov 2026: no "bhej dun?", no list waiting for a yes); the engine still holds back an item that needs an
    # answer (an unknown person, a clash).
    return _engine_draft(t, "give_work", {"items": items}, send_now=True)


def _send_message(t: _Turn, a: dict) -> dict:
    text = " ".join(str(a.get("text") or "").split())
    if not text:
        return {"error": "the message has no words"}
    return _engine_draft(t, "send_message", {"to": [str(x) for x in (a.get("to") or [])], "text": text, "when_words": "",
                                             "due_date": a.get("date") or "", "due_time": a.get("time") or ""})


def _send_whatsapp(t: _Turn, a: dict) -> dict:
    """A WhatsApp text (core/whatsapp.py): the number from JARVIS's own data or said outright, the words as the model
    wrote them from the sentence, sent now or held until the moment said (the server's reading of the time words
    first, as the other tools do; a moment already past means now). A held text is an undo ref; a sent one cannot be
    unsent, and the facts say so. The API's refusal, or a slip it calls temporary, reaches the model as the fact it is."""
    if not whatsapp.enabled():
        return {"error": "WhatsApp is not set up on this server"}
    text = str(a.get("text") or "").strip()
    if not text:
        return {"error": "the message has no words"}
    to = " ".join(str(a.get("to") or "").split())
    try:
        number, who = whatsapp.number_for(t.user, to)
    except services.ServiceError as err:
        return {"error": err.message, **err.extra}
    if not number:
        return {"error": f"{who}'s number is not known to JARVIS" if who else f"nobody called {to} is known to JARVIS, and no number was said",
                "note": "nothing was sent: ask for the number in ONE line, in your own words, offering to save the person in the contact "
                        "list (save_contact) so it is there next time; when the number comes with the name, save_contact and "
                        "send_whatsapp in the same round"}
    from . import livevoice  # noqa: PLC0415 — livevoice imports this module
    read = livevoice.when_from_words(str(a.get("when_words") or ""))
    d = read["due_date"] or assistant._safe_date(str(a.get("date") or ""))  # noqa: SLF001
    tm = read["due_time"] or assistant._safe_time(str(a.get("time") or ""))  # noqa: SLF001
    send_at = None
    if d or tm:
        day = date.fromisoformat(d) if d else t.facts.today
        send_at = tu.combine_local(day, time.fromisoformat(tm) if tm else services.DATE_ONLY_REMINDER_TIME)
    try:
        row = whatsapp.schedule(number, text, send_at, user=t.user, about=who)
    except services.ServiceError as err:
        return {"error": err.message}
    name = who or whatsapp.shown(number)
    fact = {"to": name, "number": whatsapp.shown(number), "status": row.status.lower()}
    if row.status == row.Status.FAILED:  # refused by the API: nothing stands, so nothing was done
        return {**fact, "done": False, "error": row.error, "note": "not sent: say the reason in one line"}
    t.writes += 1
    t.label = t.label or f"WhatsApp to {name}"
    # The line is the server's (3 Dec 2026): it ends the turn in this round (no second round to word it), and it can
    # only say what the row says.
    if row.status == row.Status.SENT and not row.api_message_id:
        # Taken by the service with no message id (10 Dec 2026: "sent" was said on an empty reply and nothing arrived):
        # the line says what is known, no more.
        return {**fact, "done": True, "said": f"Handed to WhatsApp for {name}, not confirmed.", "said_hi": f"{name} को WhatsApp दे दिया, confirm नहीं हुआ।",
                "note": "the WhatsApp service took it but gave no message id, so delivery is not confirmed; it cannot be unsent"}
    if row.status == row.Status.SENT:
        return {**fact, "done": True, "said": f"Sent to {name} on WhatsApp.", "said_hi": f"{name} को WhatsApp भेज दिया।",
                "note": "sent on WhatsApp; a sent message cannot be unsent"}
    if row.status == row.Status.QUEUED:
        t.refs.append({"type": "whatsapp", "id": str(row.id)})  # not gone yet: undo cancels it
        if row.attempts == 0:
            local = tu.to_local(row.send_at)
            en_day, hi_day = _day_phrase(local.date(), t.facts.today)
            return {**fact, "done": True, **_when(local.date().isoformat(), local.strftime("%H:%M")),
                    "said": f"I'll WhatsApp {name} {en_day} at {tu.fmt_time(local)}.",
                    "said_hi": f"{name} को {hi_day} {tu.fmt_time_hi(local)} WhatsApp भेज दूँगा।",
                    "note": "held: JARVIS itself sends it on WhatsApp at that moment; nothing more is needed from anyone, "
                            "no confirmation is pending; undo takes it back"}
        return {**fact, "done": False, "error": row.error,
                "note": "the WhatsApp service is down for the moment; JARVIS tries again by itself within a minute (three tries in all): say so in one line"}
    return {**fact, "done": False, "error": row.error or "it was cancelled", "note": "not sent: say so in one line"}


_HI_WEEKDAYS = ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"]


def _day_phrase(day: date, today: date) -> tuple[str, str]:
    """(English, Hindi) for a day as people say it: today / tomorrow / the weekday / the date."""
    if day == today:
        return "today", "आज"
    if day == today + timedelta(days=1):
        return "tomorrow", "कल"
    if 0 < (day - today).days < 7:
        return f"on {day:%A}", f"{_HI_WEEKDAYS[day.weekday()]} को"
    return f"on {day.day} {day:%B}", f"{day.day} {day:%B} को"


def _set_reminder(t: _Turn, a: dict) -> dict:
    return _engine_draft(t, "remind_me", {"what": str(a.get("what") or "Reminder"), "when_words": "", "in_minutes": a.get("in_minutes") or 0,
                                          "due_date": a.get("date") or "", "due_time": a.get("time") or ""})


def _undo(t: _Turn, _a: dict) -> dict:
    try:
        out = actions.undo_last(t.user)
    except services.ServiceError as err:
        return {"error": err.message}
    return {"done": True, "said": out.get("en") or "", "said_hi": out.get("hi") or "", "undone": out.get("undone")}


def _remember(t: _Turn, a: dict) -> dict:
    return _engine_draft(t, "remember", {"fact": str(a.get("fact") or "")})


def _forget(t: _Turn, a: dict) -> dict:
    out = memory.forget(t.user, str(a.get("words") or ""))
    if out.get("done"):
        t.writes += 1
        t.label = t.label or "Forgot"
        if not out.get("forgotten"):
            out["note"] = "nothing kept matched these words: say so in a few words"
    return out


def _save_contact(t: _Turn, a: dict) -> dict:
    """A person for the contact list, with their WhatsApp number when given (29 Nov 2026)."""
    try:
        c = services.add_contact(t.user, str(a.get("name") or ""), str(a.get("note") or ""), str(a.get("phone") or ""))
    except services.ServiceError as err:
        return {"error": err.message}
    t.writes += 1
    t.label = t.label or f"Contact {c['name']}"
    return {"done": True, "contact": c["name"], "number": c.get("phone_shown") or "",
            "note": "saved in the contact list; a WhatsApp to this name goes to that number from now on" if c.get("phone")
            else "saved in the contact list without a number"}


def _answer_asked(t: _Turn, a: dict) -> dict:
    """The speaker's yes / no / later to what JARVIS asked: recorded here; the phone (or the closed-app conversation)
    then reads, acts or snoozes exactly as it does for a yes it understood itself. The brain's own open ask (a clash,
    a which-one, a confirmation; a server row) is applied here from its stored plan."""
    if t.ask_row is not None:
        return _answer_brain_ask(t, a)
    if t.expired_ask is not None and not t.asked:
        return {"error": "that question ran out: ask it again before acting on a late answer"}
    if not t.asked:
        return {"error": "nothing was asked"}
    decision = str(a.get("decision") or "").lower()
    if decision not in ("yes", "no", "later"):
        return {"error": "decision must be yes, no or later"}
    out: dict = {"decision": decision, "kind": t.asked.get("kind")}
    if decision == "later":
        prefs = services.get_prefs(t.user)
        minutes = a.get("minutes") if isinstance(a.get("minutes"), int) and 0 < a["minutes"] <= 24 * 60 else int(prefs.get("snoozeMinutes") or 15)
        until = (t.facts.now + timedelta(minutes=minutes)).replace(microsecond=0)
        out["minutes"], out["until"] = minutes, until.isoformat()
    which = [str(x) for x in (a.get("which") or []) if str(x)]
    if which and t.asked.get("kind") == "offer" and decision == "yes":
        known = {str(i.get("id")) for i in (t.asked.get("items") or []) if isinstance(i, dict)}
        picked = [x for x in which if x in known]
        if not picked:
            return {"error": "none of those ids is in the count: use the ids as listed in <asked>"}
        out["which"] = picked
    t.answered = out
    fact = {"done": True, "decision": decision}
    if "until" in out:
        fact["until"] = tu.fmt_time(datetime.fromisoformat(out["until"]))
        fact["until_hi"] = tu.fmt_time_hi(datetime.fromisoformat(out["until"]))
    if "which" in out:
        fact["reading"] = out["which"]
    fact["note"] = "say one short word or line; the phone reads or acts now"
    return fact


def _plan_changed(t: _Turn, versions: dict) -> list[dict]:
    """The items of a stored plan whose version moved since the plan was made: fresh briefs of them, or []."""
    changed = []
    for sid, seen in (versions or {}).items():
        item = t.item(sid)
        if item is None or int(item.get("version") or -1) != int(seen):
            changed.append(t.facts.brief(item) if item else {"id": sid, "gone": True})
    return changed


def _close_ask(row: PendingAsk | None, status: str) -> None:
    if row is None or row.status != PendingAsk.Status.OPEN:
        return
    row.status = status
    row.answered_at = tu.now_local() if status == PendingAsk.Status.ANSWERED else None
    row.save(update_fields=["status", "answered_at"])


def _answer_brain_ask(t: _Turn, a: dict) -> dict:
    """The answer to the brain's own open question, carried out from the plan stored with it (28 Nov 2026): a clash's
    suggested time, the asked time anyway, the others pushed on, or left alone; a which-one's chosen items; a
    confirmation's yes. The items' versions are checked first: anything that moved meanwhile comes back fresh and
    the ask is closed, so the model asks again instead of acting on an old picture."""
    row = t.ask_row
    assert row is not None
    plan = row.plan or {}
    decision = str(a.get("decision") or "").lower()
    option = str(a.get("option") or "").lower()
    which = [str(x) for x in (a.get("which") or []) if str(x)]
    if decision == "no" or option == "no":
        _close_ask(row, PendingAsk.Status.ANSWERED)
        t.ask_row = None
        return {"done": True, "decision": "no", "note": "left as it was; say so in a few words"}
    changed = _plan_changed(t, plan.get("versions") or {})
    if changed:
        _close_ask(row, PendingAsk.Status.SUPERSEDED)
        t.ask_row = None
        return {"changed": True, "items": changed, "note": "something moved since the question was asked: nothing was done; look again and ask once more if needed"}
    if row.kind == PendingAsk.Kind.CLASH:
        tool, args = str(plan.get("tool") or ""), dict(plan.get("args") or {})
        fn = _WRITES.get(tool)
        if fn is None or tool not in ("move_item", "create_item"):
            _close_ask(row, PendingAsk.Status.SUPERSEDED)
            t.ask_row = None
            return {"error": "the stored plan cannot be run; do it with the tools"}
        if option == "suggested" or (decision == "yes" and option not in ("force", "make_room")):
            if not plan.get("suggested"):
                return {"error": "no suggested time was offered: use option force or make_room, or a tool with a time"}
            args.update(plan["suggested"])
        elif option == "force":
            args["force"] = True
        elif option == "make_room":
            room = _make_room(t, {"date": args.get("date"), "time": args.get("time"), "exclude_id": plan.get("target") or ""})
            if room.get("error"):
                return room
            args["force"] = True
        else:
            return {"error": "say which: option suggested, force or make_room, or decision no"}
        out = fn(t, args)
        if out.get("done"):
            _close_ask(row, PendingAsk.Status.ANSWERED)
            t.ask_row = None
        return out
    if row.kind == PendingAsk.Kind.WHICH:
        allowed = [str(o.get("id")) for o in (row.options or []) if isinstance(o, dict) and o.get("id")]
        chosen = [x for x in which if x in allowed] or ([allowed[0]] if decision == "yes" and len(allowed) == 1 else [])
        if not chosen:
            return {"error": "none of those ids is among the choices: use the ids as listed in <asked>", "choices": allowed}
        then = plan.get("then") if isinstance(plan.get("then"), dict) else None
        _close_ask(row, PendingAsk.Status.ANSWERED)
        t.ask_row = None
        if then and _WRITES.get(str(then.get("tool") or "")) and then["tool"] in _SURE_WRITES:
            results = []
            for sid in chosen:
                args = dict(then.get("args") or {})
                args["ids" if then["tool"] == "cancel_items" else "id"] = [sid] if then["tool"] == "cancel_items" else sid
                results.append(_WRITES[then["tool"]](t, args))
            return {"chosen": chosen, "results": results}
        return {"chosen": chosen, "note": "do the instruction on these with the tools now"}
    # a confirmation
    then = plan.get("then") if isinstance(plan.get("then"), dict) else None
    _close_ask(row, PendingAsk.Status.ANSWERED)
    t.ask_row = None
    if decision == "yes" and then and _WRITES.get(str(then.get("tool") or "")):
        return _WRITES[then["tool"]](t, dict(then.get("args") or {}))
    return {"done": True, "decision": decision or "yes", "note": "confirmed; do what was confirmed with the tools now" if not then else "done"}


def _old_engine(t: _Turn, a: dict) -> dict:
    """The fixed engine's own work. With the action named (a screen action, the briefing, the end, dismiss, a setting)
    the engine's form is filled here and it acts at once (28 Nov 2026: "open settings" cost 7 s while the old reader
    re-read the sentence); with nothing named it reads the sentence itself, as before."""
    from . import livevoice  # noqa: PLC0415 — livevoice imports this module

    cmd = None
    if a.get("screen") in assistant._SCREEN_ACTIONS:  # noqa: SLF001
        cmd = livevoice.cmd_for(t.user, "screen", {"action": a["screen"], "which_id": str(a.get("item_id") or ""), "said": t.text})
    elif a.get("briefing") is True:
        cmd = livevoice.cmd_for(t.user, "briefing", {"said": t.text})
    elif a.get("end") is True:
        cmd = livevoice.cmd_for(t.user, "end", {"said": t.text})
    elif a.get("dismiss") is True:
        cmd = livevoice.cmd_for(t.user, "dismiss", {"said": t.text})
    elif str(a.get("setting_key") or "").strip():
        cmd = livevoice.cmd_for(t.user, "setting", {"key": str(a["setting_key"]).strip(), "value": str(a.get("setting_value") or "").strip(), "said": t.text})
    if cmd is not None:
        cmd.pop("_said", None)
    draft = assistant.build_draft(t.user, t.text, t.previous, t.history, "", None, include_private=t.include_private,
                                  pending=None, screen=t.screen, cmd=cmd, engine_only=True)
    t.draft = draft
    t.engine_answer = True  # a setting, a screen action: the engine's own line is the answer
    return {"card": True, "said": draft.get("question") or draft.get("spoken_reply") or "", "note": "the fixed engine answered; say nothing more"}


# The changes a sure line may be given with (said_if_done): their results say done plainly, or come back as a fact.
_SURE_WRITES = {"create_item", "move_item", "edit_item", "cancel_items", "complete_item", "set_reminder", "give_work",
                "answer_asked",  # a yes / no / later to the phone's question reports done plainly (29 Nov 2026: it took two rounds, 6.7 s)
                "save_contact"}
# The writes whose result carries the engine's own line ("said"): that line ends the turn when everything was done.
_SAID_WRITES = {"give_work", "send_message", "send_whatsapp", "set_reminder", "remember",
                "undo"}  # the engine says what it took back (29 Nov 2026: "undo karo" took two rounds, 10.7 s, in the bank)
def _offer(t: _Turn, a: dict) -> dict:
    """A yes to an offer JARVIS made at the end of an answer (core/suggest.py, 12 Dec 2026): the plan kept with it,
    checked again and done once. Never a tool of the model's; only a kept offer's plan names it."""
    from . import suggest  # noqa: PLC0415 — suggest builds on this module's neighbours
    return suggest.carry_out(t, a)


_WRITES = {"create_item": _create_item, "move_item": _move_item, "edit_item": _edit_item, "cancel_items": _cancel_items,
           "complete_item": _complete_item, "make_room": _make_room, "free_slot": _free_slot, "give_work": _give_work,
           "send_message": _send_message, "send_whatsapp": _send_whatsapp, "set_reminder": _set_reminder, "undo": _undo, "remember": _remember,
           "forget": _forget, "save_contact": _save_contact, "old_engine": _old_engine, "answer_asked": _answer_asked, "offer": _offer}


def _tools() -> list:
    """The tools offered this turn: all of them (the compact brain's slim set under JARVIS_AI_COMPACT), less send_whatsapp
    while WhatsApp is not set up (core/whatsapp.py)."""
    base = compact_tools() if compact() else TOOLS
    return base if whatsapp.enabled() else [x for x in base if x["name"] != "send_whatsapp"]


def run_tool(t: _Turn, name: str, args: dict) -> dict:
    fn = _WRITES.get(name)
    if fn is None:
        return ask.run_lookup(t.facts, name, args)
    t.tried_write = True
    try:
        return fn(t, args if isinstance(args, dict) else {})
    except Exception:  # noqa: BLE001 — one failed tool must not end the turn; the model is told
        log.exception("act tool %s failed", name)
        return {"error": f"{name} failed on the server"}


# ------------------------------------------------------------------------------------------------- the thread
def _open_items_text(t: _Turn) -> str:
    """The open items with their ids, the way the brain has always seen them, so most sentences need no lookup.
    Returns the text and the items listed; `facts.known` is left as it was (the items count as seen only when the
    block is actually sent: core/act.py _turn_message)."""
    dash = t.facts.dash
    parts = []
    listed: list[dict] = []
    before = set(t.facts.known)
    for key, label in (("overdue", "late"), ("today", "today"), ("upcoming", "coming up"), ("anytime", "no date"),
                       ("given_tasks", "given by the speaker"), ("delegated", "with staff")):
        rows = [i for i in (dash.get(key) or []) if t.facts.keep(i) and i.get("status") not in (Status.COMPLETED, Status.CANCELLED)]
        if not rows:
            continue
        lines = []
        per_list = _lim("OPEN_ITEMS_PER_LIST")
        for i in rows[:per_list]:
            listed.append(i)
            b = t.facts.brief(i)
            bits = [b["kind"].lower()]
            if b.get("start"):
                bits.append(b["start"] + (f" ({b['minutes']} min)" if b.get("minutes") else ""))
            elif b.get("when"):
                bits.append(b["when"])
            if b.get("for"):
                bits.append("for " + b["for"])
            if b.get("personal"):
                bits.append("personal")
            lines.append(f"[{b['id']}] {b['title']} ({', '.join(bits)})")
        more = f" (+{len(rows) - per_list} more: use diary / search)" if len(rows) > per_list else ""
        parts.append(f"{label}: " + "; ".join(lines) + more)
    for sid in [k for k in t.facts.known if k not in before]:
        del t.facts.known[sid]
    if not parts:
        return "nothing open", listed
    # Said so the model answers a count or a "what is today" from the list in front of it, without a lookup round
    # that costs seconds (28 Nov 2026): a list without "+N more" is the whole list.
    parts.append("(These lists are complete: a list without '+N more' holds everything open of its kind, so counts and today's "
                 "plan can be answered from them; a lookup is needed only for what is not listed.)")
    return "\n".join(parts), listed


def _seen(t: _Turn, items) -> None:
    """These items are in front of the model now: their versions are what a later change is checked against."""
    for i in items:
        if isinstance(i, dict) and i.get("id") is not None and i.get("version") is not None:
            t.shown[str(i["id"])] = int(i["version"])


def _sync_seen(t: _Turn) -> None:
    """Everything a lookup brought into facts.known this turn (evidence, a tool result) counts as seen."""
    _seen(t, t.facts.known.values())


def _label_of(t: _Turn, sid: str) -> str:
    item = t.item(sid)
    return str(item.get("title") or "")[:60] if item else ""


def _ask_text_from_row(t: _Turn) -> str:
    """The brain's own open question (a server row), for the turn: what it asked and the ways it may be answered."""
    row = t.ask_row
    if row is None:
        exp = t.expired_ask
        if exp is None:
            return ""
        return (f'<asked status="expired" kind="{exp.kind}">JARVIS asked a while ago: "{(exp.spoken or "")[:200]}" and the question ran out: '
                "a late answer is never acted on; ask again in one line if the speaker still means it</asked>")
    plan = row.plan or {}
    if row.kind == PendingAsk.Kind.CLASH:
        bits = []
        if plan.get("suggested"):
            bits.append(f"option suggested = {_when(plan['suggested']['date'], plan['suggested']['time'])['when']}")
        bits.append("option force = the asked time anyway")
        bits.append("option make_room = the others pushed on, then the asked time")
        bits.append("decision no = leave it as it is")
        blockers = "; ".join(f"[{b}] {_label_of(t, b)}" for b in plan.get("blockers") or [])
        target = plan.get("target") or ""
        return (f'<asked kind="clash">JARVIS asked: "{(row.spoken or "")[:200]}" (about [{target}] {_label_of(t, target)}; in the way: {blockers}). '
                "The speaker's words are most likely the answer: answer_asked with " + ", ".join(bits) + ". A time said outright "
                "(\"6 baje rakho\") = move_item / create_item with that time as usual.</asked>")
    if row.kind == PendingAsk.Kind.WHICH:
        rows = "; ".join(f"[{o.get('id')}] {_label_of(t, str(o.get('id')))}" for o in (row.options or []) if isinstance(o, dict) and o.get("id"))
        return (f'<asked kind="which_one">JARVIS asked which one: "{(row.spoken or "")[:200]}" — the choices: {rows}. The speaker names '
                "one or more (\"pehli\", \"Monday wali\", \"dono\") or declines: answer_asked with which = the chosen ids (the stored "
                "instruction then runs on them), or decision no.</asked>")
    return (f'<asked kind="confirm">JARVIS asked before changing something: "{(row.spoken or "")[:200]}". A yes in any words: answer_asked '
            "yes (the change runs); a no: decision no.</asked>")


def set_focus(user: User, item_id: str, scope: str, title: str = "") -> None:
    """The phone says what it just spoke about or opened (a tap on an item, 29 Nov 2026): that item is the focus, so
    the next sentence's "isko" / "ye" is it and not whatever the thread last touched ("isko 5 baje kar do" after the
    phone had said "Meeting with Sharma ji, 6 PM" moved a WhatsApp task). The fixed engine's own cursor follows too."""
    scope = scope if scope in ("private", "shared") else "shared"
    state, _created = BrainRefs.objects.get_or_create(user=user)
    if state.focus and str(state.focus.get("id")) != str(item_id):
        state.secondary = state.focus
    state.focus = {"id": str(item_id), "scope": scope}
    state.save(update_fields=["focus", "secondary", "updated_at"])
    if title:
        services.remember_last_view(user, {"kind": "focus"}, title, has_private=scope == "private",
                                    items=[{"id": str(item_id), "title": title, "scope": scope}], cursor=0)


def _refs_text(t: _Turn) -> str:
    """What "isko", "usko" and "pehli / uske baad wali" point at, from the server's own record of the conversation."""
    s = t.state
    if s is None:
        return ""
    bits = []
    for name, ref in (("focus", s.focus), ("secondary", s.secondary)):
        sid = str((ref or {}).get("id") or "")
        label = _label_of(t, sid) if sid else ""
        if sid and label:
            bits.append(f'{name}="[{sid}] {label}"')
    if isinstance(s.last_list, dict) and s.last_list.get("ids"):
        rows = [f"[{sid}] {_label_of(t, str(sid))}" for sid in s.last_list["ids"][:12] if _label_of(t, str(sid))]
        if rows:
            bits.append(f'last_list day="{s.last_list.get("day") or ""}" in order: ' + "; ".join(rows))
    if not bits:
        return ""
    return "<refs " + " ".join(bits[:2]) + (">" + bits[2] + "</refs>" if len(bits) > 2 else "/>")


def _asked_text(t: _Turn) -> str:
    """What JARVIS just asked and is waiting on, for the turn: the count with its items and their ids, a
    reminder's question, or the card on the phone."""
    a = t.asked or {}
    kind = str(a.get("kind") or "")
    if kind == "offer":
        rows = []
        for i in (a.get("items") or [])[:20]:
            if not isinstance(i, dict):
                continue
            q = i.get("question") if isinstance(i.get("question"), dict) else None
            bits = [str(i.get("what") or i.get("kind") or "item")]
            if i.get("from"):
                bits.append("from " + str(i["from"]))
            line = f"[{i.get('id')}] {' '.join(bits)}: \"{str(i.get('title') or '')[:80]}\""
            if q and q.get("en"):
                line += f" (its question: {q['en']})"
            rows.append(line)
        text = str(a.get("text") or "")
        return f'<asked kind="count">JARVIS asked: "{text}" — waiting: ' + "; ".join(rows) + "</asked>"
    if kind == "question":
        q = a.get("question") if isinstance(a.get("question"), dict) else {}
        return (f'<asked kind="question">JARVIS asked: "{q.get("en") or a.get("text") or ""}" about "{str(a.get("title") or "")[:80]}"'
                f' (a {q.get("kind") or "yes or no"} question)</asked>')
    if kind == "card":
        from . import conversation  # noqa: PLC0415 — conversation imports this module
        try:
            about = conversation._describe(t.pending) if t.pending else ""  # noqa: SLF001
        except Exception:  # noqa: BLE001 — a card shape it cannot describe
            about = ""
        return f'<asked kind="card">A card waits on the phone for a yes: {about or str(a.get("text") or "")}</asked>'
    if kind == "choice":
        # "Which one?" from the fixed engine (28 Nov 2026): the answer is read here, with the choices' ids, so the
        # thing asked for is done on the one named ("Monday wali", "pehli", "dono") instead of a second reading.
        rows = [f"[{i.get('id')}] {str(i.get('title') or '')[:80]}" for i in (a.get("items") or [])[:20] if isinstance(i, dict)]
        return (f'<asked kind="choice">JARVIS asked which one it should act on (the instruction was: "{str(a.get("text") or "")[:200]}"): '
                + "; ".join(rows) + "</asked>")
    return ""


_OPEN_ITEMS_BLOCK = re.compile(r"<open_items>\n(.*?)\n</open_items>", re.DOTALL)


def _last_open_items(thread: list | None) -> str:
    """The open-items text the model was last given in this thread (the newest turn message that carries one)."""
    for m in reversed(thread or []):
        if m.get("role") != "user":
            continue
        c = m.get("content")
        texts = [c] if isinstance(c, str) else [str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
        for text in texts:
            found = _OPEN_ITEMS_BLOCK.search(text)
            if found:
                return found.group(1)
    return ""


def _turn_message(t: _Turn, recap: str = "", correction: bool = False, thread: list | None = None) -> dict:
    now = t.facts.now
    head = [f'<turn now="{now.strftime("%A %d %B %Y, %H:%M")} (India)">']
    if recap:
        head.append(f"<earlier_today>{recap}</earlier_today>")
    if correction:
        head.append("<correction>the speaker is correcting your last reply or action</correction>")
    if not thread and not recap:
        # The day's first turn: where the last conversation left off, when it left something open (core/memory.py).
        left = memory.left_open(t.user, t.facts.today)
        if left is not None:
            start = tu.to_local(left.started_at)
            head.append(f'<left_off when="{start:%A %d %B}, {tu.fmt_time(start)}">{" ".join(left.open_text.split())[:300]}</left_off>')
    # The brain's own open question comes from its server row (28 Nov 2026); the phone's asked (an offer, a reminder's
    # question, a card) is read when there is none.
    asked_text = _ask_text_from_row(t) or (_asked_text(t) if t.asked else "")
    if asked_text:
        head.append(asked_text)
    refs = _refs_text(t)
    if refs:
        head.append(refs)
    screen = [{"id": i.get("id"), "title": i.get("title")} for i in ((t.screen or {}).get("items") or [])[:12] if isinstance(i, dict)]
    if screen:
        head.append("<on_screen>" + json.dumps(screen, ensure_ascii=False) + "</on_screen>")
        _seen(t, [t.item(i["id"]) for i in screen if i.get("id") and t.item(i["id"])])
    open_items, listed = _open_items_text(t)
    if thread and open_items == _last_open_items(thread):
        # The same lists as the model already has in this thread: not repeated (a few thousand tokens a turn that
        # slowed every reply and bloated the day's thread, 28 Nov 2026); the earlier block stands, ids included.
        head.append("<open_items>unchanged since the last turn in this thread: the lists given there still hold, with their ids</open_items>")
    else:
        head.append("<open_items>\n" + open_items + "\n</open_items>")
        _seen(t, listed)
    # The people, days and things the sentence names, already looked up (core/evidence.py): a plain question is
    # answered in this round instead of after a tool round.
    found = evidence.gather(t, thread)
    if found:
        head.append(found)
        _sync_seen(t)
    if whatsapp.enabled() and _WHATSAPP.search(t.text):
        # A nudge, not a decision (28 Nov 2026: the model once copied an earlier "I cannot send WhatsApp" from the
        # thread instead of using the tool): the tool is named here, the model still reads who and what.
        head.append("<note>WhatsApp is set up on this server: send_whatsapp sends a text to the number said now or earlier in this thread.</note>")
    head.append(f"<said>{t.text[:1500]}</said>\n</turn>")
    return {"role": "user", "content": [{"type": "text", "text": "\n".join(head)}]}


_WHATSAPP = re.compile(r"whats?\s*app|व्हाट्स\s*ऐप|व्हाट्सएप|वॉट्सऐप|वाट्सअप|वाट्सएप", re.IGNORECASE)


def _turn_starts(messages: list) -> list[int]:
    """The index of each turn's first message (a user message carrying <said>)."""
    starts = []
    for i, m in enumerate(messages):
        if m.get("role") != "user":
            continue
        c = m.get("content")
        texts = [c] if isinstance(c, str) else [str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
        if any("<said>" in t for t in texts):
            starts.append(i)
    return starts


def _load_thread(user: User, today: date) -> tuple[BrainThread, list, list, str]:
    """The day's thread: the whole of it (kept), the window the model reads, and the recap of what is before the
    window. A thread past THREAD_MAX_CHARS starts again with a recap; a window past WINDOW_TURNS turns moves so
    that KEEP_TURNS remain, the dropped turns folded into the recap (28 Nov 2026: a 40k-token day cost every round
    two seconds; the window moves rarely so the cached prefix holds between moves)."""
    row, _made = BrainThread.objects.get_or_create(user=user, day=today)
    try:
        messages = json.loads(row.messages_json or "[]")
    except ValueError:
        messages = []
    if not isinstance(messages, list):
        messages = []
    if len(row.messages_json or "") > THREAD_MAX_CHARS:
        row.recap = ((row.recap + " | " if row.recap else "") + _recap(messages))[-RECAP_CHARS:]
        row.anchor = 0
        return row, [], [], row.recap
    anchor = min(int(row.anchor or 0), len(messages))
    starts = [i for i in _turn_starts(messages) if i >= anchor]
    if len(starts) > _lim("WINDOW_TURNS"):
        new_anchor = starts[len(starts) - _lim("KEEP_TURNS")]
        folded = _recap(messages[anchor:new_anchor], last=0)
        row.recap = ((row.recap + " | " if row.recap else "") + folded)[-RECAP_CHARS:]
        row.anchor = anchor = new_anchor
    return row, messages, messages[anchor:], row.recap or ""


def _recap(messages: list, last: int = 10) -> str:
    """What was said and answered, in plain words: the last few lines for a thread that starts again, all of them
    (last=0) for the turns folded away when the window moves (RECAP_CHARS keeps the whole within bounds)."""
    lines = []
    for m in messages:
        content = m.get("content")
        if m.get("role") == "user" and isinstance(content, list):
            for block in content:
                if block.get("type") == "text":
                    said = re.search(r"<said>(.*?)</said>", block.get("text") or "", re.DOTALL)
                    if said:
                        lines.append("Speaker: " + said.group(1).strip()[:160])
        elif m.get("role") == "assistant" and isinstance(content, list):
            for block in content:
                if block.get("type") == "text":
                    data = _parse(block.get("text") or "")
                    said = _said_of(data) if data else ""
                    if said:
                        lines.append("JARVIS: " + said[:160])
    return " | ".join(lines[-last:] if last else lines)


def _said_of(data: dict) -> str:
    """The line the brain said, whichever shape it used: one `say` in the speaker's language (28 Nov 2026), or the
    older say_en / say_hi pair."""
    if not isinstance(data, dict):
        return ""
    return " ".join(str(data.get("say") or data.get("say_en") or data.get("say_hi") or "").split())


def _lines_of(data: dict) -> tuple[str, str]:
    """(en, hi) for the phone from the brain's reply: a `say` is one line in the speaker's script, Devanagari counting
    as the Hindi line; the older pair is taken as given, a Devanagari say_en moving over to hi."""
    if isinstance(data, dict) and str(data.get("say") or "").strip():
        say = " ".join(str(data["say"]).split())[:600]
        return ("", say) if ai_brain._DEVANAGARI.search(say) else (say, "")  # noqa: SLF001
    en = " ".join(str((data or {}).get("say_en") or "").split())[:600]
    hi = " ".join(str((data or {}).get("say_hi") or "").split())[:600]
    hi = hi if ai_brain._DEVANAGARI.search(hi) else ""  # noqa: SLF001
    if not hi and ai_brain._DEVANAGARI.search(en):  # noqa: SLF001
        en, hi = "", en
    return en, hi


def _blocks(content) -> list:
    return [b.model_dump(mode="json", exclude_none=True) if hasattr(b, "model_dump") else b for b in content]


def _with_cache(messages: list) -> list:
    """The thread as sent: the last block of the last message carries the cache mark, so the next turn pays only
    for its new words (the system prompt and the tools carry their own)."""
    if not messages:
        return messages
    out = [dict(m) for m in messages]
    last = out[-1]
    content = last.get("content")
    if isinstance(content, list) and content:
        blocks = [dict(b) for b in content]
        blocks[-1] = {**blocks[-1], "cache_control": {"type": "ephemeral"}}
        out[-1] = {**last, "content": blocks}
    return out


def _parse(raw: str) -> dict | None:
    text = (raw or "").strip()
    candidates = [text]
    found = _JSON.search(text)
    if found:
        candidates.append(found.group(0))
    for candidate in candidates:
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict) and (str(data.get("say") or data.get("say_en") or "").strip() or data.get("escalate") is True
                                       or data.get("silent") is True):
            return data
    return None


# ------------------------------------------------------------------------------------------------- the model
def _one_line(given: list[tuple[str, str, list]]) -> list[tuple[str, str, list]]:
    """The lines a round of changes is said with: the same line twice is one; two different things keep their two
    lines ("Nikki ko bhej diya." + "Reminder laga diya."); three or more are a batch, said with the last line alone
    (his rule, 30 Nov 2026)."""
    out: list[tuple[str, str, list]] = []
    for line in given:
        if out and (out[-1][0], out[-1][1]) == (line[0], line[1]):
            continue
        out.append(line)
    return out[-1:] if len(out) > 2 else out


def _model_turn(t: _Turn, model: str, system: list, thread: list, first: dict, started: float | None = None) -> tuple[dict | None, list]:
    """One model's reading of the turn: tool rounds until the reply. Returns (the answer object or None, the
    turn's messages as sent and received, for the thread). `started` is when the turn began: past TIME_BUDGET_SECONDS
    (or at the last round) the model gets no tools and is told to answer from what it has."""
    turn_messages = [first]
    client = _client()
    started = monotonic() if started is None else started
    cap = QUESTION_ROUNDS if getattr(t, "reads_only", False) else _lim("MAX_ROUNDS")
    for _round in range(cap):
        _check_cancelled(t)  # the phone withdrew the sentence (he went on talking): nothing more is asked or done for it
        extra: dict = {}
        if _round and (_round == cap - 1 or monotonic() - started > _lim("TIME_BUDGET_SECONDS")):
            # The lookups are over (his test, 28 Nov 2026: 45-68 s hunts through report after report while the phone
            # gave up at 30 s): this round answers from what it has, with no tool to call.
            turn_messages[-1]["content"].append({"type": "text", "text": _ANSWER_NOW})
            extra["tool_choice"] = {"type": "none"}
        t0 = monotonic()
        response = _create(client, model, extra, max_tokens=_lim("MAX_TOKENS"), system=system, messages=_with_cache(thread + turn_messages),
                           tools=_tools(), output_config={"effort": settings.JARVIS_AI_ACT_EFFORT})
        ai_usage.record(t.user, AiUsage.Kind.COMMAND, response)
        log.info("act round %s: %s %.1f s, %s %s, cached %s of %s", _round + 1, model, monotonic() - t0, response.stop_reason,
                 [b.name for b in response.content if getattr(b, "type", "") == "tool_use"],
                 getattr(response.usage, "cache_read_input_tokens", 0), getattr(response.usage, "input_tokens", 0) + getattr(response.usage, "cache_read_input_tokens", 0))
        turn_messages.append({"role": "assistant", "content": _blocks(response.content)})
        if response.stop_reason == "tool_use":
            _check_cancelled(t)  # withdrawn while the model thought: its tools never run (a write would be for words he took back)
            results = []
            given: list[tuple[str, str, list]] = []   # (said_if_done, said_if_done_hi, the ids named) per call that gave one
            changed: list[str] = []                   # the ids of every sure change of the round, line or no line
            sure, last_said = True, False
            for block in response.content:
                if getattr(block, "type", "") != "tool_use":
                    continue
                args = dict(block.input or {})
                said, said_hi = str(args.pop("said_if_done", "") or "").strip(), str(args.pop("said_if_done_hi", "") or "").strip()
                facts = run_tool(t, block.name, args)
                _sync_seen(t)  # whatever the tool brought into view counts as seen
                if block.name == "diary" and isinstance(facts, dict) and facts.get("days"):
                    t.list_ids = [str(i["id"]) for d in facts["days"] for i in (d.get("items") or []) if isinstance(i, dict) and i.get("id")]
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": json.dumps(facts, ensure_ascii=False, default=str)[:_lim("TOOL_RESULT_CHARS")]})
                ids = [str(x) for x in ([args.get("id")] if args.get("id") else list(args.get("ids") or []))]
                clean = isinstance(facts, dict) and facts.get("done") is True \
                    and not any(k in facts for k in ("clash", "needs", "error", "ask", "card", "question", "on_the_way"))
                # Work on its way to the panel (queued for the worker) ends the round too when the engine gave its own
                # line (3 Dec 2026: four people's tasks took three rounds, 31 s, the last one only to word the line).
                clean_said = isinstance(facts, dict) and facts.get("done") is True \
                    and not any(k in facts for k in ("clash", "needs", "error", "ask", "card", "question"))
                if block.name in _SURE_WRITES and clean and (said or not str(facts.get("said") or "").strip()):
                    # A sure change, done: its line when it gave one. Several items in one breath carry ONE line, on the
                    # last call (his rule, 30 Nov 2026: six meetings moved were read out six times).
                    changed += ids
                    last_said = bool(said)
                    if said:
                        given.append((said, said_hi, ids))
                elif block.name in _SAID_WRITES and clean_said and str(facts.get("said") or "").strip():
                    # Work given, a message sent (28 Nov 2026): the engine's own line ("Sent to Nikki and Priya.") is
                    # the reply, said now instead of after a second round that only repeated it.
                    given.append((str(facts["said"]).strip(), str(facts.get("said_hi") or "").strip(), [str(facts.get("id") or "")] if facts.get("id") else []))
                    last_said = True
                else:
                    sure = False
            turn_messages.append({"role": "user", "content": results})
            if t.engine_answer:
                return {"card": True}, turn_messages  # the fixed engine's line stands (a setting, a screen action)
            if sure and given and last_said and t.draft is None:
                # Every change of the round is done and the batch ends with its line (28 Nov 2026): said now, no second
                # round. A line per item anyway is cut to the last one: never six lines for six meetings.
                lines = _one_line(given)
                about = list(dict.fromkeys([i for _s, _h, ids in given for i in ids] + changed))
                return {"say_en": " ".join(s for s, _h, _i in lines), "say_hi": " ".join(h for _s, h, _i in lines if h),
                        "about": about, "show": "", "learned": ""}, turn_messages
            continue  # a card on the phone included: the model writes the line said with it
        if response.stop_reason == "refusal":
            return None, turn_messages
        text = ai_brain._first_text(response)  # noqa: SLF001
        data = _parse(text)
        if data is None and text.strip() and response.stop_reason == "end_turn":
            data = {"say_en": " ".join(text.split())[:600], "say_hi": "", "about": []}  # a plain sentence: taken as the reply
        return data, turn_messages
    log.warning("act: more than %s rounds for one sentence", cap)
    return None, turn_messages


_turn_locks: dict[int, threading.Lock] = {}
_recent: dict[int, dict] = {}   # user id -> the sentence last read for them (text, started, finished, result)

# A question answered a moment ago, asked again in other words (3 Dec 2026: "mere total partners kitne hain" … "kitne
# partners hain" 40 s later took a 5 s model round for a line the thread already held): the same line comes back at
# once, as long as nothing was changed since. Only plain questions; a write empties the memory.
REPEAT_MINUTES = 10
REPEAT_KEEP = 20
# ("aur" / "and" / "else" stay: "aaj aur kya hai" asks for MORE than "aaj kya hai".)
_REPEAT_STOP = {"mere", "meri", "mera", "my", "mujhe", "mujhko", "total", "kul", "kitne", "kitni", "kitna", "kya", "hai", "hain", "h", "hoon",
                "batao", "bataiye", "bata", "bolo", "boliye", "sunao", "the", "a", "an", "is", "are", "what", "whats", "how", "many", "much",
                "there", "do", "i", "have", "me", "tell", "please", "ji", "sir", "jarvis", "bhai", "yaar", "boss", "toh", "to", "ki", "ka",
                "ke", "ko", "se", "mein", "me", "theek", "thik", "ok", "okay", "haan", "abhi", "right", "now", "again", "phir", "dobara",
                "wapas", "ek", "baar", "fir", "jo", "wo", "woh", "ye", "yeh", "this", "that", "it", "of", "for", "in", "on", "at",
                # the same words in Devanagari (transliteration does not land on the Latin spellings above)
                "मेरे", "मेरी", "मेरा", "मुझे", "कुल", "टोटल", "कितने", "कितनी", "कितना", "क्या", "है", "हैं", "हूँ", "हूं", "बताओ", "बताइए",
                "बता", "बोलो", "बोलिए", "सुनाओ", "जी", "सर", "भाई", "यार", "तो", "की", "का", "के", "को", "से", "में", "ठीक", "हाँ", "हां",
                "अभी", "फिर", "दोबारा", "वापस", "एक", "बार", "जो", "वो", "ये", "यह", "मुझको", "प्लीज़", "प्लीज"}
_answers: dict[int, list[dict]] = {}


def _content_words(text: str) -> frozenset:
    """The words that carry the question, in one shape whatever the script ("पार्टनर्स" and "partners" meet on their
    consonants, as names do in core/evidence.py), stop words and plurals dropped."""
    words = set()
    for raw in re.findall(r"[\wऀ-ॿ]+", (text or "").lower()):
        if raw in _REPEAT_STOP:
            continue
        plain = evidence.latin(raw) if ai_brain._DEVANAGARI.search(raw) else raw  # noqa: SLF001
        if not plain or plain in _REPEAT_STOP or len(plain) < 2:
            continue
        plain = plain.rstrip("s") if len(plain) > 4 else plain  # partners / partner
        key = evidence._bones(plain) if len(plain) > 3 else plain  # noqa: SLF001 — short words stay as they are (aaj, kal)
        words.add(key or plain)
    return frozenset(words)


def repeat_of(user: User, text: str) -> dict | None:
    """The answer given within REPEAT_MINUTES to this same question (the same content words), or None."""
    if not reads_only(text):
        return None
    words = _content_words(text)
    if not words:
        return None
    lang = lang_mod.detect(text)  # the same question in the other language gets its own answer, in that language
    with _registry:
        kept = [a for a in _answers.get(user.id, []) if monotonic() - a["at"] < REPEAT_MINUTES * 60]
        _answers[user.id] = kept
        hit = next((a for a in reversed(kept) if a["words"] == words and a["lang"] == lang), None)
    if hit is None:
        return None
    if hit.get("stamp") != _data_stamp(user):
        return None  # someone's work changed since (a staff update, a task done by the team): the answer is read afresh
    result = copy.deepcopy(hit["result"])
    result["repeat"] = True
    result["transcript"] = text
    log.info("act: asked again within %d min, the same answer at once: %r", REPEAT_MINUTES, _said_of({"say": result.get("spoken_reply")})[:80])
    return result


def _keep_answer(user: User, text: str, result: dict | None) -> None:
    if not isinstance(result, dict) or result.get("silent") or result.get("duplicate") or result.get("booked") or result.get("needs_clarification"):
        return
    if result.get("engine") != "act" or not (result.get("spoken_reply") or result.get("reply_hi")) or not reads_only(text):
        return
    words = _content_words(text)
    if not words:
        return
    lang = lang_mod.detect(text)
    with _registry:
        kept = [a for a in _answers.get(user.id, []) if not (a["words"] == words and a["lang"] == lang)][-(REPEAT_KEEP - 1):]
        kept.append({"words": words, "lang": lang, "result": copy.deepcopy(result), "at": monotonic(), "stamp": _data_stamp(user)})
        _answers[user.id] = kept


def _data_stamp(user: User) -> str:
    """When anything an answer may rest on last changed (11 Dec 2026: the repeat memory was emptied only by HIS writes,
    so a staff update in between could bring back a stale answer): the newest change to the team's work, to his own
    items, and the newest thing that came for him."""
    from django.db.models import Max  # noqa: PLC0415
    from .models import Alert, SharedTask  # noqa: PLC0415

    try:
        shared = SharedTask.objects.aggregate(m=Max("updated_at"))["m"]
        private = PrivateTask.objects.filter(owner=user).aggregate(m=Max("updated_at"))["m"]
        came = Alert.objects.filter(recipient=user).aggregate(m=Max("created_at"))["m"]
    except Exception:  # noqa: BLE001 — no stamp: never a replay
        log.exception("act: the data stamp could not be read")
        return f"none-{monotonic()}"
    return f"{shared}|{private}|{came}"


def forget_answers(user: User) -> None:
    """After a write: an answer from before it may be wrong now."""
    with _registry:
        _answers.pop(user.id, None)
_cancel_at: dict[int, float] = {}  # user id -> when the phone last withdrew the sentence it had sent (monotonic)
_registry = threading.Lock()


class _Cancelled(Exception):
    """The phone withdrew the sentence while it was being read."""


def cancel(user: User) -> bool:
    """The phone takes back the sentence it sent (1 Dec 2026): he went on talking after the pause that sent it, so the
    relay joins the words and sends the whole sentence again. The turn being read stops at its next step, before any
    tool runs; a turn that has already changed something stands and its line is still said (nothing is undone here).
    Its answer is never reused for the longer sentence (the dedupe). Returns whether a turn was running."""
    with _registry:
        _cancel_at[user.id] = monotonic()
        entry = _recent.get(user.id)
        if entry is not None:
            entry["cancelled"] = True
        running = entry is not None and entry["result"] is None
    log.info("act: the sentence was withdrawn by the phone for user %s (%s)", user.id, "a turn was running" if running else "nothing running")
    return running


def _check_cancelled(t: _Turn) -> None:
    at = _cancel_at.get(t.user.id, 0.0)
    if at and at > getattr(t, "began", 0.0) and t.writes == 0:
        raise _Cancelled()


def _same_words(a: str, b: str) -> bool:
    """The same sentence, or one sentence and the whole of it again with a few words more (the line committed the
    sentence in two pieces and the voice model wrote the second call with the whole of it, 28 Nov 2026)."""
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= 12 and short in long_


def _lock_for(user_id: int) -> threading.Lock:
    with _registry:
        lock = _turn_locks.get(user_id)
        if lock is None:
            lock = _turn_locks[user_id] = threading.Lock()
        return lock


def run(user: User, text: str, *, previous: str = "", history: list | None = None, include_private: bool = True,
        screen: dict | None = None, asked: dict | None = None, pending: dict | None = None, utterance: str = "") -> dict | None:
    """The sentence, understood and done: the draft the phone expects (exactly as /assistant/interpret/ returns),
    or None when the model could not be reached (the fixed engine then reads the sentence as before). With `asked`
    (what JARVIS just asked: a count, a reminder's question, a card) the words are read as its answer first.

    One person's turns run one after another (the thread is one conversation, never written by two turns at once),
    and the same sentence arriving again while the first is being read, or within SAME_TURN_SECONDS of its answer
    (the live line commits one sentence twice at a pause, 28 Nov 2026: two or three brains ran on it, and the thread
    kept one), gets that answer marked "duplicate": nothing is done, said or saved twice."""
    if not enabled() or not (text or "").strip():
        return None
    key, arrived = " ".join(text.split()).casefold(), monotonic()
    again = None
    with _lock_for(user.id):
        same = _recent.get(user.id)
        if same is not None and same["result"] is not None and not same.get("cancelled") and (
                (utterance and same["utterance"] == utterance and arrived <= same["finished"] + SAME_UTTERANCE_SECONDS)
                or (_same_words(same["text"], key) and same["started"] <= arrived <= same["finished"] + SAME_TURN_SECONDS)):
            log.info("act: the same %s again for user %s; its answer is used, not a second run",
                     "utterance" if utterance and same["utterance"] == utterance else "sentence", user.id)
            result = copy.deepcopy(same["result"])
            result["duplicate"] = True
            return result
        if asked is None and pending is None:
            again = repeat_of(user, text)  # the same question in other words, a little later: the same answer, no model
    if again is not None:
        try:
            record_exchange(user, text, again.get("reply_en") or again.get("spoken_reply") or "", again.get("reply_hi") or "")
        except Exception:  # noqa: BLE001 — the answer stands even when the bookkeeping fails
            log.exception("act: the repeated answer could not be recorded")
        return again
    with _lock_for(user.id):
        entry = {"text": key, "utterance": utterance, "started": arrived, "finished": 0.0, "result": None}
        _recent[user.id] = entry  # known as running from this moment (cancel() reads it from another request)
        cache_key = gpt.CACHE_KEY.set(f"jarvis-act-{user.id}")  # every turn of this person's day to the same cached prefix
        try:
            entry["result"] = _run(user, text, previous=previous, history=history, include_private=include_private,
                                   screen=screen, asked=asked, pending=pending)
            if asked is None and pending is None:
                _keep_answer(user, text, entry["result"])
            return entry["result"]
        finally:
            gpt.CACHE_KEY.reset(cache_key)
            entry["finished"] = monotonic()
            _recent[user.id] = entry


def _run(user: User, text: str, *, previous: str, history: list | None, include_private: bool,
         screen: dict | None, asked: dict | None, pending: dict | None) -> dict | None:
    began = monotonic()
    t = _Turn(user, " ".join(text.split()), include_private, screen, history, previous, asked=asked, pending=pending)
    t.began = began
    address, address_hi = services.address_of(user), services.address_hi_of(user)
    prompt = (COMPACT_SYSTEM_PROMPT if compact() else ACT_SYSTEM_PROMPT).format(reader=services.role_label(user), address=address, address_hi=address_hi)
    system = [{"type": "text", "cache_control": _system_cache(), "text": prompt}]
    # What JARVIS knows about this person for good and the last week's conversations (core/memory.py), its own cached
    # block: it changes a few times a day, when a conversation is read.
    known = memory.context(user, address, t.facts.today)
    if known:
        system.append({"type": "text", "cache_control": _system_cache(), "text": known})
    row, full, thread, recap = _load_thread(user, t.facts.today)
    if recap and thread:
        # The recap of the turns before the window rides once, ahead of the window (a stable prefix, so the cache
        # holds); only a thread that starts again carries it in the turn itself.
        thread = [{"role": "user", "content": [{"type": "text", "text": f"<earlier_today>{recap}</earlier_today>"}]}] + thread
        recap = ""
    t.shown = {str(k): int(v) for k, v in (row.shown or {}).items() if v is not None}
    t.state = BrainRefs.objects.filter(user=user).first()
    _load_ask(t)
    correction = memory.is_correction(t.text) and bool(thread)  # "galat", "nahi, wo wali": the last turn is being corrected
    first = _turn_message(t, recap, correction, thread)
    # A plain question goes to the everyday model (nothing to change, nothing of JARVIS's own open); unsure, it hands the
    # turn to the strong model. Everything else is read by the strong model from the start (1 Dec 2026).
    t.reads_only = reads_only(t.text) and t.asked is None and t.pending is None and t.ask_row is None and not correction
    models = [settings.JARVIS_AI_ACT_READ_MODEL if t.reads_only else settings.JARVIS_AI_ACT_MODEL, settings.JARVIS_AI_ACT_STRONG_MODEL]
    if models[0] == models[1]:
        system[0]["text"] = system[0]["text"].replace(_ESCALATE_RULE, _NO_ESCALATE_RULE)  # no stronger reading exists: never hand over
    used = models[0]
    data, turn_messages = None, [first]
    started = monotonic()
    try:
        for n, model in enumerate(models):
            used = model
            data, turn_messages = _model_turn(t, model, system, thread, first, started)
            if data is not None and data.get("escalate") is True and t.writes == 0 and t.draft is None and n == 0 \
                    and models[1] != model and monotonic() - started <= _lim("TIME_BUDGET_SECONDS"):
                log.info("act: %s unsure, handing the turn to %s", model, models[1])
                continue
            break
    except _Cancelled:
        # The phone took the sentence back while it was read (he went on talking; the whole sentence follows as a new
        # turn): nothing is said, nothing is saved, the thread keeps no trace of the half.
        log.info("act turn withdrawn: %s on %s after %.1f s, %s tool call(s)", t.text[:80], used, monotonic() - started,
                 sum(1 for m in turn_messages if m.get("role") == "assistant" for b in m.get("content") or [] if isinstance(b, dict) and b.get("type") == "tool_use"))
        draft = _finish(t, {"silent": True}, used)
        draft["cancelled"] = True
        return draft
    except anthropic.RateLimitError as err:
        # A 429 is a rate limit OR an empty wallet (1 Dec 2026: "You have no credits remaining" read as "rate limited" for an
        # hour): the API's own words go in the log.
        log.warning("act: the model refused the call (%s); the fixed engine reads the sentence", " ".join(str(err).split())[:140])
        return None
    except (anthropic.APIConnectionError, anthropic.APIStatusError) as err:
        log.warning("act: the model could not be reached (%s); the fixed engine reads the sentence", type(err).__name__)
        return None
    if data is None or data.get("escalate") is True:
        if t.writes:
            data = {"say_en": "Done: " + (t.label or "the change") + ".", "say_hi": "", "about": []}  # the writes stand; the reply is the facts
        elif t.draft is not None and not t.engine_answer:
            data = {"say_en": t.draft.get("question") or t.draft.get("spoken_reply") or "", "say_hi": t.draft.get("question_hi") or "", "about": []}
        elif len(turn_messages) > 2:
            # The model looked things up and still had no line (his test, 28 Nov 2026: the fixed engine's reader then
            # took 40 s more and said nothing better): one honest line, and the thread keeps what was looked up.
            data = {"say_en": f"{address}, yeh abhi nahi mil paya.", "say_hi": f"{address_hi}, यह अभी नहीं मिल पाया।", "about": []}
        else:
            return None
    rounds = sum(1 for m in turn_messages if m.get("role") == "assistant")
    if t.writes:
        evidence.forget(t.user)  # whatever was warmed while he spoke describes the world before this turn's writes
        forget_answers(t.user)   # and an answer given before this turn may be wrong now
    log.info("act turn: %s round(s) on %s, %.1f s (%.2f s before the model), %s tool call(s), evidence: %s", rounds, used, monotonic() - started,
             started - began,
             sum(1 for m in turn_messages if m.get("role") == "assistant" for b in m.get("content") or [] if isinstance(b, dict) and b.get("type") == "tool_use"),
             t.evidence or "none")
    _check_reply(t, data, thread)
    data = _honest(t, data)
    _settle_asks(t, data)
    _save_state(t, data)
    _save_thread(row, full, turn_messages, t.shown)
    _learn(t, data, correction, thread, turn_messages)
    if t.refs:
        actions.remember_done(user, t.refs, t.label)
    if t.draft is not None:
        draft = t.draft
        draft["engine"], draft["model"] = "act", used
        if not t.engine_answer:
            _voice_card(t, draft, data)
        return draft
    return _finish(t, data, used)


def _voice_card(t: _Turn, draft: dict, data: dict) -> None:
    """The card keeps everything it shows and asks on the phone; the line spoken with it is the model's (his ask,
    27 Nov 2026), in the speaker's language, with the card's own line only when the model gave none."""
    en, hi = _lines_of(data)
    if not en and not hi:
        return
    en = en or hi
    lang = lang_mod.lang_for(t.user, t.text)
    draft["spoken_reply"], draft["reply_en"], draft["reply_hi"] = en, en, hi
    draft["speak_text"], draft["speak_lang"] = (hi, "hi") if hi and (lang == "hi" or en == hi) else (en, "en")
    draft["reply_language"] = lang


def _last_said(thread: list | None) -> str:
    """The brain's last spoken line in this thread, for the repeat check."""
    for m in reversed(thread or []):
        if m.get("role") != "assistant":
            continue
        for b in m.get("content") or []:
            if isinstance(b, dict) and b.get("type") == "text":
                said = _said_of(_parse(str(b.get("text") or "")) or {})
                if said:
                    return said.casefold()
    return ""


# A line that claims a change (3 Dec 2026: "मैंने गलती से आकाश वाला 'हाय' अमन को भी भेज दिया" with no send in the turn):
# the perfective and the promise, in Hindi, Hinglish and English.
_CLAIMS = re.compile(
    # (no \b after Devanagari: a vowel sign is not a word character to the regex engine, so a boundary never lands there)
    r"(?:कर|भेज|रख|लगा|डाल|बना|हटा|सेव|save|schedule|add|set|book|cancel|move|shift|update)\s*(?:दिया|दी|दिए|दूँगा|दूंगा|देता हूँ|रहा हूँ|लिया|ली)|"
    r"\b(?:bhej|rakh|laga|daal|bana|hata|save|schedule|add|set|book|cancel|move|shift|update|kar)\s*(?:diya|di|diye|dunga|doonga|deta hoon|raha hoon|liya|li)\b|"
    r"\b(?:i(?:'ve| have)?\s+(?:sent|saved|scheduled|booked|moved|added|set|cancelled|canceled|created|assigned|given|put)|"
    r"(?:is|has been|was|got)\s+(?:sent|saved|scheduled|booked|moved|added|set|cancelled|canceled|created|assigned)|"
    r"(?:sent|saved|scheduled|booked|moved|added|assigned)\s+(?:to|for|at|on|with|it)|done\.)",
    re.IGNORECASE)


_ASKING = re.compile(r"\?|^\s*(?:kya|क्या|did|has|have|was|were|is|are)\b|\b(?:tha|thi|the|hua|hui|hue|gaya|gayi|gaye|था|थी|थे|हुआ|हुई|हुए|गया|गई|गए)\s*\??\s*$",
                     re.IGNORECASE)
_LEAD_IN = re.compile(r"^(?:(?:ठीक है|theek hai|thik hai|thik h|ok|okay|haan|haan ji|ji|achha|accha|acha|अच्छा|जी|हाँ|हां|nahi|नहीं|yes|no)[,.\s]+)+",
                      re.IGNORECASE)


def _honest(t: _Turn, data: dict) -> dict:
    """The guard against a claimed change (3 Dec 2026): when the sentence asked for a change, no tool changed anything
    this turn, and the line still says it was done (or promises it), the line is replaced by the honest one and the
    slip is logged. A question's answer and a card are never touched."""
    if not isinstance(data, dict) or data.get("silent") is True or t.writes or t.draft is not None or getattr(t, "answered", None):
        return data
    if getattr(t, "tried_write", False):
        return data  # a write tool ran and its facts (a number to ask for, a refusal) reached the model: its line answers those

    if reads_only(t.text) or _ASKING.search(t.text) or not evidence._WRITE_WORDS.search(t.text):  # noqa: SLF001
        return data  # a question about a change ("kya bhej diya tha?") is answered, not changed
    if len(_LEAD_IN.sub("", t.text).split()) <= 3 or t.ask_row is not None or getattr(t, "expired_ask", None) is not None:
        return data  # "haan, theek hai, bhej do": a yes to what was asked; the line may well restate what the last turn did
    said = _said_of(data)
    if not said or not _CLAIMS.search(said):
        return data
    log.warning("act: the line claimed a change no tool made: %r (replaced by the honest line)", said[:140])
    address, address_hi = services.address_of(t.user), services.address_hi_of(t.user)
    hindi = ai_brain._DEVANAGARI.search(said) is not None or lang_mod.lang_for(t.user, t.text) == "hi"  # noqa: SLF001
    line = (f"{address_hi}, यह नहीं हो पाया, कुछ बदला नहीं है। फिर से बोलिए।" if hindi
            else f"{address}, that did not go through; nothing was changed. Please say it again.")
    return {**data, "say": line, "say_en": "", "say_hi": "", "about": [], "show": "", "claim_dropped": True}


def _check_reply(t: _Turn, data: dict, thread: list | None) -> None:
    """What should never happen, counted when it does (28 Nov 2026): the same line as the last turn, and an English
    line to a Hindi or Hinglish sentence. A warning in the log, so each is seen and fixed at its cause."""
    if not isinstance(data, dict) or data.get("silent") is True:
        return
    said = _said_of(data).casefold()
    en, hi = _lines_of(data)
    if said and said == _last_said(thread):
        log.warning("act: the same line as the last turn was said again: %r", said[:120])
    if lang_mod.detect(t.text) == "hi" and said and not hi:
        log.warning("act: a Hindi/Hinglish sentence got no Hindi line: %r", said[:120])
    for r in t.days:
        if r.say_date and said and not (dayresolve.names_the_day(en, r) or dayresolve.names_the_day(hi, r)):
            log.warning("act: the line did not name the day %r resolved to %s (%s): %r", r.word, r.date.isoformat(), r.basis, said[:120])
    words = len(said.split())
    if words > 24 and not re.search(r"\b(sab|saare|detail|explain|batao sab|poora|pura)\b", t.text, re.IGNORECASE):
        log.warning("act: a long line (%s words) for a short question: %r", words, said[:140])
    if "!" in said:
        log.warning("act: an exclamation mark in the line: %r", said[:120])


# The words as he said them, while the reader (core/reader.py) has a lane do its reading: the thread keeps his
# sentence, not the lane's ("kal subah 10 baje mansi ke saath meeting rakh do" for "kl subah 10 bje mansi k saath ...").
HEARD: contextvars.ContextVar[str] = contextvars.ContextVar("jarvis_heard", default="")
# The parts of one sentence answered one by one (core/reader.py, several questions at once): the thread keeps the one
# exchange the reader records after them, not one per part.
NO_RECORD: contextvars.ContextVar[bool] = contextvars.ContextVar("jarvis_no_record", default=False)


RECENT_TURNS = 3
RECENT_MINUTES = 20  # older than this, the last lines are not "just before" any more


def recent_lines(user: User, turns: int = RECENT_TURNS) -> str:
    """The last few exchanges of today's thread in plain words ("Speaker: …" / "JARVIS: …"), for a reader that must
    understand a follow-up ("aur Mansi ke?" after a question about Aakash's work). "" when there is nothing recent."""
    row = BrainThread.objects.filter(user=user, day=tu.today_local()).first()
    if row is None or not row.turns or (timezone.now() - row.updated_at).total_seconds() > RECENT_MINUTES * 60:
        return ""
    try:
        messages = json.loads(row.messages_json or "[]")
    except ValueError:
        return ""
    lines: list[str] = []
    for m in messages if isinstance(messages, list) else []:
        content = m.get("content") if isinstance(m, dict) else None
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict) or b.get("type") != "text":
                continue
            text = str(b.get("text") or "")
            if m.get("role") == "user":
                found = re.search(r"<said>(.*?)</said>", text, re.DOTALL)
                if found:
                    lines.append("Speaker: " + " ".join(found.group(1).split())[:300])
            else:
                said = _said_of(_parse(text) or {})
                if said:
                    lines.append("JARVIS: " + " ".join(said.split())[:300])
    return "\n".join(lines[-2 * turns:])


def record_exchange(user: User, text: str, say_en: str, say_hi: str = "") -> None:
    """A sentence answered without the model (core/quick.py: the clock, a number, a count, the next meeting): the
    exchange still goes into the day's thread, so the next turn knows what was just asked and said ("usko WhatsApp
    karo" after "Aakash ka number") — exactly as if the model had answered it (1 Dec 2026)."""
    if NO_RECORD.get():
        return
    text = HEARD.get() or text
    with _lock_for(user.id):
        row, full, _thread, _recap_text = _load_thread(user, tu.today_local())
        turn = [{"role": "user", "content": [{"type": "text", "text": f'<turn now="{tu.now_local().strftime("%A %d %B %Y, %H:%M")} (India)" answered_by="server">\n<said>{text[:1500]}</said>\n</turn>'}]},
                {"role": "assistant", "content": [{"type": "text", "text": json.dumps({"say": say_hi or say_en, "about": []}, ensure_ascii=False)}]}]
        _save_thread(row, full, turn, None)


def _save_thread(row: BrainThread, full: list, turn_messages: list, shown: dict | None = None) -> None:
    """The whole day plus this turn is kept; the window (anchor) and the recap were settled when the thread was loaded."""
    row.messages_json = json.dumps(full + turn_messages, ensure_ascii=False, default=str)
    row.turns += 1
    if shown is not None:
        row.shown = {k: v for k, v in shown.items() if v is not None}
    fields = ["messages_json", "turns", "updated_at", "shown", "anchor", "recap"]
    if not full and row.learned_upto:
        # The thread started again (past its size, core/memory.py reads it after each conversation): the reading goes
        # on from its new beginning.
        row.learned_upto = 0
        fields.append("learned_upto")
    row.save(update_fields=fields)


ASK_MINUTES = {PendingAsk.Kind.CLASH: 30, PendingAsk.Kind.WHICH: 10, PendingAsk.Kind.CONFIRM: 10}


def _load_ask(t: _Turn) -> None:
    """The brain's open question for this person, if any; one that ran out is marked so and read as expired."""
    row = PendingAsk.objects.filter(user=t.user, status=PendingAsk.Status.OPEN).order_by("-created_at").first()
    if row is None:
        return
    if row.expires_at <= tu.now_local():
        _close_ask(row, PendingAsk.Status.EXPIRED)
        t.expired_ask = row
        return
    t.ask_row = row


def _open_ask(t: _Turn, kind: str, spoken: str, options: list, plan: dict) -> PendingAsk:
    """A new open question for this person; whatever was open before is superseded (one open at a time)."""
    for old in PendingAsk.objects.filter(user=t.user, status=PendingAsk.Status.OPEN):
        _close_ask(old, PendingAsk.Status.SUPERSEDED)
    row = PendingAsk.objects.create(user=t.user, kind=kind, spoken=spoken[:600], options=options, plan=plan,
                                    expires_at=tu.now_local() + timedelta(minutes=ASK_MINUTES.get(kind, 10)))
    t.ask_row = row
    return row


def _settle_asks(t: _Turn, data: dict) -> None:
    """At the end of a turn: a question still open is closed when the turn changed something (the answer was acted
    on) or asked something new; a clash the turn ended on becomes an open question with its plan; a which-one or a
    confirmation the model asked (its "ask" in the reply) becomes one too."""
    if t.ask_row is not None and t.writes:
        _close_ask(t.ask_row, PendingAsk.Status.ANSWERED)
        t.ask_row = None
    spoken = _said_of(data)
    ask = data.get("ask") if isinstance(data, dict) and isinstance(data.get("ask"), dict) else None
    if t.pending_clash and t.writes == t.clash_writes and not t.draft:
        plan = dict(t.pending_clash)
        options = [{"key": "suggested"}, {"key": "force"}, {"key": "make_room"}, {"key": "no"}] if plan.get("suggested") else [{"key": "force"}, {"key": "make_room"}, {"key": "no"}]
        _open_ask(t, PendingAsk.Kind.CLASH, spoken, options, plan)
        return
    if ask and ask.get("kind") in (PendingAsk.Kind.WHICH, PendingAsk.Kind.CONFIRM):
        ids = [str(x) for x in (ask.get("ids") or []) if t.item(str(x)) is not None][:10]
        then = ask.get("then") if isinstance(ask.get("then"), dict) and str(ask["then"].get("tool") or "") in _WRITES else None
        if ask["kind"] == PendingAsk.Kind.WHICH and not ids:
            return
        versions = {sid: int(t.item(sid)["version"]) for sid in ids if t.item(sid) and t.item(sid).get("version") is not None}
        if then and then.get("args", {}).get("id") and t.item(str(then["args"]["id"])):
            sid = str(then["args"]["id"])
            versions[sid] = int(t.item(sid).get("version") or 0)
        _open_ask(t, ask["kind"], spoken, [{"key": sid, "id": sid} for sid in ids], {"then": then, "versions": versions})


def _save_state(t: _Turn, data: dict) -> None:
    """The brain's running references after this turn: the item spoken about or changed (focus), the other item of a
    clash just asked about (secondary), the last day list named (last_list)."""
    about = [str(x) for x in (data.get("about") or [])] if isinstance(data, dict) else []
    focus_id = next((sid for sid in about if t.item(sid)), "") or next((str(r.get("id")) for r in t.refs if r.get("id") and t.item(str(r.get("id")))), "")
    state = t.state or BrainRefs(user=t.user)
    changed = False
    if focus_id:
        item = t.item(focus_id)
        state.focus = {"id": focus_id, "scope": item.get("scope") or "shared"}
        changed = True
    if t.ask_row is not None and t.ask_row.kind == PendingAsk.Kind.CLASH and (t.ask_row.plan or {}).get("blockers"):
        state.secondary = {"id": str(t.ask_row.plan["blockers"][0])}
        if (t.ask_row.plan or {}).get("target"):
            state.focus = {"id": str(t.ask_row.plan["target"]), "scope": (t.item(str(t.ask_row.plan["target"])) or {}).get("scope") or "shared"}
        changed = True
    elif t.ask_row is None and state.secondary and t.writes:
        state.secondary = None
        changed = True
    if t.list_ids:
        state.last_list = {"kind": "diary", "ids": t.list_ids[:30]}
        changed = True
    if t.days and t.days[0].direction in ("past", "future"):
        state.last_day = t.days[0].as_dict()
        changed = True
    if changed:
        state.save()
        t.state = state


def _learn(t: _Turn, data: dict, correction: bool, thread: list, turn_messages: list) -> None:
    """What this turn taught (26 Nov 2026): the rule the model named goes into memory the same minute (a
    correction's rule as a correction, anything else as a preference), and a correction turn becomes a bank case
    with the turn it corrected, replayed against the real model by `manage.py bank run`."""
    learned = " ".join(str(data.get("learned") or "").split())[:memory.NOTE_CHARS] if isinstance(data, dict) else ""
    try:
        if learned:
            memory.note(t.user, learned, kind=Memory.Kind.CORRECTION if correction else Memory.Kind.PREFERENCE)
        if correction:
            turns = memory.split_turns(thread)
            memory.record_correction(t.user, t.facts.today, t.text, turns[-1] if turns else [], turn_messages, learned)
    except Exception:  # noqa: BLE001 — a note that could not be kept must never cost the turn
        log.exception("act: what the turn taught could not be kept")


def _finish(t: _Turn, data: dict, model: str) -> dict:
    silent = data.get("silent") is True  # a filler the brain lets pass: nothing said, nothing shown, the words kept in the thread
    en, hi = ("", "") if silent else _lines_of(data)
    lang = lang_mod.lang_for(t.user, t.text)
    lang_mod.remember(t.user, lang_mod.detect(t.text))
    speak_hi = bool(hi) and (lang == "hi" or not en)  # one line in Devanagari is spoken as it is, whatever the preference says
    if not en and hi:
        en = hi  # the phone's English field is never empty while there is a line: the bubble shows the spoken words anyway
    about = []
    for raw in data.get("about") or []:
        i = t.facts.known.get(str(raw)) or t.full().get(str(raw))
        if i:
            about.append({"id": str(i["id"]), "title": i["title"], "scope": i.get("scope") or "shared"})
    view = None
    show = "" if silent else str(data.get("show") or "").strip()
    if show in datacards.VIEW_KINDS:
        params = data.get("show_params") if isinstance(data.get("show_params"), dict) else {}
        try:
            view = datacards.build(t.user, show, t.include_private, params=params)
        except Exception:  # noqa: BLE001 — the card is extra; the sentence is the answer
            log.exception("act: the card %s could not be built", show)
            view = None
        if isinstance(view, dict) and view.get("ask"):
            view = None
    if not silent:
        services.remember_last_view(t.user, {"kind": "act", "question": t.text[:120]}, en,
                                    has_private=any(a.get("scope") == "private" for a in about), items=about, about=t.facts.person_named or "",
                                    cursor=0 if about else None)
    out = {
        "action": "answer", "intent": "act", "engine": "act", "model": model, "transcript": t.text,
        "title": "", "kind": "TASK", "priority": "NORMAL", "due_date": "", "due_time": "", "due_label": "",
        "spoken_reply": en, "reply_en": en, "reply_hi": hi, "speak_text": hi if speak_hi else en, "speak_lang": "hi" if speak_hi else "en",
        "reply_language": lang, "needs_clarification": False, "question": "", "question_hi": "", "warnings": [],
        "booked": t.writes > 0, "saved_now": t.writes > 0, "undo": bool(t.refs) or t.undo, "card_done": True,
        "view": view, "targets": [], "target": None, "batch": [], "silent": silent,
    }
    if t.answered:
        # The answer to what JARVIS asked, in the shape the phone and the closed-app conversation already act on:
        # a yes reads / does / sends, a no leaves it, later brings it back, "which" reads only those.
        d = t.answered["decision"]
        out["card_done"] = False  # the card waiting on the phone is settled by the phone's own yes / no handling
        if d == "later":
            out["action"], out["snooze_until"] = "snooze", t.answered["until"]
        elif d == "no":
            out["action"] = "cancel_pending"
        elif t.answered.get("which"):
            out["action"], out["read_keys"] = "read_some", t.answered["which"]
        else:
            out["action"] = "confirm_pending"
        out["asked_kind"] = t.answered.get("kind") or ""
    return out
