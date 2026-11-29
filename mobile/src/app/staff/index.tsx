/**
 * Log (people): the staff panel's people, department by department, and his own contacts (a client, a vendor, the
 * CA...) with their WhatsApp numbers (29 Nov 2026). Every person carries a message icon: a WhatsApp text, typed or
 * spoken, now or at a moment. A tap on a staff member opens their page (tasks, progress, give a task); a contact can
 * be added here or by telling JARVIS who someone is and their number.
 */
import { Redirect, useRouter } from 'expo-router';
import React, { useEffect, useMemo, useState } from 'react';
import { Alert, Pressable, RefreshControl, ScrollView, StyleSheet, TextInput, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { BAR_HEIGHT, BottomBar } from '@/components/BottomBar';
import { MessageSheet } from '@/components/MessageSheet';
import { Button, Chip, Empty, Icon, IconButton, Tag, Txt } from '@/components/ui';
import { ApiError, api } from '@/lib/api';
import { useSession } from '@/lib/session';
import { deptTone, initials, leaveLabel } from '@/lib/staff';
import { colors, fonts, radius } from '@/lib/theme';
import type { ContactItem, StaffOption } from '@/lib/types';

export default function StaffScreen() {
  const { user } = useSession();
  if (!user) return <Redirect href="/login" />;
  return <PeopleBody />;
}

type Mode = 'staff' | 'contacts';

function PeopleBody() {
  const router = useRouter();
  const [mode, setMode] = useState<Mode>('staff');
  const [staff, setStaff] = useState<StaffOption[] | null>(null);
  const [contacts, setContacts] = useState<ContactItem[] | null>(null);
  const [connected, setConnected] = useState(true);
  const [error, setError] = useState('');
  const [q, setQ] = useState('');
  const [syncing, setSyncing] = useState(false);
  const [msg, setMsg] = useState<{ to: string; number?: string } | null>(null);
  const [adding, setAdding] = useState(false);

  const loadStaff = async () => {
    try {
      const r = await api<{ results: StaffOption[]; connected?: boolean }>('/staff/');
      setStaff(r.data.results);
      setConnected(r.data.connected !== false);
      setError('');
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Staff list nahi aa payi.');
    }
  };
  const loadContacts = async () => {
    try {
      const r = await api<{ results: ContactItem[] }>('/contacts/');
      setContacts(r.data.results);
    } catch {
      setContacts([]);
    }
  };
  const load = () => Promise.all([loadStaff(), loadContacts()]).then(() => undefined);
  useEffect(() => {
    const kick = setTimeout(load, 0);
    return () => clearTimeout(kick);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once
  }, []);
  const resync = async () => {
    setSyncing(true);
    try {
      await api('/staff/sync/', { method: 'POST' });
    } catch {
      // the list below still loads from what JARVIS has
    }
    await load();
    setSyncing(false);
  };

  const needle = q.trim().toLowerCase();
  const groups = useMemo(() => {
    const rows = (staff ?? []).filter((s) => !needle || `${s.name} ${s.department} ${s.level ?? ''} ${s.role ?? ''}`.toLowerCase().includes(needle));
    const byDept = new Map<string, StaffOption[]>();
    for (const s of rows) {
      const d = s.department || 'Other';
      byDept.set(d, [...(byDept.get(d) ?? []), s]);
    }
    return [...byDept.entries()].sort((a, b) => a[0].localeCompare(b[0])).map(([dept, people]) => ({ dept, people: people.sort((a, b) => a.name.localeCompare(b.name)) }));
  }, [staff, needle]);
  const shownContacts = (contacts ?? []).filter((c) => !needle || `${c.name} ${c.note} ${c.phone_shown ?? ''}`.toLowerCase().includes(needle));
  const total = staff?.length ?? 0;
  const away = staff?.filter((s) => s.on_leave).length ?? 0;
  const busy = staff?.filter((s) => (s.open_tasks ?? 0) > 0).length ?? 0;
  const back = () => (router.canGoBack() ? router.back() : router.replace('/'));
  const removeContact = (c: ContactItem) => {
    Alert.alert(c.name, 'Contact list se hata dun?', [
      { text: 'Rehne do', style: 'cancel' },
      { text: 'Hata do', style: 'destructive', onPress: () => api(`/contacts/${c.id}/`, { method: 'DELETE' }).then(loadContacts).catch(() => undefined) },
    ]);
  };

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: colors.bg }} edges={['top']}>
      <View style={s.top}>
        <IconButton icon="chevron-back" label="Back" onPress={back} />
        <Txt variant="title" style={{ flex: 1, textAlign: 'center' }}>Log</Txt>
        {mode === 'staff'
          ? <IconButton icon={syncing ? 'hourglass-outline' : 'refresh-outline'} label="Refresh from the staff panel" onPress={resync} />
          : <IconButton icon="person-add-outline" label="Naya contact" onPress={() => setAdding(true)} color={colors.accent} />}
      </View>
      <View style={s.modes}>
        <Chip label={`Staff${staff ? ` · ${total}` : ''}`} selected={mode === 'staff'} onPress={() => setMode('staff')} color={colors.accent} icon="people-outline" />
        <Chip label={`Contacts${contacts ? ` · ${contacts.length}` : ''}`} selected={mode === 'contacts'} onPress={() => setMode('contacts')} color={colors.accent} icon="person-circle-outline" />
      </View>
      <ScrollView contentContainerStyle={{ padding: 20, paddingTop: 4, paddingBottom: BAR_HEIGHT + 40 }} refreshControl={<RefreshControl refreshing={false} onRefresh={load} tintColor={colors.accent} />} keyboardShouldPersistTaps="handled">
        <View style={s.search}>
          <Icon name="search-outline" size={16} color={colors.muted} />
          <TextInput value={q} onChangeText={setQ} placeholder={mode === 'staff' ? 'Naam ya department' : 'Naam, number ya note'} placeholderTextColor={colors.faint} style={s.searchInput} autoCorrect={false} />
          {q ? <Pressable onPress={() => setQ('')} hitSlop={8}><Icon name="close-circle" size={16} color={colors.faint} /></Pressable> : null}
        </View>
        {error ? <Txt variant="small" style={{ color: colors.danger, marginBottom: 10 }}>{error}</Txt> : null}

        {mode === 'staff' ? (
          <>
            {staff ? (
              <View style={s.statRow}>
                <Stat label="Log" value={total} />
                <Stat label="Kaam ke saath" value={busy} tone={colors.accent} />
                <Stat label="Chhutti par" value={away} tone={away ? colors.warn : colors.muted} />
              </View>
            ) : null}
            {!connected ? <Txt variant="caption" style={{ color: colors.warn, marginBottom: 10 }}>Staff panel is server par connected nahi; ye test list hai.</Txt> : null}
            {!staff && !error ? <Txt variant="small" style={{ textAlign: 'center', marginTop: 30 }}>Aa raha hai…</Txt> : null}
            {staff && !groups.length ? <Empty text={q ? `“${q}” jaisa koi nahi.` : 'Panel mein abhi koi staff nahi.'} /> : null}
            {groups.map((g) => (
              <View key={g.dept} style={{ marginBottom: 18 }}>
                <View style={s.deptHead}>
                  <View style={[s.deptDot, { backgroundColor: deptTone(g.dept) }]} />
                  <Txt variant="label">{g.dept}</Txt>
                  <Txt variant="caption" style={{ marginLeft: 8 }}>{g.people.length}</Txt>
                </View>
                <View style={s.listCard}>
                  {g.people.map((p, i) => (
                    <Pressable key={p.id} onPress={() => router.push({ pathname: '/staff/[id]', params: { id: String(p.id) } })}
                      style={({ pressed }) => [s.row, i < g.people.length - 1 && s.rowLine, pressed && { backgroundColor: colors.surfaceAlt }]}>
                      <View style={[s.avatar, { backgroundColor: deptTone(g.dept) + '22' }]}>
                        <Txt style={{ color: deptTone(g.dept), fontFamily: fonts.semibold, fontSize: 14 }}>{initials(p.name)}</Txt>
                      </View>
                      <View style={{ flex: 1 }}>
                        <View style={{ flexDirection: 'row', alignItems: 'center' }}>
                          <Txt variant="heading" numberOfLines={1} style={{ flexShrink: 1 }}>{p.name}</Txt>
                          {p.self ? <Tag label="Aap" color={colors.accent} bg={colors.accentSoft} /> : null}
                        </View>
                        <Txt variant="caption" numberOfLines={1}>{[p.level, p.role].filter(Boolean).join(' · ') || p.designation || ''}</Txt>
                        {p.on_leave ? <Tag label={leaveLabel(p)} icon="airplane-outline" color={colors.warn} bg={colors.warnSoft} /> : null}
                      </View>
                      <View style={{ alignItems: 'flex-end', marginLeft: 8, marginRight: 4 }}>
                        <Txt style={[s.count, { color: p.open_tasks ? colors.ink : colors.faint }]}>{p.open_tasks ?? 0}</Txt>
                        <Txt variant="caption">kaam</Txt>
                      </View>
                      <Pressable onPress={() => setMsg({ to: p.name })} hitSlop={6} style={s.msgBtn} accessibilityLabel={`${p.name} ko message`}>
                        <Icon name="chatbubble-ellipses-outline" size={20} color={colors.success} />
                      </Pressable>
                    </Pressable>
                  ))}
                </View>
              </View>
            ))}
          </>
        ) : (
          <>
            {adding ? <AddContact onDone={() => { setAdding(false); loadContacts(); }} onCancel={() => setAdding(false)} /> : null}
            {!contacts ? <Txt variant="small" style={{ textAlign: 'center', marginTop: 30 }}>Aa raha hai…</Txt> : null}
            {contacts && !shownContacts.length ? (
              <Empty text={q ? `“${q}” jaisa koi contact nahi.` : 'Abhi koi contact nahi. Upar + se jodiye, ya JARVIS se boliye “Sharma ji ka number 98765 43210 hai”.'} />
            ) : null}
            {shownContacts.length ? (
              <View style={s.listCard}>
                {shownContacts.map((c, i) => (
                  <Pressable key={c.id} onPress={() => setMsg({ to: c.name, number: c.phone_shown || undefined })} onLongPress={() => removeContact(c)} delayLongPress={400}
                    style={({ pressed }) => [s.row, i < shownContacts.length - 1 && s.rowLine, pressed && { backgroundColor: colors.surfaceAlt }]}>
                    <View style={[s.avatar, { backgroundColor: colors.accentSoft }]}>
                      <Txt style={{ color: colors.accentDeep, fontFamily: fonts.semibold, fontSize: 14 }}>{initials(c.name)}</Txt>
                    </View>
                    <View style={{ flex: 1 }}>
                      <Txt variant="heading" numberOfLines={1}>{c.name}</Txt>
                      <Txt variant="caption" numberOfLines={1}>{[c.note, c.phone_shown].filter(Boolean).join(' · ') || 'Number nahi hai'}</Txt>
                    </View>
                    <Pressable onPress={() => setMsg({ to: c.name, number: c.phone_shown || undefined })} hitSlop={6} style={s.msgBtn} accessibilityLabel={`${c.name} ko message`}>
                      <Icon name="chatbubble-ellipses-outline" size={20} color={c.phone ? colors.success : colors.faint} />
                    </Pressable>
                  </Pressable>
                ))}
              </View>
            ) : null}
            {contacts ? <Txt variant="caption" style={{ textAlign: 'center', marginTop: 12 }}>Hataane ke liye naam ko der tak dabaiye.</Txt> : null}
          </>
        )}
      </ScrollView>
      <BottomBar active="staff" />
      {msg ? <MessageSheet to={msg.to} number={msg.number} onClose={() => setMsg(null)} /> : null}
    </SafeAreaView>
  );
}

/** A new contact: name, WhatsApp number, who they are. */
function AddContact({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const [name, setName] = useState('');
  const [phone, setPhone] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const save = async () => {
    setBusy(true);
    setError('');
    try {
      await api('/contacts/', { method: 'POST', body: { name: name.trim(), phone: phone.trim(), note: note.trim() } });
      onDone();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Save nahi hua.');
    } finally {
      setBusy(false);
    }
  };
  return (
    <View style={s.form}>
      <Txt variant="label" style={{ marginBottom: 8 }}>Naya contact</Txt>
      <TextInput value={name} onChangeText={setName} placeholder="Naam (Sharma ji)" placeholderTextColor={colors.faint} style={s.field} autoCorrect={false} />
      <TextInput value={phone} onChangeText={setPhone} placeholder="WhatsApp number (98765 43210)" placeholderTextColor={colors.faint} style={s.field} keyboardType="phone-pad" />
      <TextInput value={note} onChangeText={setNote} placeholder="Kaun hain (CA, Pune vendor)" placeholderTextColor={colors.faint} style={s.field} autoCorrect={false} />
      {error ? <Txt variant="small" style={{ color: colors.danger, marginBottom: 8 }}>{error}</Txt> : null}
      <View style={{ flexDirection: 'row' }}>
        <Button title="Rehne do" kind="ghost" onPress={onCancel} compact style={{ flex: 1 }} />
        <Button title="Save karo" icon="checkmark" onPress={save} loading={busy} disabled={!name.trim()} compact style={{ flex: 1, marginLeft: 8 }} />
      </View>
    </View>
  );
}

function Stat({ label, value, tone = colors.ink }: { label: string; value: number; tone?: string }) {
  return (
    <View style={s.stat}>
      <Txt style={[s.statValue, { color: tone }]}>{String(value)}</Txt>
      <Txt variant="caption">{label}</Txt>
    </View>
  );
}

const s = StyleSheet.create({
  top: { flexDirection: 'row', alignItems: 'center', paddingHorizontal: 12, paddingTop: 6 },
  modes: { flexDirection: 'row', paddingHorizontal: 20, paddingTop: 6, paddingBottom: 2 },
  statRow: { flexDirection: 'row', gap: 10, marginBottom: 14 },
  stat: { flex: 1, backgroundColor: colors.surface, borderRadius: radius.md, borderWidth: 1, borderColor: colors.line, padding: 12 },
  statValue: { fontSize: 22, fontFamily: fonts.semibold, lineHeight: 28 },
  search: { flexDirection: 'row', alignItems: 'center', backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, borderRadius: 999, paddingHorizontal: 14, paddingVertical: 8, marginBottom: 14 },
  searchInput: { flex: 1, marginLeft: 8, color: colors.text, fontFamily: fonts.regular, fontSize: 16, paddingVertical: 0 },
  deptHead: { flexDirection: 'row', alignItems: 'center', marginBottom: 8, marginLeft: 2 },
  deptDot: { width: 8, height: 8, borderRadius: 4, marginRight: 8 },
  listCard: { backgroundColor: colors.surface, borderRadius: radius.lg, borderWidth: StyleSheet.hairlineWidth, borderColor: colors.line, overflow: 'hidden' },
  row: { flexDirection: 'row', alignItems: 'center', paddingVertical: 12, paddingLeft: 12, paddingRight: 6, minHeight: 64 },
  rowLine: { borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: colors.line },
  avatar: { width: 40, height: 40, borderRadius: 20, alignItems: 'center', justifyContent: 'center', marginRight: 12 },
  count: { fontSize: 18, fontFamily: fonts.semibold, lineHeight: 22 },
  msgBtn: { width: 44, height: 44, borderRadius: 22, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.successSoft, marginLeft: 4 },
  form: { backgroundColor: colors.surface, borderRadius: radius.lg, borderWidth: StyleSheet.hairlineWidth, borderColor: colors.line, padding: 14, marginBottom: 14 },
  field: { backgroundColor: colors.bg, borderWidth: 1, borderColor: colors.line, borderRadius: radius.sm, paddingHorizontal: 12, paddingVertical: 10, color: colors.text, fontFamily: fonts.regular, fontSize: 16, marginBottom: 8 },
});
