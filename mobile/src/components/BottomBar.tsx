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
import { colors, fonts } from '@/lib/theme';

import { Orb } from './Orb';
import { Icon, Txt } from './ui';

export type TabKey = 'home' | 'lists' | 'staff' | 'panel';
export const BAR_HEIGHT = 64;
const ORB = 62;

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
        <Icon name={on ? t.on : t.icon} size={22} color={on ? colors.accent : colors.muted} />
        <Txt variant="caption" numberOfLines={1} style={{ marginTop: 3, color: on ? colors.accent : colors.muted, fontFamily: on ? fonts.semibold : fonts.medium }}>
          {t.label}
        </Txt>
      </Pressable>
    );
  };
  return (
    <View style={[s.bar, { paddingBottom: insets.bottom, height: BAR_HEIGHT + insets.bottom }]}>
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
  );
}

const s = StyleSheet.create({
  bar: {
    flexDirection: 'row',
    alignItems: 'stretch',
    backgroundColor: colors.surface,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: colors.line,
  },
  tab: { flex: 1, alignItems: 'center', justifyContent: 'center', paddingTop: 8 },
  slot: { width: ORB + 24, alignItems: 'center' },
  orbWrap: { position: 'absolute', top: -(ORB / 2) + 6, width: ORB, height: ORB },
});
