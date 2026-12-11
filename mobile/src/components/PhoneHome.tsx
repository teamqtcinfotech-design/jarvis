/**
 * Phone: the home is a glance (the brief of 29 Nov 2026, redrawn 10 Dec 2026 on his ask: "the UI is too bad … easy
 * words a child can understand, still professional"). From the top: the menu, one plain sign of what JARVIS will do
 * right now (Ready / Quiet till 7 AM / In a meeting) and the bell with what waits for him (a count, never the items);
 * the greeting with how many things are left; the NEXT thing as one big card with Done / Move / Open; a clash, if two
 * meetings overlap, with "Fix it"; the rest of today as short rows (late first, in red); three counts; the reports.
 * The orb sits in the middle of the bottom bar and opens the talk layer; the side menu (avatar) holds everything else.
 */
import * as Haptics from 'expo-haptics';
import { useRouter } from 'expo-router';
import React, { useEffect, useRef, useState } from 'react';
import { Pressable, RefreshControl, ScrollView, StyleSheet, View, useWindowDimensions } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import Svg, { Circle, Defs, RadialGradient, Stop } from 'react-native-svg';

import { type AlertGroup, describeWaiting, type EngineItem, pileOf, useAlertEngine } from '@/lib/alertEngine';
import { api } from '@/lib/api';
import { unlock } from '@/lib/appLock';
import { useConversation } from '@/lib/conversation';
import { describeItem } from '@/lib/describe';
import { dayLabel, greeting, isoDate, timeLabelHi, timeOf } from '@/lib/format';
import { twin } from '@/lib/lang';
import { addressHiOf, addressOf, mdWord } from '@/lib/names';
import { usePrefs } from '@/lib/prefs';
import { presenceLabel } from '@/lib/presence';
import { say } from '@/lib/speech';
import { initials } from '@/lib/staff';
import { colors, fonts, glass, radius } from '@/lib/theme';
import type { Kind, Priority, SessionUser, StaffOption, TaskItem } from '@/lib/types';
import { useDashboard } from '@/lib/useDashboard';
import { useWalkie } from '@/lib/walkie';
import { wakeWordOf } from '@/lib/wakeWords';

import { AssistantStage, CAN_BLUR } from './AssistantStage';
import { BAR_HEIGHT, BottomBar, useAboveBar } from './BottomBar';
import { DataCard } from './DataCard';
import { Drawer } from './Drawer';
import { navItems } from './nav';
import { TaskSheet } from './TaskSheet';
import { Icon, Txt } from './ui';

/** Work that can be fitted into free time (never a meeting or a call) and its usual minutes when none is estimated. */
const USUAL: Partial<Record<Kind, number>> = { TASK: 30, PAYMENT: 10, FOLLOW_UP: 15 };
const RANK: Record<Priority, number> = { URGENT: 0, HIGH: 1, NORMAL: 2, LOW: 3 };
const closed = (t: TaskItem) => t.status === 'COMPLETED' || t.status === 'CANCELLED';
/** The small word on the right of a row: what kind of thing it is, in its own quiet colour. */
const KIND_TAG: Record<Kind, { word: string; fg: string; bg: string }> = {
  MEETING: { word: 'Meeting', fg: colors.accentDeep, bg: colors.accentSoft },
  CALL: { word: 'Call', fg: colors.info, bg: colors.infoSoft },
  PAYMENT: { word: 'Payment', fg: colors.warn, bg: colors.warnSoft },
  FOLLOW_UP: { word: 'Follow-up', fg: colors.inkSoft, bg: colors.surfaceAlt },
  TASK: { word: 'Task', fg: colors.inkSoft, bg: colors.surfaceAlt },
  APPROVAL: { word: 'Approval', fg: colors.accentDeep, bg: colors.accentSoft },
};
const hourWord = (h: number) => `${h % 12 || 12} ${h < 12 ? 'AM' : 'PM'}`;
const hhmm = (ms: number) => {
  const d = new Date(ms);
  return `${d.getHours()}:${String(d.getMinutes()).padStart(2, '0')}`;
};

/** Soft colour behind the glass (11 Dec 2026): three wide, faint lights, fixed, so the frosted cards read as glass. */
function Backdrop() {
  const { width, height } = useWindowDimensions();
  const blob = (id: string, color: string, size: number, left: number, top: number, strength: number) => (
    <Svg width={size} height={size} style={{ position: 'absolute', left, top }}>
      <Defs>
        <RadialGradient id={id} cx="50%" cy="50%" r="50%">
          <Stop offset="0" stopColor={color} stopOpacity={strength} />
          <Stop offset="1" stopColor={color} stopOpacity={0} />
        </RadialGradient>
      </Defs>
      <Circle cx={size / 2} cy={size / 2} r={size / 2} fill={`url(#${id})`} />
    </Svg>
  );
  return (
    <View style={StyleSheet.absoluteFill} pointerEvents="none">
      {blob('homeA', '#5FD6C7', width * 1.3, -width * 0.55, -width * 0.6, 0.42)}
      {blob('homeB', '#8EC5FF', width * 1.1, width * 0.35, height * 0.18, 0.3)}
      {blob('homeC', '#B9F0E4', width * 1.2, -width * 0.4, height * 0.62, 0.35)}
    </View>
  );
}

function Tag({ word, fg, bg }: { word: string; fg: string; bg: string }) {
  return (
    <View style={[s.tag, { backgroundColor: bg }]}>
      <Txt style={[s.tagText, { color: fg }]} numberOfLines={1}>{word}</Txt>
    </View>
  );
}

export function PhoneHome({ user }: { user: SessionUser }) {
  const router = useRouter();
  const conv = useConversation();
  const aboveBar = useAboveBar();
  const engine = useAlertEngine();
  const walkie = useWalkie();
  const { prefs, update: updatePrefs } = usePrefs();
  const { data, reload, error: loadError } = useDashboard();
  const [menu, setMenu] = useState(false);
  /** Marked done from the NEXT card: hidden at once, before the list comes back from the server. */
  const [doneIds, setDoneIds] = useState<string[]>([]);
  const [openTask, setOpenTask] = useState<TaskItem | null>(null);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(t);
  }, []);

  // An answer that arrives while the talk sheet is closed must not sit unseen at the bottom of the page:
  // the page moves to it.
  const pageRef = useRef<React.ComponentRef<typeof ScrollView>>(null);
  const answerY = useRef(0);
  const sheetOpen = useRef(false);
  useEffect(() => {
    sheetOpen.current = conv.talkOpen;
  }, [conv.talkOpen]);
  const newestAnswer = conv.answers[0]?.id;
  useEffect(() => {
    if (!newestAnswer || sheetOpen.current) return undefined;
    const t = setTimeout(() => pageRef.current?.scrollTo({ y: Math.max(0, answerY.current - 8), animated: true }), 200);
    return () => clearTimeout(t);
  }, [newestAnswer]);

  const isMD = user.role === 'MD';
  const address = addressOf(user);
  const addressHi = addressHiOf(user);
  // One app-built line, spoken in the language JARVIS is using with him (the speaker icon on a card).
  const speakTwin = (en: string, hi: string) => {
    const t = twin(en, hi);
    say(t.text, { interrupt: true, lang: t.lang, fallback: t.fallback });
  };
  const paName = data?.pa_name || 'your PA';
  const md = mdWord(data);
  const presence = engine.presence.state;
  const items = navItems(user, data, engine);
  const gone = (t: TaskItem) => closed(t) || doneIds.includes(t.id);
  const everything = data ? [...data.overdue, ...data.today, ...data.upcoming, ...data.anytime] : [];
  const open = everything.filter((t) => !gone(t));
  // (1) Late and urgent: the late ones first, urgent among them first.
  const late = (data?.overdue ?? []).filter((t) => !gone(t)).sort((a, b) => RANK[a.priority] - RANK[b.priority]);
  const urgent = open.filter((t) => t.priority === 'URGENT' && !t.overdue);
  // (2) Today by the clock: everything of today with a time, the next one marked; the untimed ones counted.
  const timeline = (data?.today ?? [])
    .filter((t) => !gone(t) && (t.scheduled_start || t.due_at))
    .map((t) => ({ t, at: Date.parse(t.scheduled_start ?? t.due_at!) }))
    .filter((x) => !Number.isNaN(x.at))
    .sort((a, b) => a.at - b.at);
  const untimed = (data?.today ?? []).filter((t) => !gone(t) && !(t.scheduled_start || t.due_at)).length;
  const nextIdx = timeline.findIndex((x) => x.at >= now - 5 * 60_000);
  const midnight = (() => {
    const d = new Date(now);
    d.setHours(24, 0, 0, 0);
    return d.getTime();
  })();
  // Free right now? Nothing timed is running, and the next timed item is at least half an hour away (or there is none).
  const freeTill = (() => {
    if (!data) return null;
    const spans = timeline.map(({ t, at }) => ({ start: at, end: t.scheduled_end ? Date.parse(t.scheduled_end) : at + 30 * 60_000 }));
    if (spans.some((w) => w.start <= now && now < w.end)) return null;
    const coming = spans.filter((w) => w.start > now).sort((a, b) => a.start - b.start)[0];
    if (coming && coming.start - now < 30 * 60_000) return null;
    return { until: coming ? new Date(coming.start).toISOString() : null };
  })();
  // (3) What is waiting for him: one pile, the latest first (the same rows the sheet shows). The held items count too.
  const pile = pileOf(engine.waiting, engine.held);
  const openPile = (g: AlertGroup | 'other' | null, item?: EngineItem) => {
    if (item && engine.waiting.some((w) => w.key === item.key)) engine.focus(item);
    engine.setAllGroup(g);
    engine.setAllVisible(true);
  };
  const latest = pile[0] ?? null;
  const setSpotlight = engine.setSpotlight;
  useEffect(() => {
    setSpotlight(latest);
  }, [setSpotlight, latest]);
  useEffect(() => () => setSpotlight(null), [setSpotlight]);
  // Free time analysed into named work (his ask): the server's suggestion when it is waiting (a yes places it), else
  // the same fit done here: late first, then due today without a time, then undated; urgent first.
  const served = pile.find((i) => i.question?.kind === 'place') ?? null;
  const plan: { title: string; minutes: number }[] = (() => {
    if (!data) return [];
    if (served?.question?.plan?.length) return served.question.plan.map((p) => ({ title: p.title, minutes: p.minutes }));
    if (!freeTill) return [];
    const end = freeTill.until ? Date.parse(freeTill.until) : midnight;
    const cands = [...data.overdue, ...data.today.filter((t) => !t.due_at || Date.parse(t.due_at) <= now), ...data.anytime]
      .filter((t) => USUAL[t.kind] !== undefined && !closed(t) && !(t.scheduled_start && Date.parse(t.scheduled_start) >= now))
      .map((t, i) => ({ t, i, group: t.overdue ? 0 : t.due_date ? 1 : 2 }))
      .sort((a, b) => a.group - b.group || RANK[a.t.priority] - RANK[b.t.priority] || a.i - b.i);
    const out: { title: string; minutes: number }[] = [];
    let cursor = now;
    for (const { t } of cands) {
      const minutes = Math.min(t.estimated_minutes || USUAL[t.kind] || 30, 120);
      if (cursor + minutes * 60_000 > end) continue;
      out.push({ title: t.title, minutes });
      cursor += minutes * 60_000;
    }
    return out;
  })();
  // (4) The team at a glance (MD): who holds how much, who is on leave; from the staff list, refreshed now and then.
  const [staff, setStaff] = useState<StaffOption[] | null>(null);
  useEffect(() => {
    if (!isMD) return undefined;
    let alive = true;
    const load = () => api<{ results: StaffOption[] }>('/staff/').then((r) => alive && setStaff(r.data.results)).catch(() => undefined);
    const kick = setTimeout(load, 400);
    const t = setInterval(load, 5 * 60_000);
    return () => {
      alive = false;
      clearTimeout(kick);
      clearInterval(t);
    };
  }, [isMD]);
  const away = (staff ?? []).filter((p) => p.on_leave);
  // A task he asked to open by voice ("pehla wala kholo"): its sheet comes up just as if he had tapped it.
  const voiceItem = conv.itemToOpen && data
    ? [...everything, ...(data.pa_tasks ?? []), ...(data.mg_tasks ?? []), ...(data.given_tasks ?? []), ...(data.team_tasks ?? []), ...(data.md_tasks ?? []), ...data.delegated]
        .find((t) => t.id === conv.itemToOpen) ?? null
    : null;

  const tick = () => Haptics.selectionAsync().catch(() => undefined); // a small tap he can feel
  // A tap on an item: JARVIS says it in one line and listens (his rule, 29 Nov 2026: "define it in short, then
  // listen; if I say mark it done or reschedule, do it on the spot"); a long press opens its sheet.
  const tapItem = (t: TaskItem) => {
    tick();
    conv.focusItem({ id: t.id, scope: t.scope, title: t.title }, describeItem(t));
  };
  const holdItem = (t: TaskItem) => {
    tick();
    setOpenTask(t);
  };
  // Free time today, as a window he can see: now until the next timed item (or the end of the office day) when he is
  // free now, else the first gap of half an hour or more between today's timed items.
  const OFFICE_END = 18;
  const freeWindow = (() => {
    if (!data) return null;
    const dayEnd = new Date(now);
    dayEnd.setHours(OFFICE_END, 0, 0, 0);
    const spans = timeline.map(({ t, at }) => ({ start: at, end: t.scheduled_end ? Date.parse(t.scheduled_end) : at + 30 * 60_000 }));
    if (freeTill) {
      const to = freeTill.until ? Date.parse(freeTill.until) : Math.max(dayEnd.getTime(), now + 30 * 60_000);
      return { from: now, to, nowFree: true };
    }
    let cursor = now;
    for (const w of spans.filter((x) => x.end > now).sort((a, b) => a.start - b.start)) {
      if (w.start - cursor >= 30 * 60_000) return { from: cursor, to: w.start, nowFree: false };
      cursor = Math.max(cursor, w.end);
    }
    return dayEnd.getTime() - cursor >= 30 * 60_000 && cursor > now ? { from: cursor, to: dayEnd.getTime(), nowFree: false } : null;
  })();
  const hoursWord = (ms: number) => {
    const m = Math.round(ms / 60_000);
    if (m < 60) return `${m} min`;
    const h = Math.floor(m / 60);
    const rest = m % 60;
    return rest >= 15 ? `${h} h ${rest} min` : `${h} h`;
  };
  const select = (key: string) => {
    setMenu(false);
    if (key === 'settings') router.push('/settings');
    else if (key === 'briefing') router.push('/briefing');
    else if (key === 'staff_panel') router.push('/staff');
    else if (key === 'company_panel') router.push('/panel');
    else if (key === 'held') engine.setHeldVisible(true);
    else if (key === 'messages') report('messages', 'Messages');
    else if (key === 'private') {
      // The personal list sits behind the fingerprint (when the lock is on).
      unlock('Personal list').then((ok) => ok && router.push({ pathname: '/lists/[section]', params: { section: key } })).catch(() => undefined);
    } else router.push({ pathname: '/lists/[section]', params: { section: key } });
  };
  // While JARVIS is up, the page behind goes soft (a real blur on Android 12 and later).
  const soft = conv.talkOpen && CAN_BLUR ? s.blurred : null;
  // The last thing he said and JARVIS's answer to it (an answer alone when JARVIS spoke first), for the strip above the bar.
  const lastExchange = (() => {
    const msgs = conv.messages.filter((m) => m.tone !== 'error');
    if (!msgs.length) return null;
    let i = msgs.length - 1;
    const jarvis = msgs[i].role === 'jarvis' ? msgs[i--].text : '';
    const user = i >= 0 && msgs[i].role === 'user' ? msgs[i].text : '';
    return user || jarvis ? { user, jarvis } : null;
  })();
  // A report opens right in front of him (the sheet shows it fitted to the screen), not somewhere down the page.
  const report = (kind: string, label: string) => {
    tick();
    conv.showView(kind, label);
    conv.openTalk();
  };
  const reports = isMD
    ? [
        { kind: 'today', label: "Today's plan", icon: 'today-outline' },
        { kind: 'week', label: 'This week', icon: 'bar-chart-outline' },
        { kind: 'performance', label: 'Team performance', icon: 'podium-outline' },
        { kind: 'people', label: 'My team', icon: 'people-outline' },
        { kind: 'done', label: 'Done', icon: 'checkmark-done-outline' },
        { kind: 'late', label: 'Late', icon: 'alert-circle-outline' },
        { kind: 'messages', label: 'Messages', icon: 'chatbubbles-outline' },
        { kind: 'pa', label: `With ${paName}`, icon: 'person-outline' },
      ]
    : [
        { kind: 'today', label: 'My day', icon: 'today-outline' },
        { kind: 'pa', label: 'My work', icon: 'list-outline' },
        { kind: 'busy', label: `When ${md} is busy`, icon: 'time-outline' },
        { kind: 'performance', label: 'Staff performance', icon: 'podium-outline' },
        { kind: 'people', label: 'Staff list', icon: 'people-outline' },
        { kind: 'done', label: 'Done', icon: 'checkmark-done-outline' },
        { kind: 'requests', label: `${md}'s answers`, icon: 'hand-left-outline' },
      ];

  // What waits for him, said as a count only (his rule: never the items unasked) when he holds the bell.
  const said = describeWaiting(pile, address, addressHi);

  // The sign at the top: what JARVIS will do right now, in plain words.
  const status = (() => {
    const wake = prefs.wakeWordEnabled ? wakeWordOf(prefs.wakeWord).phrase : '';
    switch (presence) {
      case 'meeting': return { dot: colors.info, icon: 'calendar-outline', text: 'In a meeting · silent', fg: colors.info, bg: colors.infoSoft };
      case 'quiet': return { dot: '', icon: 'moon-outline', text: `Quiet till ${hourWord(prefs.quietEndHour)}`, fg: colors.inkSoft, bg: colors.surfaceAlt };
      case 'facedown': return { dot: '', icon: 'phone-portrait-outline', text: 'Face down · silent', fg: colors.inkSoft, bg: colors.surfaceAlt };
      case 'away': return { dot: colors.faint, icon: '', text: 'Away · saving reminders', fg: colors.inkSoft, bg: colors.surface };
      default: return { dot: colors.success, icon: '', text: wake ? `Ready · say “${wake}”` : 'Ready', fg: colors.text, bg: colors.surface };
    }
  })();
  // Ready is only a green dot on his badge (his ask, 11 Dec 2026: "Ready — make it just a green dot"); a word shows
  // only when JARVIS will NOT speak (quiet, meeting, face down, away).
  const ready = presence === 'present' || presence === 'idle';

  // The NEXT thing today, as one big card: when it starts, what it is, and three buttons.
  const next = nextIdx >= 0 ? timeline[nextIdx] : null;
  const nextChip = next
    ? (() => {
        const mins = Math.round((next.at - now) / 60_000);
        if (mins <= 0) return 'Now';
        if (mins < 180) return `Next · in ${hoursWord(next.at - now)}`;
        return 'Next';
      })()
    : '';
  const rangeOf = (t: TaskItem) => {
    const start = t.scheduled_start ?? t.due_at;
    return t.scheduled_end ? `${timeOf(start)} – ${timeOf(t.scheduled_end)}` : timeOf(start);
  };
  const subOf = (t: TaskItem) =>
    [KIND_TAG[t.kind]?.word, t.assignee?.type === 'USER' || t.assignee?.type === 'STAFF' ? t.assignee.staff_name : '', t.section].filter(Boolean).join(' · ');
  // Done in one tap where it is plainly his to close (his own list, or a personal item); anything else opens its sheet,
  // where the right way (propose, ask TaskPanel…) is offered.
  const markDone = async (t: TaskItem) => {
    tick();
    const quick = t.scope === 'private' || (isMD && t.assignee?.type !== 'STAFF' && t.kind !== 'APPROVAL');
    if (!quick) {
      setOpenTask(t);
      return;
    }
    setDoneIds((ids) => [...ids, t.id]);
    const base = t.scope === 'private' ? `/private-tasks/${t.id}/` : `/shared-tasks/${t.id}/`;
    try {
      await api(`${base}complete/`, { method: 'POST', body: { expected_version: t.version } });
      reload(true);
    } catch {
      setDoneIds((ids) => ids.filter((id) => id !== t.id));
      setOpenTask(t);
    }
  };
  // Move: JARVIS asks when, in one line, and listens (the same as a tap on an item: one line, then listen).
  const moveItem = (t: TaskItem) => {
    tick();
    conv.focusItem({ id: t.id, scope: t.scope, title: t.title }, { en: `${t.title}: when should I move it to?`, hi: `${t.title} — कब पर रख दूँ?` });
  };

  // Two meetings or calls at the same time today or tomorrow: shown once, with "Fix it".
  const clash = (() => {
    if (!data) return null;
    const timed = [...data.today, ...data.upcoming]
      .filter((t) => !gone(t) && (t.kind === 'MEETING' || t.kind === 'CALL') && (t.scheduled_start || t.due_at))
      .map((t) => {
        const st = Date.parse(t.scheduled_start ?? t.due_at!);
        return { t, st, en: t.scheduled_end ? Date.parse(t.scheduled_end) : st + 30 * 60_000 };
      })
      .filter((x) => !Number.isNaN(x.st) && x.en > now && x.st < now + 2 * 86_400_000)
      .sort((a, b) => a.st - b.st);
    for (let i = 0; i < timed.length; i++) {
      const j = i + 1;
      if (j < timed.length && timed[j].st < timed[i].en) return { a: timed[i], b: timed[j] };
    }
    return null;
  })();
  const fixClash = () => {
    if (!clash) return;
    tick();
    const { a, b } = clash;
    const day = dayLabel(isoDate(new Date(b.st)));
    const dayHi = day === 'Today' ? 'आज' : day === 'Tomorrow' ? 'कल' : '';
    conv.focusItem(
      { id: b.t.id, scope: b.t.scope, title: b.t.title },
      {
        en: `${a.t.title} and ${b.t.title} are both at ${timeOf(new Date(b.st).toISOString())}. When should I move ${b.t.title}?`,
        hi: `${dayHi} ${timeLabelHi(hhmm(b.st))} दो मीटिंग हैं — ${a.t.title} और ${b.t.title}। ${b.t.title} कब रख दूँ?`.trim(),
      },
    );
  };

  // The rest of today, as short rows: late first (red), then urgent, then what comes after the NEXT one.
  const rows: { t: TaskItem; left: string; leftTone?: string; tag: { word: string; fg: string; bg: string } }[] = [
    ...late.slice(0, 3).map((t) => ({ t, left: 'Late', leftTone: colors.danger, tag: { word: t.due_date ? `Since ${dayLabel(t.due_date)}` : 'Late', fg: colors.danger, bg: colors.dangerSoft } })),
    ...urgent.filter((t) => t.id !== next?.t.id).slice(0, 2).map((t) => ({ t, left: timeOf(t.scheduled_start ?? t.due_at) || 'Today', leftTone: colors.danger, tag: { word: 'Urgent', fg: colors.danger, bg: colors.dangerSoft } })),
    ...timeline.filter((x, i) => i > nextIdx && nextIdx >= 0 && !(x.t.priority === 'URGENT')).slice(0, 4).map(({ t }) => ({ t, left: timeOf(t.scheduled_start ?? t.due_at), tag: KIND_TAG[t.kind] ?? KIND_TAG.TASK })),
  ];
  const leftToday = (data?.today ?? []).filter((t) => !gone(t)).length + late.length;
  const pending = data?.requests.filter((r) => r.state === 'PENDING').length ?? 0;
  const tiles = isMD
    ? [
        { n: pending, label: 'Need your OK', onPress: () => select('requests') },
        { n: data?.messages_unseen ?? 0, label: (data?.messages_unseen ?? 0) === 1 ? 'New message' : 'New messages', onPress: () => select('messages') },
        { n: staff ? staff.length - away.length : 0, label: 'Team at work', onPress: () => router.push('/staff') },
      ]
    : [
        { n: pending, label: `Waiting for ${md}`, onPress: () => select('requests') },
        { n: data?.messages_unseen ?? 0, label: (data?.messages_unseen ?? 0) === 1 ? 'New message' : 'New messages', onPress: () => select('messages') },
        { n: late.length, label: 'Late', onPress: () => select('late') },
      ];

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: colors.bg }} edges={['top']}>
      {/* The top: menu, the sign of what JARVIS will do now, and the bell with what waits. */}
      <Backdrop />
      <View style={[s.top, soft]}>
        <Pressable onPress={() => { tick(); setMenu(true); }} style={s.avatar} accessibilityLabel={ready ? `Open menu. ${status.text}` : 'Open menu'}>
          <Txt style={s.avatarText}>{initials(user.name || 'JA')}</Txt>
          {ready ? <View style={s.readyDot} /> : null}
        </Pressable>
        {ready ? (
          <View style={{ flex: 1 }} />
        ) : (
          <Pressable onPress={() => { tick(); setMenu(true); }} style={[s.pill, { backgroundColor: status.bg }]} accessibilityLabel={`${status.text}. Open menu to change`}>
            {status.icon ? <Icon name={status.icon} size={14} color={status.fg} /> : <View style={[s.dot, { backgroundColor: status.dot }]} />}
            <Txt variant="caption" numberOfLines={1} style={{ color: status.fg, fontWeight: '600', marginLeft: 7, fontSize: 12.5 }}>{status.text}</Txt>
          </Pressable>
        )}
        <View style={{ flexDirection: 'row', alignItems: 'center' }}>
          {walkie.enabled ? (
            <Pressable onPress={() => { tick(); router.push('/walkie'); }} style={[s.round, { marginRight: 8 }]} accessibilityLabel="Walkie-talkie">
              <Icon name={walkie.state === 'listening' ? 'volume-high' : 'radio-outline'} size={19} color={walkie.state === 'listening' ? colors.success : colors.ink} />
            </Pressable>
          ) : null}
          <Pressable
            onPress={() => { tick(); openPile(null, latest ?? undefined); }}
            onLongPress={() => { tick(); speakTwin(said.en, said.hi); }}
            delayLongPress={350}
            style={s.round}
            accessibilityLabel={pile.length ? `${pile.length} waiting for you` : 'Nothing waiting'}
          >
            <Icon name="notifications-outline" size={20} color={colors.ink} />
            {pile.length ? (
              <View style={s.bellCount}><Txt style={s.bellCountText}>{pile.length > 99 ? '99+' : pile.length}</Txt></View>
            ) : null}
          </Pressable>
        </View>
      </View>

      <ScrollView
        ref={pageRef}
        style={soft}
        contentContainerStyle={[s.body, { paddingBottom: BAR_HEIGHT + 40 }]}
        refreshControl={<RefreshControl refreshing={false} onRefresh={() => reload(true)} tintColor={colors.accent} />}
        showsVerticalScrollIndicator={false}
      >
        <Txt style={s.hello} numberOfLines={1}>{greeting()}, {address}</Txt>
        <Txt variant="small" style={{ marginTop: 2, color: colors.muted }} numberOfLines={1}>
          {[data?.date_label ?? '', data ? (leftToday ? `${leftToday} ${leftToday === 1 ? 'thing' : 'things'} left today` : 'All clear today') : ''].filter(Boolean).join(' · ')}
        </Txt>

        {!data ? (
          <View style={[s.card, { marginTop: 14 }]}>
            <Txt variant="body" style={{ color: colors.muted }}>{loadError ? 'Cannot reach the server. Pull down to try again.' : 'Loading your day…'}</Txt>
          </View>
        ) : null}

        {/* NEXT: the one thing coming up, big, with the three things he does with it. */}
        {data && next ? (
          <Pressable onPress={() => tapItem(next.t)} onLongPress={() => holdItem(next.t)} delayLongPress={300} style={[s.card, s.hero]} accessibilityLabel={`Next: ${next.t.title}`}>
            <View style={s.heroHead}>
              <View style={[s.chip, nextChip === 'Now' && { backgroundColor: colors.accent }]}>
                <Txt style={[s.chipText, nextChip === 'Now' && { color: colors.white }]}>{nextChip}</Txt>
              </View>
              <Txt variant="small" style={{ color: colors.muted }} numberOfLines={1}>{rangeOf(next.t)}</Txt>
            </View>
            <Txt style={s.heroTitle} numberOfLines={2}>{next.t.title}</Txt>
            {subOf(next.t) ? <Txt variant="small" style={{ color: colors.muted, marginTop: 2 }} numberOfLines={1}>{subOf(next.t)}</Txt> : null}
            <View style={s.heroActions}>
              <Pressable onPress={() => markDone(next.t)} style={({ pressed }) => [s.act, s.actPrimary, pressed && { opacity: 0.85 }]} accessibilityLabel="Mark done">
                <Icon name="checkmark" size={17} color={colors.onInk} />
                <Txt style={[s.actText, { color: colors.onInk }]}>Done</Txt>
              </Pressable>
              <Pressable onPress={() => moveItem(next.t)} style={({ pressed }) => [s.act, pressed && { opacity: 0.85 }]} accessibilityLabel="Move it">
                <Icon name="time-outline" size={17} color={colors.ink} />
                <Txt style={s.actText}>Move</Txt>
              </Pressable>
              <Pressable onPress={() => holdItem(next.t)} style={({ pressed }) => [s.act, pressed && { opacity: 0.85 }]} accessibilityLabel="Open it">
                <Icon name="open-outline" size={17} color={colors.ink} />
                <Txt style={s.actText}>Open</Txt>
              </Pressable>
            </View>
          </Pressable>
        ) : null}

        {/* A clash: two meetings at the same time, in amber, with Fix it. */}
        {clash ? (
          <View style={s.clash}>
            <Icon name="warning-outline" size={22} color={colors.warn} />
            <View style={{ flex: 1, marginHorizontal: 12 }}>
              <Txt variant="heading" style={{ fontSize: 14, color: colors.text }} numberOfLines={1}>
                Two at {timeOf(new Date(clash.b.st).toISOString())} {dayLabel(isoDate(new Date(clash.b.st))).toLowerCase()}
              </Txt>
              <Txt variant="caption" style={{ color: colors.inkSoft }} numberOfLines={1}>{clash.a.t.title} and {clash.b.t.title}</Txt>
            </View>
            <Pressable onPress={fixClash} style={({ pressed }) => [s.fix, pressed && { opacity: 0.85 }]} accessibilityLabel="Fix the clash">
              <Txt style={{ color: colors.white, fontFamily: fonts.semibold, fontSize: 13 }}>Fix it</Txt>
            </Pressable>
          </View>
        ) : null}

        {/* The rest of today: short rows, late first. */}
        {data ? (
          <View style={{ marginTop: 18 }}>
            <View style={s.sectionHead}>
              <Txt style={s.sectionTitle}>{next ? 'Later today' : 'Today'}</Txt>
              <Pressable onPress={() => { tick(); select('today'); }} hitSlop={10} accessibilityLabel="See all of today">
                <Txt variant="small" style={{ color: colors.accentDeep, fontWeight: '600' }}>See all</Txt>
              </Pressable>
            </View>
            {rows.length ? (
              <View style={s.list}>
                {rows.map(({ t, left, leftTone, tag }, i) => (
                  <Pressable
                    key={`${t.scope}-${t.id}`}
                    onPress={() => tapItem(t)}
                    onLongPress={() => holdItem(t)}
                    delayLongPress={300}
                    style={({ pressed }) => [s.row, i > 0 && s.rowLine, pressed && { backgroundColor: colors.surfaceAlt }]}
                  >
                    <Txt style={[s.rowTime, leftTone ? { color: leftTone } : null]} numberOfLines={1}>{left}</Txt>
                    <Txt variant="body" numberOfLines={1} style={{ flex: 1, fontSize: 15 }}>{t.title}</Txt>
                    <Tag {...tag} />
                  </Pressable>
                ))}
              </View>
            ) : (
              <View style={[s.list, { paddingVertical: 14, paddingHorizontal: 14 }]}>
                <Txt variant="body" style={{ color: colors.muted, fontSize: 15 }}>{next ? 'Nothing else with a time today.' : 'Nothing with a time today.'}</Txt>
              </View>
            )}
            {untimed ? (
              <Txt variant="caption" style={{ marginTop: 8, color: colors.muted }}>
                {untimed} {untimed === 1 ? 'task' : 'tasks'} without a time
              </Txt>
            ) : null}
          </View>
        ) : null}

        {/* Free time as a window he can see (his ask, 29 Nov 2026): when, how long, and what fits. */}
        {freeWindow ? (
          <View style={s.free}>
            <View style={s.freeHead}>
              <Icon name="sparkles-outline" size={15} color={colors.accentDeep} />
              <Txt variant="heading" style={{ color: colors.accentDeep, marginLeft: 6, flex: 1, fontSize: 15 }} numberOfLines={1}>
                {freeWindow.nowFree ? 'You are free now' : 'Free time later'} · {hoursWord(freeWindow.to - freeWindow.from)}
              </Txt>
            </View>
            <Txt variant="small" style={{ color: colors.accentDeep, marginTop: 2 }} numberOfLines={1}>
              {freeWindow.nowFree ? 'Now' : timeOf(new Date(freeWindow.from).toISOString())} – {timeOf(new Date(freeWindow.to).toISOString())}
              {plan.length ? ` · ${plan.length} ${plan.length === 1 ? 'thing fits' : 'things fit'}` : ''}
            </Txt>
            {plan.slice(0, 3).map((p, i) => (
              <View key={`${p.title}-${i}`} style={s.freeRow}>
                <View style={[s.dot, { backgroundColor: colors.accent, marginRight: 10 }]} />
                <Txt variant="body" numberOfLines={1} style={{ flex: 1, fontSize: 15 }}>{p.title}</Txt>
                <Txt variant="small" style={{ color: colors.inkSoft }}>{p.minutes} min</Txt>
              </View>
            ))}
            {served?.question && plan.length ? (
              <Pressable onPress={() => { tick(); engine.answerQuestion(served, served.question!, true).catch(() => undefined); }} style={[s.act, s.actPrimary, { alignSelf: 'flex-start', marginTop: 10, flex: 0, paddingHorizontal: 16 }]} accessibilityLabel="Put them in">
                <Icon name="calendar-outline" size={15} color={colors.onInk} />
                <Txt style={[s.actText, { color: colors.onInk }]}>Put them in</Txt>
              </Pressable>
            ) : null}
          </View>
        ) : null}

        {/* Three counts, one tap each. */}
        {data ? (
          <View style={s.tiles}>
            {tiles.map((tile) => (
              <Pressable key={tile.label} onPress={() => { tick(); tile.onPress(); }} style={({ pressed }) => [s.tile, pressed && { opacity: 0.85 }]} accessibilityLabel={`${tile.n} ${tile.label}`}>
                <Txt style={[s.tileNum, !tile.n && { color: colors.faint }]}>{tile.n}</Txt>
                <Txt variant="caption" style={{ color: colors.muted }} numberOfLines={1}>{tile.label}</Txt>
              </Pressable>
            ))}
          </View>
        ) : null}

        {data && loadError ? (
          <Pressable onPress={() => reload(true)} style={s.offline}>
            <Txt variant="small" style={{ color: colors.warn }}>Old data: the server cannot be reached. Tap to try again.</Txt>
          </Pressable>
        ) : null}

        {/* Reports */}
        <View style={[s.sectionHead, { marginTop: 20 }]}>
          <Txt style={s.sectionTitle}>Reports</Txt>
        </View>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ columnGap: 8, paddingRight: 18, paddingTop: 6, paddingBottom: 18 }} style={{ marginHorizontal: -18, paddingLeft: 18, marginTop: -6, marginBottom: -18 }}>
          {reports.map((r) => (
            <Pressable key={r.kind} onPress={() => report(r.kind, r.label)} style={({ pressed }) => [s.report, pressed && { opacity: 0.8 }]}>
              <Icon name={r.icon} size={16} color={colors.accentDeep} />
              <Txt variant="small" style={{ color: colors.text, marginLeft: 8, fontWeight: '500' }}>{r.label}</Txt>
            </Pressable>
          ))}
        </ScrollView>

        {/* Latest answer */}
        {conv.answers.length ? (
          <View onLayout={(e) => { answerY.current = e.nativeEvent.layout.y; }}>
            <View style={[s.sectionHead, { marginTop: 20 }]}>
              <Txt style={s.sectionTitle} numberOfLines={1}>{conv.answers[0].question}</Txt>
              <Pressable onPress={conv.clearAnswers} hitSlop={8}>
                <Txt variant="small" style={{ color: colors.muted }}>Clear</Txt>
              </Pressable>
            </View>
            <DataCard view={conv.answers[0].view} extraText={conv.answers[0].text} onRemove={() => conv.removeAnswer(conv.answers[0].id)} />
          </View>
        ) : null}
      </ScrollView>

      {/* The last exchange (his rule, 30 Nov 2026: what is said must be seen): his line and JARVIS's answer sit above
          the bar while the conversation is closed; a tap opens it. */}
      {!conv.talkOpen && lastExchange ? (
        <Pressable onPress={() => conv.openTalk('dock')} style={[s.exchange, { bottom: aboveBar + 6 }]} accessibilityLabel="Open the conversation">
          {lastExchange.user ? (
            <Txt variant="caption" numberOfLines={1} style={{ color: colors.muted }}>{lastExchange.user}</Txt>
          ) : null}
          {lastExchange.jarvis ? (
            <Txt variant="small" numberOfLines={2} style={{ color: colors.text, marginTop: 2 }}>{lastExchange.jarvis}</Txt>
          ) : null}
        </Pressable>
      ) : null}

      <BottomBar active="home" />

      <Drawer
        open={menu}
        onClose={() => setMenu(false)}
        title={isMD ? address : user.name}
        subtitle={[isMD ? 'Managing Director' : '', data?.date_label ?? ''].filter(Boolean).join(' · ')}
        badge={initials(user.name || 'JA')}
        items={items}
        onSelect={select}
        meetingMode={engine.presence.inMeeting}
        onMeetingMode={engine.setMeetingMode}
        presence={presenceLabel[presence].detail}
        meetingFromDiary={engine.presence.diaryMeeting && !engine.meetingMode}
        quietOn={prefs.quietHoursEnabled}
        quietHours={`${hourWord(prefs.quietStartHour)} – ${hourWord(prefs.quietEndHour)}`}
        onQuiet={(on) => updatePrefs({ quietHoursEnabled: on })}
      />
      <AssistantStage />
      {openTask ?? voiceItem ? (
        <TaskSheet item={openTask ?? voiceItem} onClose={() => { setOpenTask(null); conv.clearItemToOpen(); }} />
      ) : null}
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  top: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: 16, paddingTop: 4, paddingBottom: 2 },
  avatar: { width: 42, height: 42, borderRadius: 21, backgroundColor: colors.accentSoft, alignItems: 'center', justifyContent: 'center', borderWidth: 1, borderColor: glass.edge },
  avatarText: { color: colors.accentDeep, fontFamily: fonts.semibold, fontSize: 15 },
  readyDot: { position: 'absolute', right: -1, bottom: -1, width: 13, height: 13, borderRadius: 7, backgroundColor: colors.success, borderWidth: 2.5, borderColor: colors.bg },
  pill: { flexDirection: 'row', alignItems: 'center', flexShrink: 1, marginHorizontal: 10, borderWidth: 1, borderColor: glass.edge, borderRadius: 999, paddingHorizontal: 12, height: 32, boxShadow: glass.shadow },
  round: { width: 42, height: 42, borderRadius: 21, backgroundColor: glass.fillStrong, borderWidth: 1, borderColor: glass.edge, alignItems: 'center', justifyContent: 'center', boxShadow: glass.shadow },
  bellCount: { position: 'absolute', top: -3, right: -3, minWidth: 20, height: 20, borderRadius: 10, paddingHorizontal: 5, backgroundColor: colors.accent, alignItems: 'center', justifyContent: 'center', borderWidth: 2, borderColor: colors.bg },
  bellCountText: { color: colors.white, fontFamily: fonts.semibold, fontSize: 10, lineHeight: 13 },
  dot: { width: 8, height: 8, borderRadius: 4 },
  body: { paddingHorizontal: 18, paddingTop: 8 },
  blurred: { filter: [{ blur: 14 }] },
  hello: { fontFamily: fonts.semibold, fontSize: 22, lineHeight: 29, color: colors.ink, letterSpacing: -0.3 },
  // Glass cards (his ask, 11 Dec 2026: "a little glassmorphism, modern card design"): a see-through white over the
  // soft colour wash, a bright edge, and a wide faint shadow instead of a hard one.
  card: { backgroundColor: glass.fill, borderRadius: 22, borderWidth: 1, borderColor: glass.edge, padding: 16, boxShadow: glass.shadow },
  hero: { marginTop: 14 },
  heroHead: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  chip: { backgroundColor: colors.accentSoft, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 4, marginRight: 10 },
  chipText: { color: colors.accentDeep, fontFamily: fonts.semibold, fontSize: 12 },
  heroTitle: { fontFamily: fonts.semibold, fontSize: 20, lineHeight: 27, color: colors.ink, marginTop: 12 },
  heroActions: { flexDirection: 'row', columnGap: 8, marginTop: 16 },
  act: { flex: 1, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', minHeight: 44, borderRadius: 14, borderWidth: 1, borderColor: colors.line, backgroundColor: glass.fillStrong },
  actPrimary: { backgroundColor: colors.ink, borderColor: colors.ink },
  actText: { marginLeft: 6, fontFamily: fonts.semibold, fontSize: 14, color: colors.ink },
  clash: { marginTop: 12, flexDirection: 'row', alignItems: 'center', backgroundColor: colors.warnSoft, borderRadius: 16, paddingVertical: 12, paddingHorizontal: 14 },
  fix: { backgroundColor: colors.warn, borderRadius: 10, minHeight: 38, paddingHorizontal: 14, alignItems: 'center', justifyContent: 'center' },
  sectionHead: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 },
  sectionTitle: { fontFamily: fonts.semibold, fontSize: 16, color: colors.ink, flexShrink: 1 },
  list: { backgroundColor: glass.fill, borderRadius: 20, borderWidth: 1, borderColor: glass.edge, overflow: 'hidden', boxShadow: glass.shadow },
  row: { flexDirection: 'row', alignItems: 'center', minHeight: 54, paddingHorizontal: 14 },
  rowLine: { borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: colors.line },
  rowTime: { width: 70, fontSize: 13, fontFamily: fonts.semibold, color: colors.ink, fontVariant: ['tabular-nums'] },
  tag: { marginLeft: 10, borderRadius: 8, paddingHorizontal: 8, paddingVertical: 3, maxWidth: 110 },
  tagText: { fontFamily: fonts.semibold, fontSize: 11 },
  free: { marginTop: 12, paddingVertical: 12, paddingHorizontal: 14, borderRadius: 20, backgroundColor: colors.accentSoft, borderWidth: 1, borderColor: glass.edge },
  freeHead: { flexDirection: 'row', alignItems: 'center' },
  freeRow: { flexDirection: 'row', alignItems: 'center', minHeight: 36 },
  tiles: { flexDirection: 'row', columnGap: 8, marginTop: 14 },
  tile: { flex: 1, minHeight: 64, borderRadius: 18, borderWidth: 1, borderColor: glass.edge, backgroundColor: glass.fill, justifyContent: 'center', paddingHorizontal: 12, boxShadow: glass.shadow },
  tileNum: { fontFamily: fonts.semibold, fontSize: 20, lineHeight: 26, color: colors.ink, fontVariant: ['tabular-nums'] },
  offline: { marginTop: 12, paddingVertical: 8, paddingHorizontal: 12, borderRadius: 10, backgroundColor: colors.warnSoft },
  report: { flexDirection: 'row', alignItems: 'center', backgroundColor: glass.fill, borderWidth: 1, borderColor: glass.edge, borderRadius: 999, paddingVertical: 10, paddingHorizontal: 16, boxShadow: '0px 4px 12px rgba(15,23,42,0.06)' },
  exchange: { position: 'absolute', left: 12, right: 12, backgroundColor: glass.fillStrong, borderRadius: radius.lg, borderWidth: 1, borderColor: glass.edge, paddingVertical: 8, paddingHorizontal: 14, boxShadow: glass.shadowLift },
});
