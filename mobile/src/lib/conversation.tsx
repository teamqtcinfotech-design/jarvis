/**
 * The JARVIS conversation, shared by the main screen (orb) and the full-transcript view.
 *
 * Rules:
 * - Two-way, like a phone call: once the user taps the orb or says "Hey JARVIS", JARVIS listens, replies,
 *   and listens again after every reply, until the user says "bas" / "thank you" or goes quiet.
 * - Quiet handling: a couple of silent re-listens (he may be thinking), then one gentle "Sir?", then a couple
 *   more, then JARVIS rests (tap or "Hey JARVIS" wakes it again). Silence never means "he's gone".
 * - While a card waits, everything said goes to the AI with a description of the card; the AI decides
 *   whether it was a yes, a no, a change, or something unrelated. No fixed words.
 * - Audio never leaves the phone; only the recognised text goes to our server.
 */
import * as Haptics from 'expo-haptics';
import * as Notifications from 'expo-notifications';
import { AndroidImportance, AndroidNotificationVisibility } from 'expo-notifications';
import { router } from 'expo-router';
import React, { createContext, useContext, useEffect, useRef, useState } from 'react';
import { Animated, AppState, Platform } from 'react-native';

import { type AlertGroup, type AlertQuestion, type EngineItem, type HeldOffer, GROUP_ORDER, GROUP_WORDS, describeWaiting, groupOf, pileOf, questionFor, useAlertEngine } from './alertEngine';
import { isLockedNow, lockAvailable, lockEnabled, onLockChange, onceUnlocked, recentlyUnlocked } from './appLock';
import { noteHere } from './presence';
import { langOfText, pinnedLang, replyLang, setReplyLang, twin } from './lang';
import { addressHiOf, addressOf, mdWord, mdWordHi } from './names';
import { useDashboard } from './useDashboard';
import { ApiError, api, currentServer, deviceTokens, newIdempotencyKey } from './api';
import { dataChanged } from './bus';
import { downloadCsv, downloadPdf, shareText } from './download';
import { CONFIRMABLE, SERVER_SAVED, TASK_DRAFTS, describeDraft } from './drafts';
import { dayLabel, dayLabelHi, timeLabel, timeLabelHi } from './format';
import { usePrefs } from './prefs';
import { WAKE_PHRASE, WAKE_WORDS, wakeWordOf } from './wakeWords';
import { useSession } from './session';
import { ackOnLine, closeLine, collecting, hasCollected, type LineState, lineOpen, lineSpeaking, lineState, liveAvailable, notDoneLine, onItAfterMs, openLine, prefetchLine, sayOnLine, takeCollected } from './liveVoice';
import { enqueue, flush, queued } from './offlineQueue';
import { onSpeakingChange, restAfter, say, setSpeechQuiet, stopSpeaking, type SpeakLang, restOfCutShort } from './speech';
import type { AlertAnswer, AskAnswer, AskedNow, ContactItem, DataView, Draft, DraftAction, StaffOption } from './types';
import { SILENCE_CODES, useVoiceCapture, type WaitKind } from './voice';
import { useDictation } from './dictation';
import { type ChatDay, useChatHistory } from './chatHistory';
import { onBarge, onWake, pushToken, wakeConsumePending, wakeKind, wakeNoteEmpty, wakePause, wakeResume, wakeSetListening, wakeStart, wakeStatus, wakeSupported } from './wake';

export interface Msg {
  id: string;
  role: 'user' | 'jarvis';
  text: string;
  tone?: 'error' | 'saved';
  /** JARVIS just did something by itself: an Undo button sits under this line for a minute. */
  undo?: boolean;
  sources?: AskAnswer['sources'];
  /** When it was said (so the screen can tell whether an answer card is still the latest thing). */
  at: number;
}

export type OrbState = 'idle' | 'listening' | 'thinking' | 'speaking';
type Busy = '' | 'thinking' | 'searching' | 'saving';

/** An answer drawn as data (timeline / chart / table), kept so it can be read, downloaded or removed. */
export interface Answer {
  id: string;
  view: DataView;
  question: string;
  /** Spoken text that goes with it (a briefing). */
  text?: string;
  at: number;
}

interface ConversationValue {
  messages: Msg[];
  draft: Draft | null;
  draftError: string;
  busy: Busy;
  speaking: boolean;
  listening: boolean;
  partial: string;
  orb: OrbState;
  status: string;
  /** 0..1 loudness while listening, for the orb. */
  level: Animated.Value;
  /** Think time (11 Dec 2026): what the ring under his words counts down ('' none, 'think', 'hold' after "ek minute",
   *  'long' in a long message), the ring itself (1 → 0, then it is sent), and the Send button that sends at once. */
  waitKind: WaitKind;
  wait: Animated.Value;
  sendNow: () => void;
  /** Pause (11 Dec 2026): everything off and free; Resume carries on where it stopped (see pauseTalk / resumeTalk). */
  paused: boolean;
  pause: () => void;
  resume: () => void;
  answers: Answer[];
  removeAnswer: (id: string) => void;
  clearAnswers: () => void;
  /** Fetch one report / view and show it as an answer card (the Reports row; a tap on a person). `query` = its filters. */
  showView: (kind: string, label: string, query?: string) => void;
  /** A task he asked to open by voice ("pehla wala kholo"): the home screen opens its sheet, then clears this. */
  itemToOpen: string;
  clearItemToOpen: () => void;
  /** Phone only: the full-screen talk sheet. Opened by the floating orb, "Hey JARVIS" and held-alert offers. */
  talkOpen: boolean;
  /** When the talk sheet was last opened (a tap, "Hey JARVIS", an offer): answers older than that are not "current". */
  talkOpenedAt: number;
  /** How it was opened: by "Hey JARVIS" (the orb in the middle), to type, or from the home orb (the orb docked
   *  above the type box with the conversation above it, like a chat). */
  talkMode: 'voice' | 'type' | 'dock';
  openTalk: (mode?: 'voice' | 'type' | 'dock') => void;
  closeTalk: () => void;
  micPress: () => void;
  /** A tap on an item (29 Nov 2026): the brain is told it is the focus, JARVIS says it in one line, then listens in
   *  place, with no chat screen: "isko 5 baje kar do" / "ho gaya" next does it on the spot. */
  focusItem: (item: { id: string; scope: 'private' | 'shared'; title: string }, line: { en: string; hi: string }) => void;
  /** "Bol kar" on a person's message sheet (29 Nov 2026): the next sentence is the WhatsApp text for that person
   *  ("Sharma ji ko WhatsApp bhejo: …"), scheduling words and all, read by the brain as usual. */
  dictateTo: (name: string) => void;
  send: (text: string) => void;
  editDraft: (patch: Partial<Draft>) => void;
  cancelDraft: () => void;
  save: () => void;
  /** Take back what JARVIS saved or sent a moment ago (the Undo button under its "Done" line). */
  undo: () => void;
  clear: () => void;
  /** Used when JARVIS is woken by "Hey JARVIS": greets, then listens. */
  greet: () => void;
  /** The chat kept on the server (11 Dec 2026): the days before this session's lines, oldest first, loaded as he
   *  scrolls up; `loadEarlier` brings the next day. */
  earlier: ChatDay[];
  earlierMore: boolean;
  earlierLoading: boolean;
  loadEarlier: () => void;
  /** Settings → delete the chat history: the kept lines go from the server and the screen is cleared. */
  forgetChat: () => Promise<number>;
  /** The mic by the type box (8 Dec 2026): the phone's recogniser writes what he says into the box, in Hinglish,
   *  until he taps the mic again (or goes quiet for a while); nothing is sent until he taps Send. `dictated` is
   *  everything heard in the dictation that is running (or the last one), for the box to show. */
  dictating: boolean;
  dictated: string;
  startDictation: () => void;
  stopDictation: () => void;
}

const ConversationContext = createContext<ConversationValue | null>(null);

const HHMM = /^([01]?\d|2[0-3]):([0-5]\d)$/;
// AI-written "done" lines are used only where "saved" really means done. A staff task still waiting for
// the staff app, or a team split, gets an exact status line instead.
const AI_DONE_OK: DraftAction[] = ['private_task', 'own_task', 'remember', 'accept_request', 'decline_request', 'complete'];
// How long the Undo button stays under a "Done" line (the server allows a little longer).
const UNDO_FOR_MS = 60_000;
const nowMs = () => Date.now();
// "I have a long message": the next listening keeps going across pauses until he says "bas".
const LONG_CUE = /\b(lamba|lambi|long|bada|badi)\s+(message|msg|note|baat|instruction|instructions|list)\b|\bsunte\s+raho\b|\bsuno\s+pehle\b|\blikhte\s+jao\b|\bnote\s+karte\s+jao\b|\bmain\s+bol(ta|ti)\s+(hoon|hu|hun)\b|\bdictation\b|\blet\s+me\s+finish\b|लंबा\s+मैसेज|लंबी\s+बात|सुनते\s+रहो/i;
const BASE_HINTS = ['JARVIS', 'Jarvis', 'Hey JARVIS', ...WAKE_WORDS.flatMap((w) => [w.phrase, w.name])];
// Quiet rounds (each about 6 s of the recogniser hearing nothing). While JARVIS is waiting on him (a question, a
// card, just woken): listen once more, ask "Sir?" once, listen, then rest. After a plain answer: rest after the
// first quiet round. Resting hands the microphone back to "Hey JARVIS", which cannot listen while this does.
const NUDGE_AFTER_ROUNDS = 2;
const REST_AFTER_ROUNDS = 3;
// The wake phrase as the phone's speech recogniser writes it, at the start of what was heard: see src/lib/wakeWords.ts.
// Words the room says on its own. Heard right after a wake, with nothing else, they mean the wake was false.
const FILLER = new Set(['ok', 'okay', 'k', 'haan', 'ha', 'han', 'hmm', 'hm', 'mm', 'yes', 'no', 'nah', 'hello', 'hi', 'hey', 'achha', 'accha',
  'acha', 'theek', 'thik', 'hai', 'ji', 'kya', 'what', 'oh', 'ah', 'um', 'uh', 'yeah', 'yep', 'huh', 'so', 'ठीक', 'हाँ', 'हां', 'जी',
  'अच्छा', 'क्या', 'हैं', 'है', 'नहीं']);
const fillerWords = (text: string) => text.toLowerCase().replace(/[^\p{L}\p{N} ]/gu, ' ').split(/\s+/).filter(Boolean);
const isFiller = (text: string) => {
  const words = fillerWords(text);
  return words.length > 0 && words.length <= 2 && words.every((w) => FILLER.has(w));
};
/** "Hello", "hi", "hey": he is greeting JARVIS back, never a sound from the room (11 Dec 2026, his report: after the
 *  floating button "I say hello, it stops, says Tap and speak"). */
const GREETING_WORDS = new Set(['hello', 'helo', 'hi', 'hii', 'hey', 'हेलो', 'हैलो', 'हाय']);
const isGreeting = (text: string) => fillerWords(text).some((w) => GREETING_WORDS.has(w));

let seq = 0;
const newId = () => `m${Date.now()}-${seq++}`;

/** "Go on from where you stopped", as people say it and as the recogniser writes it. */
const CONTINUE_WORDS = /(continue|carry on|go on|go ahead|keep going|resume|aage (bolo|badho|sunao|padho|batao|bataiye|boliye)|jaari rakho|jari rakho|wahi(n)? se|jahan (se )?(ruke|roka|chhoda|chhode)|phir se (bolo|sunao)|bolte raho|कंटिन्यू|कन्टिन्यू|आगे (बोलो|बढ़ो|सुनाओ|पढ़ो|बताओ|बताइए|बोलिए)|जारी रखो|वहीं से|जहाँ (से )?(रुके|रोका|छोड़ा))/i;

/** Questions answered in free words, read by the server ("kal shaam tak", "Sunil ko de do"), not by yes / no. */
const FREE_ANSWER_KINDS = new Set<AlertQuestion['kind']>(['promise', 'unseen', 'reassign']);
/** "Kaun se?" / "dikhao" to a suggestion spoken without names: the items are named now, the question stays open. */
const WHICH_ONES = /\b(kaun|kaunse|konse|which|dikhao|dikha|show|batao|bata)\b|कौन|दिखाओ|बताओ/i;
/** "Baaki baad mein" / "others in 20 minutes": the whole batch waits, not just the one on the banner. */
const THE_OTHERS = /\b(baaki|baki|others?|the rest|rest|sab|sabhi|all|sare|saare)\b|बाकी|सब|सारे/i;

/* His words on the batch of alerts, or on the banner in front of him, done on the phone before anything reaches the
 * brain (his rule, 24 Nov 2026): "sab seen kar do", "sabhi messages ok daal do", "sab done", "sab hata do", "sab 15
 * minute baad", "sirf urgent wale", "only meetings", "approvals wale dikhao", "kitne tasks, kitni meetings?", and
 * "isko hata do / isko baad mein / isko done / ok" for the one on the banner. Never a "kaun sa?" back. */
const ALL_WORDS = /\b(sab|sabhi|saare|sare|saari|sari|all|everything|every|dono|teeno|sab ke sab|sare ke sare|poore|pure ke pure)\b|सब|सभी|सारे|सारी|(\d+)\s*ke\s*\1\b/i;
const APPROVE_WORDS = /\b(approve|approved|approv|manzoor|manjoor|manzur|sanction|accept)\b|मंज़ूर|मंजूर|अप्रूव|एक्सेप्ट/i;
const DECLINE_WORDS = /\b(decline|declined|reject|rejected|mana kar|mana karo|mana kardo|approve mat|mat karo|na kar do|nahi karna)\b|मना|रिजेक्ट/i;
/** Words that carry no name: the batch words above, plus the small words around them. */
const NOISE = new Set(['ko', 'ka', 'ki', 'ke', 'wala', 'wali', 'wale', 'vala', 'vali', 'vale', 'kar', 'do', 'karo', 'kardo', 'kr', 'the', 'a', 'an', 'to', 'for', 'of',
  'mere', 'mera', 'meri', 'sir', 'jarvis', 'hey', 'please', 'is', 'isko', 'ise', 'ye', 'yeh', 'this', 'that', 'it', 'mark', 'as', 'them', 'these', 'those', 'one',
  'in', 'on', 'and', 'aur', 'ya', 'or', 'bhi', 'abhi', 'now', 'kya', 'hai', 'hain', 'h', 'me', 'mein', 'se', 'sab', 'all', 'please', 'plz', 'jo', 'wo', 'woh', 'us', 'unko']);
/** "Nancy wali", "Pune wala", "Himanshu ka": the items of the batch those words pick out (the best match; ties together). */
function byWords(text: string, items: EngineItem[]): EngineItem[] {
  const tokens = text.toLowerCase().replace(/[^\p{L}\p{N}\s]/gu, ' ').split(/\s+/).filter((t) => t.length >= 3 && !NOISE.has(t));
  if (!tokens.length) return [];
  let best = 0;
  const scored = items.map((i) => {
    const hay = `${i.title} ${i.from ?? ''} ${i.body}`.toLowerCase();
    const score = tokens.filter((t) => hay.includes(t)).length;
    best = Math.max(best, score);
    return { i, score };
  });
  return best ? scored.filter((s) => s.score === best).map((s) => s.i) : [];
}
const THIS_WORDS = /\b(isko|ise|is|iska|ye|yeh|this|that|it|isse)\b|इसको|इसे|इसका|ये|यह/i;
const COUNT_WORDS = /\b(kitne|kitni|kitna|how many|count|break ?up)\b|कितने|कितनी|कितना/i;
const LATER_WORDS = /\b(baad mein|baad me|baad|later|snooze|yaad dilana|yaad dila|batana|bata dena|remind)\b|बाद में|याद दिलाना|बताना/i;
const SEEN_WORDS = /\b(seen|dekh liya|dekh li|dekha|padh liya|padh li|mark(?:ed)? (?:as )?read|ok|okay|theek hai|acknowledge|got it)\b|देख लिया|पढ़ लिया|ओके|ठीक है/i;
const DONE_WORDS = /\b(done|ho gaya|ho gaye|hogaya|complete|completed|poora|poore|pura|pure|khatam|finished?)\b|हो गया|हो गए|पूरा|पूरे|ख़त्म/i;
const REMOVE_WORDS = /\b(hata do|hatao|hata|htao|remove|dismiss|clear|band karo|band kar|delete)\b|हटा|हटाओ|बंद करो/i;
const UNREAD_WORDS = /\b(unread|unseen|rehne do|rahne do|chhodo|chhod do|mat padho|nahi padhna)\b|रहने दो|छोड़ दो|अनरीड/i;
const READ_WORDS = /\b(padho|padh do|padh ke|read|sunao|suna do|batao|bata do)\b|पढ़ो|सुनाओ|बताओ/i;
// A plain yes or no to the count ("Sir, ek reminder hai. Kya main bataun?"): taken here, never sent to the brain
// (27 Nov 2026: "batao batao" came back as "kya bataun, mausam ke baare mein?"). A few words, all of one kind.
const OFFER_YES = new Set(['haan', 'han', 'ha', 'haanji', 'hanji', 'ji', 'yes', 'yeah', 'ok', 'okay', 'sure', 'batao', 'bataiye', 'bata', 'do',
  'bolo', 'boliye', 'sunao', 'sunaiye', 'suna', 'padho', 'padhiye', 'padh', 'theek', 'thik', 'hai', 'sir', 'please',
  'हाँ', 'हां', 'जी', 'बताओ', 'बताइए', 'बता', 'दो', 'बोलो', 'बोलिए', 'सुनाओ', 'सुनाइए', 'सुना', 'पढ़ो', 'पढ़िए', 'ठीक', 'है', 'सर']);
const OFFER_NO = new Set(['nahi', 'nahin', 'nhi', 'na', 'no', 'nope', 'not', 'now', 'abhi', 'baad', 'mein', 'me', 'rehne', 'rahne', 'do',
  'chhodo', 'chhod', 'chodo', 'mat', 'ji', 'sir', 'later', 'नहीं', 'नही', 'ना', 'बाद', 'में', 'रहने', 'दो', 'छोड़ो', 'अभी', 'मत', 'जी', 'सर']);
const OFFER_FILLER = new Set(['ji', 'sir', 'do', 'hai', 'जी', 'सर', 'दो', 'है']);
// The words that MAKE it a no (11 Dec 2026, his report: "dus baje … fir bataunga" again and again): a stray word from
// the room ("me", "na", "now", "abhi", "mat") only rides along with one of these, never counts as a no by itself.
const OFFER_NO_CORE = new Set(['nahi', 'nahin', 'nhi', 'no', 'nope', 'later', 'baad', 'rehne', 'rahne', 'chhodo', 'chhod', 'chodo',
  'नहीं', 'नही', 'बाद', 'रहने', 'छोड़ो']);
function offerAnswer(text: string): 'yes' | 'no' | null {
  const words = text.toLowerCase().replace(/[.,!?।]/g, ' ').split(/\s+/).filter(Boolean);
  if (!words.length || words.length > 5) return null;
  const clearNo = words.some((w) => OFFER_NO_CORE.has(w)) || /^(?:not now|na na|ना ना)$/.test(words.join(' '));
  if (words.every((w) => OFFER_NO.has(w)) && clearNo) return 'no';
  if (words.every((w) => OFFER_YES.has(w)) && words.some((w) => !OFFER_FILLER.has(w))) return 'yes';
  return null;
}
const SHOW_WORDS = /\b(dikhao|dikha do|dikhaao|show|list)\b|दिखाओ/i;
/** "Koi update hai?", "kuch aaya?", "anything for me?": the count by kind, then "padhun?"; nothing is read unasked. */
const UPDATE_Q = /\b(koi update|kuch update|update hai|updates? (?:hai|hain|aaya|aaye)|kya aaya|kya aya|kuch aaya|kuch aya|kuch naya|kya naya|koi notification|koi alert|notifications?|alerts?|mere liye kuch|anything (?:for me|new|waiting)|what'?s new|any updates?)\b|कोई अपडेट|क्या आया|कुछ नया|कुछ आया/i;
const ONLY_WORDS = /\b(sirf|only|just|wale|wali|vale|vali)\b|सिर्फ़|सिर्फ|वाले|वाली/i;
const URGENT_WORDS = /\b(urgent|zaroori|jaroori|zaruri|important|high)\b|ज़रूरी|जरूरी|अर्जेंट/i;
/** A sentence that gives work, sends a message or sets a time is never a word on the batch. */
const NOT_BATCH = /\b(bhejo|bhej do|bhejna|send|bolo|kaho|kehna|ki|baje|bje|kal|parso|aaj|tomorrow|today|am|pm|o'?clock)\b|भेजो|बोलो|बजे|कल|आज|\d{1,2}:\d{2}/i;
const GROUP_TESTS: [AlertGroup, RegExp][] = [
  ['meeting', /\b(meeting|meetings|call|calls)\b|मीटिंग|कॉल/i],
  ['approval', /\b(approval|approvals|manzoori|manjoori|manzuri)\b|मंज़ूरी|मंजूरी/i],
  ['message', /\b(message|messages|msg|msgs|sandesh)\b|संदेश|मैसेज|मेसेज/i],
  ['task', /\b(task|tasks|kaam)\b|टास्क|काम/i],
  ['request', /\b(request|requests)\b|रिक्वेस्ट/i],
];
function minutesIn(text: string): number | undefined {
  const m = text.match(/(\d+)\s*(?:min|mins|minute|minutes|मिनट)/i);
  if (m) return Number(m[1]);
  const h = text.match(/(\d+)\s*(?:ghante|ghanta|hour|hours|hr|hrs|घंटे|घंटा)/i);
  if (h) return Number(h[1]) * 60;
  if (/\b(aadhe ghante|aadha ghanta|half an hour)\b|आधे घंटे/i.test(text)) return 30;
  if (/\b(ek ghante|ek ghanta|an hour|one hour)\b|एक घंटे/i.test(text)) return 60;
  return undefined;
}
// His words about JARVIS's own voice (24 Nov 2026): "padhna band karo" / "bas" / "ruko" stops the reading where it is
// (nothing is dropped); "isse pehle wala" goes back one; "mujhse abhi bolo mat" keeps JARVIS quiet for a while.
const STOP_WORDS = /\b(stop|ruko|ruk jao|bas karo|bas|chup|mat padho|padhna band|sunana band|nahi padhna|don'?t read|stop reading|stop speaking)\b|रुको|बस|चुप|मत पढ़ो|पढ़ना बंद/i;
const PREV_WORDS = /\b(pichhla|pichla|previous|pehle wala|pehle wali|isse pehle|iske pehle|usse pehle|go back|peeche wala)\b|पिछला|पहले वाला|इससे पहले|उससे पहले/i;
const QUIET_WORDS = /\b(bolo mat|mat bolo|bolo hi mat|bolna mat|chup raho|chup ho jao|chup karo|be quiet|don'?t speak|don'?t disturb|disturb mat|suggestions? mat|yaad mat dila|remind mat|mute|silent|silent kar do|silent rehna|inko silent|ye silent)\b|बोलो मत|मत बोलो|चुप रहो|चुप करो|डिस्टर्ब मत|साइलेंट/i;
// Voice mode off by voice (his ask, 26 Nov 2026): "ab bolo mat" / "suno mat" with no time in it ends the open
// conversation and keeps it from starting again by itself for a while. With a time ("1 ghante tak bolo mat") the
// quiet rule above applies instead.
const VOICE_OFF_WORDS = /\b(suno mat|mat suno|sunna band|sunna bandh|sunna band karo|listening (?:off|band)|mic (?:off|band)|voice (?:mode )?(?:off|band)|bolo mat|mat bolo|chup raho|chup ho jao|stop listening|go to sleep|so jao)\b|सुनो मत|मत सुनो|सुनना बंद|बोलो मत|मत बोलो|चुप रहो|चुप हो जाओ/i;
/** Voice mode: how long a quiet line stays open before it closes and rests (11 Dec 2026, his rule: "no cost, only while
 *  listening and speaking": the wake word or a tap opens it again; it no longer reopens by itself), how long a line
 *  keeps coming back with nothing said at all, and how long "suno mat" or the X keeps it from starting by itself. */
const VOICE_MODE_IDLE_SECONDS = 30;
const VOICE_MODE_SILENCE_MS = 30 * 60_000;
const VOICE_OFF_FOR_MS = 10 * 60_000;
/** He spoke this recently: a conversation is going on, and nothing new is said or shown over it. */
const EXCHANGE_MS = 20_000;
/** He spoke on the open line this recently: the count of what came waits for the line to close (12 Dec 2026). */
const TALKED_ON_LINE_MS = 2 * 60_000;
// With the live line open: nothing of JARVIS's own (a reminder, the count of what came) is said while a conversation is
// going on, and a conversation is going on until a few seconds of quiet after the last word either way (his rule,
// 1 Dec 2026: "no interruption of any kind; after the conversation, when the chat closes or I stop for a few seconds").
// Until then what comes waits on the strip and is offered as a count. (28 Nov–30 Nov this was a minute and a half.)
const EXCHANGE_LIVE_MS = 8_000;
// "Nahi" to the count of what came, mid-conversation: nothing more is offered or said for this long, unless he asks
// for them ("ab batao jo aaye the"); they stay on the strip and the list.
const OFFERS_MUTE_MS = 30 * 60_000;
const READ_THEM_NOW = /\b(reminders?|alerts?|updates?|messages?|jo\s+aaye|aaye\s+the|jitne\s+aaye|kya\s+aaya)\b[\s\S]*\b(batao|bataiye|sunao|sunaiye|padho|padhiye|bolo|dikhao)\b|\b(ab|abhi)\s+(batao|bataiye|sunao)\b|(रिमाइंडर|अलर्ट|मैसेज|जो\s+आए|आए\s+थे)[\s\S]*(बताओ|बताइए|सुनाओ|पढ़ो|दिखाओ)|अब\s+बताओ/i;
/** "5 baje tak": minutes from now till that clock time today (the evening reading when the morning one has gone). */
function untilMinutes(text: string): number | undefined {
  const m = text.match(/(\d{1,2})(?::(\d{2}))?\s*(?:baje|बजे|pm|am|o'?clock)/i);
  if (!m) return undefined;
  let h = Number(m[1]);
  const mi = Number(m[2] ?? 0);
  const now = new Date();
  if (/pm/i.test(m[0]) && h < 12) h += 12;
  if (!/am|pm/i.test(m[0]) && h <= 12 && h * 60 + mi <= now.getHours() * 60 + now.getMinutes()) h += 12;
  const target = new Date(now);
  target.setHours(h, mi, 0, 0);
  const diff = Math.round((target.getTime() - now.getTime()) / 60_000);
  return diff > 0 ? diff : undefined;
}
const clockIn = (minutes: number) => {
  const d = new Date(Date.now() + minutes * 60_000);
  const h = d.getHours() % 12 || 12;
  const mm = d.getMinutes();
  return `${h}${mm ? `:${String(mm).padStart(2, '0')}` : ''} ${d.getHours() < 12 ? 'AM' : 'PM'}`;
};
// Going through the alerts by voice: skip to the next one; lay them all out.
const NEXT_WORDS =/^(?:ok(?:ay)?[,.]?\s*)?(?:next|agla|agli|aage|skip|chhodo|rehne do|next (?:one|wala|notification|alert)|agla (?:wala|notification|alert)|अगला|आगे|स्किप)[.!]?$/i;
const SHOW_ALL_WORDS = /\b(?:show (?:me )?(?:all|the) (?:incoming |new |pending )?(?:notification|notifications|alerts?|banners?)|show (?:me )?all|sab(?:hi)? (?:notification|notifications|alerts?|banners?)|(?:notification|notifications|alerts?|banners?)(?: dikhao| dikha do| dikhaao| batao|\?)|saare (?:notification|notifications|alerts?)|kya (?:aaya|aya) hai|what(?:'s| is| has) (?:waiting|new|come|pending for me)|सब (?:नोटिफ़िकेशन|नोटिफिकेशन|अलर्ट)|क्या आया है)/i;
const QUALIFIED = /\d|\b(?:last|pichhle|pichle|minute|minutes|min|ghante|ghanta|hour|hours|aaj|kal|today|yesterday|seen|unseen|dekhe|dekha|approved|approve|declined|waiting|sirf|only|from|se|wale|wali|urgent|important|meeting|meetings|task|tasks|message|messages|approval|approvals|mansi|nikki|himanshu|seema|sir)\b/i;

/** What he talked over is offered back for three minutes. */
const stillFresh = (at: number) => Date.now() - at < 3 * 60_000;

/** Where the conversation was when he paused it: what Resume picks up. */
interface PauseSnap {
  at: number;
  /** The part of JARVIS's line it had not said yet (it was mid-sentence). */
  rest: { text: string; lang: SpeakLang } | null;
  /** His words so far, when he was mid-sentence. */
  half: string;
  /** The question JARVIS had asked and was waiting on. */
  asked: string;
  /** What they were talking about (his last sentence), for "Hum X ki baat kar rahe the". */
  topic: string;
}
/** Paused longer than this: Resume first asks whether to carry on with what they were talking about. */
const RESUME_RECAP_MS = 10 * 60_000;
/** His half-said words lead his next sentence only this soon after Resume. */
const CARRY_FOR_MS = 2 * 60_000;
/** A line this short is said again whole after a pause (a part of it from the middle sounded wrong, 12 Dec 2026). */
const SHORT_LINE_CHARS = 160;
/** The brain's line waits at most this long for the voice to start it before it is shown anyway. */
const HELD_SHOW_MAX_MS = 6000;
/** The first few words of what they were talking about, for the recap question. */
const topicOf = (text: string) => {
  const words = text.replace(/[?？!।.]+$/g, '').trim().split(/\s+/);
  return words.length > 8 ? `${words.slice(0, 8).join(' ')}…` : words.join(' ');
};

export function ConversationProvider({ children }: { children: React.ReactNode }) {
  const { user } = useSession();
  const { prefs, applyServerPrefs, update: updatePrefs } = usePrefs();
  const { setVoiceProbe, setTalking, acknowledgeByRef, acknowledge, current: currentAlert, offer, acceptOffer, declineOffer,
    setHeldVisible, held, setPresenter, answerQuestion, snooze, snoozeAll, snoozeOffer, dismiss, presence, presentNext, skip: skipAlert, setAllVisible,
    allVisible, waiting, batchItems, offerBatch, seenAll, completeAll, approveAll, dismissAll, readItems, offeredItems, spotlight,
    stopReading, pendingReads, previous: previousAlert, setQuietFor } = useAlertEngine();
  const inMeeting = presence.inMeeting;
  const { data: dash } = useDashboard();
  const paName = dash?.pa_name ?? '';
  const isMD = user?.role === 'MD';
  const address = addressOf(user);
  const addressHi = addressHiOf(user);
  const md = mdWord(dash);            // how the MD is referred to on the PA's side ("Sent to Ma'am")
  const mdHi = mdWordHi(dash);

  const [messages, setMessages] = useState<Msg[]>([]);
  const [draft, setDraftState] = useState<Draft | null>(null);
  const [draftError, setDraftError] = useState('');
  const [busy, setBusy] = useState<Busy>('');
  const [speaking, setSpeaking] = useState(false);
  const [hints, setHints] = useState<string[]>(BASE_HINTS);
  const [answers, setAnswers] = useState<Answer[]>([]);
  const [talkOpen, setTalkOpen] = useState(false);
  const [talkOpenedAt, setTalkOpenedAt] = useState(0);
  const [talkMode, setTalkMode] = useState<'voice' | 'type' | 'dock'>('voice');
  const [itemToOpen, setItemToOpen] = useState('');
  // The live conversation (src/lib/liveVoice.ts): the line's state, and whether its voice is playing right now.
  const [live, setLive] = useState<LineState>('off');
  /** His words as the live line hears them, before the sentence is final (shown under the orb, 30 Nov 2026). */
  const [livePartial, setLivePartial] = useState('');
  const [liveSpeaking, setLiveSpeaking] = useState(false);
  /** The relay's own phase of the conversation (idle | hearing | committed | speaking), so the screen says the truth
   *  (3 Dec 2026: it said "Listening" through a 34 s brain run). */
  const [livePhase, setLivePhase] = useState('');
  // In a meeting with silent replies on: JARVIS still saves and sends, but answers on the screen (and a vibration),
  // never aloud; the live line (which speaks by itself) is not opened then.
  const quietReplies = inMeeting && prefs.meetingQuietReplies;
  // Pause (his ask, 11 Dec 2026): the line closed (no cost), the mic, "Hey JARVIS" and every spoken word off, "Paused"
  // on the screen; Resume carries on where it stopped (see pauseTalk / resumeTalk). pauseRef holds where that was.
  const [paused, setPaused] = useState(false);
  const pauseRef = useRef<PauseSnap | null>(null);
  // His half-said words at the pause: they lead the next sentence he finishes after Resume (both ways of listening).
  const carryRef = useRef<{ text: string; at: number } | null>(null);
  useEffect(() => {
    setSpeechQuiet(quietReplies || paused);
    return () => setSpeechQuiet(false);
  }, [quietReplies, paused]);
  // A server with no live line says so in /me/: the phone's own recogniser is the way then.
  const liveOnServer = user?.features?.live !== false;
  // The day the live minutes ran out (11 Dec 2026, his daily cap): the phone's own listener for the rest of that day.
  const [liveCappedOn, setLiveCappedOn] = useState('');
  const liveWanted = liveAvailable && liveOnServer && prefs.liveVoice && !!user && !quietReplies && liveCappedOn !== new Date().toDateString();
  const lastLiveSay = useRef('');       // the last line the server had the voice read (its transcript is not shown twice)
  const liveSayAt = useRef(0);          // when that line was handed to the voice
  const liveSpeakAt = useRef(0);        // when the line started speaking its current line (for the rest of it after a pause)
  // The brain's line on the live line is shown when the voice starts saying it, not seconds before (12 Dec 2026, his
  // test: the answer stood on the screen while the voice was still silent, and "देख रहा हूँ" came under it).
  const heldShow = useRef<Msg[]>([]);
  const heldShowTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const showOnSpeak = useRef(false);
  const endAfterSpeech = useRef(false); // "bas": the line closes once its goodbye is said
  const lineEndedBy = useRef('');       // the relay closed the line itself ("idle", "cap"): not a drop, never reopened
  const answersRef = useRef<Answer[]>([]); // what is on screen, for "is list ka PDF" and "pehla wala"
  const lastQuestion = useRef('');
  const lastCountAt = useRef(0); // when a count was last answered with a card ("20 tasks"): "kaun se?" points at it
  // Voice mode (his ask, 26 Nov 2026): the line opened by itself when the app came up and stays open; when it was
  // last heard from; until when he has switched it off ("suno mat", the X, "bas"); and whether he spoke a moment
  // ago (an exchange), so alerts keep their distance only while a conversation is really going on.
  const voiceModeRef = useRef(false);
  const lastHeardAt = useRef(0);
  const voiceOffUntil = useRef(0);
  const talkOpenRef = useRef(false);
  const [exchanging, setExchanging] = useState(false);
  const exchangeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // "Nahi" to the count of what came while talking: the rest of the conversation is his; nothing is offered or said
  // until he asks for them or the mute runs out (the engine keeps them on the strip and the list meanwhile).
  const [offersMuted, setOffersMuted] = useState(false);
  const muteTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const muteOffers = (on: boolean) => {
    if (muteTimer.current) clearTimeout(muteTimer.current);
    muteTimer.current = null;
    setOffersMuted(on);
    if (on) muteTimer.current = setTimeout(() => setOffersMuted(false), OFFERS_MUTE_MS);
  };
  // The lock cover (AppLock): while it is up nothing opens and nothing is said; a wake waits for the unlock.
  const [locked, setLockedState] = useState(isLockedNow());
  const wakeWaiting = useRef(false);
  useEffect(() => onLockChange(setLockedState), []);
  const markExchange = (forMs?: number, heard = true) => {
    if (heard) lastHeardAt.current = nowMs();
    const ms = forMs ?? (lineOpen() || talkOpenRef.current ? EXCHANGE_LIVE_MS : EXCHANGE_MS);
    setExchanging(true);
    if (exchangeTimer.current) clearTimeout(exchangeTimer.current);
    exchangeTimer.current = setTimeout(() => {
      exchangeTimer.current = null;
      setExchanging(false);
    }, ms);
  };
  useEffect(() => {
    talkOpenRef.current = talkOpen;
  }, [talkOpen]);

  const messagesRef = useRef<Msg[]>([]);
  const draftRef = useRef<Draft | null>(null);
  const editedRef = useRef(false); // the user changed the card by hand, so the AI's "done" line may be stale
  const expectingRef = useRef(false); // JARVIS asked something and is waiting for the answer
  const silenceRef = useRef(0);
  const previousRef = useRef(''); // the sentence a clarification answer belongs to
  const langRef = useRef<SpeakLang>('en');
  const idemKey = useRef('');
  const offerRef = useRef<HeldOffer | null>(null); // "shall I read them?" is waiting for an answer
  const presentedOffer = useRef(0);
  const wokeAtRef = useRef(0);
  /** The last wake was a tap (the floating button, the Talk button): he meant it, it is never a false wake. */
  const wokeByTapRef = useRef(false);
  const calledRef = useRef(false); // he has just called JARVIS ("Ji Sir?") and has not said anything yet
  const longNextRef = useRef(false); // he said "lamba message hai": the next listening keeps going until "bas"
  // JARVIS just spoke an alert and asked its question ("Accept it?", "Done, or later?"): the next words answer it.
  const questionRef = useRef<{ item: EngineItem; q: AlertQuestion; spoken: string } | null>(null);
  // What JARVIS was saying when he talked over it (the part not yet said), for "continue".
  const cutRef = useRef<{ text: string; lang: SpeakLang; at: number } | null>(null);
  // JARVIS just asked "which one?": the options, so the next words are matched against them by the AI.
  const choicesRef = useRef<{
    intent: 'complete_task' | 'accept_request' | 'decline_request' | 'change_task' | 'delete_task';
    items: { id: string; title: string }[];
  } | null>(null);
  const fns = useRef<{
    heard: (t: string) => void;
    voiceError: (m: string, c: string) => void;
    presentOffer: (o: HeldOffer, greetFirst: boolean) => void;
    presentAlert: (item: EngineItem, spoken: string) => void;
    wake: () => void;
    barge: () => void;
    liveTool: (name: string, args: Record<string, unknown>, utterance?: string, callId?: string) => Promise<string>;
    flushOffline: () => Promise<void>;
    autoVoice: (greetFirst: boolean) => 'started' | 'later' | 'no';
    reopenLive: () => void;
    afterGreeting: (offerAt: number, startedAt: number) => void;
  }>({ heard: () => undefined, voiceError: () => undefined, presentOffer: () => undefined, presentAlert: () => undefined,
    wake: () => undefined, barge: () => undefined, liveTool: async () => '{}', flushOffline: async () => undefined,
    autoVoice: () => 'no', reopenLive: () => undefined, afterGreeting: () => undefined });

  // Which language the recogniser starts in. 'auto' is Indian English (Hinglish included) and, on Android 14+, the
  // phone switches to Hindi by itself. Older phones cannot switch, so there, once the last several turns were all
  // Hindi, the recogniser starts in Hindi instead. A pinned "Mostly pure Hindi" always wins.
  const [learnedHindi, setLearnedHindi] = useState(false);
  const recentLangs = useRef<('hi' | 'en')[]>([]);
  const canSwitchByItself = Platform.OS === 'android' && Number(Platform.Version) >= 34;
  const listenLang = prefs.listenLang === 'hi-IN' ? 'hi-IN' : learnedHindi && !canSwitchByItself ? 'hi-IN' : 'auto';
  const voice = useVoiceCapture(listenLang, {
    hints,
    thinkSeconds: prefs.thinkSeconds,
    onFinal: (text) => fns.current.heard(text),
    onError: (message, code) => fns.current.voiceError(message, code),
  });
  const { start: startVoice, cancel: cancelVoice, probe, level } = voice;

  // The alert engine borrows the microphone for its 2-second "is anyone talking?" check
  // (the background listener steps aside for it).
  useEffect(() => {
    setVoiceProbe(async () => {
      wakePause();
      await new Promise((r) => setTimeout(r, 250));
      try {
        return await probe();
      } finally {
        wakeResume();
      }
    });
    return () => setVoiceProbe(null);
  }, [setVoiceProbe, probe]);

  // Names the recogniser should expect, so "JARVIS", "Mansi" and "Sharma ji" are not turned into other words:
  // the two of them, the staff, and the contacts this person has explained to JARVIS.
  const mdName = dash?.md_name ?? '';
  // The first live line of the session is made ready as soon as he is signed in: the orb connects at once.
  useEffect(() => {
    if (user && liveAvailable && liveOnServer) prefetchLine();
  }, [user, liveOnServer]);
  useEffect(() => {
    if (!user) return;
    let cancelled = false;
    const people = [address, paName, mdName, md].filter(Boolean);
    Promise.all([
      api<{ results: StaffOption[] }>('/staff/').then((r) => r.data.results.map((s) => s.name)).catch(() => [] as string[]),
      api<{ results: ContactItem[] }>('/contacts/').then((r) => r.data.results.map((c) => c.name)).catch(() => [] as string[]),
    ]).then(([staff, contacts]) => {
      if (cancelled) return;
      const names = [...people, ...staff, ...contacts].flatMap((n) => [n, n.split(' ')[0]]).filter((n) => n.length > 1);
      setHints([...BASE_HINTS, ...new Set(names)].slice(0, 60));
    });
    return () => {
      cancelled = true;
    };
  }, [user, address, paName, mdName, md]);

  // ---------------------------------------------------------------- helpers
  // Every line shown is kept on the server, so the whole chat is there by day (11 Dec 2026, see chatHistory.ts).
  const chat = useChatHistory(!!user);
  const push = (role: Msg['role'], text: string, extra: Partial<Msg> = {}) => {
    const msg: Msg = { id: newId(), role, text, at: nowMs(), ...extra };
    chat.keep({ id: msg.id, role: msg.role, text: msg.text, tone: msg.tone, at: msg.at });
    if (extra.undo) setTimeout(clearUndo, UNDO_FOR_MS); // the Undo button goes once the window has passed
    if (role === 'jarvis' && extra.tone !== 'error' && collecting() && lineOpen()) {
      heldShow.current = [...heldShow.current, msg]; // the voice is about to say it: shown when it does (showHeld)
      return;
    }
    messagesRef.current = [...messagesRef.current, msg];
    setMessages(messagesRef.current);
  };
  /** The held line goes on the screen: the voice has started saying it, or it never will (closed, paused, no voice). */
  const showHeld = () => {
    showOnSpeak.current = false;
    if (heldShowTimer.current) clearTimeout(heldShowTimer.current);
    heldShowTimer.current = null;
    if (!heldShow.current.length) return;
    messagesRef.current = [...messagesRef.current, ...heldShow.current];
    heldShow.current = [];
    setMessages(messagesRef.current);
  };
  /** The brain's run is over: what it had JARVIS say shows the moment the voice starts it (at most a few seconds on). */
  const armHeldShow = (output: string) => {
    if (!heldShow.current.length) return;
    let spoken = false;
    try {
      spoken = !!(JSON.parse(output) as { say?: string }).say;
    } catch {
      spoken = false;
    }
    if (!spoken || !lineOpen()) {
      showHeld();
      return;
    }
    showOnSpeak.current = true;
    if (heldShowTimer.current) clearTimeout(heldShowTimer.current);
    heldShowTimer.current = setTimeout(showHeld, HELD_SHOW_MAX_MS);
  };
  const clearUndo = () => {
    if (!messagesRef.current.some((m) => m.undo)) return;
    messagesRef.current = messagesRef.current.map((m) => (m.undo ? { ...m, undo: false } : m));
    setMessages(messagesRef.current);
  };

  // The mic by the type box (his ask, 8 Dec 2026): the phone's recogniser writes what he says INTO THE BOX, in
  // Hinglish, for as long as he talks; nothing is sent until he taps Send himself. The orb keeps its own way. While
  // the box's mic writes, the orb's listening, the room check and "Hey JARVIS" stand aside (one recogniser).
  const dictation = useDictation(listenLang, { hints, onError: (message) => push('jarvis', message, { tone: 'error' }) });
  const { cancel: cancelDictation } = dictation;
  const setDraft = (d: Draft | null) => {
    draftRef.current = d;
    setDraftState(d);
  };
  const addAnswer = (view: DataView, question: string, text?: string) => {
    setAnswers((prev) => [{ id: newId(), view, question, text, at: Date.now() }, ...prev].slice(0, 20));
  };
  const removeAnswer = (id: string) => setAnswers((prev) => prev.filter((a) => a.id !== id));
  const clearAnswers = () => setAnswers([]);
  const clearItemToOpen = () => setItemToOpen('');
  /** The data card he is looking at, in a few plain fields, sent along with what he says. */
  const onScreen = () => {
    // The alerts he is going through (the list is open, or JARVIS just asked about one): "this one", "pehla wala",
    // "Sharmaji wali" point at them.
    if (allVisible || questionRef.current) {
      const items = waiting
        .map((w) => ({ id: w.ref?.id ?? (w.refType === 'shared_task' ? w.refId : w.requestId) ?? '', title: w.title }))
        .filter((i) => i.id && i.title)
        .slice(0, 15);
      if (items.length) return { kind: 'alerts', title: 'Waiting for you', items, filters: null };
    }
    const top = answersRef.current[0];
    if (!top) return null;
    return {
      kind: top.view.kind,
      title: top.view.title,
      items: top.view.rows.slice(0, 15).filter((r) => r.id && r.title).map((r) => ({ id: r.id, title: r.title })),
      // The request this card answered, so "sirf meetings" / "sab dikhao" start from the same list.
      filters: top.view.request ?? null,
    };
  };
  const showView = async (kind: string, label: string, query = '') => {
    setBusy('thinking');
    try {
      const res = await api<DataView>(`/views/${kind}/${query ? `?${query}` : ''}`);
      addAnswer(res.data, label);
    } catch {
      push('jarvis', `Couldn't load ${label.toLowerCase()} right now.`, { tone: 'error' });
    } finally {
      setBusy('');
    }
  };
  const openTalk = (mode: 'voice' | 'type' | 'dock' = 'voice') => {
    if (isLockedNow()) return; // the lock cover is up: the conversation (a modal, drawn over it) never opens on top of it
    setTalkOpen(true);
    setTalkMode(mode);
    setTalkOpenedAt(Date.now());
  };
  // Closing the sheet ends the conversation too: the microphone and the voice stop, so nothing keeps running
  // out of sight (and "Hey JARVIS" is listening again at once).
  const closeTalk = () => {
    showHeld();
    setTalkOpen(false);
    pauseRef.current = null; // the X ends the conversation, a pause included: "Hey JARVIS" starts afresh
    setPaused(false);
    carryRef.current = null;
    expectingRef.current = false;
    silenceRef.current = 0;
    calledRef.current = false;
    questionRef.current = null; // an unanswered alert question stays on its banner, nothing more is asked
    cancelVoice();
    dictation.cancel();
    stopSpeaking();
    // The X is his "switch it off": voice mode does not come back by itself for a while.
    voiceModeRef.current = false;
    voiceOffUntil.current = Date.now() + VOICE_OFF_FOR_MS;
    closeLine();
  };
  const history = () =>
    messagesRef.current.filter((m) => m.tone !== 'error').slice(-8).map((m) => ({ role: m.role, text: m.text }));
  const listen = () => {
    if (!user) return;
    if (pauseRef.current) return; // paused: the mic stays off until Resume
    if (dictation.isActive()) return; // the box's mic has the recogniser: he is writing, not talking to the orb
    if (lineOpen()) return; // the live line listens by itself, all the time
    // A short answer is expected only when JARVIS has just asked one thing (a card, a "which one?", an offer, an
    // alert's question); otherwise he gets a long moment to start speaking. After "lamba message hai" JARVIS keeps
    // listening across pauses until he says "bas".
    const long = longNextRef.current;
    longNextRef.current = false;
    const quick = !long && (!!draftRef.current || !!offerRef.current || !!choicesRef.current || !!questionRef.current);
    if (wakeSupported && prefs.wakeWordEnabled) {
      // One microphone user at a time: the background listener lets go first, then the recogniser starts.
      wakePause();
      setTimeout(() => startVoice({ quick, long }), 300);
    } else {
      startVoice({ quick, long });
    }
  };
  /** Show a JARVIS line, speak it, and (unless the conversation is over) listen again. */
  const reply = (show: string, speakText: string | undefined, lang: SpeakLang, keepOpen: boolean, extra: Partial<Msg> = {}) => {
    // Nothing to say (an item saved quietly while a clash question is still open): no empty bubble, no empty speech.
    if (!show && !speakText) return;
    // The bubble shows the words the voice says (the Devanagari line when the reply is Hindi), never a different
    // version of them (his test, 28 Nov 2026: the text and the voice did not match).
    push('jarvis', lang === 'hi' && speakText ? speakText : show, extra);
    expectingRef.current = keepOpen;
    silenceRef.current = 0;
    say(speakText || show, { interrupt: true, lang, fallback: show, onDone: keepOpen ? listen : undefined });
  };
  /** The card waiting for a yes / no / change (a card still asking a question is not "waiting"). */
  const waitingCard = () => {
    const d = draftRef.current;
    return d && !d.needs_clarification && d.action !== 'choose_destination' ? d : null;
  };
  const hiLine = (roman: string, devanagari: string) =>
    langRef.current === 'hi' ? { show: roman, speak: devanagari, lang: 'hi' as SpeakLang } : null;

  // ---------------------------------------------------------------- what the user said
  /** His words on the batch or the banner (see ALL_WORDS … above): true when done here, nothing goes to the brain. */
  const handleBatch = (text: string): boolean => {
    const items = batchItems();
    // "Isko": the item in front of him. On the home screen that is the one the turning banner shows (the spotlight);
    // with the sheet open, or elsewhere, the one JARVIS is on.
    const cur = (!allVisible && spotlight) || currentAlert;
    if (!items.length && !cur) return false;
    if (text.trim().split(/\s+/).length > 10 || NOT_BATCH.test(text)) return false;
    const groups = GROUP_TESTS.filter(([, re]) => re.test(text)).map(([g]) => g);
    const urgent = URGENT_WORDS.test(text);
    // "Himanshu ki taraf se", "from Mansi": a sender named among those who sent something waiting.
    const senders = Array.from(new Set(items.map((i) => (i.from || '').toLowerCase()).filter((f) => f.length >= 3)));
    const sender = senders.find((f) => new RegExp(`\\b${f.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`, 'i').test(text)) ?? null;
    const named = groups.length > 0 || urgent || !!sender;
    const subset = items.filter((i) => (!groups.length || groups.includes(groupOf(i))) && (!urgent || i.priority === 'URGENT' || i.priority === 'HIGH')
      && (!sender || (i.from || '').toLowerCase() === sender));
    const verb = LATER_WORDS.test(text) || SEEN_WORDS.test(text) || DONE_WORDS.test(text) || REMOVE_WORDS.test(text)
      || APPROVE_WORDS.test(text) || DECLINE_WORDS.test(text) || READ_WORDS.test(text) || SHOW_WORDS.test(text);
    // "Nancy wali approve kar do", "Pune wala done": the words pick the items out of the batch (within the pile named, if any).
    const picked = verb ? byWords(text, subset) : [];
    // "16 jo nahi padhe unko padh do", "unread wale padho", "baaki padho": the whole batch (or what is left of it).
    const readAll = READ_WORDS.test(text) && /\b\d+\b|\b(unko|inko|unread|nahi padhe|baaki|baki|saare|sab)\b|उनको|बाकी/i.test(text);
    const bulk = ALL_WORDS.test(text) || (named && !picked.length) || readAll;
    // "Aage wale bhi padho", "agla padho", "aur padho" while a read is on: the next one, never the count again.
    if (!picked.length && pendingReads() > 0 && text.split(/\s+/).length <= 6
        && (READ_WORDS.test(text) || /\b(aage|agle|agla|aur|next|baaki|baki)\b|आगे|अगला|और|बाकी/i.test(text))
        && !LATER_WORDS.test(text) && !SEEN_WORDS.test(text) && !DONE_WORDS.test(text) && !REMOVE_WORDS.test(text)) {
      questionRef.current = null;
      expectingRef.current = false;
      silenceRef.current = 0;
      skipAlert();
      return true;
    }
    const thisOne = !bulk && !picked.length && THIS_WORDS.test(text) && !!cur;
    const chosen = picked.length ? picked : subset;
    const targets = thisOne && cur ? [cur] : chosen;
    const n = targets.length;
    const one = thisOne || n === 1;
    const settle = (en: string, hi: string, listenAfter = false) => {
      offerRef.current = null;
      questionRef.current = null;
      expectingRef.current = listenAfter;
      silenceRef.current = 0;
      push('jarvis', en);
      const t = twin(en, hi);
      say(t.text, { interrupt: true, lang: t.lang, fallback: t.fallback, onDone: listenAfter ? listen : undefined });
    };
    const none = () => settle('None of those among them.', 'उनमें से कोई नहीं है।', true);
    const split = () => {
      const piles = new Map<AlertGroup, number>();
      for (const i of items) piles.set(groupOf(i), (piles.get(groupOf(i)) ?? 0) + 1);
      return {
        en: GROUP_ORDER.filter((g) => piles.get(g)).map((g) => `${piles.get(g)} ${GROUP_WORDS[g].en[piles.get(g) === 1 ? 0 : 1]}`).join(', '),
        hi: GROUP_ORDER.filter((g) => piles.get(g)).map((g) => `${piles.get(g)} ${GROUP_WORDS[g].hi}`).join(', '),
      };
    };
    // "Himanshu ki taraf se koi message?": yes or no, the count, and "padhun?" for those alone.
    if (sender && !verb && (UPDATE_Q.test(text) || groups.length)) {
      const who = items.find((i) => (i.from || '').toLowerCase() === sender)?.from || sender;
      if (!subset.length) {
        settle(`No, nothing from ${who}${groups.length ? ` among the ${GROUP_WORDS[groups[0]].en[1]}` : ''}.`, `नहीं, ${who} की तरफ़ से कुछ नहीं।`);
        return true;
      }
      const o = offerBatch(subset);
      const g = groups.length === 1 ? GROUP_WORDS[groups[0]] : null;
      const what = g ? (subset.length === 1 ? g.en[0] : g.en[1]) : subset.length === 1 ? 'update' : 'updates';
      settle(`Yes, ${subset.length} ${what} from ${who}. Shall I read ${subset.length === 1 ? 'it' : 'them'}?`,
        `जी, ${who} की तरफ़ से ${subset.length} ${g ? g.hi : 'अपडेट'}। पढ़ूँ?`, true);
      offerRef.current = o;
      return true;
    }
    // "Koi update hai?": yes, with the count by kind, and "padhun?"; nothing is read unasked.
    if (UPDATE_Q.test(text) && !bulk && !THIS_WORDS.test(text) && !SEEN_WORDS.test(text) && !DONE_WORDS.test(text) && !REMOVE_WORDS.test(text) && !LATER_WORDS.test(text)) {
      const o = offerBatch();
      if (!o) {
        settle('No, nothing new for you.', 'नहीं, आपके लिए कुछ नया नहीं है।');
        return true;
      }
      const c = split();
      settle(`Yes: ${c.en}. Shall I read them?`, `जी: ${c.hi}। पढ़ूँ?`, true);
      offerRef.current = o; // "haan" reads them one at a time; "baad mein" puts the batch to sleep
      return true;
    }
    // "Kitne tasks, kitni meetings?" while the count is on the table: the split by kind; "padhun?" still stands. Only a
    // count question ABOUT the pile (a kind named, or two or three bare words): "mere total partners kitne hain" with an
    // offer waiting is his own question for the brain, not the pile's count (3 Dec 2026: it answered "1 update" instead).
    if (COUNT_WORDS.test(text) && (named || ((offerRef.current || questionRef.current) && text.trim().split(/\s+/).length <= 3))) {
      const c = split();
      const keep = offerRef.current;
      settle(`${c.en || 'Nothing is waiting'}.`, `${c.hi || 'कुछ इंतज़ार में नहीं'}।`, !!keep);
      offerRef.current = keep;
      return true;
    }
    if (!bulk && !thisOne && !picked.length) return false;
    const them = one ? 'it' : picked.length ? `those ${n}` : `all ${n}`;
    if (DECLINE_WORDS.test(text) || APPROVE_WORDS.test(text)) {
      // "20 ke 20 approve kar do", "sab approvals decline", "Nancy wali approve": every approval or request among them, at once.
      const yes = !DECLINE_WORDS.test(text);
      const eligible = targets.filter((i) => i.question?.kind === 'approve' || (i.alertKind === 'NEW_REQUEST' && !!i.requestId));
      if (!eligible.length) {
        settle(one ? 'That is not an approval.' : 'None of those is an approval.', one ? 'ये कोई मंज़ूरी नहीं है।' : 'उनमें कोई मंज़ूरी नहीं है।', true);
        return true;
      }
      const single = eligible.length === 1;
      void approveAll(eligible, yes).then((k) => settle(
        yes ? (single ? 'Approved.' : `Approved ${k}.`) : (single ? 'Declined.' : `Declined ${k}.`),
        yes ? (single ? 'मंज़ूर कर दिया।' : `${k} मंज़ूर कर दिए।`) : (single ? 'मना कर दिया।' : `${k} मना कर दिए।`),
      ));
      return true;
    }
    if (LATER_WORDS.test(text)) {
      if (!n) { none(); return true; }
      const mins = minutesIn(text);
      void (async () => {
        let back: { label: string; labelHi: string } | null = null;
        if (!named && !thisOne && !picked.length) back = await snoozeAll(mins);
        else {
          for (const item of targets) {
            const r = await snooze(item, mins);
            if (r) back = { label: r.label, labelHi: r.labelHi };
          }
          if (!named) declineOffer();
        }
        if (back) settle(`I'll bring ${them} back ${back.label}.`, `${back.labelHi || back.label} फिर बताऊँगा।`);
        else settle(`Okay, ${them} later.`, 'ठीक है, बाद में।');
      })();
      return true;
    }
    if (SEEN_WORDS.test(text)) {
      if (!n) { none(); return true; }
      void seenAll(targets).then((k) => settle(one ? 'Seen.' : `Done, ${k} marked seen.`, one ? 'देख लिया।' : `हो गया, ${k} देख लिए।`));
      return true;
    }
    if (DONE_WORDS.test(text)) {
      if (!n) { none(); return true; }
      void completeAll(targets).then((k) => settle(
        one ? (k ? 'Marked done.' : 'Okay, cleared.') : `Done: ${k} marked done, the rest cleared.`,
        one ? (k ? 'पूरा मार्क कर दिया।' : 'ठीक है, हटा दिया।') : `हो गया: ${k} पूरे मार्क किए, बाकी हटा दिए।`,
      ));
      return true;
    }
    if (REMOVE_WORDS.test(text)) {
      if (!n) { none(); return true; }
      void dismissAll(targets).then(() => settle(
        one ? "Removed; it's still on your list." : `Cleared ${n} from the screen; they're still on your lists.`,
        one ? 'हटा दिया; लिस्ट में है।' : `${n} स्क्रीन से हटा दिए; लिस्ट में हैं।`,
      ));
      return true;
    }
    if (UNREAD_WORDS.test(text)) {
      declineOffer();
      settle(one ? 'Okay, it stays.' : 'Okay, they stay unread on your list.', 'ठीक है, वैसे ही रहेंगे।');
      return true;
    }
    if (!thisOne && !named && !picked.length && SHOW_WORDS.test(text)) {
      // "Sab dikhao" / "show all": laid out as cards with their buttons, the count said, then JARVIS listens.
      const c = split();
      setAllVisible(true);
      settle(`${c.en}.`, `${c.hi}।`, true);
      return true;
    }
    if (!thisOne && (READ_WORDS.test(text) || SHOW_WORDS.test(text) || ONLY_WORDS.test(text) || (named && text.trim().split(/\s+/).length <= 3))) {
      // "Sirf urgent wale", "only meetings", "approvals wale dikhao", "Nancy wali padho", "sab padho": those, one at a time, each with its question.
      if (!chosen.length) { none(); return true; }
      offerRef.current = null;
      questionRef.current = null;
      silenceRef.current = 0;
      readItems(chosen);
      return true;
    }
    return false;
  };

  // "Till when?" was asked after "mujhse abhi bolo mat" with no time said: the next sentence answers it.
  const quietAskRef = useRef(false);
  const sayNow = (en: string, hi: string, listenAfter = false) => {
    offerRef.current = null;
    questionRef.current = null;
    expectingRef.current = listenAfter;
    silenceRef.current = 0;
    push('jarvis', en);
    const t = twin(en, hi);
    say(t.text, { interrupt: true, lang: t.lang, fallback: t.fallback, onDone: listenAfter ? listen : undefined });
  };
  /** His words about JARVIS's own voice: stop reading, go back one, be quiet for a while. True when done here. */
  const handleQuiet = (text: string): boolean => {
    const words = text.trim().split(/\s+/).length;
    if (quietAskRef.current) {
      quietAskRef.current = false;
      const mins = minutesIn(text) ?? untilMinutes(text) ?? 60;
      setQuietFor(mins);
      sayNow(`Okay, quiet till ${clockIn(mins)}.`, `ठीक है, ${clockIn(mins)} तक चुप रहूँगा।`);
      return true;
    }
    // "Suno mat" / "ab bolo mat" with no time in it, while the conversation is open: voice mode goes off. JARVIS
    // says so, the line closes once that is said, and it does not come back by itself for a while (the orb or "Hey
    // JARVIS" bring it back at once).
    if (VOICE_OFF_WORDS.test(text) && words <= 8 && (lineOpen() || talkOpenRef.current) && minutesIn(text) === undefined && untilMinutes(text) === undefined) {
      stopSpeaking();
      declineOffer();
      stopReading();
      voiceModeRef.current = false;
      voiceOffUntil.current = Date.now() + VOICE_OFF_FOR_MS;
      expectingRef.current = false;
      silenceRef.current = 0;
      questionRef.current = null;
      const t = twin(`Okay, ${address}.`, `ठीक है, ${addressHi}।`);
      push('jarvis', t.fallback);
      if (lineOpen()) {
        endAfterSpeech.current = true; // the line says it and closes (the same way as after "bas")
        say(t.text, { interrupt: true, lang: t.lang, fallback: t.fallback });
      } else {
        say(t.text, { interrupt: true, lang: t.lang, fallback: t.fallback, onDone: closeTalk });
      }
      return true;
    }
    if (QUIET_WORDS.test(text) && words <= 10) {
      stopSpeaking();
      declineOffer();
      stopReading();
      const mins = minutesIn(text) ?? untilMinutes(text);
      if (mins) {
        setQuietFor(mins);
        sayNow(`Okay, quiet till ${clockIn(mins)}.`, `ठीक है, ${clockIn(mins)} तक चुप रहूँगा।`);
      } else {
        quietAskRef.current = true;
        sayNow('Till when?', 'कब तक?', true);
      }
      return true;
    }
    if (STOP_WORDS.test(text) && words <= 5) {
      stopSpeaking();
      declineOffer();
      stopReading();
      sayNow('Okay.', 'ठीक है।');
      return true;
    }
    if (PREV_WORDS.test(text) && words <= 7 && (currentAlert || questionRef.current || pendingReads() > 0)) {
      questionRef.current = null;
      expectingRef.current = false;
      silenceRef.current = 0;
      previousAlert();
      return true;
    }
    return false;
  };

  const heard = (said: string) => {
    Haptics.selectionAsync().catch(() => undefined); // instant "got it" tick
    setHeldVisible(false); // he is talking: nothing should sit on top of the conversation
    noteHere('spoke');
    markExchange();
    silenceRef.current = 0;
    expectingRef.current = false;
    // "Hey JARVIS" said while JARVIS was already listening is a call, not an instruction: answer it here, at
    // once. With more after it ("Hey JARVIS, kal 5 baje…") only the rest is the instruction.
    const text = withDictation(withCarry(said.replace(WAKE_PHRASE, '').trim()));
    if (!text) {
      greet();
      return;
    }
    // Just called, and all that followed was one or two small words. A greeting back ("hello") or a call he made by
    // tapping (the floating button, the Talk button) is him: JARVIS answers and keeps listening for what he wants
    // (11 Dec 2026, his report: "I say hello, it stops, says Tap and speak"). Only after "Hey JARVIS", which the
    // room can set off, is a stray "okay" / "haan" a false wake, closed quietly.
    if (calledRef.current && !questionRef.current && isFiller(text)) {
      if (wokeByTapRef.current || isGreeting(text)) {
        push('user', text);
        const t = twin(`Yes ${address}, tell me.`, isMD ? `जी ${addressHi}, बताइए।` : 'जी, बताइए।');
        reply(t.fallback, t.lang === 'hi' ? t.text : undefined, t.lang, true);
        return; // still called: he has not said what he wants yet, so the quiet rounds then rest as after the greeting
      }
      calledRef.current = false;
      expectingRef.current = false;
      wakeNoteEmpty();
      return;
    }
    // "Continue" / "aage bolo" after he talked over JARVIS: the rest of what it was saying, from the sentence it
    // stopped in. Nothing is asked of the server; the words are already here.
    const cut = cutRef.current;
    if (cut && stillFresh(cut.at) && CONTINUE_WORDS.test(text) && text.split(/\s+/).length <= 8) {
      cutRef.current = null;
      calledRef.current = false;
      push('user', text);
      expectingRef.current = true;
      say(cut.text, { interrupt: true, lang: cut.lang, onDone: listen });
      return;
    }
    calledRef.current = false;
    // "Lamba message hai" / "sunte raho" / "long message": he wants to speak for a while. JARVIS says so, and the
    // next listening keeps going across pauses until "bas"; everything said is then one instruction.
    if (LONG_CUE.test(text) && text.split(/\s+/).length <= 8 && !waitingCard()) {
      push('user', text);
      longNextRef.current = true;
      const t = twin(`Go ahead, ${address}, I'm listening. Say “bas” when you're done.`, `बोलिए ${addressHi}, मैं सुन रहा हूँ। ख़त्म होने पर “बस” बोलिए।`);
      reply(t.fallback, t.lang === 'hi' ? t.text : undefined, t.lang, true);
      return;
    }
    push('user', text);
    lastQuestion.current = text;
    // "Kaun se?" right after a count ("20 tasks"): the list is already on the screen; it is pointed at, not read.
    if (WHICH_ONES.test(text) && text.split(/\s+/).length <= 3 && nowMs() - lastCountAt.current < 120_000) {
      lastCountAt.current = 0;
      const t = twin("They're on the screen.", 'स्क्रीन पर हैं।');
      push('jarvis', t.fallback);
      expectingRef.current = true;
      silenceRef.current = 0;
      say(t.text, { interrupt: true, lang: t.lang, fallback: t.fallback, onDone: listen });
      return;
    }
    if (handleQuiet(text)) return; // "bas", "isse pehle wala", "abhi bolo mat": about JARVIS's own voice, done here
    if (handleBatch(text)) return; // a word on the batch or the banner: done here, never a "which one?"
    const pendingOffer = offerRef.current;
    if (pendingOffer) {
      if (answerOffer(offerAnswer(text))) return; // "batao" / "nahi": settled here, never read by the brain
      interpret(text, '', `JARVIS asked: "${pendingOffer.text}" (${pendingOffer.count} alerts kept while away)`);
      return;
    }
    const pq = questionRef.current;
    // Going through the alerts: "next" leaves this one waiting and says the next; "sab dikhao" lays them all out as
    // cards with their buttons and the microphone. Neither goes to the server.
    if ((pq || currentAlert) && NEXT_WORDS.test(text) && text.split(/\s+/).length <= 4) {
      questionRef.current = null;
      expectingRef.current = false;
      silenceRef.current = 0;
      skipAlert();
      return;
    }
    // Only the plain "show me what is waiting": a question with a span, a day, a sender, a state or a kind ("last 10
    // minutes", "aaj ke", "Mansi ne", "dekhe hue", "sirf approvals") is answered by the server's notifications card.
    if (SHOW_ALL_WORDS.test(text) && !QUALIFIED.test(text) && text.split(/\s+/).length <= 6) {
      // "Show me all the notifications": laid out as cards, and said pile by pile (tasks, approvals, meetings,
      // messages), so nothing is missed; then JARVIS listens for what to do with them.
      questionRef.current = null;
      silenceRef.current = 0;
      const all = [...waiting, ...held.filter((h) => !waiting.some((w) => w.key === h.key))];
      setAllVisible(all.length > 0);
      const d = describeWaiting(all, address, addressHi);
      const t = twin(d.en, d.hi);
      push('jarvis', d.en);
      expectingRef.current = all.length > 0;
      say(t.text, { interrupt: true, lang: t.lang, fallback: t.fallback, onDone: all.length ? listen : undefined });
      return;
    }
    if (pq && FREE_ANSWER_KINDS.has(pq.q.kind)) {
      // "Kal shaam tak" / "nahi ho payega, ..." / "Sunil ko de do": free words, read by the server.
      answerOnServer(pq, text);
      return;
    }
    if (pq) {
      // The answer to the alert's question; anything else he says is understood as itself (the banner stays).
      interpret(text, '', `JARVIS asked: "${pq.q.en || pq.spoken}" about "${pq.item.title}"`);
      return;
    }
    const card = waitingCard();
    // The card itself goes along too, so a "yes" can take the time JARVIS offered, or a new time can be checked.
    if (card) interpret(text, card.transcript, describeDraft(card), null, card);
    else interpret(text, previousRef.current, '', choicesRef.current);
  };

  const voiceError = (message: string, code: string) => {
    if (SILENCE_CODES.has(code)) {
      if (!expectingRef.current) return; // the user tapped once and said nothing: just rest
      silenceRef.current += 1;
      // An alert's question with no answer: one more listen, then it stays on its banner, nothing more is said
      // about it; the next of several that came together is told now.
      if (questionRef.current) {
        if (silenceRef.current < 2) listen();
        else {
          questionRef.current = null;
          silenceRef.current = 0;
          expectingRef.current = false;
          presentNext();
        }
        return;
      }
      // Woken by "Hey JARVIS", greeted, and nothing said (most likely a false wake): two quiet rounds, then rest
      // without a word. No "Sir?" nudge for a call that never had anything behind it.
      const calledOnly = calledRef.current && !draftRef.current && !offerRef.current && !choicesRef.current && !previousRef.current;
      if (calledOnly) {
        if (silenceRef.current < 2) listen();
        else {
          silenceRef.current = 0;
          expectingRef.current = false;
          calledRef.current = false;
          if (!wokeByTapRef.current) wakeNoteEmpty(); // a tap with nothing said is not a false "Hey JARVIS"
        }
        return;
      }
      // Is JARVIS waiting on him (a card, a question, a "which one?", an offer, an alert's own question)?
      const waiting = !!draftRef.current || !!offerRef.current || !!choicesRef.current || !!previousRef.current || !!questionRef.current;
      if (!waiting) {
        // He got his answer and said nothing more: stop here so "Hey JARVIS" is listening again straight away.
        silenceRef.current = 0;
        expectingRef.current = false;
        return;
      }
      if (silenceRef.current < NUDGE_AFTER_ROUNDS) {
        listen(); // he may be thinking: keep listening quietly
      } else if (silenceRef.current === NUDGE_AFTER_ROUNDS) {
        // (Read afresh: the check above narrowed the ref for TypeScript, but it may have been set since.)
        const pq = questionRef.current as { item: EngineItem; q: AlertQuestion; spoken: string } | null;
        if (pq) {
          // The alert's own question once more ("Rakh dun?"), not a bare "Sir?": the conversation stays open until
          // he answers or it rests (his rule, 25 Nov 2026).
          const hindi = langRef.current === 'hi' && !!pq.q.hi;
          say(hindi ? pq.q.hi : pq.q.en, { interrupt: true, lang: hindi ? 'hi' : 'en', fallback: pq.q.en, onDone: listen });
        } else {
          const hi = hiLine(`${address}?`, `${addressHi}?`);
          if (hi) say(hi.speak, { interrupt: true, lang: 'hi', fallback: hi.show, onDone: listen });
          else say(`${address}?`, { interrupt: true, onDone: listen });
        }
      } else if (silenceRef.current < REST_AFTER_ROUNDS) {
        listen();
      } else {
        // Rest. A tap or "Hey JARVIS" starts the conversation again; nothing is lost.
        silenceRef.current = 0;
        expectingRef.current = false;
        calledRef.current = false;
        if (offerRef.current) {
          offerRef.current = null;
          declineOffer(); // no answer: they stay in the list, quietly
        }
      }
      return;
    }
    expectingRef.current = false;
    push('jarvis', message, { tone: 'error' });
  };

  /** A plain yes or no to the count: yes reads them one at a time (the engine), no leaves them and brings them back
   *  at the usual "later" time. True when it was one of the two; false = the words were something else. */
  const answerOffer = (yn: 'yes' | 'no' | null): boolean => {
    if (!yn || !offerRef.current) return false;
    offerRef.current = null;
    questionRef.current = null;
    if (yn === 'yes') {
      expectingRef.current = true;
      silenceRef.current = 0;
      acceptOffer();
      return true;
    }
    expectingRef.current = false;
    if (lineOpen() || talkOpenRef.current) {
      // Mid-conversation (his rule, 28 Nov 2026): "nahi" means not now; they stay on the strip and the list, nothing
      // more is offered until he asks ("ab batao jo aaye the") or the conversation is long over.
      declineOffer();
      muteOffers(true);
      const hi = hiLine('Okay.', 'ठीक है।');
      if (hi) reply(hi.show, hi.speak, 'hi', false);
      else reply('Okay.', undefined, 'en', false);
      return true;
    }
    snoozeOffer()
      .then((back) => {
        const en = back ? `Okay, I'll bring it up again ${back.label}.` : "Okay, I'll remind you again later.";
        const hi = hiLine(en, back ? `ठीक है, ${back.labelHi || back.label} फिर बताऊँगा।` : 'ठीक है, बाद में फिर बताऊँगा।');
        if (hi) reply(hi.show, hi.speak, 'hi', false);
        else reply(en, undefined, 'en', false);
      })
      .catch(() => sayOwn(`Sorry ${address}, I couldn't set that.`, `माफ़ कीजिए ${addressHi}, वो सेट नहीं हो पाया।`, { interrupt: true }));
    return true;
  };

  // "Sir, while you were away: … Shall I read them?" — asked once JARVIS is idle (or right after "Hey JARVIS").
  const presentOffer = (o: HeldOffer, greetFirst: boolean) => {
    offerRef.current = o;
    // The count is asked from where he is and the screen stays as it was; the orb in the bar shows JARVIS listening
    // (his rule, 29 Nov 2026: the chat screen never opens by itself to begin a conversation).
    const hi = replyLang() === 'hi'; // the language JARVIS is using with him now (Hindi right after the opening greeting)
    const show = (greetFirst ? `Ji ${address}? ` : '') + o.text;
    const speak = (greetFirst ? `जी ${isMD ? addressHi : ''}? `.replace(' ?', '?') : '') + (hi ? o.textHi : o.text);
    push('jarvis', show);
    expectingRef.current = true;
    silenceRef.current = 0;
    say(speak, { interrupt: true, lang: hi || greetFirst ? 'hi' : 'en', fallback: show, onDone: listen });
  };

  // An alert JARVIS brings to him by voice (a tapped notification, or one that is due while he is here): come to
  // the orb screen, say it, ask its one question, and listen once for the answer. The alert line arrives in the
  // reader's language (the server picks); the question follows the line.
  const presentAlert = (item: EngineItem, spoken: string) => {
    const q = questionFor(item, isMD, { en: md, hi: mdHi });
    cancelVoice(); // the microphone closes first: JARVIS must never hear its own reminder as an answer
    questionRef.current = q ? { item, q, spoken } : null;
    offerRef.current = null;
    setHeldVisible(false);
    // The alert is said and asked from where he is: the banner carries it, the orb in the corner grows while it
    // waits for his answer. The talk sheet is not opened over the banners (it comes up only if his answer needs a card).
    // No line (only the question: "Shall I tell Sir when you'll do it?" after Seen): the language JARVIS uses with him.
    const hindi = spoken ? langOfText(spoken) === 'hi' : replyLang() === 'hi';
    const ask = hindi ? q?.hi : q?.en;
    const line = ask ? `${spoken} ${ask}`.trim() : spoken;
    push('jarvis', line);
    expectingRef.current = !!q;
    silenceRef.current = 0;
    calledRef.current = false;
    say(line, { interrupt: true, lang: hindi ? 'hi' : 'en', fallback: q?.en ? `${spoken} ${q.en}`.trim() : spoken, onDone: q ? listen : undefined });
  };

  /**
   * Free words after a question about work between people ("Shall I tell Sir when you'll do it?", "Ring again, or
   * give it to someone else?", "Shall I give it to someone else?"): the server reads them and does what they say.
   * A follow-up ("By when?", "Who should get it?") keeps JARVIS listening; words about something else entirely are
   * understood as a sentence of their own.
   */
  const answerOnServer = async (pq: { item: EngineItem; q: AlertQuestion; spoken: string }, text: string) => {
    if (!pq.item.alertId) {
      questionRef.current = null;
      interpret(text, previousRef.current, '');
      return;
    }
    setBusy('thinking');
    try {
      const res = await api<AlertAnswer>(`/alerts/${pq.item.alertId}/answer/`, { method: 'POST', body: { text }, timeoutMs: 30000 });
      setBusy('');
      const a = res.data;
      if (!a.handled) {
        questionRef.current = null;
        interpret(text, previousRef.current, '');
        return;
      }
      dismiss(pq.item);
      dataChanged.emit();
      const lang: SpeakLang = a.lang === 'hi' ? 'hi' : 'en';
      if (a.ask) {
        questionRef.current = { item: { ...pq.item, question: a.ask }, q: a.ask, spoken: '' };
        reply(a.show || a.ask.en, lang === 'hi' ? a.say : undefined, lang, true);
      } else {
        questionRef.current = null;
        reply(a.show || '', lang === 'hi' ? a.say : undefined, lang, false);
      }
    } catch (e) {
      setBusy('');
      questionRef.current = null;
      const msg = e instanceof ApiError ? e.message : "I couldn't reach the server.";
      push('jarvis', msg, { tone: 'error' });
      sayOwn(`Sorry ${address}, ${msg}`, `माफ़ कीजिए ${addressHi}, ${msg}`, { interrupt: true });
    }
  };

  // Woken by "Hey JARVIS": come to the orb screen, greet (and offer held alerts in the same breath), listen.
  const wake = () => {
    if (!user) return;
    if (isLockedNow()) {
      // The floating button, "Hey JARVIS" or the lock-screen button while the fingerprint cover is up: the greeting
      // waits for the unlock (his rule, 27 Nov 2026) instead of opening the conversation over the cover.
      if (!wakeWaiting.current) {
        wakeWaiting.current = true;
        onceUnlocked(() => {
          wakeWaiting.current = false;
          fns.current.wake();
        });
      }
      return;
    }
    if (pauseRef.current) {
      // "Hey JARVIS" or the floating button while paused: he wants it back, and it carries on where it stopped.
      openTalk();
      resumeTalk();
      return;
    }
    setHeldVisible(false);
    noteHere('wake');
    markExchange(); // he called: a conversation is starting
    voiceOffUntil.current = 0; // "Hey JARVIS" after "suno mat": he wants it back
    // With voice mode on and the app in front, the line he opens stays open afterwards too.
    voiceModeRef.current = prefs.autoVoice && liveWanted && AppState.currentState === 'active';
    openTalk();
    try {
      router.navigate('/');
    } catch {
      // not mounted yet; the greeting still works
    }
    if (offer && offer.id !== presentedOffer.current) {
      presentedOffer.current = offer.id;
      presentOffer(offer, true);
      return;
    }
    if (liveWanted) {
      startLive(true).catch(() => greet_());
      return;
    }
    greet_();
  };

  /** What JARVIS just asked and is waiting on, as facts for the brain (27 Nov 2026): the count with its items, the
   *  reminder's question, or the card. The brain reads the next words as the answer with this in front of it. */
  const askedNow = (card: Draft | null = null): AskedNow | null => {
    const o = offerRef.current;
    if (o) {
      return {
        kind: 'offer', text: o.text,
        items: offeredItems().slice(0, 20).map((i) => ({
          id: i.key, what: i.source === 'reminder' ? 'reminder' : (i.alertKind || i.kind || 'update').toLowerCase(), title: i.title,
          from: i.from || '', question: i.question ? { kind: i.question.kind, en: i.question.en } : null,
        })),
      };
    }
    const pq = questionRef.current;
    if (pq) return { kind: 'question', text: pq.q.en || pq.spoken, title: pq.item.title, question: { kind: pq.q.kind, en: pq.q.en || pq.spoken } };
    if (card) return { kind: 'card', text: describeDraft(card) };
    const ch = choicesRef.current;
    if (ch?.items?.length) {
      // "Which one?" is waiting: the brain reads the answer with the choices in front of it, instead of the old
      // reader taking the turn (his test, 28 Nov 2026: that reading took 16 s on the new model).
      return { kind: 'choice', text: previousRef.current || ch.intent || 'which one?', items: ch.items.slice(0, 20).map((i) => ({ id: String(i.id), title: i.title })) };
    }
    return null;
  };

  const interpret = async (text: string, previous: string, awaiting: string, choices: typeof choicesRef.current = null,
    pending: Draft | null = null) => {
    setBusy('thinking');
    try {
      // The waiting card without its long option lists (the server only needs what it says and when).
      const slim = pending ? { ...pending, categories: [], staff_candidates: [], target_candidates: [] } : null;
      const res = await api<Draft>('/assistant/interpret/', {
        method: 'POST',
        body: { text, previous, awaiting, choices, pending: slim, history: history().slice(0, -1), screen: onScreen(), asked: askedNow(pending) },
        timeoutMs: 75000, // the local brain on the server reads slowly (8 Dec 2026): a long sentence can take a minute
      });
      setBusy('');
      handleDraft(res.data);
    } catch (e) {
      setBusy('');
      // The server took too long (the local brain on a slow sentence): the line says so, and the sentence is NOT kept
      // for a re-send — the server may well have done it already, and a second copy would do it twice (9 Dec 2026,
      // after "connection nahi hai, online aate hi bhej dunga" stood on a reply that was merely late).
      if (e instanceof ApiError && e.status === 0 && e.code === 'timeout') {
        const line = twin(`${address}, this one is taking me a while. Please ask again in a moment.`,
          `${addressHi}, इस पर थोड़ा समय लग रहा है। थोड़ी देर में फिर पूछिए।`);
        push('jarvis', line.fallback, { tone: 'error' });
        say(line.text, { interrupt: true, lang: line.lang, fallback: line.fallback });
        return;
      }
      // No connection: a fresh instruction is kept on the phone and sent when the server is back (an answer to a
      // question or a waiting card belongs to this moment and is not kept).
      if (e instanceof ApiError && e.status === 0 && !awaiting && !choices && !pending && text.trim()) {
        enqueue(text);
        const line = twin(`No connection right now, ${address}. I've kept it and will send it as soon as we're back online.`,
          `${addressHi}, अभी कनेक्शन नहीं है। मैंने रख लिया है, ऑनलाइन आते ही भेज दूँगा।`);
        push('jarvis', line.fallback, { tone: 'saved' });
        say(line.text, { interrupt: true, lang: line.lang, fallback: line.fallback });
        return;
      }
      const msg = e instanceof ApiError ? e.message : 'Something went wrong.';
      push('jarvis', msg, { tone: 'error' });
      sayOwn(`Sorry ${address}. ${msg}`, `माफ़ कीजिए ${addressHi}। ${msg}`, { interrupt: true });
    }
  };

  /** What was said offline goes through now, oldest first, each announced as it lands; the rest wait if the server
   *  is still away. */
  const flushOffline = async () => {
    if (!queued().length || !user) return;
    await flush(async (q) => {
      const res = await api<Draft>('/assistant/interpret/', {
        method: 'POST',
        body: { text: q.text, previous: '', awaiting: '', choices: null, pending: null, history: [], screen: null },
        timeoutMs: 75000,
      });
      push('user', q.text);
      push('jarvis', `Back online. From earlier: “${q.text}”`);
      handleDraft(res.data);
    }, (e) => e instanceof ApiError && e.status === 0);
  };

  /** One of the lines the app builds itself, in the language JARVIS is using with this person. */
  const sayOwn = (en: string, hi: string, opts: { interrupt?: boolean; onDone?: () => void } = {}) => {
    const t = twin(en, hi);
    say(t.text, { ...opts, lang: t.lang, fallback: t.fallback });
  };

  // ---------------------------------------------------------------- the live conversation
  /** Open the live line (greeting first when woken by "Hey JARVIS"; the app's own opening line in voice mode).
   *  When it cannot open, the usual way takes over; with `tries` above one (the opening of voice mode) a line that
   *  would not open is tried again first, so the greeting comes through the line once it is connected (his ask,
   *  26 Nov 2026: "first make the voice connection, then say Namaste, Sir"). */
  const startLive = async (greet: boolean, opening?: string, tries = 1) => {
    if (!user || pauseRef.current) return; // paused: the line stays closed until Resume
    let opened = false;
    const ok = await openLine({
      onHeard: (text, final) => {
        const words = text.trim();
        if (!words) return;
        // The conversation shows itself the moment HE speaks (his rule, 30 Nov 2026: what is said must be seen while
        // it happens): the docked chat opens over the home with his words as they come, and the answer under them.
        // Never for JARVIS's own opening line, and never on a mere tap (his rule of 29 Nov 2026).
        if (!talkOpenRef.current) openTalk('dock');
        // He is speaking (words still coming): a conversation is on, so nothing of JARVIS's own is said over him, and the
        // opening's "no new update" never comes mid-sentence (1 Dec 2026: it did, because only a finished sentence counted).
        markExchange();
        if (!final) {
          setLivePartial(words);
          return;
        }
        setLivePartial('');
        Haptics.selectionAsync().catch(() => undefined);
        setHeldVisible(false);
        noteHere('spoke');
        markExchange();
        const last = messagesRef.current[messagesRef.current.length - 1];
        if (last?.role === 'user' && last.text === text) return;
        push('user', text);
        lastQuestion.current = text;
      },
      onSaid: (text) => {
        showHeld(); // (a held line first, so the chat keeps the order things were said in)
        // The server's own line was shown when it was decided; the model's reading of it is not shown again.
        const norm = (s: string) => s.replace(/[\s.,!?।]+/g, ' ').trim().toLowerCase();
        if (lastLiveSay.current && norm(text) === norm(lastLiveSay.current)) return;
        push('jarvis', text);
      },
      onTool: (callId, name, args, utterance) => fns.current.liveTool(name, args, utterance, callId)
        .then((output) => {
          armHeldShow(output);
          return output;
        }),
      onCard: (view, label) => addAnswer(view as DataView, label || 'JARVIS'),
      onNote: (note) => {
        // The relay took a sentence back (he went on talking after the pause that sent it; the whole sentence follows
        // as a new tool call): the brain run for it is withdrawn here and on the server (1 Dec 2026).
        if (note.kind === 'superseded') withdrawTool(String(note.call_id || ''));
        // The relay said "ठीक है, रख देता हूँ" for this sentence the moment it went (3 Dec 2026): when the brain comes
        // back with it done, it is shown as a notification with a chime, not spoken a second time.
        if (note.kind === 'acked') ackedTools.current.add(String(note.call_id || ''));
        if (note.kind === 'phase') setLivePhase(String(note.phase || ''));
        // The relay closed the line itself (11 Dec 2026): quiet for half a minute (it rests; the wake word or a tap opens
        // it again, and it costs nothing meanwhile), or the day's live minutes are used (his own listener from now on).
        if (note.kind === 'line_end') {
          lineEndedBy.current = String(note.why || 'idle');
          voiceModeRef.current = false;
          if (note.why === 'cap') {
            setLiveCappedOn(new Date().toDateString());
            push('jarvis', "Today's live voice time is used up; I'll listen the usual way till tomorrow.");
          }
        }
        // His voice over JARVIS's ("बस, सुनो"): the voice was cut at the relay; the phone stops what it plays too.
        if (note.kind === 'barge') stopSpeaking();
        if (note.kind === 'done') {
          // The session's own form did the work on the server (3 Dec 2026): the line goes into the chat, the lists
          // catch up, and when the relay had acked the order it is felt and seen rather than spoken.
          const text = String(note.text || '');
          if (text) push('jarvis', text);
          dataChanged.emit();
          const id = String(note.call_id || '');
          if (id && ackedTools.current.delete(id)) notifyDone(text, note.ok !== false);
        }
      },
      onState: (s, reason) => {
        setLive(s);
        if (s === 'open') opened = true;
        if (s === 'off') {
          showHeld(); // nothing more will be said on this line: what it was going to say is shown
          setLiveSpeaking(false);
          setLivePhase('');
          if (reason !== 'no_session') prefetchLine(); // the next tap connects at once
          const wasEnding = endAfterSpeech.current;
          endAfterSpeech.current = false;
          const endedBy = lineEndedBy.current;
          lineEndedBy.current = '';
          if (endedBy) {
            // Closed on purpose by the relay: no "dropped" line, no reopening; "Hey JARVIS" listens again, the chat stays.
            voiceModeRef.current = false;
            return;
          }
          // A line that dropped mid-conversation (the phone's network blinked) comes straight back by itself in voice
          // mode; only when that fails too is he told (his ask, 28 Nov 2026: never stuck).
          const dropped = reason === 'failed' && opened;
          if (dropped && voiceModeRef.current && AppState.currentState === 'active') {
            setTimeout(() => fns.current.reopenLive(), 1000);
          } else if (reason === 'failed' && (opened || tries <= 1)) {
            // (A line that never opened and is about to be tried again says nothing yet.)
            push('jarvis', 'The live line dropped. Tap the orb to carry on.', { tone: 'error' });
          }
          // A line that lived its full span in the middle of a conversation comes straight back; one that closed because
          // it was quiet rests (11 Dec 2026, his "no cost, only while listening and speaking"): the orb, a return to the
          // app or "Hey JARVIS" bring it back.
          if (reason === 'expired' && !wasEnding && voiceModeRef.current && AppState.currentState === 'active'
            && Date.now() - lastHeardAt.current < VOICE_MODE_SILENCE_MS) {
            setTimeout(() => fns.current.reopenLive(), 800);
          } else if (reason === 'idle' || reason === 'expired') {
            voiceModeRef.current = false;
          }
        }
      },
      onSpeaking: (on) => {
        setLiveSpeaking(on);
        if (on) liveSpeakAt.current = nowMs();
        if (on && showOnSpeak.current) showHeld(); // the voice has started the brain's line: now it is seen too
        // JARVIS has just finished a line: the conversation goes on for the quiet gap after it too (1 Dec 2026), so a
        // reminder or a count never lands the moment an answer ends; the gap does not count as him speaking.
        if (!on) markExchange(EXCHANGE_LIVE_MS, false);
        if (!on && endAfterSpeech.current) {
          // "Bas" / "suno mat": the goodbye is said, the line closes, and voice mode waits for him (the orb, a return
          // to the app or "Hey JARVIS" bring it back).
          endAfterSpeech.current = false;
          voiceModeRef.current = false;
          voiceOffUntil.current = Date.now() + VOICE_OFF_FOR_MS;
          closeLine();
          setTalkOpen(false);
        }
      },
      onListening: () => undefined,
      onLevel: (lvl) => level.setValue(Math.min(1, lvl / 3000)),
      onError: () => undefined,
    }, { greet, bargeIn: prefs.bargeIn, greeting: opening, idleSeconds: voiceModeRef.current ? VOICE_MODE_IDLE_SECONDS : undefined });
    if (!ok) {
      if (tries > 1 && AppState.currentState === 'active') {
        // Once more in a moment. Nothing else is said meanwhile (the count of what came waits for the greeting);
        // the hold does not count as him speaking.
        markExchange(4500, false);
        await new Promise((r) => setTimeout(r, 1500));
        if (lineState() !== 'off' || AppState.currentState !== 'active') return; // opened another way meanwhile, or he left
        await startLive(greet, opening, tries - 1);
        return;
      }
      voiceModeRef.current = false;
      // The usual turn-by-turn way: greet and listen with the phone's recogniser.
      if (greet || opening) greet_(opening);
      else listen();
    }
  };

  /** Voice mode: the quiet line comes back without a word (he said nothing to answer). */
  const reopenLive = () => {
    if (!user || pauseRef.current || !voiceModeRef.current || lineOpen() || live === 'connecting' || AppState.currentState !== 'active') return;
    if (!liveWanted) {
      voiceModeRef.current = false;
      return;
    }
    startLive(false).catch(() => undefined);
  };

  /**
   * Voice mode when JARVIS opens (his ask, 26 Nov 2026): the moment the app is up (and unlocked), JARVIS greets him
   * ("Good morning, Sir") and the line stays open behind the home, listening, so he just speaks. What has come is
   * counted by the alert engine as always ("2 messages and 1 reminder have come. Shall I read them?") right after
   * the greeting, so it is never a fixed line and never read out unasked: the few seconds of the greeting count as
   * a conversation, so the engine keeps what is due until then and offers it as a count. Coming back to the app
   * after a while reopens the line without a word; after a long while it greets again. Nothing starts when he has
   * switched it off ("suno mat", the X) a little while ago, while a conversation is open, or in a meeting with
   * silent replies; while JARVIS is only busy for a moment (speaking a reminder, thinking) the caller tries again.
   */
  const autoVoice = (greetFirst: boolean): 'started' | 'later' | 'no' => {
    if (!user || !prefs.autoVoice || quietReplies || pauseRef.current) return 'no';
    if (nowMs() < voiceOffUntil.current || lineOpen() || live === 'connecting' || talkOpen) return 'no';
    if (nowMs() - wokeAtRef.current < 8000) return 'no'; // "Hey JARVIS" opened the app: that greeting is already on its way
    if (speaking || liveSpeaking || busy || voice.state === 'listening') return 'later';
    if (questionRef.current || offerRef.current || draftRef.current) return 'later'; // JARVIS is in the middle of something with him
    // No spoken greeting when JARVIS opens (his rule, 3 Dec 2026: no "Namaste, Sir" / "Suprabhat, Sir" on open): the
    // line opens quietly and listens. What has come is still offered as a count by the alert engine, in Hindi unless
    // he has pinned English. "Hey JARVIS" keeps its "Ji Sir?", since that answers his call.
    if (greetFirst && pinnedLang() !== 'en') {
      setReplyLang('hi');
      langRef.current = 'hi';
    }
    if (!liveWanted) {
      return 'started'; // no live line on this phone: nothing is said; the count of what came comes from the engine as always
    }
    voiceModeRef.current = true;
    markExchange(2500); // the line opens first; what is due comes right after, as a count
    setHeldVisible(false);
    // The line, with no opening line through it (a line that will not open right after launch is tried three times
    // before the phone's voice steps in). The screen stays as it is: the conversation comes up when he speaks.
    startLive(false, '', 3).catch(() => undefined);
    return 'started';
  };

  /** After the opening greeting: nothing new came and nothing is being asked, so JARVIS says there is no new update
   *  (and how many older ones are still on his list), in the opening's language. */
  const afterGreeting = (offerAt: number, startedAt: number) => {
    if (!user || !lineOpen() || !voiceModeRef.current) return;
    if (presence.state === 'quiet' || presence.state === 'meeting') return; // quiet hours, a meeting: silent, always
    if (presentedOffer.current !== offerAt || offer || offerRef.current || questionRef.current || draftRef.current) return;
    // He has spoken (a word of his since the greeting counts, final or not), or JARVIS is mid-line, or a sentence is with
    // the brain: the conversation is his, and nothing of JARVIS's own cuts in (his rule, 1 Dec 2026).
    if (lastHeardAt.current > startedAt || livePartial || speaking || liveSpeaking || busy || exchanging) return;
    const n = pileOf(waiting, held).length;
    const en = n ? `${address}, no new update. ${n} from before ${n === 1 ? 'is' : 'are'} still on your list.` : `${address}, no new update right now.`;
    const hi = n ? `${addressHi}, कोई नया अपडेट नहीं है। पहले के ${n} अभी भी आपकी लिस्ट में हैं।` : `${addressHi}, अभी कोई नया अपडेट नहीं है।`;
    push('jarvis', en);
    const t = twin(en, hi);
    say(t.text, { lang: t.lang, fallback: t.fallback });
  };

  /** The brain runs in flight, by the line's call id, so one can be taken back when he goes on talking (1 Dec 2026). */
  const toolRuns = useRef(new Set<string>());
  /** Taken back (he went on talking): their line is not spoken; a change that had already stood is shown as done. */
  const withdrawnTools = useRef(new Set<string>());
  /** Given the relay's two-word ack at once (3 Dec 2026): their "done" is shown with a chime, not spoken again. */
  const ackedTools = useRef(new Set<string>());
  const withdrawTool = (callId: string) => {
    if (!callId || !toolRuns.current.has(callId)) return;
    withdrawnTools.current.add(callId);
    // The request itself is left to finish (3 Dec 2026: cut off here, a change the server had already made went
    // unseen). The server is told, so it stops before any tool runs and never answers the longer sentence with this
    // one's answer; a change that stood comes back marked booked and is shown as done.
    api('/assistant/live/cancel/', { method: 'POST', body: {}, timeoutMs: 8000 }).catch(() => undefined);
    console.log(`live tool ${callId}: taken back, he went on talking`);
  };

  const DONE_CHANNEL = 'jarvis-done';
  const doneChannel = useRef(false);
  /** The ack promised it; here is the result, done or not: felt and seen, not spoken (his rule, 3 Dec 2026). The chat
   *  already shows the line; a short buzz and a notification with the phone's chime carry it when he is not looking. */
  const notifyDone = (text: string, ok = true) => {
    Haptics.notificationAsync(ok ? Haptics.NotificationFeedbackType.Success : Haptics.NotificationFeedbackType.Error).catch(() => undefined);
    const body = text.trim();
    if (!body) return;
    (async () => {
      if (Platform.OS === 'android' && !doneChannel.current) {
        doneChannel.current = true;
        await Notifications.setNotificationChannelAsync(DONE_CHANNEL, {
          name: 'Done',
          importance: AndroidImportance.DEFAULT,
          lockscreenVisibility: AndroidNotificationVisibility.PRIVATE,
        }).catch(() => undefined);
      }
      await Notifications.scheduleNotificationAsync({
        content: { title: 'JARVIS', body, sound: true },
        trigger: Platform.OS === 'android' ? { channelId: DONE_CHANNEL } : null,
      });
    })().catch(() => undefined);
  };
  /** The brain's reply needs his word (a clash, a which-one, a question): spoken, whatever else came with it. */
  const asksHim = (d: Draft, line: string) =>
    d.needs_clarification || !!d.question || d.action === 'ask' || d.action === 'confirm_pending'
    || d.action === 'cancel_pending' || d.action === 'snooze' || /[?？]\s*$/.test(line);

  /** A form the live model filled: run it on the server exactly like a sentence the brain read, let the usual
   *  handling show cards and decide what JARVIS says, and give the model that line to read back. */
  const liveTool = async (name: string, rawArgs: Record<string, unknown>, utterance = '', callId = ''): Promise<string> => {
    const heardSaid = String(rawArgs.said ?? '').trim();
    // "Bol kar" on a message sheet: the sentence is the WhatsApp text for that person. Words he had half said before a
    // pause lead it (11 Dec 2026).
    const said = withDictation(withCarry(heardSaid));
    const args = said !== heardSaid ? { ...rawArgs, said } : rawArgs;
    // Every committed turn is forced into talk, so a cough, a half word or silence arrives too: nothing to do, and
    // nothing is said back (his go, 28 Nov 2026: no unasked speech).
    if (name === 'talk' && said.replace(/[^\p{L}\p{N}]/gu, '').length < 2) return JSON.stringify({ ok: true });
    const pq = questionRef.current;
    if (said && offersMuted && READ_THEM_NOW.test(said)) {
      // "Ab batao jo aaye the": the mute ends and the engine offers the count of what came, as always; a yes reads them.
      muteOffers(false);
      return JSON.stringify({ ok: true });
    }
    if (said && offerRef.current && answerOffer(offerAnswer(said))) {
      // A yes or no to the count on the live line: what the engine then says is the voice's answer.
      const until = nowMs() + 8000;
      while (!hasCollected() && nowMs() < until) await new Promise((r) => setTimeout(r, 60));
      return JSON.stringify({ say: takeCollected() || 'Ji.' });
    }
    if (said && (handleQuiet(said) || handleBatch(said))) {
      // A word on the batch or the banner, done on the phone: the line it says is the voice's answer.
      const until = nowMs() + 8000;
      while (!hasCollected() && nowMs() < until) await new Promise((r) => setTimeout(r, 60));
      return JSON.stringify({ say: takeCollected() || 'Ji.' });
    }
    if (pq && FREE_ANSWER_KINDS.has(pq.q.kind) && said) {
      // "Kal shaam tak" / "Sunil ko de do": free words for a question about work between people: the server reads
      // them as before, and what it answers is what the voice says.
      await answerOnServer(pq, said);
      return JSON.stringify({ say: takeCollected() || 'Ji.' });
    }
    setBusy('thinking');
    // The server may take a few seconds (the brain, a lookup): past a second and a bit the line says it is on it,
    // so the silence never feels like a drop (his ask, 28 Nov 2026); the answer follows as soon as it is there.
    const startedAt = nowMs();
    const onIt = setTimeout(() => {
      // One of the server's on-it lines, nothing about the answer itself, after the server's own wait for this line:
      // on the GPT-Live line "एक second, देख रहा हूँ" past 1.5 s (his go, 11 Dec 2026); the older line keeps 6 s (his
      // test, 28 Nov 2026: "ek pal… dekh raha hoon" before a 4 s answer was noise there). Never after the relay's own
      // two-word ack of an order ("ठीक है, रख देता हूँ"): that already told him.
      if (callId && ackedTools.current.has(callId)) return;
      if (lineOpen()) ackOnLine(replyLang() === 'hi' ? 'hi' : 'en');
    }, onItAfterMs());
    if (callId) toolRuns.current.add(callId);
    try {
      const card = waitingCard();
      const slim = card ? { ...card, categories: [], staff_candidates: [], target_candidates: [] } : null;
      const pendingOffer = offerRef.current;
      const awaiting = card ? describeDraft(card)
        : pq ? `JARVIS asked: "${pq.q.en || pq.spoken}" about "${pq.item.title}"`
        : pendingOffer ? `JARVIS asked: "${pendingOffer.text}" (${pendingOffer.count} alerts kept while away)` : '';
      const res = await api<Draft & { say: string }>('/assistant/live/tool/', {
        method: 'POST',
        body: { name, arguments: args, previous: card ? card.transcript : previousRef.current, awaiting,
          choices: card ? null : choicesRef.current, pending: slim, history: history(), screen: onScreen(), asked: askedNow(card),
          utterance_id: utterance },
        // The brain answers from what it has past 18 s (core/act.py), so this is only a backstop: a cut at 30 s left the
        // model to word the failure itself, in English, while the answer was still on its way (his test, 28 Nov 2026).
        timeoutMs: 75000,
      });
      clearTimeout(onIt);
      if (callId) toolRuns.current.delete(callId);
      setBusy('');
      const withdrawn = callId ? withdrawnTools.current.delete(callId) : false;
      const acked = callId ? ackedTools.current.delete(callId) : false;
      const d = res.data;
      const quiet = d as { duplicate?: boolean; silent?: boolean; cancelled?: boolean };
      if (quiet.duplicate || quiet.silent || quiet.cancelled) {
        // A repeat of one sentence (the first call's answer stands), a filler the brain lets pass ("okay", "hmm"), or a
        // sentence taken back: nothing is said and nothing is shown (28 Nov 2026).
        console.log(`live tool ${name}: ${quiet.duplicate ? 'duplicate' : quiet.cancelled ? 'withdrawn' : 'silent'}, ${nowMs() - startedAt} ms`);
        return JSON.stringify({ ok: true });
      }
      console.log(`live tool ${name}: ${nowMs() - startedAt} ms (${d.engine ?? ''})${acked ? ', acked' : ''}${withdrawn ? ', withdrawn' : ''}`);
      handleDraft(d);
      // A line said after a wait (a save, a search) arrives a moment later: give it that moment.
      const until = nowMs() + (d.action === 'confirm_pending' || d.action === 'ask' || d.action === 'briefing' ? 12000 : 250);
      while (!hasCollected() && nowMs() < until) await new Promise((r) => setTimeout(r, 60));
      const line = takeCollected() || d.say || '';
      lastLiveSay.current = line;
      liveSayAt.current = nowMs();
      if (d.action === 'end') endAfterSpeech.current = true;
      if (acked || withdrawn) {
        const done = !!(d.booked || d.saved_now || d.reminder_saved);
        if (!asksHim(d, line) && (acked || done)) {
          // The ack promised it: the result comes as a notification with a chime, done or not, and nothing more is
          // spoken (his rule, 3 Dec 2026). A sentence taken back whose change had already stood is told the same way.
          // Only a question (a clash, a which-one) is still spoken, since it needs his word.
          notifyDone(line || d.spoken_reply || '', done);
          return JSON.stringify({ ok: true });
        }
      }
      if (withdrawn) return JSON.stringify({ ok: true }); // nothing stood: the whole sentence is on its way, its answer follows
      return JSON.stringify(line ? { say: line } : { ok: true });
    } catch (e) {
      clearTimeout(onIt);
      setBusy('');
      if (callId) toolRuns.current.delete(callId);
      const withdrawn = callId ? withdrawnTools.current.delete(callId) : false;
      const acked = callId ? ackedTools.current.delete(callId) : false;
      if (withdrawn) {
        // Taken back (he went on talking): no error, no line; the whole sentence is already on its way.
        return JSON.stringify({ ok: true });
      }
      const msg = e instanceof ApiError ? e.message : 'Something went wrong.';
      push('jarvis', msg, { tone: 'error' });
      // The line never words a failure itself (28 Nov 2026: given an error it spoke it in English): one of the server's
      // own not-done lines is said, in his language, and the model is told nothing it could read out.
      const line = notDoneLine(replyLang() === 'hi' ? 'hi' : 'en');
      if (acked) {
        notifyDone(line || msg, false); // after the ack, a failure is a notification too, not a voice (his rule, 3 Dec 2026)
        return JSON.stringify({ ok: true });
      }
      if (line && lineOpen()) sayOnLine(line);
      return JSON.stringify({ ok: true });
    }
  };

  const handleDraft = (d: Draft) => {
    // A "which one?" asked earlier is over once anything else comes back: its options must not colour a later
    // sentence (they once turned "sab aapke hisaab se kar do" into "which one to delete?").
    if (!d.needs_clarification) choicesRef.current = null;
    // The server decided the language of this turn; every line the app says from here follows it.
    setReplyLang(d.reply_language);
    langRef.current = replyLang();
    const said: 'hi' | 'en' = d.reply_language === 'hi' ? 'hi' : 'en';
    recentLangs.current = [...recentLangs.current, said].slice(-6);
    setLearnedHindi(recentLangs.current.length >= 4 && recentLangs.current.every((l) => l === 'hi'));
    const speakText = d.speak_text || d.spoken_reply;
    const lang: SpeakLang = d.speak_lang === 'hi' ? 'hi' : 'en';
    // An answer with data: the screen gets a timeline / chart / table while the short reply is spoken. The card is
    // titled by what it shows ("Waiting for Ma'am"), not by the raw words that asked for it.
    if (d.view && d.action === 'answer') {
      addAnswer(d.view, d.view.title || lastQuestion.current);
      lastCountAt.current = COUNT_WORDS.test(lastQuestion.current) ? nowMs() : 0; // "kaun se?" next points at this card
    }
    // The server settled an alert by this instruction ("bijli wale ka approve kar do", "dekh liya"): its banner goes.
    if (d.settled?.ref_id) acknowledgeByRef(d.settled.ref_type, d.settled.ref_id).catch(() => undefined);
    // The server already saved it (a clear meeting booked at once, or a plain reminder): the lists catch up now.
    if (d.booked || d.reminder_saved || d.saved_now) {
      dataChanged.emit();
      // Silent replies in a meeting: the confirmation is felt, not heard (the words are on the screen).
      if (quietReplies) Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success).catch(() => undefined);
    }
    // The server settled the waiting card itself ("keep this one, move the others"): the card closes.
    if (d.card_done) {
      setDraft(null);
      previousRef.current = '';
    }

    const pendingOffer = offerRef.current;
    if (pendingOffer) {
      offerRef.current = null;
      if (d.action === 'confirm_pending') {
        // "Yes": the engine reads ONE, with its question, and brings the next once he has answered (his rule: one at
        // a time, never the whole batch in one breath).
        expectingRef.current = true;
        silenceRef.current = 0;
        acceptOffer();
        return;
      }
      if (d.action === 'read_some' && d.read_keys?.length) {
        // "Sirf meetings wale" / "Nikki wala pehle": the brain picked them out of the count; those are read now, the
        // rest stay on the list.
        const keys = new Set(d.read_keys);
        const chosen = offeredItems().filter((i) => keys.has(i.key));
        declineOffer();
        expectingRef.current = chosen.length > 0;
        silenceRef.current = 0;
        if (chosen.length) readItems(chosen);
        return;
      }
      if (d.action === 'snooze') {
        // "Baad mein" / "20 minute baad" to the offer: the whole batch comes back then, counted again. When the same
        // sentence also asked something ("update chhodo, jo poocha wo batao"), the brain's answer rides in the reply:
        // shown here, since this branch ends the handling (3 Dec 2026: it was spoken but never seen).
        questionRef.current = null;
        expectingRef.current = false;
        if (d.spoken_reply) push('jarvis', d.spoken_reply);
        snoozeAll(undefined, d.snooze_until || undefined)
          .then((back) => {
            const hi = hiLine(back ? `I'll bring them back ${back.label}.` : d.spoken_reply, back ? `${back.labelHi || back.label} फिर बताऊँगा।` : speakText);
            if (hi) reply(hi.show, hi.speak, 'hi', false);
            else reply(back ? `I'll bring them back ${back.label}.` : d.spoken_reply, undefined, 'en', false);
          })
          .catch(() => sayOwn(`Sorry ${address}, I couldn't set that.`, `माफ़ कीजिए ${addressHi}, वो सेट नहीं हो पाया।`, { interrupt: true }));
        return;
      }
      if (d.action === 'cancel_pending') {
        // "No" (his rule, 26 Nov 2026): what was offered is left alone and comes back later, announced the same way.
        questionRef.current = null;
        expectingRef.current = false;
        if (d.spoken_reply) push('jarvis', d.spoken_reply); // the brain's answer to the rest of the sentence, if any
        snoozeOffer()
          .then((back) => {
            const en = back ? `Okay, I'll bring it up again ${back.label}.` : "Okay, I'll remind you again later.";
            const hi = hiLine(en, back ? `ठीक है, ${back.labelHi || back.label} फिर बताऊँगा।` : 'ठीक है, बाद में फिर बताऊँगा।');
            if (hi) reply(hi.show, hi.speak, 'hi', false);
            else reply(en, undefined, 'en', false);
          })
          .catch(() => sayOwn(`Sorry ${address}, I couldn't set that.`, `माफ़ कीजिए ${addressHi}, वो सेट नहीं हो पाया।`, { interrupt: true }));
        return;
      }
      declineOffer(); // he asked for something else: leave them on the list and carry on
    }

    const pq = questionRef.current;
    if (d.action === 'snooze') {
      // "Later" in any words, with or without a time: the thing JARVIS just asked about, else the alert on screen,
      // else whatever JARVIS said last (the server knows). The reply already names the exact time.
      questionRef.current = null;
      expectingRef.current = false;
      if (THE_OTHERS.test(d.transcript || '') && (pq || currentAlert)) {
        // "Baaki 20 minute baad": everything still waiting comes back then, not just the one on the banner.
        snoozeAll(undefined, d.snooze_until || undefined)
          .then((back) => {
            const hi = hiLine(back ? `I'll bring them back ${back.label}.` : d.spoken_reply, back ? `${back.labelHi || back.label} फिर बताऊँगा।` : speakText);
            if (hi) reply(hi.show, hi.speak, 'hi', false);
            else reply(back ? `I'll bring them back ${back.label}.` : d.spoken_reply, undefined, 'en', false);
          })
          .catch(() => sayOwn(`Sorry ${address}, I couldn't set that.`, `माफ़ कीजिए ${addressHi}, वो सेट नहीं हो पाया।`, { interrupt: true }));
        return;
      }
      const target = pq?.item ?? currentAlert;
      push('jarvis', d.spoken_reply);
      const done: Promise<{ note: string; noteHi: string } | null> = target
        ? snooze(target, undefined, d.snooze_until || undefined)
        : api<{ note?: string; note_hi?: string }>('/reminders/snooze/', { method: 'POST', body: { last: true, until: d.snooze_until || undefined } })
          .then((r) => ({ note: r.data.note ?? '', noteHi: r.data.note_hi ?? '' }));
      done
        .then((back) => {
          // The time it comes back, then the server's word when a snooze goes past the deadline (the deadline stays)
          // or when this is the third "later" on the same task.
          const note = back?.note ? ` ${lang === 'hi' && back.noteHi ? back.noteHi : back.note}` : '';
          if (note) push('jarvis', note.trim());
          say(speakText + note, { interrupt: true, lang, fallback: d.spoken_reply + note });
        })
        .catch(() => sayOwn(`Sorry ${address}, I couldn't set that.`, `माफ़ कीजिए ${addressHi}, वो सेट नहीं हो पाया।`, { interrupt: true }));
      return;
    }
    if (pq && pq.q.kind === 'approve' && d.intent === 'approve_item') {
      // "Approve kar do" / "mana kar do" said to an approval's banner: the server has already decided it (and told
      // whoever asked); the banner goes, and JARVIS says the server's line below.
      questionRef.current = null;
      expectingRef.current = false;
      dismiss(pq.item);
    } else if (pq && pq.q.kind === 'place' && pq.q.plan?.length && WHICH_ONES.test(d.transcript || '')
      && (d.intent === 'query' || d.intent === 'unknown' || d.intent === 'small_talk' || d.action === 'answer')) {
      // "Kaun se?" to "you're free till 1; shall I put them in?" (said without names): name them now, keep asking.
      const line = `${pq.q.plan.map((p) => p.title).join(', ')}.`;
      questionRef.current = pq;
      expectingRef.current = true;
      silenceRef.current = 0;
      push('jarvis', line);
      say(line, { interrupt: true, lang: langOfText(line), fallback: line, onDone: listen });
      return;
    } else if (pq) {
      // His answer to the alert's question. A yes or no in any words is carried out here; a real instruction
      // instead is handled as itself below, and the alert stays on its banner.
      questionRef.current = null;
      const sameItem = !d.target || d.target.id === pq.item.ref?.id || d.target.id === pq.item.requestId;
      const yes = d.action === 'confirm_pending'
        || (pq.q.kind === 'accept' && d.action === 'accept_request' && sameItem)
        || (pq.q.kind === 'done' && d.action === 'complete' && sameItem)
        || (pq.q.kind === 'move' && d.action === 'change_task' && sameItem);
      const no = d.action === 'cancel_pending' || (pq.q.kind === 'accept' && d.action === 'decline_request' && sameItem);
      if (yes || no) {
        expectingRef.current = false;
        answerQuestion(pq.item, pq.q, yes).catch(() => undefined);
        return;
      }
      // Not a yes, not a no, and no instruction either (a stray word, or the room): the question still stands.
      // Listen once more instead of answering "Ji?" and losing it.
      if ((d.intent === 'small_talk' || d.intent === 'unknown') && !d.view && silenceRef.current < 2) {
        silenceRef.current += 1;
        questionRef.current = pq;
        expectingRef.current = true;
        listen();
        return;
      }
    }

    if (d.action === 'ask') {
      push('jarvis', d.spoken_reply);
      say(speakText, { interrupt: true, lang, fallback: d.spoken_reply }); // "Ek second Sir…" while the search runs
      ask(d.ask_text, d.reply_language);
      return;
    }
    if (d.action === 'end') {
      // "bas / thank you / stop": the conversation is over. JARVIS says its goodbye and steps off the screen.
      setDraft(null);
      previousRef.current = '';
      push('jarvis', d.spoken_reply);
      expectingRef.current = false;
      calledRef.current = false;
      silenceRef.current = 0;
      say(speakText || d.spoken_reply, { interrupt: true, lang, fallback: d.spoken_reply, onDone: () => setTalkOpen(false) });
      return;
    }
    if (d.action === 'dismiss') {
      // "ye hatao / band karo": the banner if there is one, otherwise the card he is looking at.
      if (currentAlert) acknowledge(currentAlert).catch(() => undefined);
      else if (answersRef.current[0]) removeAnswer(answersRef.current[0].id);
      setHeldVisible(false);
      reply(d.spoken_reply || 'Done.', speakText, lang, true);
      return;
    }
    if (d.action === 'screen') {
      // Voice works the screen: download or share the card on it, open a task, go somewhere.
      const top = answersRef.current[0];
      const act = d.screen_action ?? '';
      reply(d.spoken_reply || 'Okay.', speakText, lang, act !== 'go_home' && act !== 'open_settings');
      if (act === 'export_pdf' && top) downloadPdf(top.view, top.text).catch(() => undefined);
      else if (act === 'export_csv' && top) downloadCsv(top.view).catch(() => undefined);
      else if (act === 'share' && top) shareText(top.view, top.text).catch(() => undefined);
      else if (act === 'open_item' && d.target) {
        setTalkOpen(false);
        setItemToOpen(d.target.id);
      } else if (act === 'open_settings') {
        setTalkOpen(false);
        router.push('/settings');
      } else if (act === 'open_walkie') {
        // "Talk to Mansi on the walkie": the Talk screen, with the named people already picked.
        setTalkOpen(false);
        const ids = (d.assignees ?? []).map((p) => p.id).filter(Boolean);
        router.push(ids.length ? `/walkie?to=${ids.join(',')}` : '/walkie');
      } else if (act === 'go_home') {
        setTalkOpen(false);
        router.navigate('/');
      }
      return;
    }
    if (d.action === 'briefing') {
      push('jarvis', d.spoken_reply);
      say(speakText, { interrupt: true, lang, fallback: d.spoken_reply });
      briefing();
      return;
    }
    if (d.action === 'confirm_pending') {
      // The AI understood a "yes" in whatever words were used. If JARVIS had offered another time (a clash, a free
      // slot) and he took it, or he named a time himself, the card moves there first.
      const o = d.overrides;
      const cur = draftRef.current;
      if (cur && o && (o.due_date || o.due_time)) {
        editedRef.current = true; // the AI's "done" line named the old time
        if (cur.action === 'change_task' || cur.action === 'arrange_request') {
          const changes = { ...cur.changes, ...(o.due_date ? { due_date: o.due_date } : {}), ...(o.due_time ? { due_time: o.due_time } : {}) };
          setDraft({ ...cur, changes, arrange: cur.action === 'arrange_request' ? { ...(cur.arrange ?? {}), ...changes } : cur.arrange });
        }
        else setDraft({ ...cur, due_date: o.due_date ?? cur.due_date, due_time: o.due_time ?? cur.due_time, schedule: null });
      } else if (cur && o && cur.action !== 'change_task' && cur.action !== 'arrange_request' && (o.duration_minutes || o.batch?.length)) {
        // He settled a clash: keep this one short (a new length), or push the others (they ride along as a batch).
        editedRef.current = true;
        setDraft({ ...cur, duration_minutes: o.duration_minutes ?? cur.duration_minutes,
          batch: o.batch?.length ? [...(cur.batch ?? []), ...o.batch] : cur.batch, schedule: null });
      }
      save();
      return;
    }
    if (d.action === 'set_setting' && !d.needs_clarification && d.setting_patch) {
      // Settings change straight away (no yes needed): the server already validated them. "Hey JARVIS" is this
      // phone's own switch (one microphone per device), so it is applied here, not through the server.
      const { wakeWordEnabled, ...shared } = d.setting_patch as Record<string, unknown>;
      if (typeof wakeWordEnabled === 'boolean') {
        updatePrefs({ wakeWordEnabled });
        wakeSetListening(wakeWordEnabled).catch(() => undefined);
      }
      if (Object.keys(shared).length) {
        api('/me/prefs/', { method: 'PATCH', body: shared })
          .then((r) => applyServerPrefs(r.data))
          .catch(() => undefined);
      }
      reply(d.spoken_reply, speakText, lang, true);
      return;
    }
    if (d.action === 'cancel_pending') {
      setDraft(null);
      previousRef.current = '';
      reply(d.spoken_reply || `Okay ${address}, cancelled.`, speakText, lang, true);
      return;
    }
    choicesRef.current = null;
    if (d.needs_clarification || d.action === 'choose_destination') {
      previousRef.current = d.transcript;
      if (CONFIRMABLE.includes(d.action) || d.action === 'choose_destination') setDraft(d);
      // "Which one?" — remember the options so the answer ("both", "the franchise one") is matched against them.
      const intent = d.action === 'complete' ? 'complete_task'
        : d.action === 'arrange_request' ? 'change_task'
        : d.action === 'accept_request' || d.action === 'decline_request' || d.action === 'change_task' || d.action === 'delete_task' ? d.action
        : null;
      if (intent && d.target_candidates?.length) {
        choicesRef.current = { intent, items: d.target_candidates.map((c) => ({ id: c.id, title: c.title })) };
      }
      reply(d.spoken_reply, speakText, lang, true); // a question: listen for the answer
      return;
    }
    previousRef.current = '';
    if (CONFIRMABLE.includes(d.action)) {
      idemKey.current = newIdempotencyKey();
      editedRef.current = false;
      setDraftError('');
      setDraft(d); // a new card, or the corrected version of the waiting one
      reply(d.spoken_reply, speakText, lang, true); // "shall I save it?"
      return;
    }
    // Anything else (an answer, small talk, or JARVIS saying what it just did): say it and keep listening. A waiting
    // card simply stays on screen. Something JARVIS did by itself carries an Undo button for a minute.
    if (d.booked && d.undo) {
      Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success).catch(() => undefined);
      reply(d.spoken_reply, speakText, lang, true, { tone: 'saved', undo: true });
      return;
    }
    reply(d.spoken_reply, speakText, lang, true);
  };

  /** "Undo" under JARVIS's "Done" line: what it saved or sent a moment ago is taken back (and anyone already told
   *  hears that it was withdrawn). */
  const undo = async () => {
    cancelVoice();
    clearUndo();
    try {
      const res = await api<{ en: string; hi: string; undone: number }>('/assistant/undo/', { method: 'POST', body: {} });
      dataChanged.emit();
      const t = twin(res.data.en, res.data.hi);
      reply(res.data.en, t.lang === 'hi' ? t.text : undefined, t.lang, false);
    } catch (e) {
      const msg = e instanceof ApiError ? e.message : 'Could not undo.';
      push('jarvis', msg, { tone: 'error' });
    }
  };

  const ask = async (question: string, lang: string) => {
    setBusy('searching');
    try {
      const res = await api<AskAnswer>('/assistant/ask/', {
        method: 'POST',
        body: { question, lang, history: history() },
        timeoutMs: 75000,
      });
      setBusy('');
      const a = res.data;
      push('jarvis', a.text, { sources: a.sources });
      expectingRef.current = true;
      silenceRef.current = 0;
      say(a.speak_text || a.text, { lang: a.speak_lang === 'hi' ? 'hi' : 'en', fallback: a.text, onDone: listen }); // queued after the holding line
    } catch (e) {
      setBusy('');
      const timeout = e instanceof ApiError && e.code === 'timeout';
      const msg = timeout ? 'That search took too long.' : "I couldn't get the answer.";
      push('jarvis', `${msg} Please try again.`, { tone: 'error' });
      sayOwn(`Sorry ${address}, ${msg} Please try again.`,
        `माफ़ कीजिए ${addressHi}, ${timeout ? 'उस खोज में बहुत समय लग गया।' : 'जवाब नहीं मिल पाया।'} फिर से कोशिश कीजिए।`, { interrupt: true });
    }
  };

  const briefing = async () => {
    setBusy('thinking');
    try {
      const res = await api<{ text: string; view?: DataView | null }>('/assistant/briefing/?kind=now', { timeoutMs: 45000 });
      setBusy('');
      if (res.data.view) addAnswer(res.data.view, 'Briefing', res.data.text);
      push('jarvis', res.data.text);
      expectingRef.current = true;
      silenceRef.current = 0;
      say(res.data.text, { lang: langOfText(res.data.text), onDone: listen }); // written in the reader's language by the server
    } catch {
      setBusy('');
      push('jarvis', "I couldn't prepare the briefing right now.", { tone: 'error' });
    }
  };

  /** What is wrong with one item of a card, before anything is sent; '' when it can be saved. */
  const problemWith = (d: Draft): string => {
    if (!TASK_DRAFTS.includes(d.action)) return '';
    if (!d.title.trim()) return 'Please add what the task should say.';
    if (d.due_time && !HHMM.test(d.due_time)) return 'Time must look like 14:30.';
    if (d.due_time && !d.due_date) return 'Pick a day for this time.';
    if (d.schedule?.hard) return 'Another meeting is at this time. Say which way: keep it short, move the other, or a new time.';
    if (d.action === 'delegation' && !d.staff) return 'Choose who should do this.';
    if (d.action === 'team_delegation' && !d.team?.members.length) return 'No one in that team can take this.';
    if ((d.action === 'person_task' || d.action === 'person_meeting') && !d.assignees?.length) return 'Say who should get this.';
    return '';
  };

  /** A card (one item, or several said in one go) of the team's kind: saved on the server by the same path the voice
   *  uses, so the people it is for are checked there and one Undo takes it all back. */
  const saveOnServer = async (d: Draft, key: string): Promise<{ spoken: string; spokenHi: string }> => {
    const res = await api<{ en: string; hi: string; saved: number }>('/assistant/execute/', {
      method: 'POST',
      body: { card: { ...d, categories: [], staff_candidates: [], target_candidates: [] } },
      idempotencyKey: key,
      timeoutMs: 45000,
    });
    return { spoken: res.data.en, spokenHi: res.data.hi };
  };

  /** Save one item of a card (the main one, or one of several said in one breath). Resolves to its spoken lines. */
  const saveOne = async (d: Draft, key: string): Promise<{ spoken: string; spokenHi: string } | null> => {
    if (SERVER_SAVED.includes(d.action)) return saveOnServer({ ...d, batch: [] }, key);
    const body = {
      title: d.title.trim(),
      notes: d.notes,
      kind: d.kind,
      priority: d.priority,
      due_date: d.due_date || null,
      due_time: d.due_time ? d.due_time.padStart(5, '0') : null,
      duration_minutes: d.duration_minutes,
      remind_before_minutes: d.remind_before_minutes,
      announcement: d.announcement,
      due_at: d.due_at || null, // "in 5 minutes": the exact moment, seconds included
      source: 'VOICE',
    };
    // "I'll remind you tomorrow at 4 PM." / "कल 4 बजे याद दिला दूँगा।" — the card's day and time in both languages.
    const whenEn = d.due_date ? ` I'll remind you ${dayLabel(d.due_date).toLowerCase()}${d.due_time ? ` at ${timeLabel(d.due_time)}` : ''}.` : '';
    const whenHi = d.due_date ? ` ${dayLabelHi(d.due_date)}${d.due_time ? ` ${timeLabelHi(d.due_time)}` : ''} याद दिला दूँगा।` : '';
    {
      // Every saved line in both languages: the one JARVIS is using with this person is spoken (see lang.ts).
      let spoken = '';
      let spokenHi = '';
      if (d.action === 'private_task') {
        await api('/private-tasks/', { method: 'POST', body, idempotencyKey: key });
        spoken = `Saved, ${address}.${whenEn}`;
        spokenHi = `सेव हो गया, ${addressHi}।${whenHi}`;
      } else if (d.action === 'delegation') {
        const res = await api<any>('/delegations/', {
          method: 'POST',
          body: { ...body, staff_id: d.staff?.id, category_key: d.category_key, description: d.transcript },
          idempotencyKey: key,
          timeoutMs: 30000,
        });
        const who = res.data?.assignee?.staff_name ?? 'the staff member';
        if (res.status === 202) {
          spoken = `${address}, sent to ${who}. I'm waiting for the staff app to confirm and will tell you.`;
          spokenHi = `${addressHi}, ${who} को भेज दिया। स्टाफ़ ऐप के कन्फ़र्म करने का इंतज़ार है, बता दूँगा।`;
        } else {
          spoken = `Done, ${address}. ${who} has the task now. I'll keep track of it.`;
          spokenHi = `हो गया, ${addressHi}। ${who} के पास टास्क पहुँच गया। मैं नज़र रखूँगा।`;
        }
      } else if (d.action === 'team_delegation') {
        const res = await api<{ assigned: string[]; pending: string[]; not_assigned: { name: string; reason: string }[] }>(
          '/delegations/team/',
          {
            method: 'POST',
            body: { ...body, staff_ids: d.team?.members.map((m) => m.id) ?? [], category_key: d.category_key, description: d.transcript },
            idempotencyKey: key,
            timeoutMs: 120000,
          },
        );
        const r = res.data;
        spoken = `${address}, given to ${r.assigned.length} ${r.assigned.length === 1 ? 'person' : 'people'}.`;
        spokenHi = `${addressHi}, ${r.assigned.length} लोगों को दे दिया।`;
        if (r.pending.length) {
          spoken += ` ${r.pending.length} still being confirmed.`;
          spokenHi += ` ${r.pending.length} अभी कन्फ़र्म होने बाकी हैं।`;
        }
        if (r.not_assigned.length) {
          const names = r.not_assigned.map((n) => n.name).join(', ');
          spoken += ` Could not give it to: ${names}.`;
          spokenHi += ` इन्हें नहीं दे पाया: ${names}।`;
        }
      } else if (d.action === 'pa_task' || d.action === 'pa_meeting') {
        const meeting = d.action === 'pa_meeting';
        const res = await api<any>('/pa-tasks/', {
          method: 'POST',
          body: { ...body, description: d.transcript, meeting_with_pa: meeting },
          idempotencyKey: key,
        });
        const who = res.data?.assignee?.staff_name ?? d.pa_name ?? 'your PA';
        if (meeting) {
          spoken = `Saved, ${address}. I've told ${who}, and I'll remind you both.`;
          spokenHi = `सेव हो गया, ${addressHi}। ${who} को बता दिया है, और आप दोनों को याद दिला दूँगा।`;
        } else {
          spoken = `Given to ${who}, ${address}. I'll remind you both and tell you when it's done.`;
          spokenHi = `${who} को दे दिया, ${addressHi}। आप दोनों को याद दिलाऊँगा और पूरा होने पर बताऊँगा।`;
        }
      } else if (d.action === 'mg_task') {
        // The manager's task, from the MD or the PA: she is told at once.
        const res = await api<any>('/mg-tasks/', { method: 'POST', body: { ...body, description: d.transcript }, idempotencyKey: key });
        const who = res.data?.assignee?.staff_name ?? d.mg_name ?? 'the manager';
        spoken = `Given to ${who}, ${address}. I'll tell you when it's done.`;
        spokenHi = `${who} को दे दिया, ${addressHi}। पूरा होने पर बताऊँगा।`;
      } else if (d.action === 'pa_self_task') {
        // Mansi's own task: straight onto her list, nothing is sent to Sir for approval.
        await api('/pa-tasks/self/', { method: 'POST', body: { ...body, description: d.transcript }, idempotencyKey: key });
        spoken = `Saved in your own tasks, ${address}.${whenEn}`;
        spokenHi = `आपके अपने टास्क में सेव हो गया, ${addressHi}।${whenHi}`;
      } else if (d.action === 'accept_request' || d.action === 'decline_request') {
        const list = d.targets?.length ? d.targets : d.target ? [d.target] : [];
        if (!list.length) return null;
        const verb = d.action === 'accept_request' ? 'accept' : 'decline';
        for (const t of list) {
          await api(`/requests/${t.id}/${verb}/`, { method: 'POST', body: {}, idempotencyKey: `${key}-${t.id}` });
          acknowledgeByRef('request', t.id).catch(() => undefined); // the banner about it goes away
        }
        if (list.length === 1) {
          spoken = verb === 'accept' ? `Accepted, ${address}. It's on your list.` : `Declined, ${address}.`;
          spokenHi = verb === 'accept' ? `मंज़ूर कर दिया, ${addressHi}। आपकी लिस्ट में आ गया।` : `मना कर दिया, ${addressHi}।`;
        } else {
          spoken = `${verb === 'accept' ? 'Accepted' : 'Declined'} all ${list.length}, ${address}.`;
          spokenHi = `सभी ${list.length} ${verb === 'accept' ? 'मंज़ूर' : 'मना'} कर दिए, ${addressHi}।`;
        }
      } else if (d.action === 'complete') {
        const list = d.targets?.length ? d.targets : d.target ? [d.target] : [];
        if (!list.length) return null;
        let sentToSir = 0;
        for (const t of list) {
          const path = t.scope === 'private' ? `/private-tasks/${t.id}/complete/` : `/shared-tasks/${t.id}/complete/`;
          const res = await api(path, { method: 'POST', body: { expected_version: t.version ?? 1 } });
          if (res.status === 202) sentToSir += 1;
        }
        if (list.length === 1) {
          spoken = sentToSir ? `Sent to ${md} to confirm, ${address}.` : `Marked as done, ${address}.`;
          spokenHi = sentToSir ? `${mdHi} को कन्फ़र्म करने के लिए भेज दिया, ${addressHi}।` : `पूरा हुआ मार्क कर दिया, ${addressHi}।`;
        } else {
          spoken = `Marked ${list.length} as done, ${address}.` + (sentToSir ? ` ${sentToSir} sent to ${md} to confirm.` : '');
          spokenHi = `${list.length} पूरे हुए मार्क कर दिए, ${addressHi}।` + (sentToSir ? ` ${sentToSir} ${mdHi} को कन्फ़र्म करने भेजे।` : '');
        }
      } else if (d.action === 'remember') {
        await api('/memories/', { method: 'POST', body: { text: d.memory_text }, idempotencyKey: key });
        spoken = `Done, ${address}. I'll remember that.`;
        spokenHi = `हो गया, ${addressHi}। याद रखूँगा।`;
      } else if (d.action === 'change_task' || d.action === 'delete_task') {
        const list = d.targets?.length ? d.targets : d.target ? [d.target] : [];
        if (!list.length) return null;
        const patch = d.action === 'change_task' ? d.changes : { status: 'CANCELLED' };
        let sentToSir = 0;
        for (const t of list) {
          const path = t.scope === 'private' ? `/private-tasks/${t.id}/` : `/shared-tasks/${t.id}/`;
          const res = await api(path, { method: 'PATCH', body: { expected_version: t.version ?? 1, ...patch } });
          if (res.status === 202) sentToSir += 1;
        }
        const what = d.action === 'change_task' ? 'Changed' : 'Deleted';
        const whatHi = d.action === 'change_task' ? 'बदल' : 'हटा';
        if (sentToSir) {
          spoken = `Sent to ${md} to confirm, ${address}.`;
          spokenHi = `${mdHi} को कन्फ़र्म करने के लिए भेज दिया, ${addressHi}।`;
        } else if (list.length === 1) {
          spoken = `${what}, ${address}.${d.action === 'delete_task' ? " It's cancelled, not erased." : ''}`;
          spokenHi = `${whatHi} दिया, ${addressHi}।${d.action === 'delete_task' ? ' कैंसल हुआ है, मिटा नहीं।' : ''}`;
        } else {
          spoken = `${what} ${list.length}, ${address}.`;
          spokenHi = `${list.length} ${whatHi} दिए, ${addressHi}।`;
        }
      }
      return { spoken, spokenHi };
    }
  };

  /** The yes: save the card, every item of it when several were said in one breath, and say what happened. */
  const save = async () => {
    const d = draftRef.current;
    if (!d) return;
    cancelVoice();
    const items = [d, ...(d.batch ?? [])];
    for (const item of items) {
      const problem = problemWith(item);
      if (problem) return setDraftError(items.length > 1 ? `${item.title || 'One item'}: ${problem}` : problem);
    }
    setBusy('saving');
    setDraftError('');
    const key = idemKey.current;
    if (items.length > 1 && items.every((it) => SERVER_SAVED.includes(it.action) || it.action === 'private_task')) {
      // Many instructions for many people in one go: saved together on the server (one Undo takes them all back).
      try {
        const r = await saveOnServer(d, key);
        setBusy('');
        setDraft(null);
        previousRef.current = '';
        dataChanged.emit();
        Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success).catch(() => undefined);
        const t = twin(r.spoken, r.spokenHi);
        reply(r.spoken, t.lang === 'hi' ? t.text : undefined, t.lang, true, { tone: 'saved', undo: true });
      } catch (e) {
        setBusy('');
        const msg = e instanceof ApiError ? e.message : 'Could not save.';
        setDraftError(`${msg} Nothing was saved.`);
        sayOwn(`Sorry ${address}, it was not saved. ${msg}`, `माफ़ कीजिए ${addressHi}, सेव नहीं हुआ। ${msg}`, { interrupt: true });
      }
      return;
    }
    const saved: { spoken: string; spokenHi: string }[] = [];
    const failed: { title: string; msg: string; retryable: boolean }[] = [];
    for (let i = 0; i < items.length; i++) {
      try {
        // Each item keeps its own key, so a retry after a failure never saves an item twice.
        const r = await saveOne(items[i], i ? `${key}-b${i}` : key);
        if (r) saved.push(r);
      } catch (e) {
        failed.push({ title: items[i].title || 'one item', msg: e instanceof ApiError ? e.message : 'Could not save.', retryable: e instanceof ApiError && e.retryable });
      }
    }
    setBusy('');
    if (failed.length) {
      dataChanged.emit();
      if (items.length === 1) {
        const f = failed[0];
        setDraftError(`${f.msg} Nothing was saved${f.retryable ? ' — tap the button to try again' : ''}.`);
        sayOwn(`Sorry ${address}, it was not saved. ${f.msg}`, `माफ़ कीजिए ${addressHi}, सेव नहीं हुआ। ${f.msg}`, { interrupt: true });
      } else {
        // The card stays, so a tap tries the failed ones again (the saved ones are not saved twice).
        const names = failed.map((f) => `${f.title} (${f.msg})`).join('; ');
        setDraftError(`Saved ${saved.length} of ${items.length}. Could not save: ${names}`);
        sayOwn(`${address}, saved ${saved.length} of ${items.length}. Could not save ${failed.map((f) => f.title).join(' and ')}.`,
          `${addressHi}, ${items.length} में से ${saved.length} सेव हुए। ${failed.map((f) => f.title).join(' और ')} नहीं हो पाया।`, { interrupt: true });
      }
      return;
    }
    setDraft(null);
    previousRef.current = '';
    dataChanged.emit();
    Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success).catch(() => undefined);
    if (items.length > 1) {
      const t = twin(`Saved all ${items.length}, ${address}.`, `सभी ${items.length} सेव हो गए, ${addressHi}।`);
      reply(t.fallback, t.lang === 'hi' ? t.text : undefined, t.lang, true, { tone: 'saved' });
    } else if (d.done_reply && !editedRef.current && AI_DONE_OK.includes(d.action)) {
      reply(d.done_reply, d.done_speak || d.done_reply, d.done_lang === 'hi' ? 'hi' : 'en', true, { tone: 'saved' });
    } else {
      const { spoken, spokenHi } = saved[0] ?? { spoken: `Done, ${address}.`, spokenHi: `हो गया, ${addressHi}।` };
      const t = twin(spoken, spokenHi);
      reply(spoken, t.lang === 'hi' ? t.text : undefined, t.lang, true, { tone: 'saved' });
    }
  };

  const cancelDraft = () => {
    cancelVoice();
    stopSpeaking();
    expectingRef.current = false;
    setDraft(null);
    previousRef.current = '';
    push('jarvis', 'Cancelled. Nothing was saved.');
  };

  const editDraft = (patch: Partial<Draft>) => {
    if (!draftRef.current) return;
    editedRef.current = true;
    setDraft({ ...draftRef.current, ...patch });
  };

  /**
   * Pause (his ask, 11 Dec 2026): everything stops where it is and costs nothing: the line closes, the mic, "Hey
   * JARVIS" and every spoken word are off, and the screen says "Paused". Where it was is kept for Resume: the part of
   * JARVIS's line not yet said, his half-said words, a question JARVIS was waiting on, what they were talking about.
   * What arrives meanwhile is kept on the strip, never said.
   */
  const pauseTalk = () => {
    if (!user || pauseRef.current) return;
    showHeld();
    const lastJarvis = [...messagesRef.current].reverse().find((m) => m.role === 'jarvis' && m.tone !== 'error');
    // JARVIS mid-sentence: the rest of that line (the phone's own voice keeps where it was cut; on the live line it
    // is reckoned from when the voice started the brain's line). A short line is said again whole: a part of it
    // from the middle sounded like JARVIS reading from nowhere (his test, 12 Dec 2026).
    let rest: PauseSnap['rest'] = null;
    if (speaking) {
      stopSpeaking();
      rest = restOfCutShort(60_000);
    } else if (liveSpeaking && lastLiveSay.current) {
      const line = lastLiveSay.current;
      const lineMs = 600 + (line.length / 13) * 1000;
      // Only while the voice can still be on that line: after it, what plays is a line of the voice's own.
      if (nowMs() - liveSayAt.current < lineMs + 6000) {
        const played = nowMs() - Math.max(liveSpeakAt.current, liveSayAt.current + 800);
        const left = line.length <= SHORT_LINE_CHARS ? line : restAfter(line, Math.max(0, played - 1500));
        rest = left ? { text: left, lang: langOfText(left) } : null;
      }
    }
    const half = (voice.partial || livePartial).trim();
    // A question of the brain's that is waiting on him (not the voice's own small talk, "What is the first thing
    // today?", which it once asked again after a pause, 12 Dec 2026).
    const waitingOnHim = !!draftRef.current || !!questionRef.current || !!choicesRef.current || !!offerRef.current
      || (expectingRef.current && !!lastJarvis && (!liveWanted || lastJarvis.text === lastLiveSay.current));
    pauseRef.current = {
      at: nowMs(),
      rest,
      half,
      asked: !rest && waitingOnHim && lastJarvis && /[?？]\s*$/.test(lastJarvis.text) ? lastJarvis.text : '',
      topic: lastQuestion.current,
    };
    stopSpeaking();
    cancelVoice();
    dictation.cancel();
    closeLine();
    setLivePartial('');
    voiceModeRef.current = false; // the quiet line is not reopened by itself while paused
    setPaused(true);
    Haptics.selectionAsync().catch(() => undefined);
  };
  /**
   * Resume: carry on where it stopped. Paused for more than ten minutes,
   * "Hum X ki baat kar rahe the, wahin se chalein?"; otherwise the rest of JARVIS's line, or its question asked again.
   * His half-said words lead the sentence he finishes next. Then it listens, the line or the phone's own way.
   */
  const resumeTalk = () => {
    const snap = pauseRef.current;
    if (!snap) return;
    pauseRef.current = null;
    setPaused(false);
    setSpeechQuiet(quietReplies); // at once: the line below is said before the effect catches up
    noteHere('tap');
    markExchange();
    voiceOffUntil.current = 0;
    carryRef.current = snap.half ? { text: snap.half, at: nowMs() } : null;
    // What came meanwhile is not mentioned here (12 Dec 2026, his rule: nothing of the kind while we talk): it waits
    // on the strip and is counted once the conversation ends.
    let line = '';
    let lang: SpeakLang = replyLang() === 'hi' ? 'hi' : 'en';
    if (snap.topic && nowMs() - snap.at > RESUME_RECAP_MS) {
      const t = twin(`We were talking about “${topicOf(snap.topic)}”. Shall we carry on from there?`,
        `हम “${topicOf(snap.topic)}” की बात कर रहे थे, वहीं से चलें?`);
      line = t.text;
      lang = t.lang;
    } else if (snap.rest) {
      line = snap.rest.text;
      lang = snap.rest.lang;
    } else if (snap.asked) {
      line = snap.asked;
      lang = langOfText(snap.asked);
    }
    expectingRef.current = true;
    silenceRef.current = 0;
    voiceModeRef.current = prefs.autoVoice && liveWanted && AppState.currentState === 'active';
    if (line) {
      push('jarvis', line);
      lastLiveSay.current = line;
      liveSayAt.current = nowMs();
    }
    if (liveWanted) {
      startLive(!!line, line || undefined).catch(() => (line ? say(line, { interrupt: true, lang, onDone: listen }) : listen()));
      return;
    }
    if (line) say(line, { interrupt: true, lang, onDone: listen });
    else listen();
  };
  /** His half-said words from before a pause lead the sentence he finishes after it (once, and only soon after). */
  const withCarry = (text: string) => {
    const c = carryRef.current;
    if (!c || !text.trim()) return text; // nothing said (a cough on the line): the words wait for the real sentence
    carryRef.current = null;
    if (nowMs() - c.at > CARRY_FOR_MS) return text;
    return text.toLowerCase().startsWith(c.text.toLowerCase()) ? text : `${c.text} ${text}`;
  };

  const micPress = () => {
    if (pauseRef.current) {
      resumeTalk(); // a tap while paused carries on where it stopped
      return;
    }
    noteHere('tap');
    markExchange(); // he reached for JARVIS: a conversation is starting
    voiceOffUntil.current = 0; // a tap after "suno mat": he wants it back
    if (dictation.isActive()) {
      dictation.stop(); // a tap on the orb while the box's mic writes: done writing, the words stay in the box
      return;
    }
    if (liveWanted) {
      // On the live line a tap stops the voice mid-sentence; while JARVIS is only listening a tap changes nothing
      // (he is used to tapping before he speaks). The line ends with the X, with "bas", or after a quiet while.
      if (lineOpen()) {
        if (lineSpeaking()) stopSpeaking();
        else Haptics.selectionAsync().catch(() => undefined);
        return;
      }
      if (live === 'connecting') return;
      stopSpeaking();
      setHeldVisible(false);
      silenceRef.current = 0;
      expectingRef.current = true;
      voiceModeRef.current = prefs.autoVoice; // the line he opens stays open afterwards, with voice mode on
      // No "Ji Sir?" on the tap (his ask, 28 Nov 2026: it broke the flow): the orb shows it is listening, and he speaks.
      startLive(false).catch(() => listen());
      return;
    }
    if (voice.state === 'listening' && voice.partial.trim()) {
      // A tap while his words are on the screen means "that's it": they go now, the think time not waited out.
      voice.sendNow();
      return;
    }
    if (voice.state === 'listening') {
      // A tap while listening, nothing said yet, means "stop": rest until the next tap or "Hey JARVIS".
      expectingRef.current = false;
      silenceRef.current = 0;
      cancelVoice();
      return;
    }
    stopSpeaking();
    setHeldVisible(false);
    silenceRef.current = 0;
    expectingRef.current = true; // a tap opens the conversation: JARVIS keeps listening after each reply
    listen();
  };

  // The person a dictated WhatsApp is for: set by the message sheet's "Bol kar", used up by the next sentence.
  const dictateRef = useRef('');
  const withDictation = (text: string) => {
    const to = dictateRef.current;
    if (!to || !text) return text;
    dictateRef.current = '';
    return `${to} ko WhatsApp bhejo: ${text}`;
  };
  const dictateTo = (name: string) => {
    dictateRef.current = name;
    ensureListening();
  };

  /** Listening, in place: the live line if it is not open yet (it listens by itself once open), else the recogniser. */
  const ensureListening = () => {
    if (dictation.isActive()) return; // the box's mic is writing: it keeps the recogniser
    noteHere('tap');
    markExchange();
    voiceOffUntil.current = 0;
    setHeldVisible(false);
    silenceRef.current = 0;
    expectingRef.current = true;
    if (liveWanted) {
      if (lineOpen() || live === 'connecting') return;
      voiceModeRef.current = prefs.autoVoice;
      startLive(false).catch(() => listen());
      return;
    }
    if (voice.state !== 'listening') listen();
  };

  const focusItem = (item: { id: string; scope: 'private' | 'shared'; title: string }, line: { en: string; hi: string }) => {
    // The brain's focus first (a short call; the sentence that follows reads it), then the line, then the ear.
    api('/assistant/focus/', { method: 'POST', body: { id: item.id, scope: item.scope, title: item.title } }).catch(() => undefined);
    stopSpeaking();
    const t = twin(line.en, line.hi);
    push('jarvis', t.text);
    lastLiveSay.current = t.text;
    say(t.text, { interrupt: true, lang: t.lang, fallback: t.fallback, onDone: ensureListening });
    if (liveWanted && !lineOpen() && live !== 'connecting') ensureListening(); // the line takes a moment to open: start it now
  };

  const send = (text: string) => {
    const t = text.trim();
    if (!t) return;
    dictation.cancel(); // the words are in the text already
    cancelVoice();
    stopSpeaking();
    heard(t);
  };

  /** The mic by the type box: from here on what he says is written into the box (see useDictation). The orb's
   *  listening and the live line let go of the microphone first. */
  const startDictation = () => {
    if (!user) return;
    noteHere('tap');
    markExchange();
    stopSpeaking();
    cancelVoice();
    if (lineOpen() || live === 'connecting') closeLine();
    expectingRef.current = false; // nothing is awaited from the orb's recogniser: the words go into the box
    silenceRef.current = 0;
    if (wakeSupported && prefs.wakeWordEnabled) {
      // One microphone user at a time: the background listener lets go first, then the recogniser starts.
      wakePause();
      setTimeout(() => dictation.start(), 300);
    } else {
      dictation.start();
    }
  };

  const clear = () => {
    cancelVoice();
    dictation.cancel();
    stopSpeaking();
    messagesRef.current = [];
    setMessages([]);
    chat.hide(); // the screen only: the lines stay on the server, and scrolling up brings them back
    setDraft(null);
    previousRef.current = '';
    expectingRef.current = false;
  };

  /** The greeting the usual way: "Ji Sir?" with the phone's voice (or the line the app built, when it has one),
   *  then listen with the recogniser. */
  const greet_ = (opening?: string) => {
    const show = opening || `Ji ${address}?`;
    if (!opening) push('jarvis', show);
    expectingRef.current = true;
    calledRef.current = true; // he called: wait for him through the quiet rounds
    silenceRef.current = 0;
    if (opening) say(opening, { lang: langOfText(opening), interrupt: true, fallback: opening, onDone: listen });
    else say(isMD ? `जी ${addressHi}?` : 'जी?', { lang: 'hi', interrupt: true, fallback: show, onDone: listen });
  };
  const greet = () => {
    if (liveWanted && !lineOpen()) {
      startLive(true).catch(() => greet_());
      return;
    }
    greet_();
  };

  // He started talking while JARVIS was speaking (the native side heard him over the voice and stopped it): drop
  // whatever was still queued and listen at once, as a person would.
  const barge = () => {
    if (!user) return;
    noteHere('spoke');
    markExchange();
    stopSpeaking();
    const rest = restOfCutShort();
    cutRef.current = rest ? { ...rest, at: Date.now() } : null;
    // He talked over a reminder or a notification read out on the home screen: what he says is taken as the answer
    // to it (its question, if it had one, still stands); the screen stays as it is (his rule, 29 Nov 2026).
    expectingRef.current = true;
    silenceRef.current = 0;
    // The live line listens the moment it opens (no greeting: he is already talking); the usual way otherwise.
    if (liveWanted && !lineOpen()) {
      startLive(false).catch(() => listen());
      return;
    }
    listen();
  };

  useEffect(() => {
    fns.current = { heard, voiceError, presentOffer, presentAlert, wake, barge, liveTool, flushOffline, autoVoice, reopenLive, afterGreeting };
  });
  useEffect(() => onBarge(() => fns.current.barge()), []);
  // Said with no connection: tried again every 20 seconds and whenever the app comes back to the front.
  useEffect(() => {
    const tick = () => {
      fns.current.flushOffline().catch(() => undefined);
    };
    const timer = setInterval(tick, 20_000);
    const sub = AppState.addEventListener('change', (s) => {
      if (s === 'active') tick();
    });
    const kick = setTimeout(tick, 2_000);
    return () => {
      clearInterval(timer);
      sub.remove();
      clearTimeout(kick);
    };
  }, []);
  // The alert engine hands alerts that carry a question to this conversation (voice and ear live here).
  useEffect(() => {
    setPresenter((item, spoken) => {
      fns.current.presentAlert(item, spoken);
      return true;
    });
    return () => setPresenter(null);
  }, [setPresenter]);
  useEffect(() => {
    answersRef.current = answers;
  }, [answers]);

  // Speaking indicator; going to the background releases the mic and stops talking.
  useEffect(() => {
    const unsubscribe = onSpeakingChange(setSpeaking);
    const sub = AppState.addEventListener('change', (state) => {
      if (state !== 'active') {
        cancelVoice();
        cancelDictation(); // the words so far stay in the box
        stopSpeaking();
        closeLine(); // the live line is billed by the minute: never left open out of sight
      }
    });
    return () => {
      unsubscribe();
      sub.remove();
    };
  }, [cancelVoice, cancelDictation]);

  // On the live line JARVIS is listening whenever it is not speaking or thinking.
  const liveOn = live === 'open';
  const listening = voice.state === 'listening' || (liveOn && !liveSpeaking && !busy);
  const speakingAny = speaking || liveSpeaking;

  // A held-alerts offer is asked as soon as JARVIS is idle (not mid-sentence, not mid-search). Right after
  // "Hey JARVIS" the held list may arrive a moment late: if he has not started talking yet, ask it then. While the
  // live line is still connecting it waits (said then, the words would be lost).
  useEffect(() => {
    // While he has just spoken, or the opening greeting is on its way (an exchange), or the lock cover is up, the
    // offer waits its turn.
    if (!offer || offer.id === presentedOffer.current || busy || speakingAny || live === 'connecting' || exchanging || locked || offersMuted) return;
    const justWoke = Date.now() - wokeAtRef.current < 8000 && !voice.partial;
    if (listening && !justWoke && !liveOn) return;
    // On an open line where he has been talking, the count is never put between his sentences (12 Dec 2026, his rule):
    // it is asked once the line has closed (this runs again then). At the start of a talk (the greeting) it may lead.
    if (liveOn && !justWoke && Date.now() - lastHeardAt.current < TALKED_ON_LINE_MS) return;
    presentedOffer.current = offer.id;
    const kick = setTimeout(() => {
      if (listening && !liveOn) cancelVoice();
      fns.current.presentOffer(offer, false);
    }, 0);
    return () => clearTimeout(kick);
  }, [offer, listening, busy, speakingAny, liveOn, live, exchanging, locked, offersMuted, voice.partial, cancelVoice]);

  // "Hey JARVIS": the native listener either tells us directly (app open) or brings the app to the front
  // with a pending flag (app was closed). One microphone user at a time: it pauses while JARVIS talks or listens.
  useEffect(() => {
    if (!wakeSupported) return;
    const fire = () => {
      wokeAtRef.current = Date.now();
      wokeByTapRef.current = wakeKind() === 'tap';
      fns.current.wake();
    };
    const off = onWake(fire);
    const sub = AppState.addEventListener('change', (s) => {
      if (s === 'active' && wakeConsumePending()) fire();
    });
    const kick = setTimeout(() => {
      if (wakeConsumePending()) fire();
    }, 400);
    return () => {
      off();
      sub.remove();
      clearTimeout(kick);
    };
  }, []);
  useEffect(() => {
    if (!wakeSupported || !prefs.wakeWordEnabled) return;
    // While JARVIS LISTENS (or is thinking), or the box's mic writes, the background microphone steps aside. While
    // JARVIS SPEAKS it stays on, only to hear whether he starts talking over the voice (barge-in); it does not judge
    // "Hey JARVIS" then.
    // Paused by him (11 Dec 2026): "Hey JARVIS" is off too, for as long as the app is there to keep renewing it.
    if (listening || busy || dictation.active || paused) {
      // The pause expires by itself after a minute (so a closed app can never leave "Hey JARVIS" deaf);
      // keep renewing it for as long as JARVIS really is listening.
      wakePause();
      const renew = setInterval(wakePause, 20_000);
      return () => clearInterval(renew);
    }
    wakeResume();
    return undefined;
  }, [listening, busy, dictation.active, paused, prefs.wakeWordEnabled]);

  // The next line's session is kept fresh all the while the app is in front (every few minutes, and on each return),
  // so a tap on the orb connects at once instead of fetching a session first (his ask, 28 Nov 2026).
  useEffect(() => {
    if (!user || !liveWanted) return;
    const refresh = () => {
      if (AppState.currentState === 'active' && !lineOpen()) prefetchLine();
    };
    const every = setInterval(refresh, 4 * 60_000);
    const sub = AppState.addEventListener('change', (s) => {
      if (s === 'active') refresh();
    });
    return () => {
      clearInterval(every);
      sub.remove();
    };
  }, [user, liveWanted]);

  // A conversation is going on while JARVIS speaks, thinks or has the recogniser open, and while he has spoken
  // within the last moments or the opening greeting is on its way (an exchange): nothing new is said over it, and
  // what came is counted once the conversation ends (his rule, 25 Nov 2026). The live line counts the whole time it
  // is open, between sentences too: it is listening, and it closes by itself after half a minute of quiet (12 Dec
  // 2026, his test: "a reminder came in the middle of my long instruction… give it when I ended it, or when nobody
  // is speaking or listening"). So does the chat while it is on screen.
  useEffect(() => {
    const micOpen = voice.state === 'listening';
    // A mute ("nahi" to the count, mid-conversation) keeps the engine quiet the same way a conversation does, and so
    // does a pause: what comes meanwhile is kept on the strip, counted at Resume, never said.
    setTalking(micOpen || speakingAny || busy !== '' || exchanging || offersMuted || paused || live !== 'off' || talkOpen);
  }, [voice.state, speakingAny, busy, exchanging, offersMuted, paused, live, talkOpen, setTalking]);

  // Voice mode when the app comes up (his ask, 26 Nov 2026): at a cold start, and again whenever the app comes back
  // to the front (the line is closed while it is away). The fingerprint lock, a tapped notification and "Hey JARVIS"
  // all get their moment first; a reminder being spoken or a question being asked is waited out, trying again every
  // few seconds for up to two minutes. Opening the app again after a minute or more away earns a fresh greeting (his
  // ask, 26 Nov 2026); a quick switch to another app and back, only the open ear.
  const signedInAs = user?.username ?? '';
  useEffect(() => {
    if (!signedInAs || !prefs.autoVoice) return undefined;
    let cancelled = false;
    let wentBackAt = 0;
    let pending: ReturnType<typeof setTimeout> | null = null;
    const pause = (ms: number) => new Promise((r) => setTimeout(r, ms));
    const begin = async (greetFirst: boolean) => {
      // The greeting leads: from here until it has been said, the alert engine keeps what is due and the offer waits
      // its turn, so "Sir, ek reminder hai" follows "Namaste, Sir" instead of racing it (also while the fingerprint
      // is still being asked). The hold is let go the moment voice mode decides not to start.
      const hold = (ms: number) => greetFirst && markExchange(ms);
      hold(95_000);
      if ((await lockEnabled()) && (await lockAvailable())) {
        // Never talk over the locked screen: wait for the fingerprint (he may also just leave it locked).
        const until = Date.now() + 90_000;
        while (!cancelled && !recentlyUnlocked() && Date.now() < until) await pause(400);
        if (cancelled || !recentlyUnlocked()) {
          hold(0);
          return;
        }
      }
      for (let tries = 0; tries < 40 && !cancelled; tries++) {
        if (AppState.currentState !== 'active') {
          hold(0);
          return;
        }
        hold(8000);
        const r = fns.current.autoVoice(greetFirst);
        if (r === 'no') hold(0);
        if (r !== 'later') return;
        await pause(3000);
      }
      hold(0);
    };
    const schedule = (greetFirst: boolean) => {
      if (pending) clearTimeout(pending);
      pending = setTimeout(() => {
        pending = null;
        begin(greetFirst).catch(() => undefined);
      }, 600);
    };
    schedule(true);
    const sub = AppState.addEventListener('change', (s) => {
      if (s !== 'active') {
        if (!wentBackAt) wentBackAt = Date.now();
        return;
      }
      const away = wentBackAt ? Date.now() - wentBackAt : 0;
      wentBackAt = 0;
      if (away < 3000) return; // the fingerprint prompt or a permission box, not a real time away
      schedule(away >= 60_000);
    });
    return () => {
      cancelled = true;
      if (pending) clearTimeout(pending);
      sub.remove();
    };
  }, [signedInAs, prefs.autoVoice]);

  // The background service runs whenever someone is signed in: it is what brings reminders and messages to a
  // closed app. After a reboot, a reinstall, or Xiaomi stopping it, the app switches it back on whenever it comes
  // to the front, and matches the microphone part to the "Hey JARVIS" setting.
  useEffect(() => {
    if (!wakeSupported || !user) return;
    let cancelled = false;
    let pushRegistered = false;
    let configured = false;
    let configuredPaName = '';
    let configuredWake = '';
    const wake = wakeWordOf(prefs.wakeWord);
    const ensure = () => {
      wakeStatus()
        .then(async (st) => {
          if (cancelled || !st.supported) return;
          const wantListening = prefs.wakeWordEnabled && st.micAllowed;
          // Always hand the background part this session's server and login once per app start: after an
          // update or a server switch it may still be holding the previous ones (and would then fetch
          // reminders and JARVIS's voice from the wrong place). The PA's name goes along once it is known, and
          // the wake word again whenever it changes (the listener is reloaded for it).
          if (!configured || !st.running || st.listening !== wantListening || (paName && configuredPaName !== paName) || configuredWake !== wake.key) {
            const tokens = await deviceTokens();
            if (cancelled) return;
            await wakeStart({
              serverUrl: currentServer(),
              accessToken: tokens.access,
              refreshToken: tokens.refresh,
              address: addressOf(user),
              addressHi: addressHiOf(user),
              isMd: user.role === 'MD',
              username: user.username,
              paName,
              hints,
              voiceAccent: prefs.voiceAccent,
              listenLang: listenLang === 'hi-IN' ? 'hi-IN' : 'en-IN',
              replyLang: replyLang(),
              reminderSound: prefs.reminderSound,
              bargeIn: prefs.bargeIn,
              voiceName: prefs.voiceName,
              wakeModel: wake.model,
              wakePhrase: wake.phrase,
              assistantName: wake.name,
              speakWhenLocked: prefs.privateAloudWhenLocked,
              wakeWord: wantListening,
              walkie: prefs.walkieEnabled,
              walkieUrl: user.walkie_url ?? '',
              floatingButton: prefs.floatingButton,
              speakOnlyWhenHere: prefs.speakOnlyWhenHere,
              checkRoom: prefs.checkRoomBeforeSpeaking,
            });
            configured = true;
            configuredPaName = paName;
            configuredWake = wake.key;
          }
          // Live push: the server learns this phone's token once per app session (Firebase rotations are
          // re-registered natively).
          if (!pushRegistered) {
            const token = await pushToken();
            if (cancelled || !token) return;
            await api('/me/push-token/', { method: 'POST', body: { token, platform: 'android' } });
            pushRegistered = true;
          }
        })
        .catch(() => undefined);
    };
    const kick = setTimeout(ensure, 800);
    const sub = AppState.addEventListener('change', (s) => s === 'active' && ensure());
    return () => {
      cancelled = true;
      clearTimeout(kick);
      sub.remove();
    };
    // The names, the voice, the listening language and the floating button go along too, and again whenever they change.
  }, [prefs.wakeWordEnabled, prefs.wakeWord, prefs.privateAloudWhenLocked, prefs.voiceAccent, prefs.replyLanguage, prefs.reminderSound, prefs.bargeIn, prefs.voiceName, prefs.walkieEnabled, prefs.floatingButton, prefs.speakOnlyWhenHere, prefs.checkRoomBeforeSpeaking, user, paName, hints, listenLang]);

  // Signing out clears everything.
  const prevUser = useRef(user);
  useEffect(() => {
    if (prevUser.current && !user) {
      const kick = setTimeout(clear, 0);
      return () => clearTimeout(kick);
    }
    prevUser.current = user;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user]);

  const orb: OrbState = busy ? 'thinking' : speakingAny ? 'speaking' : listening ? 'listening' : 'idle';
  const status = paused ? 'Paused · tap the orb or ▶ to carry on'
    : dictation.active ? 'Writing what you say… tap the mic when done, then send'
    : quietReplies && listening ? 'In a meeting · listening, replies on screen only'
    : quietReplies && busy ? 'Thinking… (replies on screen only)'
    : live === 'connecting' ? 'Connecting…'
    : liveOn && (liveSpeaking || livePhase === 'speaking') ? 'Speaking… tap to interrupt'
    : liveOn && (busy || livePhase === 'committed') ? 'Thinking…'
    : liveOn && livePhase === 'hearing' ? 'Hearing you…'
    : liveOn ? 'Listening… just speak · say “bas” or tap ✕ to end'
    : listening && voice.longMode ? 'Listening… say “bas” when you’re done'
    : listening && voice.waitKind === 'hold' ? 'Take your time… I’m listening'
    : listening && voice.waitKind === 'think' ? 'Say more, or tap Send · “bas” sends now'
    : listening ? 'Listening…'
    : busy === 'searching' ? 'Searching the internet…'
    : busy === 'thinking' ? 'Thinking…'
    : busy === 'saving' ? 'Saving…'
    : speaking ? 'Speaking… tap to interrupt'
    : offer ? 'Shall I read them? · tap to answer'
    : draft && !draft.needs_clarification && draft.action !== 'choose_destination' ? 'Waiting for your answer · tap to speak'
    : draft ? 'Tap to answer'
    : prefs.wakeWordEnabled ? 'Say “Hey JARVIS”, or tap and speak'
    : 'Tap and speak';

  const value: ConversationValue = {
    messages, draft, draftError, busy, speaking: speakingAny, listening, partial: voice.partial || livePartial, orb, status, level,
    waitKind: voice.waitKind, wait: voice.wait, sendNow: voice.sendNow, paused, pause: pauseTalk, resume: resumeTalk,
    answers, removeAnswer, clearAnswers, showView, itemToOpen, clearItemToOpen, talkOpen, talkOpenedAt, talkMode, openTalk, closeTalk,
    micPress, focusItem, dictateTo, send, editDraft, cancelDraft, save, undo, clear, greet,
    dictating: dictation.active, dictated: dictation.text, startDictation, stopDictation: dictation.stop,
    earlier: chat.days, earlierMore: chat.more, earlierLoading: chat.loading,
    loadEarlier: () => void chat.loadOlder(new Set(messagesRef.current.map((m) => m.id))),
    forgetChat: () => {
      messagesRef.current = [];
      setMessages([]);
      return chat.forgetAll();
    },
  };
  return <ConversationContext.Provider value={value}>{children}</ConversationContext.Provider>;
}

export function useConversation() {
  const ctx = useContext(ConversationContext);
  if (!ctx) throw new Error('useConversation must be inside ConversationProvider');
  return ctx;
}
