/**
 * The mic by the type box (his ask, 8 Dec 2026): tap it and the phone's own Google recogniser WRITES what he says
 * into the box, in Roman Hinglish, for as long as he talks. Nothing is sent: he reads it, fixes a word if he likes,
 * and taps Send himself. The orb keeps its own way (speak, and it goes on the first pause); this is the other way.
 *
 * It shares the phone's one recogniser with useVoiceCapture (src/lib/voice.ts): while it runs it is the
 * recogniserOwner, and the capture ignores every event, so a dictated sentence never reaches the brain by itself.
 * Audio never leaves the phone.
 *
 * How a dictation runs: one recogniser session in continuous mode (on Android 13+ a segmented session, no beep per
 * pause; on older phones one long round). Each finished segment is added to what was heard, the words still being
 * said show after it. When Google cuts the session (it does after a while) the next one starts at once, the words
 * kept. It stops by itself after QUIET_MS without a word, or after MAX_MS in all; a tap on the mic stops it too.
 */
import { ExpoSpeechRecognitionModule, useSpeechRecognitionEvent } from 'expo-speech-recognition';
import { useCallback, useEffect, useRef, useState } from 'react';

import { stopSpeaking } from './speech';
import { ERROR_TEXT, SILENCE_CODES, joinText, recogniserLang, recogniserOwner } from './voice';

/** Nothing heard for this long: he is done, the mic stops by itself (Google's own keyboard mic does the same). */
export const QUIET_MS = 15_000;
/** The longest one dictation runs. */
export const MAX_MS = 5 * 60_000;
/** Sessions that ended without a single new word, one after the other: after this many the mic stops instead of looping. */
const DEAD_SESSIONS = 3;
/** The recogniser said nothing back after stop(): let go anyway. */
const RELEASE_MS = 2500;

/** Errors that end a dictation with a line for him (the rest only end the session, and the next one starts). */
const FATAL = new Set(['not-allowed', 'network', 'service-not-allowed', 'language-not-supported', 'audio-capture']);

interface Options {
  /** Words the recogniser should expect (JARVIS, the staff's names), so they are not misheard. */
  hints?: string[];
  onError?: (message: string) => void;
}

export function useDictation(lang: string, options: Options = {}) {
  const [active, setActive] = useState(false);
  const [text, setText] = useState('');
  const activeRef = useRef(false);
  const heard = useRef('');     // the finished segments, joined
  const saying = useRef('');    // the words of the segment still being said
  const stopAsked = useRef(false);
  const startedAt = useRef(0);
  const deadSessions = useRef(0);
  const wordsThisSession = useRef(false);
  const quietTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const releaseTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const optionsRef = useRef(options);
  useEffect(() => {
    optionsRef.current = options;
  });

  // Everything below works on refs only, so each render's copy does the same thing; the stable functions handed
  // out at the bottom call the latest copy through `fns`.
  const ours = () => recogniserOwner.current === 'dictation';
  const show = () => setText(joinText(heard.current, saying.current));
  const clearTimers = () => {
    if (quietTimer.current) clearTimeout(quietTimer.current);
    if (releaseTimer.current) clearTimeout(releaseTimer.current);
    quietTimer.current = null;
    releaseTimer.current = null;
  };
  /** The recogniser is someone else's again (once its last event has come, or RELEASE_MS after a stop with none). */
  const release = () => {
    if (ours()) recogniserOwner.current = 'capture';
  };
  /** The dictation is over: the box keeps the words, the mic is off. */
  const finish = () => {
    clearTimers();
    activeRef.current = false;
    setActive(false);
  };
  /** Ask the recogniser to stop, finals first; if it never answers, let go of it anyway. */
  const askStop = () => {
    stopAsked.current = true;
    clearTimers();
    try {
      ExpoSpeechRecognitionModule.stop();
    } catch {
      // nothing running
    }
    releaseTimer.current = setTimeout(() => {
      releaseTimer.current = null;
      if (!ours()) return;
      try {
        ExpoSpeechRecognitionModule.abort();
      } catch {
        // ignore
      }
      finish();
      release();
    }, RELEASE_MS);
  };
  const armQuiet = () => {
    if (quietTimer.current) clearTimeout(quietTimer.current);
    const left = MAX_MS - (Date.now() - startedAt.current);
    quietTimer.current = setTimeout(askStop, Math.max(500, Math.min(QUIET_MS, left)));
  };
  /** One recogniser session (a dictation is one or more of them, back to back). */
  const session = () => {
    saying.current = '';
    wordsThisSession.current = false;
    const { lang: startLang, switchExtras } = recogniserLang(lang);
    recogniserOwner.current = 'dictation';
    armQuiet();
    ExpoSpeechRecognitionModule.start({
      lang: startLang,
      interimResults: true,
      // Keep going across pauses: on Android 13+ a segmented session (each pause closes a segment, no beep), on
      // older phones one long round. The quiet timer above, not the recogniser, decides when he is done.
      continuous: true,
      addsPunctuation: true,
      contextualStrings: optionsRef.current.hints?.length ? optionsRef.current.hints.slice(0, 60) : undefined,
      androidIntentOptions: { ...switchExtras },
    });
  };

  /** Tap on the mic: write what he says into the box from here on. */
  const startNow = async () => {
    if (activeRef.current) return;
    stopSpeaking(); // JARVIS must not be mid-sentence into the microphone
    let perm = await ExpoSpeechRecognitionModule.getMicrophonePermissionsAsync();
    if (!perm.granted) perm = await ExpoSpeechRecognitionModule.requestMicrophonePermissionsAsync();
    if (!perm.granted) {
      optionsRef.current.onError?.(ERROR_TEXT['not-allowed']);
      return;
    }
    heard.current = '';
    saying.current = '';
    setText('');
    stopAsked.current = false;
    deadSessions.current = 0;
    startedAt.current = Date.now();
    activeRef.current = true;
    setActive(true);
    session();
  };
  /** Tap on the mic again: done. The last words come through first, then the mic is off. */
  const stopNow = () => {
    if (!activeRef.current) return;
    askStop();
  };
  /** Over at once, no final words waited for (the text sent, the sheet closed, the app sent to the background). */
  const cancelNow = () => {
    if (!activeRef.current) return;
    stopAsked.current = true;
    finish();
    try {
      ExpoSpeechRecognitionModule.abort(); // its "end" releases the recogniser
    } catch {
      release();
      return;
    }
    releaseTimer.current = setTimeout(release, RELEASE_MS); // and if no "end" ever comes
  };
  const fns = useRef({ start: startNow, stop: stopNow, cancel: cancelNow, session });
  useEffect(() => {
    fns.current = { start: startNow, stop: stopNow, cancel: cancelNow, session };
  });

  useSpeechRecognitionEvent('start', () => {
    // Someone else started the recogniser (the orb's listening): this dictation is over, the words stay in the box.
    if (activeRef.current && !ours()) finish();
  });
  useSpeechRecognitionEvent('result', (event) => {
    if (!ours() || !activeRef.current) return;
    const t = event.results[0]?.transcript ?? '';
    if (t.trim()) {
      wordsThisSession.current = true;
      deadSessions.current = 0;
      armQuiet(); // he is still talking
    }
    if (event.isFinal) {
      // A segment is done (or, on an older phone, the whole session): it joins what was heard.
      heard.current = joinText(heard.current, t);
      saying.current = '';
    } else {
      saying.current = t;
    }
    show();
  });
  useSpeechRecognitionEvent('error', (event) => {
    if (!ours()) return;
    if (!activeRef.current || SILENCE_CODES.has(event.error)) return; // its "end" follows and decides
    if (FATAL.has(event.error)) {
      optionsRef.current.onError?.(ERROR_TEXT[event.error] ?? event.message ?? 'Speech recognition failed.');
      stopAsked.current = true; // the "end" that follows closes the dictation
    }
    // Anything else (the session was cut, the service was busy): the "end" that follows starts the next session.
  });
  useSpeechRecognitionEvent('end', () => {
    if (!ours()) return;
    if (!activeRef.current) {
      // The last event of a dictation already finished (cancelled, or stopped and timed out): the recogniser is free.
      clearTimers();
      release();
      return;
    }
    // Words still being said when the session closed without a final for them: kept, not lost.
    if (saying.current.trim()) heard.current = joinText(heard.current, saying.current);
    saying.current = '';
    show();
    if (!wordsThisSession.current) deadSessions.current += 1;
    const over = stopAsked.current || Date.now() - startedAt.current >= MAX_MS || deadSessions.current >= DEAD_SESSIONS;
    if (over) {
      finish();
      release();
      return;
    }
    // Google closed the session (it does after a while): the next one starts at once, the words so far kept.
    setTimeout(() => {
      if (activeRef.current && ours() && !stopAsked.current) fns.current.session();
    }, 150);
  });

  const start = useCallback(() => fns.current.start(), []);
  const stop = useCallback(() => fns.current.stop(), []);
  const cancel = useCallback(() => fns.current.cancel(), []);
  /** Right now, not as of the last render (for the orb's own code paths, which must not take the recogniser). */
  const isActive = useCallback(() => activeRef.current, []);

  return { active, text, start, stop, cancel, isActive };
}
