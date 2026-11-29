/**
 * The message sheet (29 Nov 2026): a WhatsApp text to one person — typed here, or spoken ("Bol kar": the next
 * sentence is the message, scheduling words and all, read by the brain) — sent now or held for a moment; the last
 * messages to them below, a held one can be stopped. The server sends through JARVIS's own WhatsApp line.
 */
import React, { useEffect, useState } from 'react';
import { KeyboardAvoidingView, Modal, Platform, Pressable, ScrollView, StyleSheet, TextInput, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { ApiError, api } from '@/lib/api';
import { useConversation } from '@/lib/conversation';
import { dayLabel, relativeAgo, timeOf } from '@/lib/format';
import { colors, fonts, radius } from '@/lib/theme';
import type { WhatsAppItem } from '@/lib/types';

import { Button, Chip, Icon, Txt } from './ui';

type When = 'now' | 'today18' | 'tomorrow9' | 'tomorrow18';
const WHENS: { key: When; label: string }[] = [
  { key: 'now', label: 'Abhi' },
  { key: 'today18', label: 'Aaj 6 PM' },
  { key: 'tomorrow9', label: 'Kal 9 AM' },
  { key: 'tomorrow18', label: 'Kal 6 PM' },
];

function momentOf(w: When): string | null {
  if (w === 'now') return null;
  const d = new Date();
  if (w.startsWith('tomorrow')) d.setDate(d.getDate() + 1);
  d.setHours(w.endsWith('9') ? 9 : 18, 0, 0, 0);
  if (d.getTime() <= Date.now()) return null;
  return d.toISOString();
}

const STATUS: Record<WhatsAppItem['status'], { label: string; color: string }> = {
  queued: { label: 'Hold par', color: colors.warn },
  sent: { label: 'Bhej diya', color: colors.success },
  failed: { label: 'Nahi gaya', color: colors.danger },
  cancelled: { label: 'Roka', color: colors.muted },
};

export function MessageSheet({ to, number, onClose }: { to: string; number?: string; onClose: () => void }) {
  const insets = useSafeAreaInsets();
  const conv = useConversation();
  const [text, setText] = useState('');
  const [when, setWhen] = useState<When>('now');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [done, setDone] = useState('');
  const [history, setHistory] = useState<WhatsAppItem[] | null>(null);
  const load = () =>
    api<{ results: WhatsAppItem[] }>(`/whatsapp/messages/?to=${encodeURIComponent(number || to)}`)
      .then((r) => setHistory(r.data.results))
      .catch(() => setHistory([]));
  useEffect(() => {
    const kick = setTimeout(load, 0);
    return () => clearTimeout(kick);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per person
  }, [to, number]);

  const send = async () => {
    const t = text.trim();
    if (!t) return;
    setBusy(true);
    setError('');
    try {
      const r = await api<WhatsAppItem>('/whatsapp/messages/', { method: 'POST', body: { to: number || to, text: t, send_at: momentOf(when) } });
      setText('');
      setDone(r.data.status === 'queued' && r.data.send_at ? `Hold par: ${dayLabel(r.data.send_at.slice(0, 10))} ${timeOf(r.data.send_at)} ko jayega.` : r.data.status === 'sent' ? 'Bhej diya.' : r.data.error || 'Nahi gaya.');
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Bhej nahi paya.');
    } finally {
      setBusy(false);
    }
  };
  const stop = async (id: string) => {
    try {
      await api(`/whatsapp/messages/${id}/`, { method: 'DELETE' });
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Rok nahi paya.');
    }
  };
  // The spoken way: the sheet closes, JARVIS listens, and the next sentence is the message for this person.
  const speak = () => {
    onClose();
    conv.dictateTo(to);
  };

  return (
    <Modal visible transparent animationType="slide" onRequestClose={onClose} statusBarTranslucent>
      <Pressable style={s.backdrop} onPress={onClose} accessibilityLabel="Close" />
      <KeyboardAvoidingView behavior={Platform.OS === 'ios' ? 'padding' : undefined} style={s.wrap} pointerEvents="box-none">
        <View style={[s.panel, { paddingBottom: insets.bottom + 16 }]}>
          <View style={s.head}>
            <View style={s.badge}><Icon name="logo-whatsapp" size={18} color={colors.success} /></View>
            <View style={{ flex: 1, marginLeft: 10 }}>
              <Txt variant="heading" numberOfLines={1}>{to}</Txt>
              <Txt variant="caption" numberOfLines={1}>{number ? `WhatsApp · ${number}` : 'WhatsApp · number JARVIS ke paas se'}</Txt>
            </View>
            <Pressable onPress={onClose} hitSlop={10} style={s.close} accessibilityLabel="Close"><Icon name="close" size={20} color={colors.inkSoft} /></Pressable>
          </View>
          <TextInput
            value={text}
            onChangeText={(v) => { setText(v); setDone(''); }}
            placeholder="Message likhiye… ya Bol kar dabaiye"
            placeholderTextColor={colors.faint}
            multiline
            style={s.input}
            autoCorrect={false}
          />
          <View style={s.whens}>
            {WHENS.map((w) => <Chip key={w.key} label={w.label} selected={when === w.key} onPress={() => setWhen(w.key)} color={colors.accent} />)}
          </View>
          <View style={s.actions}>
            <Button title="Bol kar" icon="mic-outline" kind="secondary" onPress={speak} style={{ flex: 1 }} />
            <Button title={when === 'now' ? 'Bhejo' : 'Schedule karo'} icon={when === 'now' ? 'send-outline' : 'time-outline'} onPress={send} loading={busy} disabled={!text.trim()} style={{ flex: 1, marginLeft: 8 }} />
          </View>
          {error ? <Txt variant="small" style={{ color: colors.danger, marginTop: 8 }}>{error}</Txt> : null}
          {done ? <Txt variant="small" style={{ color: colors.success, marginTop: 8 }}>{done}</Txt> : null}
          <Txt variant="label" style={{ marginTop: 16, marginBottom: 6 }}>Pichhle messages</Txt>
          <ScrollView style={{ maxHeight: 220 }} keyboardShouldPersistTaps="handled">
            {history === null ? <Txt variant="caption">Dekh raha hoon…</Txt> : null}
            {history && !history.length ? <Txt variant="caption">Abhi tak koi message nahi.</Txt> : null}
            {history?.map((m) => {
              const st = STATUS[m.status] ?? STATUS.sent;
              const at = m.status === 'queued' && m.send_at ? `${dayLabel(m.send_at.slice(0, 10))} ${timeOf(m.send_at)}` : relativeAgo(Date.parse(m.sent_at || m.created_at));
              return (
                <View key={m.id} style={s.row}>
                  <View style={[s.dot, { backgroundColor: st.color }]} />
                  <View style={{ flex: 1 }}>
                    <Txt variant="body" numberOfLines={2}>{m.text}</Txt>
                    <Txt variant="caption">{st.label} · {at}{m.error ? ` · ${m.error}` : ''}</Txt>
                  </View>
                  {m.status === 'queued' ? (
                    <Pressable onPress={() => stop(m.id)} hitSlop={8} accessibilityLabel="Rok do">
                      <Txt variant="small" style={{ color: colors.danger, fontFamily: fonts.semibold }}>Rok do</Txt>
                    </Pressable>
                  ) : null}
                </View>
              );
            })}
          </ScrollView>
        </View>
      </KeyboardAvoidingView>
    </Modal>
  );
}

const s = StyleSheet.create({
  backdrop: { position: 'absolute', top: 0, left: 0, right: 0, bottom: 0, backgroundColor: colors.overlay },
  wrap: { flex: 1, justifyContent: 'flex-end' },
  panel: { backgroundColor: colors.bg, borderTopLeftRadius: radius.xl, borderTopRightRadius: radius.xl, paddingHorizontal: 20, paddingTop: 16 },
  head: { flexDirection: 'row', alignItems: 'center' },
  badge: { width: 36, height: 36, borderRadius: 18, backgroundColor: colors.successSoft, alignItems: 'center', justifyContent: 'center' },
  close: { width: 36, height: 36, borderRadius: 18, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.surfaceAlt },
  input: { marginTop: 14, minHeight: 88, maxHeight: 160, textAlignVertical: 'top', backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, borderRadius: radius.md, padding: 12, color: colors.text, fontFamily: fonts.regular, fontSize: 16, lineHeight: 22 },
  whens: { flexDirection: 'row', flexWrap: 'wrap', marginTop: 12 },
  actions: { flexDirection: 'row', marginTop: 4 },
  row: { flexDirection: 'row', alignItems: 'flex-start', paddingVertical: 8, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: colors.line },
  dot: { width: 8, height: 8, borderRadius: 4, marginTop: 8, marginRight: 10 },
});
