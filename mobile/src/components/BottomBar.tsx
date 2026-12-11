/**
 * The bottom bar (the brief of 29 Nov 2026): four tabs in plain words — Aaj, Kaam, Mera staff, Reports — and the orb
 * in the middle, on every main screen. A tab is one tap; the orb is talk (it never greets on a tap). The bar and the
 * orb stay in the lower part of the screen, within one thumb's reach.
 */
import * as Haptics from 'expo-haptics';
import { type Href, useRouter } from 'expo-router';
import React from 'react';
import { Pressable, StyleSheet, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { useConversation } from '@/lib/conversation';
import { useSession } from '@/lib/session';
import { colors, fonts, glass } from '@/lib/theme';

import { Orb } from './Orb';
import { Icon, Txt } from './ui';

export type TabKey = 'home' | 'lists' | 'staff' | 'panel';
/** The floating bar (11 Dec 2026, his ask: "the navbar is too old fashion … modern"): a frosted pill that floats a
 *  little above the bottom edge, the orb rising out of its middle. BAR_HEIGHT is the room it takes (pill + gap). */
const PILL = 62;
export const BAR_HEIGHT = PILL + 10;
const ORB = 58;

/** From the screen's bottom edge to just above the bar's rising orb: where something floating over the page (the
 *  last exchange) must sit so the bar never covers it. The phone's own button strip (insets.bottom) is included. */
export function useAboveBar(): number {
  const insets = useSafeAreaInsets();
  return BAR_HEIGHT + insets.bottom + 8 + ORB / 2 - 4;
}

interface Tab {
  key: TabKey;
  label: string;
  icon: string;
  on: string;
  href: Href;
}

export function BottomBar({ active }: { active: TabKey }) {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const { user } = useSession();
  const conv = useConversation();
  const isMD = user?.role === 'MD';
  const tabs: Tab[] = [
    { key: 'home', label: 'Today', icon: 'home-outline', on: 'home', href: '/' },
    { key: 'lists', label: 'Tasks', icon: 'checkbox-outline', on: 'checkbox', href: { pathname: '/lists/[section]', params: { section: 'today' } } },
    { key: 'staff', label: 'People', icon: 'people-outline', on: 'people', href: '/staff' },
    isMD
      ? { key: 'panel', label: 'Reports', icon: 'bar-chart-outline', on: 'bar-chart', href: '/panel' }
      : { key: 'panel', label: 'Updates', icon: 'newspaper-outline', on: 'newspaper', href: { pathname: '/lists/[section]', params: { section: 'updates' } } },
  ];
  const tick = () => Haptics.selectionAsync().catch(() => undefined);
  const go = (t: Tab) => {
    if (t.key === active) return;
    tick();
    router.replace(t.href);
  };
  // A tap on the orb listens AND shows the conversation, docked (his rule, 30 Nov 2026: "when I tap the orb the
  // communication must be seen"); an item tap elsewhere still speaks and listens in place.
  const talk = () => {
    tick();
    if (active !== 'home') router.replace('/');
    conv.openTalk('dock');
    conv.micPress();
  };
  const chat = () => {
    tick();
    if (active !== 'home') router.replace('/');
    conv.openTalk('dock');
  };
  const tab = (t: Tab) => {
    const on = t.key === active;
    return (
      <Pressable key={t.key} onPress={() => go(t)} style={s.tab} accessibilityRole="tab" accessibilityState={{ selected: on }} accessibilityLabel={t.label}>
        <View style={[s.iconWrap, on && s.iconOn]}>
          <Icon name={on ? t.on : t.icon} size={20} color={on ? colors.accentDeep : colors.muted} />
        </View>
        <Txt numberOfLines={1} style={[s.label, { color: on ? colors.accentDeep : colors.muted, fontFamily: on ? fonts.semibold : fonts.medium }]}>
          {t.label}
        </Txt>
      </Pressable>
    );
  };
  return (
    <View style={[s.wrap, { paddingBottom: insets.bottom + 8, height: BAR_HEIGHT + insets.bottom + 8 }]} pointerEvents="box-none">
      <View style={s.pill}>
        {tabs.slice(0, 2).map(tab)}
        <View style={s.slot}>
          {conv.talkOpen ? null : (
            <View style={s.orbWrap} pointerEvents="box-none">
              <Orb state={conv.orb} size={ORB} level={conv.level} onPress={talk} onLongPress={chat} shift />
            </View>
          )}
        </View>
        {tabs.slice(2).map(tab)}
      </View>
    </View>
  );
}

const s = StyleSheet.create({
  wrap: { justifyContent: 'flex-end', paddingHorizontal: 14, backgroundColor: 'transparent' },
  pill: {
    height: PILL,
    flexDirection: 'row',
    alignItems: 'stretch',
    borderRadius: PILL / 2,
    backgroundColor: glass.fillStrong,
    borderWidth: 1,
    borderColor: glass.edge,
    boxShadow: glass.shadowLift,
  },
  tab: { flex: 1, alignItems: 'center', justifyContent: 'center' },
  iconWrap: { width: 44, height: 28, borderRadius: 14, alignItems: 'center', justifyContent: 'center' },
  iconOn: { backgroundColor: colors.accentSoft },
  label: { fontSize: 10.5, lineHeight: 14, marginTop: 2 },
  slot: { width: ORB + 16, alignItems: 'center' },
  orbWrap: { position: 'absolute', top: -(ORB / 2) + 4, width: ORB, height: ORB },
});
