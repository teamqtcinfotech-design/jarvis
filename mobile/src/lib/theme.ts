// Calm, quiet, assistant-like (the brief of 29 Nov 2026): one accent (deep teal) for the orb and primary actions;
// red only for late / urgent, amber only for "waiting for you", green only for done; everything else neutral.
// Two palettes: near-black navy in the dark (the car), warm off-white in the light (the office). The phone's own
// dark-mode setting picks one when the app starts (the stylesheets are built once, at load).
import { Appearance } from 'react-native';

export const isDark = Appearance.getColorScheme() === 'dark';

// 11 Dec 2026 (his ask: "the colour scheme … not looking good … modern, a little glassmorphism"): the warm beige gave
// way to cool, clean neutrals (slate), the same deep teal; cards and the bar are frosted glass over soft colour.
const LIGHT = {
  bg: '#F3F6F8',
  surface: '#FFFFFF',
  surfaceAlt: '#EEF2F5',
  ink: '#0F172A', // primary: buttons, headings
  onInk: '#FFFFFF', // text on an ink button
  inkSoft: '#334155',
  text: '#1E293B',
  muted: '#64748B',
  faint: '#94A3B8',
  line: '#E2E8F0',
  // The accent (kept under its old name too, so every screen picks it up): deep teal.
  gold: '#0F8A7E',
  goldSoft: '#E1F4F1',
  accent: '#0F8A7E',
  accentSoft: '#E1F4F1',
  accentDeep: '#0B6B62',
  accentGlow: '#5FC9BC',
  success: '#1F7A4D',
  successSoft: '#E6F4EC',
  danger: '#C0392B',
  dangerSoft: '#FBEAE8',
  warn: '#B7791F',
  warnSoft: '#FBF1DF',
  info: '#2F6FB0',
  infoSoft: '#E8F0F9',
  overlay: 'rgba(20,20,39,0.38)',
  white: '#FFFFFF',
};

const DARK: typeof LIGHT = {
  bg: '#0B1020',
  surface: '#121A2E',
  surfaceAlt: '#1A2340',
  ink: '#EEF2FA',
  onInk: '#0B1020',
  inkSoft: '#C5CCDC',
  text: '#E6EAF3',
  muted: '#9AA3B8',
  faint: '#6B748A',
  line: '#232D47',
  gold: '#2BB3A3',
  goldSoft: 'rgba(43,179,163,0.16)',
  accent: '#2BB3A3',
  accentSoft: 'rgba(43,179,163,0.16)',
  accentDeep: '#1E8C80',
  accentGlow: '#5FD6C7',
  success: '#3DBE7A',
  successSoft: 'rgba(61,190,122,0.16)',
  danger: '#F0655A',
  dangerSoft: 'rgba(240,101,90,0.16)',
  warn: '#E5A63A',
  warnSoft: 'rgba(229,166,58,0.16)',
  info: '#6EA8F5',
  infoSoft: 'rgba(110,168,245,0.16)',
  overlay: 'rgba(0,0,0,0.55)',
  white: '#FFFFFF',
};

export const colors = isDark ? DARK : LIGHT;

/** Frosted glass (11 Dec 2026): a see-through white with a bright edge and a soft, wide shadow, over soft colour. */
export const glass = {
  fill: isDark ? 'rgba(18,26,46,0.72)' : 'rgba(255,255,255,0.72)',
  fillStrong: isDark ? 'rgba(18,26,46,0.9)' : 'rgba(255,255,255,0.9)',
  edge: isDark ? 'rgba(255,255,255,0.08)' : 'rgba(255,255,255,0.95)',
  shadow: isDark ? '0px 8px 24px rgba(0,0,0,0.35)' : '0px 8px 24px rgba(15,23,42,0.07)',
  shadowLift: isDark ? '0px 12px 32px rgba(0,0,0,0.45)' : '0px 12px 32px rgba(15,23,42,0.12)',
};

/** Gradients used by the orb and the hero cards. */
export const gradients = {
  orb: ['#5FD6C7', '#1E8C80', '#0B4F49'] as const,
  orbListening: ['#7FE3D6', '#2BB3A3', '#145E57'] as const,
  orbSpeaking: ['#8FD3FF', '#2B9BB3', '#0F4F66'] as const,
  hero: isDark ? (['#16243A', '#0B1020'] as const) : (['#E3F3F0', '#F8F6F1'] as const),
  sheen: ['rgba(255,255,255,0)', 'rgba(255,255,255,0.45)', 'rgba(255,255,255,0)'] as const,
};

export const priorityColor: Record<string, string> = {
  URGENT: colors.danger,
  HIGH: colors.warn,
  NORMAL: colors.info,
  LOW: '#7A8594',
};

export const prioritySoft: Record<string, string> = {
  URGENT: colors.dangerSoft,
  HIGH: colors.warnSoft,
  NORMAL: colors.infoSoft,
  LOW: colors.surfaceAlt,
};

export const priorityLabel: Record<string, string> = {
  URGENT: 'Urgent',
  HIGH: 'Important',
  NORMAL: 'Normal',
  LOW: 'Low',
};

export const kindLabel: Record<string, string> = {
  TASK: 'Task',
  MEETING: 'Meeting',
  CALL: 'Call',
  PAYMENT: 'Payment reminder',
  FOLLOW_UP: 'Follow-up',
  APPROVAL: 'Approval',
};

export const kindIcon: Record<string, string> = {
  TASK: 'checkbox-outline',
  MEETING: 'people-outline',
  CALL: 'call-outline',
  PAYMENT: 'card-outline',
  FOLLOW_UP: 'return-up-forward-outline',
  APPROVAL: 'ribbon-outline',
};

/** Tone names used by stat tiles and charts coming from the server. */
export const tone: Record<string, { fg: string; bg: string }> = {
  accent: { fg: colors.accent, bg: colors.accentSoft },
  info: { fg: colors.info, bg: colors.infoSoft },
  success: { fg: colors.success, bg: colors.successSoft },
  danger: { fg: colors.danger, bg: colors.dangerSoft },
  warn: { fg: colors.warn, bg: colors.warnSoft },
  muted: { fg: colors.muted, bg: colors.surfaceAlt },
};

// Poppins everywhere (loaded in app/_layout.tsx); Devanagari falls back to the phone's own Noto Sans Devanagari.
// Android needs the family per weight, so fontFor() maps a fontWeight to the right file; Txt applies it automatically.
export const fonts = {
  regular: 'Poppins_400Regular',
  medium: 'Poppins_500Medium',
  semibold: 'Poppins_600SemiBold',
  bold: 'Poppins_700Bold',
  /** Headings (kept under the old name so nothing else changes). */
  serif: 'Poppins_600SemiBold',
};

export function fontFor(weight?: string | number): string {
  const w = String(weight ?? '400');
  if (w === '700' || w === '800' || w === '900' || w === 'bold') return fonts.bold;
  if (w === '600') return fonts.semibold;
  if (w === '500') return fonts.medium;
  return fonts.regular;
}

// 16 px cards (the brief), 8-pt grid.
export const radius = { sm: 10, md: 12, lg: 16, xl: 24 };

export const shadow = {
  shadowColor: '#000000',
  shadowOpacity: isDark ? 0.3 : 0.06,
  shadowRadius: 14,
  shadowOffset: { width: 0, height: 4 },
  elevation: isDark ? 0 : 2,
};
