import * as SecureStore from 'expo-secure-store';
import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { AppState } from 'react-native';

import { api } from './api';
import { setPinnedLang } from './lang';
import { useSession } from './session';
import { setVoiceAccent } from './speech';
import { wakeSetSilent } from './wake';

export interface Prefs {
  /** How the phone listens. 'auto' = Hindi and English together (switches by itself on Android 14+;
   *  on older phones the Indian-English listener, which also understands Hinglish). */
  listenLang: 'auto' | 'hi-IN';
  /** Voice for English replies: Hindi accent (default) or Indian English. Hindi replies always use the Hindi voice. */
  voiceAccent: 'hi-IN' | 'en-IN';
  /** The language JARVIS replies in: 'auto' = the language you just used (the server decides), or always one. */
  replyLanguage: 'auto' | 'hi' | 'en';
  /** JARVIS's voice (the MD's choice; the server keeps it for both phones). */
  voiceName: string;
  /** Which voice line the phone opens (30 Nov 2026): '' = the server's default, 'live11' = GPT-Live through JARVIS's relay, 'realtime'. */
  liveLine: '' | 'live11' | 'realtime';
  /** How JARVIS addresses the MD ("Sir", "Ma'am"): the MD's setting. */
  addressAs: string;
  /** Whether the PA is a man or a woman ("unset", "male", "female"): the MD's setting. */
  paGender: string;
  /** Speak private task details aloud while the app is open on screen. */
  speakPrivateDetails: boolean;
  /** Also speak them when the app is in the background or the phone is locked. Off: "you have a private reminder". */
  privateAloudWhenLocked: boolean;
  awayAfterMinutes: number;
  quietHoursEnabled: boolean;
  quietStartHour: number;
  quietEndHour: number;
  /** "Hey JARVIS" listening in the background (needs the one-time setup in Settings). */
  wakeWordEnabled: boolean;
  /** Which words wake the assistant (src/lib/wakeWords.ts), and with them its name: "Hey Billy" makes it Billy. */
  wakeWord: string;
  /** Meeting mode: JARVIS stays silent and vibrates only. */
  meetingMode: boolean;
  /** In a meeting (meeting mode, or one in the diary): replies on the screen only, with a vibration, never spoken. */
  meetingQuietReplies: boolean;
  /** Work routine (server-side scheduling uses it): office hours, weekly off (Monday = 0), fixed blocks. */
  officeStart: string;
  officeEnd: string;
  weeklyOff: number[];
  routineBlocks: RoutineBlock[];
  /** How early reminders speak, by kind, when the task itself did not say. */
  remindBeforeMeeting: number;
  remindBeforeCall: number;
  remindBeforeTask: number;
  dayReminderTime: string;
  /** The spoken morning briefing, raised by the server at this time. */
  briefingEnabled: boolean;
  briefingTime: string;
  /** "Later" on a reminder, when no time is said. JARVIS learns it from what you say by voice ("10 minute baad"). */
  snoozeMinutes: number;
  /** Notification sound for reminders that arrive while the app is closed. */
  reminderSound: 'default' | 'silent';
  /** Talking over JARVIS while it speaks stops it and it listens, like a person. Off if the room echoes. */
  bargeIn: boolean;
  /** Think time (his ask, 11 Dec 2026): how many seconds JARVIS waits after his last word before it sends, when the
   *  phone's own recogniser is listening (3 / 4 / 5 / 8). "Bas" or the Send button sends at once. This phone's own. */
  thinkSeconds: number;
  /** The live conversation (Grok's realtime voice as ears and mouth; the server stays the brain): replies in about a
   *  second on one open line. Off: the usual turn by turn. This phone's own switch. */
  liveVoice: boolean;
  /** Voice mode starts by itself when JARVIS opens (his ask, 26 Nov 2026): the greeting, what has come, then it
   *  keeps listening until switched off or told "suno mat". This phone's own switch. */
  autoVoice: boolean;
  /** The floating JARVIS button over other apps (a tap talks, like "Hey JARVIS"). This phone's own switch. */
  floatingButton: boolean;
  /** Speak reminders and counts only when he is really here (a touch, a word, "Hey JARVIS" within the last few
   *  minutes); otherwise show and buzz, and count them when he is back (his ask, 26 Nov 2026). This phone's switch. */
  speakOnlyWhenHere: boolean;
  /** Listen to the room for a moment before speaking: several voices or steady noise means busy, so everything but
   *  the urgent waits (needs the phone's always-on part). This phone's switch. */
  checkRoomBeforeSpeaking: boolean;
  /** Ring until seen: work and messages from the team ring this phone until Seen is tapped (the receiver's rules). */
  ringUntilSeen: boolean;
  ringEveryMinutes: number;
  ringUrgentEveryMinutes: number;
  ringForMinutes: number;
  /** Walkie-talkie: the person's own switch, quiet until (ISO, '' = not quiet), and the MD's rule on who may start. */
  walkieEnabled: boolean;
  walkieQuietUntil: string;
  walkieAnyoneStarts: boolean;
  /** JARVIS on silent (15 Dec 2026): set by voice ("notification band karo") or the floating button's bell. From = a
   *  silence planned for later ('' = now); until = '' (not silent), 'always' (until turned back on) or an ISO time. */
  alertsSilentFrom: string;
  alertsSilentUntil: string;
}

export interface RoutineBlock {
  label: string;
  start: string;
  end: string;
  days: number[];
}

const DEFAULTS: Prefs = {
  listenLang: 'auto',
  voiceAccent: 'hi-IN',
  replyLanguage: 'auto',
  voiceName: 'naksh',
  liveLine: '',
  addressAs: 'Sir',
  paGender: 'female',
  speakPrivateDetails: true,
  privateAloudWhenLocked: false,
  awayAfterMinutes: 10,
  quietHoursEnabled: true,
  quietStartHour: 22,
  quietEndHour: 7,
  wakeWordEnabled: false,
  wakeWord: 'hey_jarvis',
  meetingMode: false,
  meetingQuietReplies: true,
  officeStart: '10:00',
  officeEnd: '19:00',
  weeklyOff: [6],
  routineBlocks: [],
  remindBeforeMeeting: 15,
  remindBeforeCall: 5,
  remindBeforeTask: 30,
  dayReminderTime: '09:30',
  briefingEnabled: true,
  briefingTime: '09:00',
  snoozeMinutes: 15,
  reminderSound: 'default',
  bargeIn: true,
  thinkSeconds: 4,
  liveVoice: true,
  autoVoice: true,
  floatingButton: true,
  speakOnlyWhenHere: true,
  checkRoomBeforeSpeaking: true,
  ringUntilSeen: true,
  ringEveryMinutes: 10,
  ringUrgentEveryMinutes: 1,
  ringForMinutes: 30,
  walkieEnabled: true,
  walkieQuietUntil: '',
  walkieAnyoneStarts: true,
  alertsSilentFrom: '',
  alertsSilentUntil: '',
};

const KEY = 'jarvis.prefs';
const SYNC_MS = 45_000;

interface PrefsValue {
  prefs: Prefs;
  /** Change settings from the app: saved locally, sent to the server (shared with the background listener). */
  update: (patch: Partial<Prefs>) => void;
  /** Settings that arrived from the server (JARVIS changed them by voice, or another device did). */
  applyServerPrefs: (data: Partial<Prefs>) => void;
}

const PrefsContext = createContext<PrefsValue | null>(null);

function clean(data: Partial<Prefs> | null | undefined): Partial<Prefs> {
  const out: Partial<Prefs> = {};
  if (!data) return out;
  for (const k of Object.keys(DEFAULTS) as (keyof Prefs)[]) {
    if (data[k] !== undefined && typeof data[k] === typeof DEFAULTS[k]) (out as any)[k] = data[k];
  }
  return out;
}

/** Settings that belong to THIS phone, not to the person: never sent to the server, never taken from it.
 *  "Hey JARVIS" is a microphone on one device; switching it on here must not switch it on on the other phone. */
const DEVICE_ONLY: (keyof Prefs)[] = ['wakeWordEnabled', 'liveVoice', 'autoVoice', 'floatingButton', 'speakOnlyWhenHere', 'checkRoomBeforeSpeaking', 'thinkSeconds'];

function withoutDeviceOnly(patch: Partial<Prefs>): Partial<Prefs> {
  const out = { ...patch };
  for (const k of DEVICE_ONLY) delete out[k];
  return out;
}

export function PrefsProvider({ children }: { children: React.ReactNode }) {
  const { user } = useSession();
  const [prefs, setPrefs] = useState<Prefs>(DEFAULTS);
  // When the user changed something here, a server pull that was already in flight must not put the old value
  // back (that is how "meeting mode" used to switch itself on again).
  const lastLocalChange = useRef(0);

  useEffect(() => {
    SecureStore.getItemAsync(KEY).then((raw) => {
      if (!raw) return;
      try {
        const loaded = { ...DEFAULTS, ...clean(JSON.parse(raw)) } as Prefs;
        setPrefs(loaded);
        setVoiceAccent(loaded.voiceAccent);
        setPinnedLang(loaded.replyLanguage);
      } catch {
        // ignore corrupt prefs
      }
    });
  }, []);

  const applyServerPrefs = useCallback((data: Partial<Prefs>) => {
    const patch = withoutDeviceOnly(clean(data));
    if (!Object.keys(patch).length) return;
    setPrefs((prev) => {
      const next = { ...prev, ...patch };
      SecureStore.setItemAsync(KEY, JSON.stringify(next)).catch(() => undefined);
      if (patch.voiceAccent) setVoiceAccent(patch.voiceAccent);
      if (patch.replyLanguage) setPinnedLang(patch.replyLanguage);
      return next;
    });
  }, []);

  const update = useCallback((patch: Partial<Prefs>) => {
    lastLocalChange.current = Date.now();
    setPrefs((prev) => {
      const next = { ...prev, ...patch };
      SecureStore.setItemAsync(KEY, JSON.stringify(next)).catch(() => undefined);
      if (patch.voiceAccent) setVoiceAccent(patch.voiceAccent);
      if (patch.replyLanguage) setPinnedLang(patch.replyLanguage);
      return next;
    });
    const sentAt = Date.now();
    const shared = withoutDeviceOnly(patch);
    if (!Object.keys(shared).length) return; // a device-only setting: nothing for the server
    api<Partial<Prefs>>('/me/prefs/', { method: 'PATCH', body: shared })
      .then((r) => {
        if (sentAt >= lastLocalChange.current) applyServerPrefs(r.data); // the server's copy after our change
      })
      .catch(() => undefined); // offline: local copy still applies
  }, [applyServerPrefs]);

  // Keep in step with the server: on sign-in, whenever the app comes to the front, and every so often.
  useEffect(() => {
    if (!user) return;
    let cancelled = false;
    const pull = () => {
      const startedAt = Date.now();
      return api<Partial<Prefs>>('/me/prefs/')
        .then((r) => {
          if (cancelled || startedAt < lastLocalChange.current) return; // older than a change made here
          applyServerPrefs(r.data);
        })
        .catch(() => undefined);
    };
    const kick = setTimeout(pull, 300);
    const timer = setInterval(pull, SYNC_MS);
    const sub = AppState.addEventListener('change', (s) => s === 'active' && pull());
    return () => {
      cancelled = true;
      clearTimeout(kick);
      clearInterval(timer);
      sub.remove();
    };
  }, [user, applyServerPrefs]);

  // JARVIS on silent: the background part and the floating button's bell follow the app's copy at once.
  useEffect(() => {
    wakeSetSilent(prefs.alertsSilentFrom, prefs.alertsSilentUntil);
  }, [prefs.alertsSilentFrom, prefs.alertsSilentUntil]);

  return <PrefsContext.Provider value={{ prefs, update, applyServerPrefs }}>{children}</PrefsContext.Provider>;
}

export function usePrefs() {
  const ctx = useContext(PrefsContext);
  if (!ctx) throw new Error('usePrefs must be inside PrefsProvider');
  return ctx;
}
