import { Redirect, useRouter } from 'expo-router';
import React, { useEffect, useRef, useState } from 'react';
import { Keyboard, KeyboardAvoidingView, Linking, Platform, Pressable, ScrollView, StyleSheet, TextInput, View } from 'react-native';
import { SafeAreaView, useSafeAreaInsets } from 'react-native-safe-area-context';

import { DraftCard } from '@/components/DraftCard';
import { Icon, IconButton, Txt } from '@/components/ui';
import { useConversation } from '@/lib/conversation';
import { useSession } from '@/lib/session';
import { colors, fonts, radius } from '@/lib/theme';
import { joinText } from '@/lib/voice';

/** Signed out (by hand, or the login expired) while this screen is open: go to the login page before the screen
 *  below runs, because the conversation it depends on is gone the moment the user is. */
export default function Talk() {
  const { user } = useSession();
  if (!user) return <Redirect href="/login" />;
  return <TalkScreen />;
}

/** The whole conversation, for reading back. The orb screen is the main way to talk. */
function TalkScreen() {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const conv = useConversation();
  const [typed, setTyped] = useState('');
  const scrollRef = useRef<React.ComponentRef<typeof ScrollView>>(null);
  // The type box must stay above the keyboard. Some phones shrink the window for the keyboard and some only slide
  // it (or do nothing): the box is padded up by hand only when the window did not shrink.
  const [keyboard, setKeyboard] = useState(0);
  const [rootH, setRootH] = useState(0);
  const [fullH, setFullH] = useState(0);
  if (rootH > fullH) setFullH(rootH);
  useEffect(() => {
    const show = Keyboard.addListener('keyboardDidShow', (e) => setKeyboard(e.endCoordinates.height));
    const hide = Keyboard.addListener('keyboardDidHide', () => setKeyboard(0));
    return () => {
      show.remove();
      hide.remove();
    };
  }, []);
  // React Native's keyboard height leaves out the navigation bar under the keyboard (10 Dec 2026): added back, or the
  // box sits under the keyboard's top on a phone with the three-button bar.
  const keyboardPad = keyboard > 0 && rootH > fullH - 80 ? keyboard + insets.bottom : 0;

  // The mic by the type box (8 Dec 2026): what it hears lands in the box after whatever was typed before the tap,
  // and stays there when it stops; he taps Send himself. Only the box that started it follows it.
  const dictPrefix = useRef('');
  const dictMine = useRef(false);
  useEffect(() => {
    if (!dictMine.current) return;
    setTyped(joinText(dictPrefix.current, conv.dictated));
    if (!conv.dictating) dictMine.current = false;
  }, [conv.dictated, conv.dictating]);

  const send = () => {
    const t = typed.trim();
    if (!t) return;
    dictMine.current = false; // the box empties: the mic (if it was writing) must not fill it again
    setTyped('');
    conv.send(t);
  };
  /** The mic by the box: start writing what he says into it, or stop (the words stay). */
  const dictate = () => {
    if (conv.dictating) {
      conv.stopDictation();
      return;
    }
    Keyboard.dismiss();
    dictPrefix.current = typed;
    dictMine.current = true;
    conv.startDictation();
  };

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: colors.bg }} edges={['top']}>
      <View style={s.top}>
        <IconButton icon="chevron-back" label="Back" onPress={() => (router.canGoBack() ? router.back() : router.replace('/'))} />
        <View style={{ flex: 1, alignItems: 'center' }}>
          <Txt style={s.brand}>JARVIS</Txt>
          <Txt variant="caption" style={{ color: conv.listening || conv.dictating ? colors.gold : colors.muted }}>{conv.status}</Txt>
        </View>
        <IconButton icon="trash-outline" label="Clear conversation" onPress={conv.clear} color={colors.muted} />
      </View>

      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined} onLayout={(e) => setRootH(e.nativeEvent.layout.height)}>
        <ScrollView
          ref={scrollRef}
          contentContainerStyle={{ padding: 18, paddingBottom: 24, flexGrow: 1 }}
          keyboardShouldPersistTaps="handled"
          onContentSizeChange={() => scrollRef.current?.scrollToEnd({ animated: true })}
        >
          {!conv.messages.length ? <Txt variant="small" style={{ textAlign: 'center', marginTop: 40 }}>Nothing yet. Tap the mic, speak, then send.</Txt> : null}
          {conv.messages.map((m) =>
            m.role === 'user' ? (
              <View key={m.id} style={s.userRow}>
                <View style={s.userBubble}>
                  <Txt variant="body">{m.text}</Txt>
                </View>
              </View>
            ) : (
              <View key={m.id} style={s.jarvisRow}>
                <View style={[s.avatar, m.tone === 'error' && { backgroundColor: colors.dangerSoft }, m.tone === 'saved' && { backgroundColor: colors.successSoft }]}>
                  <Icon
                    name={m.tone === 'error' ? 'alert' : m.tone === 'saved' ? 'checkmark' : 'sparkles'}
                    size={13}
                    color={m.tone === 'error' ? colors.danger : m.tone === 'saved' ? colors.success : colors.gold}
                  />
                </View>
                <View style={{ flex: 1 }}>
                  <Txt variant="body" style={[s.jarvisText, m.tone === 'error' && { color: colors.danger }]}>{m.text}</Txt>
                  {m.sources?.length ? (
                    <View style={s.sources}>
                      {m.sources.map((src) => (
                        <Pressable key={src.url} onPress={() => Linking.openURL(src.url)} style={s.source}>
                          <Icon name="link-outline" size={12} color={colors.muted} />
                          <Txt variant="caption" numberOfLines={1} style={{ marginLeft: 4, maxWidth: 200 }}>{src.title}</Txt>
                        </Pressable>
                      ))}
                    </View>
                  ) : null}
                </View>
              </View>
            ),
          )}
          {conv.listening && conv.partial ? (
            <View style={s.userRow}>
              <View style={[s.userBubble, { opacity: 0.55 }]}>
                <Txt variant="body">{conv.partial}</Txt>
              </View>
            </View>
          ) : null}
          {conv.draft ? (
            <DraftCard
              draft={conv.draft}
              saving={conv.busy === 'saving'}
              listening={conv.listening}
              error={conv.draftError}
              onChange={conv.editDraft}
              onSave={conv.save}
              onCancel={conv.cancelDraft}
              onReply={conv.send}
            />
          ) : null}
        </ScrollView>

        <View style={[s.composer, { paddingBottom: keyboardPad ? keyboardPad + 8 : insets.bottom + 10 }]}>
          <View style={s.inputWrap}>
            <TextInput
              value={typed}
              onChangeText={setTyped}
              onFocus={() => conv.dictating && conv.stopDictation()}
              placeholder={conv.dictating ? 'Speak… it is written here. Tap the mic when done.' : 'Ask or tell JARVIS…'}
              placeholderTextColor={colors.faint}
              style={s.input}
              multiline
            />
            {typed.trim() ? (
              <Pressable onPress={send} style={s.send} accessibilityLabel="Send">
                <Icon name="arrow-up" size={20} color={colors.white} />
              </Pressable>
            ) : null}
          </View>
          {/* the mic writes into the box (the orb on the home screen is the one that talks back on its own) */}
          <Pressable
            onPress={dictate}
            style={({ pressed }) => [s.mic, conv.dictating && { backgroundColor: colors.gold }, pressed && { transform: [{ scale: 0.95 }] }]}
            accessibilityLabel={conv.dictating ? 'Stop writing' : 'Speak into the box'}
          >
            <Icon name={conv.dictating ? 'mic' : 'mic-outline'} size={26} color={colors.white} />
          </Pressable>
        </View>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  top: { flexDirection: 'row', alignItems: 'center', paddingHorizontal: 10, paddingTop: 4, paddingBottom: 6 },
  brand: { fontFamily: fonts.serif, fontSize: 16, fontWeight: '700', lineHeight: 24, letterSpacing: 2, color: colors.ink },
  userRow: { flexDirection: 'row', justifyContent: 'flex-end', marginBottom: 14 },
  userBubble: { maxWidth: '82%', backgroundColor: colors.surfaceAlt, borderRadius: 20, borderBottomRightRadius: 6, paddingVertical: 10, paddingHorizontal: 14 },
  jarvisRow: { flexDirection: 'row', alignItems: 'flex-start', marginBottom: 16 },
  avatar: { width: 26, height: 26, borderRadius: 13, backgroundColor: colors.goldSoft, alignItems: 'center', justifyContent: 'center', marginRight: 10, marginTop: 1 },
  jarvisText: { fontSize: 16, lineHeight: 24 },
  sources: { flexDirection: 'row', flexWrap: 'wrap', marginTop: 6, columnGap: 8, rowGap: 6 },
  source: { flexDirection: 'row', alignItems: 'center', backgroundColor: colors.surfaceAlt, borderRadius: 999, paddingHorizontal: 8, paddingVertical: 3 },
  composer: { flexDirection: 'row', alignItems: 'flex-end', paddingHorizontal: 14, paddingTop: 10, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: colors.line, backgroundColor: colors.bg },
  inputWrap: { flex: 1, flexDirection: 'row', alignItems: 'flex-end', backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, borderRadius: radius.xl, paddingLeft: 16, paddingRight: 6, minHeight: 48, marginRight: 10 },
  input: { flex: 1, fontSize: 16, color: colors.text, paddingVertical: 12, maxHeight: 120 },
  send: { width: 36, height: 36, borderRadius: 18, backgroundColor: colors.ink, alignItems: 'center', justifyContent: 'center', marginBottom: 6 },
  mic: { width: 52, height: 52, borderRadius: 26, backgroundColor: colors.ink, alignItems: 'center', justifyContent: 'center' },
});
