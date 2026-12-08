/**
 * The locked screen: shown over everything when JARVIS starts after being closed, until the fingerprint / face / PIN
 * is given. The person's data never shows behind it. Coming back from the background or recents never asks again,
 * however long it was (his rule, 3 Dec 2026: only a closed app asks); the Personal list and the Devices page keep
 * their own ask.
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { AppState, type AppStateStatus, Pressable, StyleSheet, View } from 'react-native';

import { lockEnabled, recentlyUnlocked, setCovered, unlock } from '@/lib/appLock';
import { useSession } from '@/lib/session';
import { colors, fonts } from '@/lib/theme';

import { Icon, Txt } from './ui';

const PROMPT_TIMEOUT_MS = 30_000; // a fingerprint prompt that never answers (MIUI, a second prompt over the first) frees the button

export function AppLock() {
  const { user } = useSession();
  const [locked, setLocked] = useState(false);
  const [asking, setAsking] = useState(false);
  const askingRef = useRef(false); // the in-progress guard as a ref: the button and the listeners never hold a stale copy
  const wentBackAt = useRef(0);

  const ask = useCallback(async () => {
    if (askingRef.current) return;
    askingRef.current = true;
    setAsking(true);
    let ok = false;
    try {
      ok = await Promise.race([
        unlock('Unlock JARVIS'),
        new Promise<boolean>((resolve) => setTimeout(() => resolve(false), PROMPT_TIMEOUT_MS)),
      ]);
    } catch {
      ok = false;
    }
    askingRef.current = false;
    setAsking(false);
    if (ok) setLocked(false);
  }, []);

  // A cold start only: the app was closed (swiped away, or the phone restarted) and starts fresh.
  useEffect(() => {
    if (!user) return undefined; // signed out: nothing to lock (the cover is not drawn without a user)
    let alive = true;
    (async () => {
      if (!(await lockEnabled())) return;
      if (!recentlyUnlocked() && alive) {
        setLocked(true);
        ask().catch(() => undefined);
      }
    })();
    const sub = AppState.addEventListener('change', (s: AppStateStatus) => {
      if (s === 'background' || s === 'inactive') {
        if (!wentBackAt.current) wentBackAt.current = Date.now();
        return;
      }
      // Back in front from the background or recents: no ask, however long it was (his rule, 3 Dec 2026). Only a
      // closed app, starting again, asks (the cold start above).
      if (s === 'active') wentBackAt.current = 0;
    });
    return () => {
      alive = false;
      sub.remove();
    };
  }, [user, ask]);

  // The rest of the app is told while the cover is up (nothing opens, nothing is said until the unlock).
  const covering = !!user && locked;
  useEffect(() => {
    setCovered(covering);
    return () => setCovered(false);
  }, [covering]);

  if (!covering) return null;
  return (
    <View style={s.cover} pointerEvents="auto">
      <View style={s.crest}>
        <Icon name="finger-print-outline" size={40} color={colors.gold} />
      </View>
      <Txt style={s.brand}>JARVIS</Txt>
      <Txt variant="small" style={{ color: colors.muted, marginTop: 6 }}>Locked</Txt>
      <Pressable onPress={ask} style={({ pressed }) => [s.button, pressed && { opacity: 0.8 }]}>
        <Icon name="lock-open-outline" size={18} color={colors.white} />
        <Txt variant="heading" style={{ color: colors.white, marginLeft: 8 }}>{asking ? 'Checking…' : 'Unlock'}</Txt>
      </Pressable>
    </View>
  );
}

const s = StyleSheet.create({
  cover: { position: 'absolute', top: 0, left: 0, right: 0, bottom: 0, backgroundColor: colors.bg, alignItems: 'center', justifyContent: 'center', zIndex: 1000, elevation: 30 },
  crest: { width: 88, height: 88, borderRadius: 44, borderWidth: 1, borderColor: colors.gold, backgroundColor: colors.goldSoft, alignItems: 'center', justifyContent: 'center' },
  brand: { fontFamily: fonts.serif, fontSize: 28, fontWeight: '700', lineHeight: 40, letterSpacing: 3, paddingLeft: 4, color: colors.ink, marginTop: 16 },
  button: { flexDirection: 'row', alignItems: 'center', backgroundColor: colors.accent, borderRadius: 24, paddingHorizontal: 22, paddingVertical: 12, marginTop: 28 },
});
