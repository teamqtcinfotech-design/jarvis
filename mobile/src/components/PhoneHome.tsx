/**
 * Phone: the home is a glance (the brief of 29 Nov 2026). Four cards in a fixed order, each answering "what needs me
 * now?" before anything else: (1) late and urgent, (2) today's timeline, (3) what is waiting for him (a count and
 * "Batao", never the items), (4) the team at a glance. Below the fold: the reports and the latest answer. The orb sits
 * in the middle of the bottom bar and opens the talk layer; the side menu (avatar) holds everything else.
 */
import * as Haptics from 'expo-haptics';
import { useRouter } from 'expo-router';
import React, { useEffect, useRef, useState } from 'react';
import { Pressable, RefreshControl, ScrollView, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { type AlertGroup, describeWaiting, type EngineItem, GROUP_ORDER, GROUP_WORDS, groupOf, pileOf, useAlertEngine } from '@/lib/alertEngine';
import { api } from '@/lib/api';
import { unlock } from '@/lib/appLock';
import { useConversation } from '@/lib/conversation';
import { describeItem } from '@/lib/describe';
import { dayLabel, greeting, relativeAgo, timeOf } from '@/lib/format';
import { twin } from '@/lib/lang';
import { addressHiOf, addressOf, mdWord } from '@/lib/names';
import { presenceLabel } from '@/lib/presence';
import { say } from '@/lib/speech';
import { initials } from '@/lib/staff';
import { colors, fonts, kindIcon, radius, shadow } from '@/lib/theme';
import type { Kind, Priority, SessionUser, StaffOption, TaskItem } from '@/lib/types';
import { useDashboard } from '@/lib/useDashboard';
import { useWalkie } from '@/lib/walkie';

import { AssistantStage, CAN_BLUR } from './AssistantStage';
import { BAR_HEIGHT, BottomBar } from './BottomBar';
import { DataCard } from './DataCard';
import { Drawer } from './Drawer';
import { navItems } from './nav';
import { TaskSheet } from './TaskSheet';
import { Icon, IconButton, Txt } from './ui';

const DOT: Record<string, string> = { present: colors.success, away: colors.faint, facedown: colors.inkSoft, meeting: colors.gold, quiet: colors.inkSoft };
/** Work that can be fitted into free time (never a meeting or a call) and its usual minutes when none is estimated. */
const USUAL: Partial<Record<Kind, number>> = { TASK: 30, PAYMENT: 10, FOLLOW_UP: 15 };
const RANK: Record<Priority, number> = { URGENT: 0, HIGH: 1, NORMAL: 2, LOW: 3 };
const closed = (t: TaskItem) => t.status === 'COMPLETED' || t.status === 'CANCELLED';

/** One glance card: a quiet label, the body, and "Sab dekho" to its list. */
function Glance({ label, dot, icon, right, more, onMore, children }: {
  label: string; dot?: string; icon?: string; right?: React.ReactNode; more?: string; onMore?: () => void; children: React.ReactNode;
}) {
  return (
    <View style={s.card}>
      <View style={s.cardHead}>
        {dot ? <View style={[s.dot, { backgroundColor: dot, marginRight: 8 }]} /> : icon ? <Icon name={icon} size={16} color={colors.accent} /> : null}
        <Txt variant="label" style={{ marginLeft: dot ? 0 : icon ? 8 : 0, flex: 1 }}>{label}</Txt>
        {right}
      </View>
      {children}
      {onMore ? (
        <Pressable onPress={onMore} hitSlop={8} style={s.more} accessibilityLabel={more ?? 'See all'}>
          <Txt variant="small" style={{ color: colors.accent, fontWeight: '600' }}>{more ?? 'See all'}</Txt>
          <Icon name="chevron-forward" size={14} color={colors.accent} />
        </Pressable>
      ) : null}
    </View>
  );
}

export function PhoneHome({ user }: { user: SessionUser }) {
  const router = useRouter();
  const conv = useConversation();
  const engine = useAlertEngine();
  const walkie = useWalkie();
  const { data, reload, error: loadError } = useDashboard();
  const [menu, setMenu] = useState(false);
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
  const everything = data ? [...data.overdue, ...data.today, ...data.upcoming, ...data.anytime] : [];
  const open = everything.filter((t) => !closed(t));
  // (1) Late and urgent: the late ones first, urgent among them first.
  const late = (data?.overdue ?? []).filter((t) => !closed(t)).sort((a, b) => RANK[a.priority] - RANK[b.priority]);
  const urgent = open.filter((t) => t.priority === 'URGENT' && !t.overdue);
  // (2) Today by the clock: everything of today with a time, the next one marked; the untimed ones counted.
  const timeline = (data?.today ?? [])
    .filter((t) => !closed(t) && (t.scheduled_start || t.due_at))
    .map((t) => ({ t, at: Date.parse(t.scheduled_start ?? t.due_at!) }))
    .filter((x) => !Number.isNaN(x.at))
    .sort((a, b) => a.at - b.at);
  const untimed = (data?.today ?? []).filter((t) => !closed(t) && !(t.scheduled_start || t.due_at)).length;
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
  const busiest = (staff ?? []).filter((p) => (p.open_tasks ?? 0) > 0).sort((a, b) => (b.open_tasks ?? 0) - (a.open_tasks ?? 0)).slice(0, 3);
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

  // The waiting pile, counted by kind in plain words (never a title), for the card and its speaker icon.
  const counts: string[] = (() => {
    const byId = new Map<string, TaskItem>();
    for (const t of everything) byId.set(t.id, t);
    const startOf = (it: EngineItem): number | null => {
      const t = it.ref?.id ? byId.get(it.ref.id) : undefined;
      const iso = t?.scheduled_start ?? t?.due_at ?? (t?.due_date ? `${t.due_date}T23:59:59` : null);
      const ms = iso ? Date.parse(iso) : NaN;
      return Number.isNaN(ms) ? null : ms;
    };
    const piles = new Map<AlertGroup, EngineItem[]>();
    for (const it of pile) piles.set(groupOf(it), [...(piles.get(groupOf(it)) ?? []), it]);
    const out: string[] = [];
    for (const g of GROUP_ORDER) {
      const list = piles.get(g) ?? [];
      const n = list.length;
      if (!n) continue;
      if (g === 'meeting') {
        const known = list.map(startOf).filter((ms): ms is number => ms !== null);
        const passed = known.filter((ms) => ms < now).length;
        out.push(`${n} meeting ${n === 1 ? 'reminder' : 'reminders'}${known.length ? ` (${passed} passed, ${known.length - passed} upcoming)` : ''}`);
        continue;
      }
      if (g === 'task') {
        const reminders = list.filter((it) => it.source === 'reminder').length;
        const fresh = n - reminders;
        if (reminders) out.push(`${reminders} task ${reminders === 1 ? 'reminder' : 'reminders'}`);
        if (fresh) out.push(`${fresh} ${fresh === 1 ? 'naya task' : 'naye task'}`);
        continue;
      }
      const w = GROUP_WORDS[g];
      out.push(`${n} ${n === 1 ? w.en[0] : w.en[1]}`);
    }
    return out;
  })();
  const said = describeWaiting(pile, address, addressHi);

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: colors.bg }} edges={['top']}>
      <View style={[s.top, soft]}>
        <Pressable onPress={() => { tick(); setMenu(true); }} style={s.avatar} accessibilityLabel="Menu">
          <Txt style={s.avatarText}>{initials(user.name || 'JA')}</Txt>
          {pile.length ? <View style={s.badge} /> : null}
        </Pressable>
        <View style={s.pill}>
          <View style={[s.dot, { backgroundColor: DOT[presence] }]} />
          <Txt variant="caption" style={{ color: colors.inkSoft, fontWeight: '500' }}>{presenceLabel[presence].title}</Txt>
        </View>
        {walkie.enabled ? (
          <IconButton icon={walkie.state === 'listening' ? 'volume-high' : 'radio-outline'} label="Walkie-talkie" color={walkie.state === 'listening' ? colors.success : colors.inkSoft}
            onPress={() => { tick(); router.push('/walkie'); }} />
        ) : <View style={{ width: 44 }} />}
      </View>

      <ScrollView
        ref={pageRef}
        style={soft}
        contentContainerStyle={[s.body, { paddingBottom: BAR_HEIGHT + 40 }]}
        refreshControl={<RefreshControl refreshing={false} onRefresh={() => reload(true)} tintColor={colors.accent} />}
        showsVerticalScrollIndicator={false}
      >
        <Txt variant="small" style={{ color: colors.muted, fontWeight: '500' }}>{greeting()},</Txt>
        <Txt variant="display">{address}</Txt>
        <Txt variant="caption" style={{ marginTop: 2 }}>{data?.date_label ?? ''}</Txt>

        {/* (1) Late and urgent: the one thing that needs him first. Red only here. */}
        <Glance label="Late · urgent" dot={late.length || urgent.length ? colors.danger : colors.faint} onMore={late.length || urgent.length ? () => { tick(); select(late.length ? 'late' : 'today'); } : undefined}>
          {!data ? (
            <Txt variant="small" style={{ marginTop: 8 }}>{loadError ? 'Cannot reach the server. Pull down to try again.' : 'Loading your day…'}</Txt>
          ) : late.length || urgent.length ? (
            <>
              <View style={s.numbers}>
                <Txt variant="number" style={{ color: late.length ? colors.danger : colors.faint }}>{late.length}</Txt>
                <Txt variant="small" style={s.numWord}>late</Txt>
                <Txt style={s.numDot}>·</Txt>
                <Txt variant="number" style={{ color: urgent.length ? colors.danger : colors.faint }}>{urgent.length}</Txt>
                <Txt variant="small" style={s.numWord}>urgent</Txt>
              </View>
              {[...late, ...urgent].slice(0, 2).map((t) => (
                <Pressable key={`${t.scope}-${t.id}`} onPress={() => tapItem(t)} onLongPress={() => holdItem(t)} delayLongPress={300} style={s.line}>
                  <View style={[s.dot, { backgroundColor: colors.danger, marginRight: 10 }]} />
                  <Txt variant="heading" numberOfLines={1} style={{ flex: 1 }}>{t.title}</Txt>
                  <Txt variant="small" numberOfLines={1} style={s.when}>{t.overdue ? (t.due_date ? dayLabel(t.due_date) : t.due_label) : 'urgent'}</Txt>
                </Pressable>
              ))}
            </>
          ) : (
            <Txt variant="body" style={{ marginTop: 8, color: colors.muted }}>Nothing late today.</Txt>
          )}
        </Glance>

        {/* (2) Today by the clock: time, what, who; the next one marked; the past ones quiet. */}
        <Glance label="Today" icon="time-outline" onMore={data ? () => { tick(); select('today'); } : undefined}
          right={data && timeline.length ? (
            <Pressable onPress={() => { const n = timeline[Math.max(0, nextIdx)]; if (n) tapItem(n.t); }} hitSlop={10} style={s.speak} accessibilityLabel="Say the next one">
              <Icon name="volume-high-outline" size={15} color={colors.accent} />
            </Pressable>
          ) : null}
        >
          {data && timeline.length ? (
            <>
              {timeline.slice(0, 5).map(({ t }, i) => {
                const past = nextIdx === -1 || i < nextIdx;
                const isNext = i === nextIdx;
                return (
                  <Pressable key={`${t.scope}-${t.id}`} onPress={() => tapItem(t)} onLongPress={() => holdItem(t)} delayLongPress={300} style={s.line}>
                    <Txt style={[s.time, past && { color: colors.faint }, isNext && { color: colors.accent }]}>{timeOf(t.scheduled_start ?? t.due_at)}</Txt>
                    <View style={[s.dot, { backgroundColor: isNext ? colors.accent : past ? colors.line : colors.faint, marginRight: 10 }]} />
                    <Txt variant={isNext ? 'heading' : 'body'} numberOfLines={1} style={[{ flex: 1 }, past && { color: colors.faint }]}>{t.title}</Txt>
                    <Icon name={kindIcon[t.kind] ?? 'ellipse-outline'} size={15} color={past ? colors.faint : colors.muted} />
                  </Pressable>
                );
              })}
              {timeline.length > 5 || untimed ? (
                <Txt variant="caption" style={{ marginTop: 8 }}>
                  {[timeline.length > 5 ? `+${timeline.length - 5} more with a time` : '', untimed ? `${untimed} ${untimed === 1 ? 'task' : 'tasks'} without a time` : ''].filter(Boolean).join(' · ')}
                </Txt>
              ) : null}
            </>
          ) : data ? (
            <Txt variant="body" style={{ marginTop: 8, color: colors.muted }}>{untimed ? `Nothing timed today · ${untimed} ${untimed === 1 ? 'task' : 'tasks'} without a time` : 'Nothing timed today.'}</Txt>
          ) : null}
          {/* Free time as a window he can see (his ask, 29 Nov 2026: "main free hoon is time, aur app keh raha hai main
              ye kar sakta hoon"): when, how long, and the work that fits, each a row. */}
          {freeWindow ? (
            <View style={s.free}>
              <View style={s.freeHead}>
                <Icon name="sparkles-outline" size={15} color={colors.accentDeep} />
                <Txt variant="heading" style={{ color: colors.accentDeep, marginLeft: 6, flex: 1 }} numberOfLines={1}>
                  {freeWindow.nowFree ? 'You are free now' : 'You will be free'}
                </Txt>
              </View>
              <Txt variant="body" style={{ color: colors.accentDeep, marginTop: 2 }} numberOfLines={1}>
                {freeWindow.nowFree ? 'Now' : timeOf(new Date(freeWindow.from).toISOString())} – {timeOf(new Date(freeWindow.to).toISOString())} · {hoursWord(freeWindow.to - freeWindow.from)}
              </Txt>
              {plan.length ? (
                <>
                  <Txt variant="caption" style={{ marginTop: 6, color: colors.accentDeep }}>What fits in this time:</Txt>
                  {plan.slice(0, 3).map((p, i) => (
                    <View key={`${p.title}-${i}`} style={s.freeRow}>
                      <View style={[s.dot, { backgroundColor: colors.accent, marginRight: 10 }]} />
                      <Txt variant="body" numberOfLines={1} style={{ flex: 1 }}>{p.title}</Txt>
                      <Txt variant="small" style={{ color: colors.inkSoft }}>{p.minutes} min</Txt>
                    </View>
                  ))}
                  {served?.question ? (
                    <Pressable onPress={() => { tick(); engine.answerQuestion(served, served.question!, true).catch(() => undefined); }} style={[s.btn, s.btnPrimary, { alignSelf: 'flex-start', marginTop: 10 }]} accessibilityLabel="Put them in">
                      <Icon name="calendar-outline" size={15} color={colors.onInk} />
                      <Txt variant="small" style={[s.btnText, { color: colors.onInk }]}>Put them in</Txt>
                    </Pressable>
                  ) : null}
                </>
              ) : (
                <Txt variant="caption" style={{ marginTop: 6, color: colors.accentDeep }}>Nothing late or undated fits here.</Txt>
              )}
            </View>
          ) : null}
        </Glance>

        {/* (3) Waiting for him: the count by kind and "Batao"; never the items themselves (his rule). Amber only here. */}
        <Glance label="For you" dot={pile.length ? colors.warn : colors.faint}
          right={pile.length ? (
            <Pressable onPress={() => { tick(); speakTwin(said.en, said.hi); }} hitSlop={10} style={s.speak} accessibilityLabel="Say it">
              <Icon name="volume-high-outline" size={15} color={colors.accent} />
            </Pressable>
          ) : null}
        >
          {pile.length ? (
            <>
              <Txt variant="title" numberOfLines={3} style={{ marginTop: 8 }}>{counts.join(' · ')}</Txt>
              {latest ? (
                <Txt variant="small" numberOfLines={1} style={{ color: colors.inkSoft, marginTop: 4 }}>
                  Latest {relativeAgo(latest.fireAt)} · {latest.concealed ? 'private reminder' : latest.title}
                </Txt>
              ) : null}
              <View style={s.actions}>
                <Pressable onPress={() => { tick(); engine.readItems(pile); }} style={[s.btn, s.btnPrimary]} accessibilityLabel="Tell me">
                  <Icon name="volume-high" size={15} color={colors.onInk} />
                  <Txt variant="small" style={[s.btnText, { color: colors.onInk }]}>Tell me</Txt>
                </Pressable>
                <Pressable onPress={() => { tick(); openPile(null, latest ?? undefined); }} style={s.btn} accessibilityLabel="See">
                  <Icon name="list-outline" size={15} color={colors.ink} />
                  <Txt variant="small" style={[s.btnText, { color: colors.ink }]}>See</Txt>
                </Pressable>
              </View>
            </>
          ) : (
            <Txt variant="body" style={{ marginTop: 8, color: colors.muted }}>Nothing new.</Txt>
          )}
        </Glance>

        {/* (4) The team at a glance (MD): who holds how much, who is away. */}
        {isMD ? (
          <Glance label="Team" icon="people-outline" onMore={() => { tick(); router.push('/staff'); }}>
            {staff ? (
              <>
                <View style={s.numbers}>
                  <Txt variant="number">{staff.length}</Txt>
                  <Txt variant="small" style={s.numWord}>people</Txt>
                  <Txt style={s.numDot}>·</Txt>
                  <Txt variant="number" style={{ color: away.length ? colors.warn : colors.faint }}>{away.length}</Txt>
                  <Txt variant="small" style={s.numWord}>on leave</Txt>
                </View>
                {busiest.map((p) => (
                  <Pressable key={p.id} onPress={() => { tick(); router.push({ pathname: '/staff/[id]', params: { id: String(p.id) } }); }} style={s.line}>
                    <View style={s.mini}><Txt style={s.miniText}>{initials(p.name)}</Txt></View>
                    <Txt variant="body" numberOfLines={1} style={{ flex: 1 }}>{p.name}</Txt>
                    <Txt variant="small" style={s.when}>{p.open_tasks} {p.open_tasks === 1 ? 'task' : 'tasks'}</Txt>
                  </Pressable>
                ))}
                {away.length ? <Txt variant="caption" numberOfLines={1} style={{ marginTop: 6 }}>On leave: {away.map((p) => p.name).join(', ')}</Txt> : null}
              </>
            ) : (
              <Txt variant="small" style={{ marginTop: 8 }}>Loading the staff list…</Txt>
            )}
          </Glance>
        ) : null}

        {data && loadError ? (
          <Pressable onPress={() => reload(true)} style={s.offline}>
            <Txt variant="small" style={{ color: colors.warn }}>Old data: the server cannot be reached. Tap to try again.</Txt>
          </Pressable>
        ) : null}

        {/* Reports (below the fold) */}
        <View style={s.sectionHead}>
          <Txt variant="label">Reports</Txt>
          <Txt variant="caption">Tap karke kholo</Txt>
        </View>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ columnGap: 8, paddingRight: 20 }} style={{ marginHorizontal: -20, paddingLeft: 20 }}>
          {reports.map((r) => (
            <Pressable key={r.kind} onPress={() => report(r.kind, r.label)} style={({ pressed }) => [s.report, pressed && { opacity: 0.8 }]}>
              <Icon name={r.icon} size={16} color={colors.accent} />
              <Txt variant="small" style={{ color: colors.text, marginLeft: 8, fontWeight: '500' }}>{r.label}</Txt>
            </Pressable>
          ))}
        </ScrollView>

        {/* Latest answer */}
        {conv.answers.length ? (
          <View onLayout={(e) => { answerY.current = e.nativeEvent.layout.y; }}>
            <View style={s.sectionHead}>
              <Txt variant="label">{conv.answers[0].question}</Txt>
              <Pressable onPress={conv.clearAnswers} hitSlop={8}>
                <Txt variant="caption" style={{ color: colors.muted }}>Clear</Txt>
              </Pressable>
            </View>
            <DataCard view={conv.answers[0].view} extraText={conv.answers[0].text} onRemove={() => conv.removeAnswer(conv.answers[0].id)} />
          </View>
        ) : null}
      </ScrollView>

      {/* The last exchange (his rule, 30 Nov 2026: what is said must be seen): his line and JARVIS's answer sit above
          the bar while the conversation is closed; a tap opens it. */}
      {!conv.talkOpen && lastExchange ? (
        <Pressable onPress={() => conv.openTalk('dock')} style={[s.exchange, { bottom: BAR_HEIGHT + 6 }]} accessibilityLabel="Open the conversation">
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
        title={isMD ? 'Managing Director' : user.name}
        subtitle={data?.date_label ?? ''}
        items={items}
        onSelect={select}
        meetingMode={engine.presence.inMeeting}
        onMeetingMode={engine.setMeetingMode}
        presence={presenceLabel[presence].detail}
        meetingFromDiary={engine.presence.diaryMeeting && !engine.meetingMode}
      />
      <AssistantStage />
      {openTask ?? voiceItem ? (
        <TaskSheet item={openTask ?? voiceItem} onClose={() => { setOpenTask(null); conv.clearItemToOpen(); }} />
      ) : null}
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  top: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: 12, paddingTop: 4 },
  avatar: { width: 40, height: 40, borderRadius: 20, backgroundColor: colors.accentSoft, alignItems: 'center', justifyContent: 'center' },
  avatarText: { color: colors.accentDeep, fontFamily: fonts.semibold, fontSize: 14 },
  badge: { position: 'absolute', top: 1, right: 1, width: 9, height: 9, borderRadius: 5, backgroundColor: colors.warn, borderWidth: 1.5, borderColor: colors.bg },
  pill: { flexDirection: 'row', alignItems: 'center', backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, borderRadius: 999, paddingHorizontal: 12, paddingVertical: 6 },
  dot: { width: 8, height: 8, borderRadius: 4 },
  body: { paddingHorizontal: 20, paddingTop: 8 },
  blurred: { filter: [{ blur: 14 }] },
  card: { marginTop: 14, backgroundColor: colors.surface, borderRadius: radius.lg, borderWidth: StyleSheet.hairlineWidth, borderColor: colors.line, padding: 16, ...shadow },
  cardHead: { flexDirection: 'row', alignItems: 'center', minHeight: 28 },
  speak: { width: 28, height: 28, borderRadius: 14, backgroundColor: colors.accentSoft, alignItems: 'center', justifyContent: 'center' },
  more: { flexDirection: 'row', alignItems: 'center', alignSelf: 'flex-end', marginTop: 10, minHeight: 32 },
  numbers: { flexDirection: 'row', alignItems: 'baseline', marginTop: 8 },
  numWord: { marginLeft: 6, color: colors.inkSoft },
  numDot: { color: colors.faint, marginHorizontal: 10, fontSize: 18 },
  line: { flexDirection: 'row', alignItems: 'center', minHeight: 44, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: colors.line },
  time: { width: 66, fontSize: 14, fontFamily: fonts.semibold, color: colors.inkSoft, fontVariant: ['tabular-nums'] },
  when: { marginLeft: 10, maxWidth: 110, textAlign: 'right', color: colors.inkSoft },
  free: { marginTop: 12, paddingVertical: 10, paddingHorizontal: 12, borderRadius: radius.md, backgroundColor: colors.accentSoft },
  freeHead: { flexDirection: 'row', alignItems: 'center' },
  freeRow: { flexDirection: 'row', alignItems: 'center', minHeight: 36 },
  actions: { flexDirection: 'row', marginTop: 12, columnGap: 8 },
  btn: { flexDirection: 'row', alignItems: 'center', minHeight: 44, paddingHorizontal: 16, borderRadius: 999, borderWidth: 1, borderColor: colors.line, backgroundColor: colors.surface },
  btnPrimary: { backgroundColor: colors.ink, borderColor: colors.ink },
  btnText: { marginLeft: 6, fontWeight: '600' },
  mini: { width: 30, height: 30, borderRadius: 15, backgroundColor: colors.accentSoft, alignItems: 'center', justifyContent: 'center', marginRight: 10 },
  miniText: { color: colors.accentDeep, fontFamily: fonts.semibold, fontSize: 12 },
  offline: { marginTop: 12, paddingVertical: 8, paddingHorizontal: 12, borderRadius: 10, backgroundColor: colors.warnSoft },
  sectionHead: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginTop: 24, marginBottom: 10 },
  report: { flexDirection: 'row', alignItems: 'center', backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, borderRadius: 999, paddingVertical: 11, paddingHorizontal: 16 },
  exchange: { position: 'absolute', left: 12, right: 12, backgroundColor: colors.surface, borderRadius: radius.lg, borderWidth: StyleSheet.hairlineWidth, borderColor: colors.line, paddingVertical: 8, paddingHorizontal: 14, ...shadow },
});
