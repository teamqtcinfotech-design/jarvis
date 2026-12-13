/**
 * Phone: JARVIS itself. There is no drawer to pull up and no second orb.
 *
 * On "Hey JARVIS" the screen behind blurs and frosts over, soft colours drift across it, and ONE orb rises in
 * the middle, slowly changing colour. His words appear under it, then the reply. Tap the orb to stop (or say
 * "bas"); tap the empty space, the X or Back to leave.
 *
 * When there is something to show (a card that needs a yes, a list, a chart) the orb glides up to the top and
 * gets small, and the card takes the screen beneath it, so nothing ever sits on top of anything else.
 *
 * The small orb in the home screen's corner opens the same place the chat way ("docked"): the conversation above,
 * a type box at the bottom, and the orb sitting just above the type box, listening from the first moment.
 */
import { useIsFocused, useRouter } from 'expo-router';
import React, { useEffect, useRef, useState } from 'react';
import { Animated, BackHandler, Easing, FlatList, Keyboard, Linking, Modal, Platform, Pressable, ScrollView, StyleSheet, TextInput, View, useWindowDimensions } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import Svg, { Circle, Defs, RadialGradient, Stop } from 'react-native-svg';

import { chipOf, useAlertEngine } from '@/lib/alertEngine';
import { dayHeading } from '@/lib/chatHistory';
import { type Msg, useConversation } from '@/lib/conversation';
import { mdWord } from '@/lib/names';
import { useSession } from '@/lib/session';
import { colors, fonts, radius } from '@/lib/theme';
import { useDashboard } from '@/lib/useDashboard';
import { joinText } from '@/lib/voice';
import { keyboardFollow, onKeyboard } from '@/lib/wake';

import { DataCard } from './DataCard';
import { DraftCard } from './DraftCard';
import { Orb } from './Orb';
import { alertLabel } from './AlertBanner';
import { Icon, Txt } from './ui';

/** One row of the chat: a day's heading, or a line (this session's, or one kept on the server). */
type ChatRow = { kind: 'day'; key: string; label: string } | { kind: 'msg'; key: string; msg: Msg };

/** "8:12 PM": the time a line was said (nothing for a line without one). */
function clock(at: number) {
  if (!at) return '';
  const d = new Date(at < 1e12 ? at * 1000 : at);
  const h = d.getHours();
  return `${h % 12 || 12}:${String(d.getMinutes()).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`;
}

const RingCircle = Animated.createAnimatedComponent(Circle);
const RING_R = 9;
const RING_C = 2 * Math.PI * RING_R;

/** Think time (his ask, 11 Dec 2026): under his words while he pauses, a ring counting down to the send, and the
 *  Send button that sends at once. After "ek minute" it reads "Send when ready" (JARVIS waits up to half a minute). */
function SendRing() {
  const conv = useConversation();
  if (!conv.listening || !conv.waitKind || !conv.partial.trim()) return null;
  const offset = conv.wait.interpolate({ inputRange: [0, 1], outputRange: [RING_C, 0] });
  return (
    <Pressable onPress={conv.sendNow} hitSlop={8} style={({ pressed }) => [s.sendNow, pressed && { opacity: 0.7 }]} accessibilityRole="button" accessibilityLabel="Send now">
      <Svg width={22} height={22} viewBox="0 0 22 22">
        <Circle cx={11} cy={11} r={RING_R} stroke={colors.accentSoft} strokeWidth={2.5} fill="none" />
        <RingCircle cx={11} cy={11} r={RING_R} stroke={colors.accent} strokeWidth={2.5} fill="none" strokeLinecap="round"
          strokeDasharray={`${RING_C} ${RING_C}`} strokeDashoffset={offset} rotation={-90} origin="11, 11" />
      </Svg>
      <Txt style={s.sendNowText}>{conv.waitKind === 'hold' ? 'Send when ready' : 'Send'}</Txt>
    </Pressable>
  );
}

/** What arrived while he was talking: a strip above the orb, never a voice over him (his ask, 25 Nov 2026). A tap
 *  opens it; it clears when the talk ends and JARVIS has offered the count. */
function ArrivedStrip() {
  const engine = useAlertEngine();
  const items = engine.arrived;
  if (!items.length) return null;
  const last = items[items.length - 1];
  const label = `${alertLabel(last)}${last.from ? ` from ${last.from}` : ''}`;
  const open = () => {
    engine.clearArrived();
    engine.setAllGroup(chipOf(last));
    engine.setAllVisible(true);
  };
  // One dark button, in words a child can read (11 Dec 2026): what came, and "Show". JARVIS never reads it out
  // over the talk; it waits here until he taps it or the talk ends.
  return (
    <Pressable onPress={open} style={({ pressed }) => [s.arrived, pressed && { opacity: 0.85 }]} accessibilityLabel="Show what came while we talked">
      <Icon name="notifications-outline" size={14} color={colors.onInk} />
      <Txt numberOfLines={1} style={s.arrivedText}>
        {items.length === 1 ? `${label} came while we talked` : `${items.length} came while we talked`}
      </Txt>
      <Txt style={[s.arrivedText, { fontFamily: fonts.semibold, marginLeft: 6 }]}>· Show</Txt>
    </Pressable>
  );
}

const BIG = 216;            // the orb in the middle
const SMALL = 0.4;          // and how small it gets at the top
const DOCK = 0.5;           // and its size when docked above the type box
const COMPOSER_H = 50;      // the type box row at the bottom
/** Android 12 and later can blur what is behind; older phones get a more solid frost instead. */
export const CAN_BLUR = Platform.OS === 'android' && Number(Platform.Version) >= 31;

/** One soft blob of colour that fades to nothing at its edge. */
function Blob({ size, color, id }: { size: number; color: string; id: string }) {
  return (
    <Svg width={size} height={size}>
      <Defs>
        <RadialGradient id={id} cx="50%" cy="50%" r="50%">
          <Stop offset="0" stopColor={color} stopOpacity={0.6} />
          <Stop offset="0.55" stopColor={color} stopOpacity={0.22} />
          <Stop offset="1" stopColor={color} stopOpacity={0} />
        </RadialGradient>
      </Defs>
      <Circle cx={size / 2} cy={size / 2} r={size / 2} fill={`url(#${id})`} />
    </Svg>
  );
}

/** The changing colours behind the orb: three soft lights that drift and breathe at different speeds. */
function Aura({ width, height }: { width: number; height: number }) {
  const [a] = useState(() => new Animated.Value(0));
  const [b] = useState(() => new Animated.Value(0));
  const [c] = useState(() => new Animated.Value(0));
  useEffect(() => {
    const drift = (v: Animated.Value, ms: number) => Animated.loop(Animated.sequence([
      Animated.timing(v, { toValue: 1, duration: ms, easing: Easing.inOut(Easing.quad), useNativeDriver: true }),
      Animated.timing(v, { toValue: 0, duration: ms, easing: Easing.inOut(Easing.quad), useNativeDriver: true }),
    ]));
    const loops = [drift(a, 6200), drift(b, 8300), drift(c, 10100)];
    loops.forEach((l) => l.start());
    return () => loops.forEach((l) => l.stop());
  }, [a, b, c]);
  const size = Math.round(Math.max(width, 320) * 1.25);
  const move = (v: Animated.Value, x: [number, number], y: [number, number], o: [number, number]) => ({
    opacity: v.interpolate({ inputRange: [0, 1], outputRange: o }),
    transform: [
      { translateX: v.interpolate({ inputRange: [0, 1], outputRange: x }) },
      { translateY: v.interpolate({ inputRange: [0, 1], outputRange: y }) },
    ],
  });
  return (
    <View style={StyleSheet.absoluteFill} pointerEvents="none">
      <Animated.View style={[s.blob, { left: -size * 0.45, top: -size * 0.25 }, move(a, [0, size * 0.22], [0, size * 0.18], [0.55, 1])]}>
        <Blob size={size} color="#2BB3A3" id="auraA" />
      </Animated.View>
      <Animated.View style={[s.blob, { left: width - size * 0.55, top: height * 0.22 }, move(b, [0, -size * 0.2], [0, size * 0.16], [1, 0.5])]}>
        <Blob size={size} color="#5FD6C7" id="auraB" />
      </Animated.View>
      <Animated.View style={[s.blob, { left: -size * 0.3, top: height - size * 0.75 }, move(c, [0, size * 0.25], [0, -size * 0.14], [0.45, 0.95])]}>
        <Blob size={size} color="#45C8FF" id="auraC" />
      </Animated.View>
    </View>
  );
}

function useKeyboardHeight() {
  const [h, setH] = useState(0);
  useEffect(() => {
    const show = Keyboard.addListener('keyboardDidShow', (e) => setH(e.endCoordinates.height));
    const hide = Keyboard.addListener('keyboardDidHide', () => setH(0));
    return () => {
      show.remove();
      hide.remove();
    };
  }, []);
  return h;
}

export function AssistantStage() {
  const conv = useConversation();
  const ringShown = conv.listening && !!conv.waitKind && !!conv.partial.trim(); // the think-time ring and Send
  const { user } = useSession();
  const { data } = useDashboard();
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const { width, height } = useWindowDimensions();
  const [typed, setTyped] = useState('');
  // The mic by the type box (8 Dec 2026): what it hears lands in the box after whatever was typed before the tap,
  // and stays there when it stops; he taps Send himself. Only the box that started it follows it (the Talk screen
  // has its own).
  const dictPrefix = useRef('');
  const dictMine = useRef(false);
  useEffect(() => {
    if (!dictMine.current) return;
    setTyped(joinText(dictPrefix.current, conv.dictated));
    if (!conv.dictating) dictMine.current = false;
  }, [conv.dictated, conv.dictating]);
  const [mounted, setMounted] = useState(conv.talkOpen);
  if (conv.talkOpen && !mounted) setMounted(true); // mount as soon as it opens; unmount after the fade out
  const [fade] = useState(() => new Animated.Value(0));
  const [rise] = useState(() => new Animated.Value(0));      // the orb coming up as the stage opens
  const [orbTop] = useState(() => new Animated.Value(0));    // where the orb's box sits: big in the middle, small at the top, or docked above the type box
  const [orbSize] = useState(() => new Animated.Value(1));   // and how big it is there
  const [typingChoice, setTypingChoice] = useState<{ at: number; on: boolean } | null>(null);
  const [readAll, setReadAll] = useState('');
  const [setAside, setSetAside] = useState('');
  const [rootH, setRootH] = useState(0);
  const [fullH, setFullH] = useState(0);
  if (rootH > fullH) setFullH(rootH);
  const scrollRef = useRef<React.ComponentRef<typeof ScrollView>>(null);
  const keyboard = useKeyboardHeight();
  const isMD = user?.role === 'MD';
  // The stage's content still starts under the status bar on Android (the window is not translucent any more, see
  // the Modal below, but the content is not inset either), so the status bar's height is kept at the top.
  const topInset = insets.top;

  // Typing or talking: as it was opened (pencil = typing), unless he switched since.
  const typing = typingChoice && typingChoice.at === conv.talkOpenedAt ? typingChoice.on : conv.talkMode === 'type';
  const setTyping = (on: boolean) => setTypingChoice({ at: conv.talkOpenedAt, on });

  // What is there to show. An answer that came as data and is still the latest thing takes the screen; a card
  // left waiting from earlier never hides it (a line offers the way back to the card).
  const lastUser = [...conv.messages].reverse().find((m) => m.role === 'user');
  const lastJarvis = [...conv.messages].reverse().find((m) => m.role === 'jarvis');
  const topAnswer = conv.answers[0];
  const shown = topAnswer && topAnswer.id !== setAside && topAnswer.at >= Math.max(lastUser?.at ?? 0, conv.talkOpenedAt) ? topAnswer : null;
  const said = shown ? [...conv.messages].reverse().find((m) => m.role === 'jarvis' && m.at >= shown.at) : undefined;
  const compact = Boolean(shown || conv.draft || typing || keyboard > 0);
  // Opened from the home orb: the chat way, orb docked above the type box, everything else above it.
  const docked = conv.talkMode === 'dock';
  // In the app's own window while the home screen is in front (10 Dec 2026): React Native 0.88 makes a Modal's window
  // translucent whenever the app is edge-to-edge (always, on Expo 58), and such a window neither shrinks for the
  // keyboard nor tells us its height — the type box sat under the keyboard. With another screen in front (Hey JARVIS
  // from the staff list), the Modal still lays it over everything; there it is the voice, not the type box.
  const homeFocused = useIsFocused();
  const inWindow = homeFocused;
  // The app's window is "adjustPan": Android itself slides it up, with the keyboard, until the box is just above the
  // keyboard. Lifting the box by hand as well lifted it twice — first the slide, then a jump of a whole keyboard's
  // height once the keyboard had settled (11 Dec 2026, his phone: "the keyboard open in chat is still hanging, not
  // smooth"; the box floated mid-screen). So in the app's window the box is left to Android; only the Modal (which
  // does not slide) is padded by hand, and only when it did not shrink. React Native's keyboard height leaves out the
  // navigation bar under the keyboard, so the bar is added back there.
  const keyboardPad = !inWindow && keyboard > 0 && rootH > fullH - 80 ? keyboard + insets.bottom : 0;
  const bottomPad = keyboardPad ? keyboardPad + 8 : insets.bottom + 10; // under the type box in the chat layout
  // The box rides WITH the keyboard (11 Dec 2026): while the stage is up in the app's window, Android's own slide is
  // off and the native side says, as the keyboard starts to move, how high it ends and how long it takes; the content
  // moves up by that much in the same time and curve. An app whose native part lacks it keeps Android's slide.
  const [lift] = useState(() => new Animated.Value(0));
  const following = useRef(false);
  const nativeMovedAt = useRef(0);
  useEffect(() => {
    if (!mounted || !inWindow) return undefined;
    if (!keyboardFollow(true)) return undefined;
    following.current = true;
    const off = onKeyboard(({ height, duration }) => {
      nativeMovedAt.current = Date.now();
      Animated.timing(lift, {
        toValue: Math.max(0, height),
        duration: Math.min(Math.max(duration || 250, 120), 450),
        easing: Easing.bezier(0.2, 0, 0, 1), // Android's own keyboard curve
        useNativeDriver: true,
      }).start();
    });
    return () => {
      off();
      keyboardFollow(false);
      following.current = false;
      lift.setValue(0);
    };
  }, [mounted, inWindow, lift]);
  // An older phone that does not report the keyboard's move: follow React Native's keyboard events instead.
  useEffect(() => {
    if (!following.current || Date.now() - nativeMovedAt.current < 1500) return;
    Animated.timing(lift, { toValue: keyboard, duration: 200, easing: Easing.out(Easing.cubic), useNativeDriver: true }).start();
  }, [keyboard, lift]);
  const raise = Animated.multiply(lift, -1);

  const closeTalk = conv.closeTalk;
  useEffect(() => {
    if (!mounted || !inWindow) return undefined;
    const sub = BackHandler.addEventListener('hardwareBackPress', () => {
      closeTalk();
      return true;
    });
    return () => sub.remove();
  }, [mounted, inWindow, closeTalk]);

  // Where the orb sits. It is one orb the whole time: it only moves and changes size.
  const bigTop = Math.round(height * 0.3 - BIG / 2);
  const smallTop = topInset + 6 - (BIG * (1 - SMALL)) / 2; // so its visible top edge is just under the status bar
  const dockBottom = (rootH || height) - bottomPad - COMPOSER_H - 8; // its visible bottom edge, just above the type box
  const dockTop = dockBottom - (BIG * DOCK) / 2 - BIG / 2;
  const targetTop = docked ? dockTop : compact ? smallTop : bigTop;
  const targetScale = docked ? DOCK : compact ? SMALL : 1;
  useEffect(() => {
    Animated.spring(orbTop, { toValue: targetTop, friction: 9, tension: 60, useNativeDriver: true }).start();
    Animated.spring(orbSize, { toValue: targetScale, friction: 9, tension: 60, useNativeDriver: true }).start();
  }, [targetTop, targetScale, orbTop, orbSize]);

  // Open: everything fades in and the orb rises into place. Close: fade out, then leave.
  useEffect(() => {
    if (conv.talkOpen) {
      fade.setValue(0);
      rise.setValue(0);
      Animated.parallel([
        Animated.timing(fade, { toValue: 1, duration: 260, useNativeDriver: true }),
        Animated.spring(rise, { toValue: 1, friction: 7, tension: 50, useNativeDriver: true }),
      ]).start();
    } else if (mounted) {
      Animated.timing(fade, { toValue: 0, duration: 200, useNativeDriver: true }).start(({ finished }) => finished && setMounted(false));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conv.talkOpen]);

  // He got a short spoken answer and there is nothing to look at: JARVIS steps off the screen by itself after a
  // few quiet seconds. A card, a list, a long answer, the type box or the chat layout keep it open.
  const last = conv.messages[conv.messages.length - 1];
  const nothingToRead = !last || (last.text.length <= 140 && !last.sources?.length && last.tone !== 'error');
  const resting = conv.talkOpen && conv.orb === 'idle' && !compact && !docked && nothingToRead;
  const closeRef = useRef(conv.closeTalk);
  useEffect(() => {
    closeRef.current = conv.closeTalk;
  });
  useEffect(() => {
    if (!resting) return undefined;
    const t = setTimeout(() => closeRef.current(), 6000);
    return () => clearTimeout(t);
  }, [resting, last?.id]);

  // The chat opens with today's earlier lines (kept on the server); older days come as he scrolls up.
  const loadEarlier = conv.loadEarlier;
  const noEarlier = !conv.earlier.length && conv.earlierMore;
  useEffect(() => {
    if (mounted && docked && noEarlier) loadEarlier();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mounted, docked]);

  if (!mounted) return null;

  const send = () => {
    const t = typed.trim();
    if (!t) return;
    dictMine.current = false; // the box empties: the mic (if it was writing) must not fill it again
    setTyped('');
    Keyboard.dismiss(); // the answer gets the whole screen, not the half the keyboard leaves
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
  const boxPlaceholder = conv.dictating ? 'Speak… it is written here. Tap the mic when done.' : 'Type to JARVIS…';
  const micLabel = conv.dictating ? 'Stop writing' : 'Speak into the box';
  const md = mdWord(data);
  const suggestions = isMD
    ? ["What's my plan today?", 'Show my staff list', `Show ${data?.pa_name || 'PA'}'s tasks for tomorrow`, 'Meeting with Sharma ji tomorrow at 11']
    : [`When is ${md} free today?`, 'Show my tasks', `Bank meeting for ${md} tomorrow at 3`, 'What got done?'];
  const recent = conv.draft ? conv.messages.slice(-2) : conv.messages.slice(-6);
  // The chat's rows: each kept day under its heading, then this session's lines (under "Today" when days came before).
  const chatRows: ChatRow[] = [];
  for (const d of conv.earlier) {
    chatRows.push({ kind: 'day', key: `day-${d.day}`, label: dayHeading(d.day) });
    for (const line of d.lines) chatRows.push({ kind: 'msg', key: line.id, msg: line });
  }
  const now = new Date();
  const todayKey = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
  if (conv.messages.length && conv.earlier.length && !conv.earlier.some((d) => d.day === todayKey)) {
    chatRows.push({ kind: 'day', key: 'day-today', label: 'Today' });
  }
  for (const m of conv.messages) chatRows.push({ kind: 'msg', key: m.id, msg: m });
  const chatRowsNewestFirst = [...chatRows].reverse();
  // Lines from the same side in a row sit close together; the time goes under the last of them.
  const placeOf = new Map<string, { tight: boolean; time: boolean }>();
  chatRows.forEach((r, i) => {
    if (r.kind !== 'msg') return;
    const prev = chatRows[i - 1];
    const next = chatRows[i + 1];
    placeOf.set(r.key, {
      tight: prev?.kind === 'msg' && prev.msg.role === r.msg.role,
      time: !(next?.kind === 'msg' && next.msg.role === r.msg.role),
    });
  });

  /** Pause / Resume (11 Dec 2026): everything off and free while paused; Resume carries on where it stopped. At the
   *  bottom in every layout (12 Dec 2026, his ask), a filled teal play button while paused. */
  const pauseButton = (
    <Pressable onPress={conv.paused ? conv.resume : conv.pause} hitSlop={8} accessibilityRole="button" accessibilityLabel={conv.paused ? 'Resume' : 'Pause'}
      style={({ pressed }) => [s.pause, conv.paused && s.pauseOn, pressed && { opacity: 0.7 }]}>
      <Icon name={conv.paused ? 'play' : 'pause'} size={20} color={conv.paused ? colors.white : colors.inkSoft} />
    </Pressable>
  );

  const orbY = Animated.add(orbTop, rise.interpolate({ inputRange: [0, 1], outputRange: [60, 0] }));
  const orbScale = Animated.multiply(orbSize, rise.interpolate({ inputRange: [0, 1], outputRange: [0.6, 1] }));
  const headRoom = topInset + 6 + BIG * SMALL + 6;      // space the small orb takes at the top

  /** One line of the conversation (12 Dec 2026, his "the details of the chat"): his words in a teal bubble on the
   *  right, JARVIS's in a white one on the left, the time under the last of a run of lines from the same side. */
  const renderMsg = (m: Msg, place: { tight?: boolean; time?: boolean } = { time: true }) =>
    m.role === 'user' ? (
      <View key={m.id} style={[s.userRow, place.tight && s.rowTight]}>
        <View style={s.userBubble}><Txt variant="body" style={s.userText}>{m.text}</Txt></View>
        {place.time ? <Txt style={[s.time, { textAlign: 'right' }]}>{clock(m.at)}</Txt> : null}
      </View>
    ) : (
      <View key={m.id} style={[s.jarvisRow, place.tight && s.rowTight]}>
        {/* Only a saved thing or a problem carries a small mark (11 Dec 2026). */}
        {m.tone === 'error' || m.tone === 'saved' ? (
          <View style={[s.avatar, { backgroundColor: m.tone === 'error' ? colors.dangerSoft : colors.successSoft }]}>
            <Icon name={m.tone === 'error' ? 'alert' : 'checkmark'} size={13} color={m.tone === 'error' ? colors.danger : colors.success} />
          </View>
        ) : null}
        <View style={{ flexShrink: 1, maxWidth: '88%' }}>
          <View style={[s.jarvisBubble, m.tone === 'error' && { borderColor: colors.dangerSoft }]}>
            <Txt variant="body" style={[s.jarvisText, m.tone === 'error' && { color: colors.danger }]}>{m.text}</Txt>
          </View>
          {place.time ? <Txt style={s.time}>{clock(m.at)}</Txt> : null}
          {m.sources?.length ? (
            <View style={[s.sources, { justifyContent: 'flex-start' }]}>
              {m.sources.map((src) => (
                <Pressable key={src.url} onPress={() => Linking.openURL(src.url)} style={s.source}>
                  <Icon name="link-outline" size={12} color={colors.muted} />
                  <Txt variant="caption" numberOfLines={1} style={{ marginLeft: 4, maxWidth: 200 }}>{src.title}</Txt>
                </Pressable>
              ))}
            </View>
          ) : null}
          {m.undo ? (
            <Pressable onPress={conv.undo} style={[s.undo, { alignSelf: 'flex-start' }]} accessibilityRole="button" accessibilityLabel="Undo">
              <Icon name="arrow-undo-outline" size={14} color={colors.accentDeep} />
              <Txt variant="caption" style={s.undoText}>Undo</Txt>
            </Pressable>
          ) : null}
        </View>
      </View>
    );

  const stage = (
      <Animated.View style={[StyleSheet.absoluteFill, { opacity: fade }]} onLayout={(e) => setRootH(e.nativeEvent.layout.height)}>
        {/* frost + drifting colours over the (blurred) home; a tap on empty space leaves. The chat way gets a near-solid
            page instead (12 Dec 2026, his test: "the chat is on a transparent, faded background"): the home no longer
            shows through the lines, and the colours only tint it. */}
        <View style={[StyleSheet.absoluteFill, { backgroundColor: docked ? colors.bg : CAN_BLUR ? 'rgba(248,248,253,0.72)' : 'rgba(248,248,253,0.93)' },
          docked && { opacity: 0.985 }]} />
        <View style={[StyleSheet.absoluteFill, docked && { opacity: 0.3 }]} pointerEvents="none">
          <Aura width={width} height={height} />
        </View>
        <Pressable style={StyleSheet.absoluteFill} onPress={compact || docked ? undefined : conv.closeTalk} accessibilityLabel="Close JARVIS" />

        {/* the chat way: the conversation above, the type box below, the orb docked just above it */}
        {docked ? (
          <Animated.View style={[s.content, { paddingTop: topInset + 58, paddingBottom: bottomPad, transform: [{ translateY: raise }] }]} pointerEvents="box-none">
            {!chatRows.length && !conv.busy && !shown && !conv.draft ? (
              <ScrollView style={s.fill} keyboardShouldPersistTaps="handled" showsVerticalScrollIndicator={false}>
                <View style={{ rowGap: 8, marginTop: 4 }}>
                  <Txt variant="small" style={{ textAlign: 'center', marginBottom: 2 }}>Speak, or type below.</Txt>
                  {suggestions.map((q) => (
                    <Pressable key={q} onPress={() => conv.send(q)} style={({ pressed }) => [s.suggestion, pressed && { opacity: 0.7 }]}>
                      <Icon name="sparkles-outline" size={14} color={colors.accent} />
                      <Txt variant="small" style={{ color: colors.text, marginLeft: 8, flex: 1 }}>{q}</Txt>
                    </Pressable>
                  ))}
                </View>
              </ScrollView>
            ) : (
              // The whole chat (11 Dec 2026, his "I scroll up and half my chat is gone"): every line of this session and
              // the days kept on the server, newest at the bottom; scrolling to the top brings the day before.
              <FlatList
                inverted
                style={s.fill}
                data={chatRowsNewestFirst}
                keyExtractor={(r) => r.key}
                renderItem={({ item }) => (item.kind === 'day'
                  ? <View style={s.dayPill}><Txt variant="caption" style={s.dayPillText}>{item.label}</Txt></View>
                  : renderMsg(item.msg, placeOf.get(item.key)))}
                contentContainerStyle={{ paddingTop: 12 }}
                keyboardShouldPersistTaps="handled"
                showsVerticalScrollIndicator={false}
                onEndReached={() => conv.earlierMore && conv.loadEarlier()}
                onEndReachedThreshold={0.3}
                initialNumToRender={20}
                windowSize={11}
                ListHeaderComponent={(
                  <View>
                    {shown ? (
                      <View style={{ marginTop: 12 }}>
                        <DataCard key={shown.id} view={shown.view} onRemove={() => conv.removeAnswer(shown.id)} />
                      </View>
                    ) : null}
                    {conv.draft ? (
                      <DraftCard draft={conv.draft} saving={conv.busy === 'saving'} listening={conv.listening} error={conv.draftError} onChange={conv.editDraft} onSave={conv.save} onCancel={conv.cancelDraft} onReply={conv.send} />
                    ) : null}
                  </View>
                )}
                ListFooterComponent={conv.earlierLoading
                  ? <Txt variant="caption" style={s.dayHeading}>Loading earlier…</Txt>
                  : !conv.earlierMore && conv.earlier.length ? <Txt variant="caption" style={s.dayHeading}>The start of your chat</Txt> : undefined}
              />
            )}
            {/* the orb (absolute, see below) sits in this gap, with its status line just above it */}
            <ArrivedStrip />
            <Txt numberOfLines={1} style={[s.status, { marginTop: 6, marginBottom: ringShown ? 6 : BIG * DOCK + 14 }, (conv.listening || conv.dictating || !!conv.partial) && { color: colors.accent }]}>
              {conv.partial ? conv.partial : conv.status}
            </Txt>
            {ringShown ? <View style={{ marginBottom: BIG * DOCK + 8 }}><SendRing /></View> : null}
            <View style={[s.composer, { paddingTop: 0 }]}>
              <View style={s.inputWrap}>
                <TextInput
                  value={typed}
                  onChangeText={setTyped}
                  onFocus={() => conv.dictating && conv.stopDictation()}
                  placeholder={boxPlaceholder}
                  placeholderTextColor={colors.faint}
                  style={s.input}
                  onSubmitEditing={send}
                  returnKeyType="send"
                />
                {typed.trim() ? (
                  <Pressable onPress={send} style={({ pressed }) => [s.send, pressed && { opacity: 0.7 }]} accessibilityLabel="Send">
                    <Icon name="arrow-up" size={18} color={colors.white} />
                  </Pressable>
                ) : null}
              </View>
              <Pressable onPress={dictate} style={({ pressed }) => [s.round, s.roundDark, conv.dictating && s.roundWriting, pressed && { opacity: 0.7 }]} accessibilityLabel={micLabel}>
                <Icon name="mic" size={20} color={colors.white} />
              </Pressable>
            </View>
          </Animated.View>
        ) : null}

        {/* the words under the big orb */}
        {!compact && !docked ? (
          <View style={[s.voice, { top: bigTop + BIG - 6 }]} pointerEvents="box-none">
            <ArrivedStrip />
            <Txt style={[s.status, (conv.listening || !!conv.partial) && { color: colors.accent }]}>{conv.status}</Txt>
            {conv.partial ? (
              // His words as they come, on the live line too (3 Dec 2026: they showed only for the phone's own
              // recogniser, so the old exchange sat there while he spoke)
              <>
                <Txt style={s.partial}>{conv.partial}</Txt>
                <SendRing />
              </>
            ) : (
              <ScrollView style={{ maxHeight: height * 0.3, alignSelf: 'stretch' }} contentContainerStyle={{ alignItems: 'center' }} showsVerticalScrollIndicator={false}>
                {lastUser && lastJarvis && lastUser.at <= lastJarvis.at ? <Txt style={s.heard}>“{lastUser.text}”</Txt> : null}
                {lastJarvis ? <Txt style={[s.reply, lastJarvis.tone === 'error' && { color: colors.danger }]}>{lastJarvis.text}</Txt> : null}
                {lastJarvis?.sources?.length ? (
                  <View style={s.sources}>
                    {lastJarvis.sources.map((src) => (
                      <Pressable key={src.url} onPress={() => Linking.openURL(src.url)} style={s.source}>
                        <Icon name="link-outline" size={12} color={colors.muted} />
                        <Txt variant="caption" numberOfLines={1} style={{ marginLeft: 4, maxWidth: 200 }}>{src.title}</Txt>
                      </Pressable>
                    ))}
                  </View>
                ) : null}
                {lastJarvis?.undo ? (
                  <Pressable onPress={conv.undo} style={s.undo} accessibilityRole="button" accessibilityLabel="Undo">
                    <Icon name="arrow-undo-outline" size={14} color={colors.accentDeep} />
                    <Txt variant="caption" style={s.undoText}>Undo</Txt>
                  </Pressable>
                ) : null}
              </ScrollView>
            )}
          </View>
        ) : null}

        {/* something to show: it gets the screen under the small orb */}
        {compact && !docked ? (
          <Animated.View style={[s.content, { paddingTop: headRoom, paddingBottom: keyboardPad, transform: [{ translateY: raise }] }]} pointerEvents="box-none">
            <Txt numberOfLines={1} style={[s.status, { marginBottom: 6 }, (conv.listening || !!conv.partial) && { color: colors.accent }]}>
              {conv.partial ? conv.partial : conv.status}
            </Txt>
            <SendRing />
            {shown ? (
              <View style={s.fill}>
                {said ? (
                  <Pressable style={s.said} onPress={() => setReadAll((id) => (id === shown.id ? '' : shown.id))}>
                    <Txt variant="body" numberOfLines={readAll === shown.id ? 12 : 3} style={{ lineHeight: 21, textAlign: 'center' }}>{said.text}</Txt>
                  </Pressable>
                ) : null}
                {conv.draft ? (
                  <Pressable style={s.waiting} onPress={() => setSetAside(shown.id)}>
                    <Icon name="document-text-outline" size={15} color={colors.warn} />
                    <Txt variant="small" numberOfLines={1} style={s.waitingText}>
                      Still waiting for your yes: {conv.draft.title || conv.draft.target?.title || 'a card'}
                    </Txt>
                    <Txt variant="small" style={{ color: colors.warn, fontWeight: '600' }}>Open</Txt>
                  </Pressable>
                ) : null}
                <DataCard key={shown.id} fit view={shown.view} onRemove={() => conv.removeAnswer(shown.id)} />
              </View>
            ) : (
              <ScrollView
                ref={scrollRef}
                style={s.fill}
                contentContainerStyle={{ paddingBottom: 12 }}
                keyboardShouldPersistTaps="handled"
                showsVerticalScrollIndicator={false}
                onContentSizeChange={() => scrollRef.current?.scrollToEnd({ animated: true })}
              >
                {!recent.length && !conv.busy ? (
                  <View style={{ rowGap: 8, marginTop: 4 }}>
                    <Txt variant="small" style={{ textAlign: 'center', marginBottom: 2 }}>Type, or tap the orb and speak.</Txt>
                    {suggestions.map((q) => (
                      <Pressable key={q} onPress={() => conv.send(q)} style={({ pressed }) => [s.suggestion, pressed && { opacity: 0.7 }]}>
                        <Icon name="sparkles-outline" size={14} color={colors.accent} />
                        <Txt variant="small" style={{ color: colors.text, marginLeft: 8, flex: 1 }}>{q}</Txt>
                      </Pressable>
                    ))}
                  </View>
                ) : null}
                {recent.map((m) => renderMsg(m))}
                {conv.draft ? (
                  <DraftCard draft={conv.draft} saving={conv.busy === 'saving'} listening={conv.listening} error={conv.draftError} onChange={conv.editDraft} onSave={conv.save} onCancel={conv.cancelDraft} onReply={conv.send} />
                ) : null}
              </ScrollView>
            )}

            {/* the bottom row: a type box when typing, otherwise one small key to start typing */}
            {typing || keyboard > 0 ? (
              <View style={[s.composer, { paddingBottom: (keyboardPad ? 8 : insets.bottom + 10) }]}>
                <View style={s.inputWrap}>
                  <TextInput
                    value={typed}
                    onChangeText={setTyped}
                    onFocus={() => conv.dictating && conv.stopDictation()}
                    placeholder={boxPlaceholder}
                    placeholderTextColor={colors.faint}
                    style={s.input}
                    onSubmitEditing={send}
                    returnKeyType="send"
                    autoFocus
                  />
                  {typed.trim() ? (
                    <Pressable onPress={send} style={({ pressed }) => [s.send, pressed && { opacity: 0.7 }]} accessibilityLabel="Send">
                      <Icon name="arrow-up" size={18} color={colors.white} />
                    </Pressable>
                  ) : null}
                </View>
                <Pressable onPress={dictate} style={({ pressed }) => [s.round, s.roundDark, conv.dictating && s.roundWriting, pressed && { opacity: 0.7 }]} accessibilityLabel={micLabel}>
                  <Icon name="mic" size={20} color={colors.white} />
                </Pressable>
              </View>
            ) : (
              <View style={[s.composer, { paddingBottom: insets.bottom + 10, justifyContent: 'space-between' }]}>
                {pauseButton}
                <Pressable onPress={() => setTyping(true)} style={({ pressed }) => [s.round, pressed && { opacity: 0.7 }]} accessibilityLabel="Type instead">
                  <Icon name="create-outline" size={20} color={colors.inkSoft} />
                </Pressable>
              </View>
            )}
          </Animated.View>
        ) : null}

        {/* the one orb: big in the middle, or small at the top when there is something to show (docked, it rides up
            with the type box when the keyboard opens) */}
        <Animated.View style={[s.orb, { left: (width - BIG) / 2, transform: [{ translateY: docked ? Animated.add(orbY, raise) : orbY }, { scale: orbScale }] }]} pointerEvents="box-none">
          <Orb state={conv.orb} size={BIG} level={conv.level} onPress={conv.micPress} shift />
        </Animated.View>

        {/* the chat's glass header: the conversation slides under it when the keyboard lifts it */}
        {docked ? <View style={[s.glassHead, { height: topInset + 62 }]} pointerEvents="none" /> : null}

        {/* always in the same two corners: the whole conversation, and the way out */}
        <Pressable onPress={() => { conv.closeTalk(); router.push('/talk'); }} hitSlop={10} accessibilityLabel="Whole conversation" style={({ pressed }) => [s.corner, { top: topInset + 10, left: 14 }, pressed && { opacity: 0.6 }]}>
          <Icon name="chatbubbles-outline" size={19} color={colors.inkSoft} />
        </Pressable>
        <Pressable onPress={conv.closeTalk} hitSlop={10} accessibilityLabel="Close" style={({ pressed }) => [s.corner, { top: topInset + 10, right: 14 }, pressed && { opacity: 0.6 }]}>
          <Icon name="close" size={21} color={colors.inkSoft} />
        </Pressable>
        {/* Pause / Resume, docked: at the bottom beside the orb, under his thumb (12 Dec 2026, his ask: "give the button
            in the bottom, not in the up"); it rides up with the type box when the keyboard opens. */}
        {docked ? (
          <Animated.View style={[s.pauseDock, { top: dockTop + BIG / 2 - 23, transform: [{ translateY: raise }] }]} pointerEvents="box-none">
            {pauseButton}
          </Animated.View>
        ) : null}
        {/* The chat's title (11 Dec 2026): who you are talking to, and what it is doing right now. */}
        {docked ? (
          <View style={[s.title, { top: topInset + 10 }]} pointerEvents="none">
            <Txt style={s.titleText}>JARVIS</Txt>
            <View style={{ flexDirection: 'row', alignItems: 'center' }}>
              <View style={[s.titleDot, { backgroundColor: conv.paused ? colors.accent : conv.listening ? colors.success : conv.speaking ? colors.info : conv.busy ? colors.warn : colors.faint }]} />
              <Txt numberOfLines={1} style={s.titleSub}>{conv.paused ? 'Paused' : conv.listening ? 'Listening' : conv.speaking ? 'Speaking' : conv.busy ? 'Thinking' : 'Ready'}</Txt>
            </View>
          </View>
        ) : null}

        {/* when it is only the orb: how to stop, and the pencil to type instead */}
        {!compact && !docked ? (
          <View style={[s.foot, { bottom: insets.bottom + 18 }]} pointerEvents="box-none">
            <View style={{ marginRight: 10 }}>{pauseButton}</View>
            <View style={s.hint}>
              <Txt variant="caption" style={{ color: colors.inkSoft }}>
                {conv.paused ? 'Paused · tap the orb to carry on'
                  : conv.listening && conv.partial.trim() ? 'Tap the orb to send · or say “bas”'
                  : conv.listening ? 'Tap the orb to stop' : conv.speaking ? 'Tap the orb to interrupt' : 'Tap the orb to speak'}
              </Txt>
            </View>
            <Pressable onPress={() => setTyping(true)} style={({ pressed }) => [s.round, { marginLeft: 10 }, pressed && { opacity: 0.7 }]} accessibilityLabel="Type instead">
              <Icon name="create-outline" size={20} color={colors.inkSoft} />
            </Pressable>
          </View>
        ) : null}
      </Animated.View>
  );
  return inWindow ? (
    <View style={[StyleSheet.absoluteFill, s.layer]}>{stage}</View>
  ) : (
    <Modal visible transparent animationType="none" onRequestClose={conv.closeTalk}>{stage}</Modal>
  );
}

const s = StyleSheet.create({
  layer: { zIndex: 50, elevation: 50 }, // over the home screen's bar and cards, in the same window
  blob: { position: 'absolute' },
  arrived: { flexDirection: 'row', alignItems: 'center', alignSelf: 'center', maxWidth: '94%', minHeight: 36, paddingHorizontal: 14, borderRadius: 18, backgroundColor: colors.ink, marginBottom: 8 },
  arrivedText: { color: colors.onInk, fontFamily: fonts.medium, fontSize: 12, marginLeft: 6, flexShrink: 1 },
  orb: { position: 'absolute', top: 0, width: BIG, height: BIG },
  voice: { position: 'absolute', left: 24, right: 24, alignItems: 'center' },
  status: { fontSize: 13, lineHeight: 18, color: colors.muted, fontFamily: fonts.medium, textAlign: 'center' },
  dayHeading: { textAlign: 'center', color: colors.faint, marginVertical: 10 },
  partial: { marginTop: 12, fontSize: 22, lineHeight: 31, color: colors.accentDeep, fontFamily: fonts.semibold, textAlign: 'center' },
  sendNow: { flexDirection: 'row', alignItems: 'center', alignSelf: 'center', marginTop: 10, paddingLeft: 8, paddingRight: 14, paddingVertical: 6,
    borderRadius: 999, backgroundColor: colors.accentSoft, borderWidth: 1, borderColor: colors.accent, columnGap: 8 },
  sendNowText: { color: colors.accentDeep, fontFamily: fonts.semibold, fontSize: 14 },
  heard: { marginTop: 12, fontSize: 14, lineHeight: 20, color: colors.muted, textAlign: 'center' },
  reply: { marginTop: 8, fontSize: 19, lineHeight: 28, color: colors.ink, fontFamily: fonts.medium, textAlign: 'center' },
  sources: { flexDirection: 'row', flexWrap: 'wrap', justifyContent: 'center', marginTop: 10, columnGap: 8, rowGap: 6 },
  source: { flexDirection: 'row', alignItems: 'center', backgroundColor: 'rgba(255,255,255,0.7)', borderRadius: 999, paddingHorizontal: 8, paddingVertical: 3 },
  undo: { flexDirection: 'row', alignItems: 'center', alignSelf: 'center', marginTop: 10, paddingHorizontal: 14, paddingVertical: 7,
    borderRadius: 999, backgroundColor: colors.accentSoft, borderWidth: 1, borderColor: colors.accent, columnGap: 6 },
  undoText: { color: colors.accentDeep, fontFamily: fonts.semibold, fontSize: 13 },
  content: { position: 'absolute', top: 0, left: 0, right: 0, bottom: 0, paddingHorizontal: 14 },
  fill: { flex: 1, minHeight: 0 },
  said: { marginBottom: 8, paddingHorizontal: 8 },
  waiting: { flexDirection: 'row', alignItems: 'center', backgroundColor: colors.warnSoft, borderRadius: radius.md, paddingVertical: 8, paddingHorizontal: 10, marginBottom: 8 },
  waitingText: { flex: 1, marginHorizontal: 8, color: colors.warn },
  suggestion: { flexDirection: 'row', alignItems: 'center', backgroundColor: 'rgba(255,255,255,0.85)', borderWidth: 1, borderColor: colors.line, borderRadius: radius.md, paddingVertical: 12, paddingHorizontal: 14 },
  userRow: { alignItems: 'flex-end', marginTop: 14 },
  userBubble: { maxWidth: '84%', backgroundColor: colors.accent, borderRadius: 20, borderBottomRightRadius: 6, paddingVertical: 10, paddingHorizontal: 15 },
  userText: { color: colors.white, fontSize: 16, lineHeight: 23 },
  jarvisRow: { flexDirection: 'row', alignItems: 'flex-start', marginTop: 14 },
  jarvisBubble: { backgroundColor: colors.surface, borderRadius: 20, borderBottomLeftRadius: 6, borderWidth: 1, borderColor: colors.line,
    paddingVertical: 10, paddingHorizontal: 15, boxShadow: '0px 2px 10px rgba(15,23,42,0.06)' },
  jarvisText: { color: colors.text, fontSize: 16, lineHeight: 24 },
  rowTight: { marginTop: 4 },
  time: { fontSize: 11, lineHeight: 15, color: colors.faint, fontFamily: fonts.medium, marginTop: 4, marginHorizontal: 6 },
  dayPill: { alignSelf: 'center', backgroundColor: 'rgba(15,23,42,0.06)', borderRadius: 999, paddingHorizontal: 12, paddingVertical: 4, marginTop: 16, marginBottom: 4 },
  dayPillText: { color: colors.muted, fontFamily: fonts.medium },
  pause: { width: 46, height: 46, borderRadius: 23, backgroundColor: 'rgba(255,255,255,0.95)', borderWidth: 1, borderColor: colors.line, alignItems: 'center', justifyContent: 'center' },
  pauseOn: { backgroundColor: colors.accent, borderColor: colors.accent },
  pauseDock: { position: 'absolute', left: 22 },
  avatar: { width: 26, height: 26, borderRadius: 13, backgroundColor: colors.accentSoft, alignItems: 'center', justifyContent: 'center', marginRight: 10, marginTop: 1 },
  composer: { flexDirection: 'row', alignItems: 'center', paddingTop: 8 },
  inputWrap: { flex: 1, flexDirection: 'row', alignItems: 'center', backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.line, borderRadius: 26, paddingLeft: 16, paddingRight: 7, minHeight: 50, marginRight: 8 },
  input: { flex: 1, fontSize: 15, color: colors.text, paddingVertical: 10, fontFamily: fonts.regular },
  send: { width: 36, height: 36, borderRadius: 18, backgroundColor: colors.ink, alignItems: 'center', justifyContent: 'center', marginLeft: 6 },
  round: { width: 50, height: 50, borderRadius: 25, backgroundColor: 'rgba(255,255,255,0.92)', borderWidth: 1, borderColor: colors.line, alignItems: 'center', justifyContent: 'center' },
  roundDark: { backgroundColor: colors.ink, borderColor: colors.ink },
  roundWriting: { backgroundColor: colors.gold, borderColor: colors.gold }, // the box's mic is writing
  glassHead: { position: 'absolute', top: 0, left: 0, right: 0, backgroundColor: 'rgba(244,246,248,0.88)', borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: 'rgba(15,23,42,0.08)' },
  title: { position: 'absolute', left: 70, right: 70, height: 42, alignItems: 'center', justifyContent: 'center' },
  titleText: { fontFamily: fonts.semibold, fontSize: 16, lineHeight: 21, color: colors.ink },
  titleDot: { width: 7, height: 7, borderRadius: 4, marginRight: 6 },
  titleSub: { fontFamily: fonts.medium, fontSize: 12, lineHeight: 16, color: colors.muted },
  corner: { position: 'absolute', width: 42, height: 42, borderRadius: 21, backgroundColor: 'rgba(255,255,255,0.9)', borderWidth: 1, borderColor: colors.line, alignItems: 'center', justifyContent: 'center' },
  foot: { position: 'absolute', left: 0, right: 0, flexDirection: 'row', alignItems: 'center', justifyContent: 'center' },
  hint: { backgroundColor: 'rgba(255,255,255,0.9)', borderWidth: 1, borderColor: colors.line, borderRadius: 999, paddingHorizontal: 14, paddingVertical: 9 },
});
