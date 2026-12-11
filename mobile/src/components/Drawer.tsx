/**
 * The side menu (the redesign of 10 Dec 2026, his ask: "easy words a child can understand, still professional").
 * Who you are at the top, the two quiet switches (Quiet hours, In a meeting) with what each does in one line, then
 * the lists in three groups — My work, My team, Inbox — and the Morning brief and Settings at the foot.
 */
import React, { useEffect, useState } from 'react';
import { Animated, Dimensions, Easing, Modal, Pressable, ScrollView, StyleSheet, Switch, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { colors, fonts, radius } from '@/lib/theme';

import { Icon, Txt } from './ui';

export interface DrawerItem {
  key: string;
  label: string;
  icon: string;
  count?: number;
  tone?: string;
  detail?: string;
  /** Where it sits in the menu: My work, My team, Inbox, or the two buttons at the foot. */
  group?: 'work' | 'team' | 'inbox' | 'foot';
}

const WIDTH = Math.min(340, Dimensions.get('window').width * 0.88);
const GROUPS: { key: NonNullable<DrawerItem['group']>; title: string }[] = [
  { key: 'work', title: 'My work' },
  { key: 'team', title: 'My team' },
  { key: 'inbox', title: 'Inbox' },
];

interface Props {
  open: boolean;
  onClose: () => void;
  title: string;
  subtitle: string;
  /** The letters in the round badge at the top (the person's initials). */
  badge?: string;
  items: DrawerItem[];
  onSelect: (key: string) => void;
  meetingMode: boolean;
  onMeetingMode: (on: boolean) => void;
  presence: string;
  /** "In a meeting" comes from the diary, not the switch: switching off overrides it until the meeting ends. */
  meetingFromDiary?: boolean;
  /** Quiet hours: on or off, its times in words ("10 PM – 7 AM"), and the switch. */
  quietOn?: boolean;
  quietHours?: string;
  onQuiet?: (on: boolean) => void;
}

function Toggle({ title, detail, value, onChange }: { title: string; detail: string; value: boolean; onChange: (on: boolean) => void }) {
  return (
    <Pressable onPress={() => onChange(!value)} style={s.toggle} accessibilityRole="switch" accessibilityState={{ checked: value }} accessibilityLabel={title}>
      <View style={{ flex: 1, marginRight: 12 }}>
        <Txt variant="heading" style={{ fontSize: 15 }}>{title}</Txt>
        <Txt variant="caption" style={{ color: colors.muted, marginTop: 1 }}>{detail}</Txt>
      </View>
      <Switch value={value} onValueChange={onChange} trackColor={{ true: colors.accent, false: colors.line }} thumbColor={colors.white} />
    </Pressable>
  );
}

/** Slide-in side menu: the task lists live here, one tap away from the orb. */
export function Drawer({
  open, onClose, title, subtitle, badge, items, onSelect, meetingMode, onMeetingMode, presence, meetingFromDiary, quietOn, quietHours, onQuiet,
}: Props) {
  const insets = useSafeAreaInsets();
  const [x] = useState(() => new Animated.Value(-WIDTH));
  const [visible, setVisible] = useState(open);

  useEffect(() => {
    if (open) {
      const kick = setTimeout(() => setVisible(true), 0);
      Animated.timing(x, { toValue: 0, duration: 220, easing: Easing.out(Easing.cubic), useNativeDriver: true }).start();
      return () => clearTimeout(kick);
    }
    // Slide out first, then unmount (the callback runs after the animation, not during render).
    Animated.timing(x, { toValue: -WIDTH, duration: 180, easing: Easing.in(Easing.cubic), useNativeDriver: true }).start(
      ({ finished }) => finished && setVisible(false),
    );
    return undefined;
  }, [open, x]);

  if (!visible) return null;
  const foot = items.filter((it) => it.group === 'foot');
  const row = (it: DrawerItem) => {
    const loud = !!(it.tone && it.count);
    return (
      <Pressable key={it.key} onPress={() => onSelect(it.key)} style={({ pressed }) => [s.item, pressed && { backgroundColor: colors.surfaceAlt }]} accessibilityLabel={it.count ? `${it.label}, ${it.count}` : it.label}>
        <Icon name={it.icon} size={19} color={loud ? it.tone! : colors.inkSoft} />
        <View style={{ flex: 1, marginLeft: 14 }}>
          <Txt variant="body" style={{ color: colors.text, fontSize: 15 }} numberOfLines={1}>{it.label}</Txt>
          {it.detail ? <Txt variant="caption" style={{ color: colors.muted }} numberOfLines={1}>{it.detail}</Txt> : null}
        </View>
        {it.count ? (
          loud ? (
            <View style={[s.count, { backgroundColor: it.tone }]}>
              <Txt variant="caption" style={{ color: colors.white, fontWeight: '700' }}>{it.count}</Txt>
            </View>
          ) : (
            <Txt variant="small" style={{ color: colors.muted, fontWeight: '600', marginLeft: 8 }}>{it.count}</Txt>
          )
        ) : null}
      </Pressable>
    );
  };
  return (
    <Modal visible transparent animationType="none" onRequestClose={onClose} statusBarTranslucent>
      <Pressable style={s.backdrop} onPress={onClose} accessibilityLabel="Close menu" />
      <Animated.View style={[s.panel, { width: WIDTH, paddingTop: insets.top + 12, paddingBottom: insets.bottom + 12, transform: [{ translateX: x }] }]}>
        <View style={s.head}>
          <View style={s.badge}><Txt style={s.badgeText}>{badge || 'J'}</Txt></View>
          <View style={{ flex: 1, marginLeft: 12 }}>
            <Txt variant="heading" style={{ fontSize: 17 }} numberOfLines={1}>{title}</Txt>
            <Txt variant="caption" style={{ color: colors.muted }} numberOfLines={1}>{subtitle}</Txt>
          </View>
          <Pressable onPress={onClose} style={s.close} hitSlop={6} accessibilityLabel="Close menu">
            <Icon name="close" size={20} color={colors.ink} />
          </Pressable>
        </View>

        <View style={s.switches}>
          {onQuiet ? (
            <Toggle title="Quiet hours" detail={quietOn ? `${quietHours ?? ''} · reminders buzz, no voice` : `Off · JARVIS may speak any time`} value={!!quietOn} onChange={onQuiet} />
          ) : null}
          <Toggle
            title="In a meeting"
            detail={meetingMode ? (meetingFromDiary ? 'From your diary · silent till it ends' : 'Silent · reminders only buzz') : presence}
            value={meetingMode}
            onChange={onMeetingMode}
          />
        </View>

        <ScrollView contentContainerStyle={{ paddingBottom: 8 }} showsVerticalScrollIndicator={false}>
          {GROUPS.map((g) => {
            const list = items.filter((it) => (it.group ?? 'work') === g.key);
            if (!list.length) return null;
            return (
              <View key={g.key}>
                <Txt variant="label" style={s.groupTitle}>{g.title}</Txt>
                {list.map(row)}
              </View>
            );
          })}
        </ScrollView>

        {foot.length ? (
          <View style={s.foot}>
            {foot.map((it) => (
              <Pressable key={it.key} onPress={() => onSelect(it.key)} style={({ pressed }) => [s.footBtn, pressed && { opacity: 0.8 }]} accessibilityLabel={it.label}>
                <Icon name={it.icon} size={17} color={colors.ink} />
                <Txt variant="small" style={{ color: colors.ink, fontWeight: '600', marginLeft: 8 }} numberOfLines={1}>{it.label}</Txt>
              </Pressable>
            ))}
          </View>
        ) : null}
      </Animated.View>
    </Modal>
  );
}

const s = StyleSheet.create({
  backdrop: { position: 'absolute', top: 0, left: 0, right: 0, bottom: 0, backgroundColor: colors.overlay },
  panel: {
    position: 'absolute',
    top: 0,
    bottom: 0,
    left: 0,
    backgroundColor: colors.surface,
    borderTopRightRadius: radius.xl,
    borderBottomRightRadius: radius.xl,
    paddingHorizontal: 16,
  },
  head: { flexDirection: 'row', alignItems: 'center', paddingBottom: 14, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: colors.line },
  badge: { width: 46, height: 46, borderRadius: 23, backgroundColor: colors.accentSoft, alignItems: 'center', justifyContent: 'center' },
  badgeText: { color: colors.accentDeep, fontFamily: fonts.semibold, fontSize: 16 },
  close: { width: 44, height: 44, borderRadius: 22, backgroundColor: colors.surfaceAlt, alignItems: 'center', justifyContent: 'center' },
  switches: { paddingVertical: 6, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: colors.line },
  toggle: { flexDirection: 'row', alignItems: 'center', minHeight: 56, paddingVertical: 6 },
  groupTitle: { paddingTop: 14, paddingBottom: 4, paddingHorizontal: 6 },
  item: { flexDirection: 'row', alignItems: 'center', minHeight: 48, paddingVertical: 6, paddingHorizontal: 6, borderRadius: radius.md },
  count: { minWidth: 24, paddingHorizontal: 8, paddingVertical: 2, borderRadius: 999, alignItems: 'center', marginLeft: 8 },
  foot: { flexDirection: 'row', columnGap: 8, paddingTop: 10, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: colors.line },
  footBtn: { flex: 1, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', minHeight: 46, borderRadius: radius.md, backgroundColor: colors.surfaceAlt, paddingHorizontal: 10 },
});
