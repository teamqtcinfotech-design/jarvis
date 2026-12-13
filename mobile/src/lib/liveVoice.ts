/**
 * The live conversation: one open line from this phone to Grok's realtime voice model, which is JARVIS's ears and
 * mouth and fills the form; the JARVIS server stays the brain (see backend/core/livevoice.py).
 *
 * The session (persona, facts, form tools) and a short-lived token come from the server; the native part
 * (modules/jarvis-wake LiveVoice.kt) holds the line, the microphone and the speaker. This module is the app's side:
 * open and close the line, hand the conversation the events (heard, said, a form to run), and be JARVIS's mouth
 * while the line is open (every say() goes to the line).
 */
import { api } from './api';
import { setLiveSink, type SpeakLang } from './speech';
import { type LiveEvent, liveAck, liveInterrupt, liveSay, liveStart, liveStop, liveSupported, liveToolResult, onLive } from './wake';

export interface LiveSession {
  url: string;
  token: string;
  expires_at?: number;
  model: string;
  rate: number;
  idle_seconds: number;
  max_seconds: number;
  session: Record<string, unknown>;
  greeting: string;
  /** The phone asks for every response itself (the session never answers by itself); the one tool a turn is forced into. */
  manual_turns?: boolean;
  route_tool?: string;
  transcript_direct?: boolean;
  /** How every given line is spoken (the server's one style for the line and the spoken lines, 30 Nov 2026). */
  speak_instructions?: string;
  /** Short on-it lines per language, worded by the server's brain, that the line says word for word while a sentence
   *  runs; `failed`: the lines for a sentence that did not go through (the line never words a failure itself). */
  on_it?: { hi?: string[]; en?: string[]; failed?: { hi?: string[]; en?: string[] } };
  /** How long a sentence may be with the brain before the on-it line is said (11 Dec 2026: 1.5 s on the GPT-Live
   *  line, "एक second, देख रहा हूँ"); an older server sends none and the phone's own 6 s stands. */
  on_it_after_ms?: number;
}

export type LineState = 'off' | 'connecting' | 'open';

export interface LineHooks {
  /** What the person said (the line's own transcription); final once the model has taken the turn. */
  onHeard: (text: string, final: boolean) => void;
  /** What JARVIS said (the line's transcript of its own voice). */
  onSaid: (text: string) => void;
  /** A card the relay sends for the app to show (GPT-Live line, 30 Nov 2026): the brain's view for a lookup. */
  onCard?: (view: unknown, label: string) => void;
  /** A note from the relay for the app (1 Dec 2026): `superseded` with the call id of a sentence he went on with
   *  (the brain run for it is taken back; the whole sentence follows as a new tool call). */
  onNote?: (note: Record<string, unknown>) => void;
  /** The model filled a form: run it on the server and resolve to the tool output (JSON text with "say"). `utterance`
   *  is the id of the sentence the line committed for it (one per sentence; the server reads a repeat as one turn). */
  onTool: (callId: string, name: string, args: Record<string, unknown>, utterance: string) => Promise<string>;
  onState: (state: LineState, reason: string) => void;
  onSpeaking: (on: boolean) => void;
  onListening: (on: boolean) => void;
  onLevel: (level: number) => void;
  onError: (message: string) => void;
}

let state: LineState = 'off';
let hooks: LineHooks | null = null;
let unsubscribe: (() => void) | null = null;
let openedAt = 0;
/** The line's transcript of a line the app GAVE it to say is never shown again (the app showed what it decided to say,
 *  or chose not to show it, as with an on-it line); only words the model spoke on its own reach the chat. The native
 *  side reports every given line as "spoken" just before its transcript arrives as "said". */
let givenJustSpoken = false;
/** The server's on-it and not-done lines for this line, and the on-it one said last (never the same twice in a row). */
let onIt: { hi: string[]; en: string[] } = { hi: [], en: [] };
let notDone: { hi: string[]; en: string[] } = { hi: [], en: [] };
let lastOnIt = '';
const ON_IT_AFTER_MS = 6000;
let onItAfter = ON_IT_AFTER_MS;
/** While a form runs on the server, the lines the app would speak are collected into the tool's answer instead. */
let collector: string[] | null = null;
/** Something to do once the line has finished speaking (closing after "bas"). */
let afterSpeech: (() => void) | null = null;
let speakingNow = false;

export const liveAvailable = liveSupported;

export function lineState(): LineState {
  return state;
}

export function lineOpen(): boolean {
  return state === 'open';
}

export function lineSpeaking(): boolean {
  return speakingNow;
}

function parse(data: string): Record<string, any> {
  try {
    return JSON.parse(data || '{}');
  } catch {
    return {};
  }
}

function handle(e: LiveEvent) {
  const d = parse(e.data);
  const h = hooks;
  if (!h) return;
  switch (e.event) {
    case 'state': {
      const s = String(d.state || '');
      if (s === 'open') {
        state = 'open';
        h.onState('open', '');
      } else if (s === 'closed') {
        const wasOpen = state !== 'off';
        state = 'off';
        setLiveSink(null);
        speakingNow = false;
        h.onSpeaking(false);
        h.onState('off', String(d.reason || ''));
        if (wasOpen) {
          const seconds = Number(d.seconds || 0) || Math.round((Date.now() - openedAt) / 1000);
          api('/assistant/live/usage/', { method: 'POST', body: { seconds }, timeoutMs: 8000 }).catch(() => undefined);
        }
        afterSpeech = null;
      } else if (s === 'connecting') {
        state = 'connecting';
        h.onState('connecting', '');
      }
      break;
    }
    case 'heard':
      h.onHeard(String(d.text || ''), !!d.final);
      break;
    case 'said':
      if (givenJustSpoken) {
        givenJustSpoken = false; // the app's own line read back: already on screen, or meant not to be
        break;
      }
      h.onSaid(String(d.text || ''));
      break;
    case 'spoken': {
      // The line's own transcript of a line it was given to say, against the text (the native side checks them).
      givenJustSpoken = true;
      if (!d.match) console.warn(`live spoke differently (distance ${d.distance}): given "${d.given}" spoken "${d.spoken}"`);
      break;
    }
    case 'tool': {
      const callId = String(d.callId || '');
      const name = String(d.name || '');
      const args = parse(String(d.arguments || '{}'));
      collector = [];
      h.onTool(callId, name, args, String(d.utterance || ''))
        .then((output) => liveToolResult(callId, output))
        .catch((err) => liveToolResult(callId, JSON.stringify({ error: String(err?.message ?? err ?? 'failed').slice(0, 200) })))
        .finally(() => {
          collector = null;
        });
      break;
    }
    case 'speaking': {
      speakingNow = !!d.on;
      h.onSpeaking(speakingNow);
      if (!speakingNow && afterSpeech) {
        const fn = afterSpeech;
        afterSpeech = null;
        fn();
      }
      break;
    }
    case 'card':
      if (d.view) h.onCard?.(d.view, String(d.label || ''));
      break;
    case 'note':
      h.onNote?.(d);
      break;
    case 'listening':
      h.onListening(!!d.on);
      break;
    case 'level':
      h.onLevel(Number(d.level || 0));
      break;
    case 'error':
      h.onError(String(d.message || 'The live line failed.'));
      break;
    default:
      break;
  }
}

/** A session fetched ahead of need, so the orb connects at once (his ask, 28 Nov 2026): the server's briefing and
 *  the short-lived token take a few seconds to make, and the token lives long enough to be made early. */
let ready: { session: LiveSession; privateOk: boolean; at: number } | null = null;
let fetching: Promise<void> | null = null;
const READY_FOR_MS = 8 * 60_000; // well inside the token's life; the briefing's facts are a reference the server re-reads anyway

function fetchSession(privateOk: boolean): Promise<LiveSession> {
  return api<LiveSession>(`/assistant/live/session/${privateOk ? '' : '?private_ok=0'}`, { timeoutMs: 15000 }).then((r) => r.data);
}

/** Have the next line's session ready (after sign-in, when a line closes, when the app comes back). Best effort:
 *  a fetch that fails (the sign-in not settled yet, no network) is tried once more a few seconds later. */
export function prefetchLine(privateOk = true, retries = 1) {
  if (!liveSupported || fetching) return;
  if (ready && ready.privateOk === privateOk && Date.now() - ready.at < READY_FOR_MS / 2) return;
  fetching = fetchSession(privateOk)
    .then((session) => {
      ready = { session, privateOk, at: Date.now() };
    })
    .catch(() => {
      if (retries > 0) setTimeout(() => prefetchLine(privateOk, retries - 1), 4000);
    })
    .finally(() => {
      fetching = null;
    });
}

/** Open the line: the session from the server, then the native line. Resolves false when it could not open
 *  (no live voice on this server or this build, no token, no microphone): the caller uses the usual way. */
export async function openLine(h: LineHooks, opts: { greet: boolean; bargeIn: boolean; privateOk?: boolean; greeting?: string; idleSeconds?: number }): Promise<boolean> {
  if (!liveSupported) return false;
  if (state !== 'off') closeLine();
  hooks = h;
  state = 'connecting';
  h.onState('connecting', '');
  let session: LiveSession;
  const privateOk = opts.privateOk !== false;
  const startedAt = Date.now();
  try {
    if (ready && ready.privateOk === privateOk && Date.now() - ready.at < READY_FOR_MS) {
      session = ready.session; // made earlier: no wait
      ready = null;
      console.log('live open: session ready');
    } else {
      session = await fetchSession(privateOk);
      console.log(`live open: session fetched in ${Date.now() - startedAt} ms`);
    }
  } catch {
    state = 'off';
    h.onState('off', 'no_session');
    return false;
  }
  setTimeout(() => prefetchLine(privateOk), 3000); // and the one after this is made while this one runs
  if (!unsubscribe) unsubscribe = onLive(handle);
  openedAt = Date.now();
  onIt = { hi: session.on_it?.hi ?? [], en: session.on_it?.en ?? [] };
  notDone = { hi: session.on_it?.failed?.hi ?? [], en: session.on_it?.failed?.en ?? [] };
  onItAfter = Number(session.on_it_after_ms) > 0 ? Number(session.on_it_after_ms) : ON_IT_AFTER_MS;
  // The line is JARVIS's mouth from here: a line spoken while a form runs is the form's answer (the model reads it);
  // any other line is said by the line itself.
  setLiveSink({
    say: (text: string, _lang: SpeakLang) => {
      if (collector) collector.push(text);
      else liveSay(text);
    },
    stop: () => liveInterrupt(),
  });
  const ok = await liveStart({
    url: session.url,
    token: session.token,
    sessionJson: JSON.stringify(session.session),
    rate: session.rate,
    bargeIn: opts.bargeIn,
    bargeLevel: 1200,
    // Voice mode (the line kept open while the app is up) waits longer before closing a quiet line.
    idleSeconds: opts.idleSeconds ?? session.idle_seconds,
    maxSeconds: session.max_seconds,
    // The app's own opening line when it has one (the greeting with what has come, when JARVIS opens); else the
    // server's "Ji Sir?" after "Hey JARVIS"; nothing when he is already talking.
    greeting: opts.greeting ?? (opts.greet ? session.greeting : ''),
    manualTurns: session.manual_turns === true,
    routeTool: session.route_tool ?? '',
    transcriptDirect: session.transcript_direct === true,
    speakInstructions: session.speak_instructions ?? '',
  });
  if (!ok) {
    state = 'off';
    setLiveSink(null);
    h.onState('off', 'failed');
    return false;
  }
  return true;
}

export function closeLine() {
  if (state === 'off') return;
  console.log(`live close requested (${new Error().stack?.split('\n')[2]?.trim() ?? 'caller unknown'})`);
  liveStop(); // the native side reports "closed", which settles the state and the usage
}

/** The text collected for the form that is running right now (what handleDraft had JARVIS say), then cleared. */
export function takeCollected(): string {
  if (!collector) return '';
  const text = collector.join(' ').trim();
  collector.length = 0;
  return text;
}

export function collecting(): boolean {
  return collector !== null;
}

export function hasCollected(): boolean {
  return !!collector && collector.length > 0;
}

/** Run `fn` once the line has finished saying what it is saying now (or at once, when it is quiet). */
export function whenQuiet(fn: () => void) {
  if (speakingNow) afterSpeech = fn;
  else fn();
}

export function sayOnLine(text: string) {
  if (state === 'open') liveSay(text);
}

/** The line tells him that JARVIS is on it (a slow server turn): one of the server's own on-it lines, said word for
 *  word, a different one each time. The line's own words are never asked for here: asked for an on-it line with the
 *  question still open, the voice model answered the question itself ("I can't show you the list", 28 Nov 2026). */
/** How long a sentence may be with the brain before ackOnLine is said (the server's word for this line). */
export function onItAfterMs() {
  return onItAfter;
}

export function ackOnLine(language: 'hi' | 'en') {
  if (state !== 'open') return;
  const pool = onIt[language].filter((line) => line !== lastOnIt);
  if (pool.length === 0) {
    liveAck(language); // an older server without on-it lines: the line words it
    return;
  }
  const line = pool[Math.floor(Math.random() * pool.length)];
  lastOnIt = line;
  liveSay(line);
}

/** A sentence did not go through (the server could not be reached, or refused): one of the server's own not-done
 *  lines, said word for word; '' when the server gave none (an older server), and then nothing is said. */
export function notDoneLine(language: 'hi' | 'en'): string {
  const pool = notDone[language];
  return pool.length ? pool[Math.floor(Math.random() * pool.length)] : '';
}
