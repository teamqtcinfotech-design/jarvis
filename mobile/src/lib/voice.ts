import { ExpoSpeechRecognitionModule, useSpeechRecognitionEvent } from 'expo-speech-recognition';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Animated, Easing, Platform } from 'react-native';

import { stopSpeaking } from './speech';

export type CaptureState = 'idle' | 'listening' | 'done' | 'error';

/**
 * Who the phone's one recogniser is working for. The mic by the type box (src/lib/dictation.ts, 8 Dec 2026) writes
 * his words into the box instead of sending them: while it runs it puts itself here, and useVoiceCapture below
 * ignores every recogniser event, so a dictated sentence never reaches the brain by itself.
 */
export const recogniserOwner = { current: 'capture' as 'capture' | 'dictation' };

export const ERROR_TEXT: Record<string, string> = {
  'not-allowed': 'Microphone permission is needed. Allow it in Settings.',
  'no-speech': "I didn't hear anything. Tap the mic and speak.",
  'speech-timeout': "I didn't hear anything. Tap the mic and speak.",
  network: 'Speech service needs internet. You can type instead.',
  'service-not-allowed': 'Google speech service is not available on this phone. You can type instead.',
  'language-not-supported': 'This language is not available on the phone. Try English (India).',
  busy: 'The microphone is busy. Try again in a moment.',
  'audio-capture': 'Could not use the microphone.',
};

/** Silence (nothing was said) is not a failure: the conversation asks "are you there?" instead. */
export const SILENCE_CODES = new Set(['no-speech', 'speech-timeout']);

/** Errors that end the listening with a line for him; the rest only end one session, and the next one starts. */
const FATAL = new Set(['not-allowed', 'network', 'service-not-allowed', 'language-not-supported', 'audio-capture']);

// ---------------------------------------------------------------- think time (his ask, 11 Dec 2026)
// One recogniser session stays open while he talks (continuous: on Android 13+ a segmented session, no beep per
// pause), so no word is lost between pauses. JARVIS itself decides when he is done: THINK seconds after his last
// new word (Settings: 3 / 4 / 5 / 8), a ring on the screen counting it down. "Bas" / "itna hi" / "bhej do", or the
// Send button, sends at once; "ek minute" / "ruko" / "soch raha hoon" waits up to half a minute.

/** The think-time choices in Settings, and the default. */
export const THINK_CHOICES = [3, 4, 5, 8];
export const THINK_DEFAULT = 4;
/** "Ek minute", "ruko", "soch raha hoon": the wait becomes this long, the words so far kept. */
const HOLD_MS = 30_000;
/** A short answer to a yes / no question ("haan", "pehla wala") goes after this, not after the full think time. */
const QUICK_MS = 1200;
/** He stopped on a joining word ("Sunil ko bolo ki …"): the sentence is not over, a little longer. */
const JOINING_EXTRA_MS = 3000;
/** A long message ("lamba message hai"): the pauses between thoughts are long; "bas" ends it. */
const LONG_PAUSE_MS = 15_000;
/** Nothing said at all for this long after the mic opened: silence (normal / when JARVIS asked a yes or no). */
const START_MS = 8000;
const START_QUICK_MS = 5000;
/** "Bas" still being said (not final yet): it goes this soon unless more words come. */
const DONE_SOON_MS = 700;
/** The recogniser said nothing back after stop(): what was heard goes anyway. */
const RELEASE_MS = 1500;
/** Sessions that ended without a word, one after the other: after this many it is silence, not a loop. */
const DEAD_SESSIONS = 3;
/** The longest one message runs. */
const LONG_MAX_MS = 5 * 60_000;

/** "Bas", "itna hi", "that's all" at the end: he is done, it goes now (the word itself is left out). */
const DONE_END = /(?:^|[\s,.!?।])(bas|bas itna|bas itna hi|bas yahi|itna hi|that's all|thats all|that is all|बस|बस इतना|बस इतना ही|इतना ही)\s*[.!?।]*\s*$/i;
/** "Bhej do", "send it" at the end: it goes now, the words kept (they may be part of the instruction). */
const SEND_END = /(?:^|[\s,.!?।])(bhej do|bhejo|send it|send kar do|send karo|भेज दो|भेजो)\s*[.!?।]*\s*$/i;
/** A long message also ends on "ho gaya", "khatam", "done" (left out of what is sent). */
const LONG_END = /(?:^|[\s,.!?।])(bas|bas itna|bas itna hi|itna hi|bas itna hi tha|that's all|thats all|that is all|send it|send kar do|bhej do|khatam|ho gaya|done|बस|बस इतना|इतना ही|भेज दो|हो गया)\s*[.!?।]*\s*$/i;
/** "Ek minute", "ruko", "soch raha hoon" at the end: he needs a moment. */
const HOLD_END = /(?:^|[\s,.!?।])(ek minute|ek min|ek second|ek sec|ruko|ruk jao|rukiye|zara ruko|ruko zara|soch raha hoon|soch rahi hoon|soch raha hu|soch rahi hu|soch raha hun|soch rahi hun|sochne do|sochta hoon|sochti hoon|hold on|one minute|one second|just a minute|just a second|wait a minute|wait a second|एक मिनट|एक सेकंड|रुको|रुकिए|रुक जाओ|ज़रा रुको|सोच रहा हूँ|सोच रही हूँ|सोचने दो)\s*[.!?।,]*\s*$/i;
/** What may stand with a hold phrase and still be nothing ("haan, ek minute"). */
const FILLER = /^(?:haan|han|ha|hmm+|umm+|achha|acha|ok|okay|हाँ|हम्म|अच्छा)?[\s,.!?।]*$/i;
/** He stopped on a joining word ("Sunil ko bolo ki …", "… aur"): the sentence is not over. */
const JOINING_END = /(?:^|\s)(aur|and|phir|then|ki|ke|ko|ka|matlab|also|plus|tatha|lekin|but|या|और|फिर|कि|को|के|का)\s*[,.]?\s*$/i;

export const joinText = (a: string, b: string) => [a, b].map((x) => x.trim()).filter(Boolean).join(' ');
/** A segment that is only "ek minute" / "ruko" (and a "haan") carries nothing for the brain. */
const dropHold = (t: string) => (HOLD_END.test(t) && FILLER.test(t.replace(HOLD_END, '')) ? '' : t);
/** The same words, whatever the punctuation the recogniser adds at the end of a segment. */
const bare = (t: string) => t.toLowerCase().replace(/[\s.,!?।'"-]+/g, ' ').trim();

/** What the ring under his words is counting: '' none, 'think' the think time, 'hold' "ek minute", 'long' a long message. */
export type WaitKind = '' | 'think' | 'hold' | 'long';

/**
 * The recogniser's language options. 'auto' is Indian English (which writes Hinglish in Roman letters) and, on
 * Android 14+, lets the phone switch to Hindi by itself. Older phones fail to start the recogniser if the switch
 * options are even passed, so they are added only where Android has them.
 */
export function recogniserLang(lang: string) {
  const auto = lang === 'auto';
  const canSwitch = auto && Platform.OS === 'android' && Number(Platform.Version) >= 34;
  return {
    lang: auto ? 'en-IN' : lang,
    switchExtras: canSwitch
      ? {
          EXTRA_ENABLE_LANGUAGE_SWITCH: 'balanced' as const,
          EXTRA_LANGUAGE_SWITCH_ALLOWED_LANGUAGES: ['en-IN', 'hi-IN'],
          EXTRA_LANGUAGE_DETECTION_ALLOWED_LANGUAGES: ['en-IN', 'hi-IN'],
        }
      : {},
  };
}

interface Handlers {
  onFinal?: (text: string) => void;
  onError?: (message: string, code: string) => void;
  /** Words the recogniser should expect (JARVIS, Mansi, staff names) so they are not misheard. */
  hints?: string[];
  /** How long JARVIS waits after his last word before it sends (Settings, default THINK_DEFAULT). */
  thinkSeconds?: number;
}

interface Probe {
  resolve: (voices: boolean) => void;
  timer: ReturnType<typeof setTimeout>;
}

interface StartOpts {
  /** JARVIS asked a yes / no (a card's "save?", "which one?"): a short answer goes after QUICK_MS. */
  quick?: boolean;
  /** A long message: long pauses are fine, "bas" (or a long quiet) ends it. */
  long?: boolean;
}

/** One message being heard: one or more recogniser sessions back to back (Google cuts a session after a while). */
interface Heard {
  on: boolean;
  /** stop() was asked: the last words come through, then it is handed over. */
  finishing: boolean;
  /** A recogniser session of this message is open right now. */
  running: boolean;
  startedAt: number;
  quick: boolean;
  long: boolean;
  /** Words came in the current session / sessions in a row with none. */
  words: boolean;
  dead: number;
}
const noHeard = (): Heard => ({ on: false, finishing: false, running: false, startedAt: 0, quick: false, long: false, words: false, dead: 0 });

/**
 * Android's built-in recogniser. lang: 'auto' = Hindi + English (Indian English, which understands Hinglish; on
 * Android 14+ the phone switches to Hindi by itself), or a fixed 'hi-IN' / 'en-IN'. Audio never reaches our server.
 */
export function useVoiceCapture(lang: string, handlers: Handlers = {}) {
  const [state, setState] = useState<CaptureState>('idle');
  const [partial, setPartial] = useState('');
  const [longMode, setLongMode] = useState(false);
  const [waitKind, setWaitKind] = useState<WaitKind>('');
  const stateRef = useRef<CaptureState>('idle');
  const probing = useRef<Probe | null>(null);
  const heardRef = useRef<Heard>(noHeard());
  const done = useRef('');      // the finished segments of this message, joined
  const saying = useRef('');    // the words of the segment still being said
  const lastWords = useRef(''); // what was shown last (bare), to tell new words from a re-sent segment
  const lastWordsAt = useRef(0);
  const startTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const waitTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const capTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const releaseTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // How loud he is speaking right now (0..1), for the orb. Driven by the recogniser's volume events.
  const [level] = useState(() => new Animated.Value(0));
  // The think-time ring: 1 when the wait starts, 0 when it is sent.
  const [wait] = useState(() => new Animated.Value(0));
  const setLevel = useCallback(
    (v: number) => Animated.timing(level, { toValue: Math.max(0, Math.min(1, v)), duration: 110, useNativeDriver: true }).start(),
    [level],
  );
  const handlersRef = useRef(handlers);
  useEffect(() => {
    handlersRef.current = handlers;
  });
  const listeningNow = (s: CaptureState) => {
    stateRef.current = s; // at once, not after the render: the session's events may be quick
    setState(s);
  };

  const finishProbe = (voices: boolean) => {
    const p = probing.current;
    if (!p) return;
    probing.current = null;
    clearTimeout(p.timer);
    try {
      ExpoSpeechRecognitionModule.abort();
    } catch {
      // nothing to abort
    }
    p.resolve(voices);
  };

  const dictating = () => recogniserOwner.current === 'dictation'; // the type box's mic has the recogniser: not ours

  // Everything below works on refs, so every render's copy does the same thing; the timers and the stable functions
  // handed out at the bottom call the latest copy through `fns`.
  const clearTimers = () => {
    for (const t of [startTimer, waitTimer, capTimer, releaseTimer]) {
      if (t.current) clearTimeout(t.current);
      t.current = null;
    }
  };
  const stopRing = () => {
    wait.stopAnimation();
    wait.setValue(0);
    setWaitKind('');
  };
  const shown = () => joinText(done.current, saying.current);

  /** The message is over: everything heard is one instruction (an ending "bas" / "itna hi" itself left out). */
  const deliver = () => {
    const h = heardRef.current;
    if (!h.on) return;
    clearTimers();
    stopRing();
    heardRef.current = noHeard();
    let text = joinText(done.current, dropHold(saying.current));
    done.current = '';
    saying.current = '';
    const trimmed = text.replace(h.long ? LONG_END : DONE_END, '').replace(/[\s,]+$/, '').trim();
    if (trimmed) text = trimmed; // "bas" alone stays "bas": that is his "stop" for the conversation
    setLongMode(false);
    setLevel(0);
    listeningNow('done');
    if (text) handlersRef.current.onFinal?.(text);
    else handlersRef.current.onError?.(ERROR_TEXT['no-speech'], 'no-speech');
  };
  /** He is done (the think time ran out, "bas", Send): ask for the last words, then hand everything over. */
  const finish = () => {
    const h = heardRef.current;
    if (!h.on || h.finishing) return;
    if (dictating()) {
      // The type box's mic took the recogniser meanwhile: this listening is simply over, the recogniser untouched.
      clearTimers();
      stopRing();
      heardRef.current = noHeard();
      done.current = '';
      saying.current = '';
      listeningNow('idle');
      return;
    }
    h.finishing = true;
    clearTimers();
    stopRing();
    if (!h.running) {
      deliver(); // no session open (Google had just closed one): nothing more is coming
      return;
    }
    try {
      ExpoSpeechRecognitionModule.stop(); // the words still being said come through as a final first
    } catch {
      // nothing running
    }
    releaseTimer.current = setTimeout(() => {
      releaseTimer.current = null;
      try {
        ExpoSpeechRecognitionModule.abort();
      } catch {
        // ignore
      }
      deliver();
    }, RELEASE_MS);
  };
  /** How long to wait after these words before sending. kind '' = too short to show a ring. */
  const waitFor = (all: string): [number, WaitKind] => {
    const h = heardRef.current;
    if (h.long) return [LONG_PAUSE_MS, 'long'];
    const think = Math.max(1, handlersRef.current.thinkSeconds ?? THINK_DEFAULT) * 1000;
    const joining = JOINING_END.test(all);
    if (h.quick && !joining && all.trim().split(/\s+/).length <= 3) return [QUICK_MS, ''];
    return [joining ? think + JOINING_EXTRA_MS : think, 'think'];
  };
  /** Send ms after his last new word; the ring shows what is left. */
  const arm = (ms: number, kind: WaitKind) => {
    if (waitTimer.current) clearTimeout(waitTimer.current);
    const left = Math.max(0, lastWordsAt.current + ms - Date.now());
    waitTimer.current = setTimeout(() => fns.current.finish(), left);
    setWaitKind(kind);
    wait.stopAnimation();
    wait.setValue(kind ? left / ms : 0);
    if (kind) Animated.timing(wait, { toValue: 0, duration: left, easing: Easing.linear, useNativeDriver: false }).start();
  };
  /** New words (or a finished segment) came: decide when the message goes. */
  const onWords = (raw: string, final: boolean) => {
    const all = shown();
    const holding = HOLD_END.test(raw);
    if (!all.trim() && !holding) return; // nothing yet: the start timer runs
    if (startTimer.current) clearTimeout(startTimer.current);
    startTimer.current = null;
    const now = bare(all);
    if (now !== lastWords.current) {
      lastWords.current = now;
      lastWordsAt.current = Date.now();
    }
    const h = heardRef.current;
    const ends = DONE_END.test(all) || SEND_END.test(all) || (h.long && LONG_END.test(all));
    if (ends && final) {
      fns.current.finish();
      return;
    }
    if (holding) arm(HOLD_MS, 'hold');
    else if (ends) arm(DONE_SOON_MS, '');
    else arm(...waitFor(all));
  };
  /** One recogniser session (a message is one or more of them, back to back). */
  const session = () => {
    const h = heardRef.current;
    if (!h.on || h.finishing || dictating()) return;
    h.running = true;
    h.words = false;
    saying.current = '';
    const { lang: startLang, switchExtras } = recogniserLang(lang);
    recogniserOwner.current = 'capture';
    try {
      ExpoSpeechRecognitionModule.start({
        lang: startLang,
        interimResults: true,
        // Keep going across pauses (on Android 13+ a segmented session, no beep per pause; on older phones one long
        // round): the think time above, not the recogniser, decides when he is done.
        continuous: true,
        addsPunctuation: true,
        contextualStrings: handlersRef.current.hints?.length ? handlersRef.current.hints.slice(0, 60) : undefined,
        volumeChangeEventOptions: { enabled: true, intervalMillis: 120 },
        androidIntentOptions: { ...switchExtras },
      });
    } catch {
      h.running = false;
      fns.current.finish();
    }
  };
  const fns = useRef({ finish, session, deliver });
  useEffect(() => {
    fns.current = { finish, session, deliver };
  });

  useSpeechRecognitionEvent('start', () => {
    if (dictating() || probing.current) return;
    if (heardRef.current.on) heardRef.current.running = true;
  });
  useSpeechRecognitionEvent('result', (event) => {
    if (dictating()) return;
    const text = event.results[0]?.transcript ?? '';
    if (probing.current) {
      if (text.trim().split(/\s+/).length >= 2) finishProbe(true); // someone really is talking in the room
      return;
    }
    const h = heardRef.current;
    if (!h.on || !h.running) return; // a message already handed over: its late words are not the next one
    if (text.trim()) {
      h.words = true;
      h.dead = 0;
    }
    if (event.isFinal) {
      // A segment is done (each pause closes one): it joins what was heard.
      done.current = joinText(done.current, dropHold(text));
      saying.current = '';
    } else {
      saying.current = text;
    }
    setPartial(shown());
    onWords(text, event.isFinal);
  });
  useSpeechRecognitionEvent('volumechange', (event) => {
    if (probing.current || dictating()) return;
    setLevel((event.value + 2) / 12); // the recogniser reports -2 (silence) .. 10 (loud)
  });
  useSpeechRecognitionEvent('error', (event) => {
    if (dictating()) return;
    if (probing.current) {
      finishProbe(false);
      return;
    }
    const h = heardRef.current;
    if (!h.on || !h.running) return; // no session of this message open: not about it
    if (!FATAL.has(event.error)) return; // silence, a cut session, a busy service: the "end" that follows decides
    if (shown().trim()) {
      h.finishing = true; // what he said so far still goes; the "end" that follows hands it over
      return;
    }
    clearTimers();
    stopRing();
    heardRef.current = noHeard();
    setLongMode(false);
    listeningNow('error');
    handlersRef.current.onError?.(ERROR_TEXT[event.error] ?? event.message ?? 'Speech recognition failed.', event.error);
  });
  useSpeechRecognitionEvent('end', () => {
    if (dictating()) return;
    setLevel(0);
    if (probing.current) {
      finishProbe(false);
      return;
    }
    const h = heardRef.current;
    if (!h.on || !h.running) return; // no session of this message open (the room check's own end): not about it
    h.running = false;
    // Words still being said when the session closed without a final for them: kept, not lost.
    if (saying.current.trim()) done.current = joinText(done.current, dropHold(saying.current));
    saying.current = '';
    if (!h.words) h.dead += 1;
    if (h.finishing || Date.now() - h.startedAt >= LONG_MAX_MS || (h.dead >= DEAD_SESSIONS && !done.current)) {
      fns.current.deliver();
      return;
    }
    // Google closed the session by itself (after a while, or a long quiet): the next one starts at once, the words
    // so far kept; the think time still decides when he is done.
    setTimeout(() => {
      if (heardRef.current === h && h.on && !h.finishing && !h.running) fns.current.session();
    }, 150);
  });

  /**
   * Listen for one message. quick: JARVIS has just asked something with a short answer (a card's "save?", "which
   * one?"): "haan" goes almost at once. Otherwise he gets a long moment to start speaking, and the think time after.
   */
  const start = useCallback(async (opts: StartOpts = {}) => {
    const quick = opts.quick === true && !opts.long;
    const long = opts.long === true;
    const cutProbe = !!probing.current;
    if (cutProbe) finishProbe(false); // the user comes first
    stopSpeaking();
    clearTimers();
    stopRing();
    done.current = '';
    saying.current = '';
    lastWords.current = '';
    lastWordsAt.current = Date.now();
    setPartial('');
    setLongMode(long);
    const h: Heard = { ...noHeard(), on: true, startedAt: Date.now(), quick, long };
    heardRef.current = h;
    // Ask only when the microphone is not already allowed: the request itself opens a system screen,
    // which would push JARVIS to the background and cut the conversation.
    let perm = await ExpoSpeechRecognitionModule.getMicrophonePermissionsAsync();
    if (!perm.granted) perm = await ExpoSpeechRecognitionModule.requestMicrophonePermissionsAsync();
    if (cutProbe) await new Promise((r) => setTimeout(r, 300)); // the room check's own session closes first
    if (heardRef.current !== h) return; // cancelled, or started again, meanwhile
    if (!perm.granted) {
      heardRef.current = noHeard();
      setLongMode(false);
      listeningNow('error');
      handlersRef.current.onError?.(ERROR_TEXT['not-allowed'], 'not-allowed');
      return;
    }
    listeningNow('listening');
    startTimer.current = setTimeout(() => fns.current.finish(), long ? LONG_PAUSE_MS : quick ? START_QUICK_MS : START_MS);
    capTimer.current = setTimeout(() => fns.current.finish(), LONG_MAX_MS);
    fns.current.session();
    // Only refs and stable setters inside: the first render's copy does the same as any later one.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /** Send what was heard now (the Send button), without waiting out the think time. */
  const sendNow = useCallback(() => fns.current.finish(), []);
  const stop = sendNow;
  const cancel = useCallback(() => {
    if (probing.current) {
      finishProbe(false);
      return;
    }
    const was = heardRef.current.on;
    clearTimers();
    stopRing();
    heardRef.current = noHeard();
    done.current = '';
    saying.current = '';
    setLongMode(false);
    setPartial('');
    if ((was || stateRef.current === 'listening') && !dictating()) {
      try {
        ExpoSpeechRecognitionModule.abort();
      } catch {
        // nothing running
      }
    }
    listeningNow('idle');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // The timers must not fire into a screen that has gone.
  useEffect(() => () => clearTimers(), []);

  /**
   * "Is anyone talking in the room?" — listens for about two seconds using the phone's ON-DEVICE recogniser
   * (nothing is sent anywhere) and resolves true if speech starts. Used before JARVIS speaks a reminder.
   * Resolves false when the mic is already in use, permission is missing, or the on-device model is absent.
   */
  const probe = useCallback(
    (ms = 2200) =>
      new Promise<boolean>((resolve) => {
        // Already listening, already probing, or the type box's mic has the recogniser: no probe (it would cut them).
        if (stateRef.current === 'listening' || heardRef.current.on || probing.current || recogniserOwner.current === 'dictation') return resolve(false);
        probing.current = { resolve, timer: setTimeout(() => finishProbe(false), ms) };
        try {
          ExpoSpeechRecognitionModule.start({
            lang: 'en-IN',
            interimResults: true,
            continuous: false,
            requiresOnDeviceRecognition: true,
            androidIntentOptions: { EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS: 1500 },
          });
        } catch {
          finishProbe(false);
        }
      }),
    [],
  );

  return { state, partial, start, stop, cancel, probe, level, longMode, waitKind, wait, sendNow };
}
