/**
 * The chat, kept (11 Dec 2026, his "I scroll up and half my chat is gone"): every line the chat shows is saved on the
 * server (encrypted, his own, POST /chat/lines/), and the chat screen loads it a day at a time: today's earlier lines
 * when it opens, the day before each time he scrolls to the top (GET /chat/lines/?before=YYYY-MM-DD). Clear only
 * clears the screen; the lines stay on the server (Settings can delete them).
 */
import { useCallback, useEffect, useRef, useState } from 'react';

import { api } from './api';

export interface ChatLine {
  id: string;
  role: 'user' | 'jarvis';
  text: string;
  tone?: 'error' | 'saved';
  at: number;
}

export interface ChatDay {
  day: string; // YYYY-MM-DD
  lines: ChatLine[];
}

const FLUSH_AFTER_MS = 1500;
const BATCH = 100;

export function useChatHistory(signedIn: boolean) {
  /** Earlier days and today's lines from before this session, oldest day first. */
  const [days, setDays] = useState<ChatDay[]>([]);
  const [more, setMore] = useState(true);
  const [loading, setLoading] = useState(false);
  const daysRef = useRef<ChatDay[]>([]);
  const loadingRef = useRef(false);
  const moreRef = useRef(true);
  const outbox = useRef<ChatLine[]>([]);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  // The next try calls the latest flush through this ref (a function cannot name itself before it is declared).
  const flushRef = useRef<() => Promise<void>>(async () => undefined);
  const flush = useCallback(async () => {
    timer.current = null;
    if (!outbox.current.length) return;
    const batch = outbox.current.splice(0, BATCH);
    try {
      await api('/chat/lines/', { method: 'POST', body: { lines: batch }, timeoutMs: 15000 });
    } catch {
      outbox.current.unshift(...batch); // kept for the next try; the server keeps each line once
      if (!timer.current) timer.current = setTimeout(() => void flushRef.current(), 30_000);
      return;
    }
    if (outbox.current.length) void flushRef.current();
  }, []);
  useEffect(() => {
    flushRef.current = flush;
  }, [flush]);

  /** A line the chat just showed: saved on the server a moment later, with the others said meanwhile. */
  const keep = useCallback((line: ChatLine) => {
    if (!signedIn || !line.text.trim()) return;
    outbox.current.push(line);
    if (!timer.current) timer.current = setTimeout(() => void flush(), FLUSH_AFTER_MS);
  }, [signedIn, flush]);

  /** The day before the oldest one on screen (today's earlier lines first). `shown`: the ids already on screen. */
  const loadOlder = useCallback(async (shown: Set<string> = new Set()) => {
    if (!signedIn || loadingRef.current || !moreRef.current) return;
    loadingRef.current = true;
    setLoading(true);
    try {
      const before = daysRef.current[0]?.day;
      const r = await api<{ day: string | null; lines: ChatLine[]; older: boolean }>(`/chat/lines/${before ? `?before=${before}` : ''}`);
      if (r.data.day) {
        const lines = r.data.lines.filter((l) => !shown.has(l.id)).map((l) => ({ ...l, tone: l.tone || undefined }));
        daysRef.current = [{ day: r.data.day, lines }, ...daysRef.current];
        setDays(daysRef.current);
      }
      moreRef.current = Boolean(r.data.day) && r.data.older;
      setMore(moreRef.current);
    } catch {
      // offline: he can scroll up again later
    } finally {
      loadingRef.current = false;
      setLoading(false);
    }
  }, [signedIn]);

  /** Clear: the screen only. Scrolling up brings the kept days back. */
  const hide = useCallback(() => {
    daysRef.current = [];
    setDays([]);
    moreRef.current = true;
    setMore(true);
  }, []);

  useEffect(() => {
    if (signedIn) return undefined;
    outbox.current = [];
    const kick = setTimeout(hide, 0); // signed out: nothing of the last person's chat stays on the screen
    return () => clearTimeout(kick);
  }, [signedIn, hide]);

  /** Settings → delete the chat: every kept line goes from the server, and nothing still waiting here is sent after. */
  const forgetAll = useCallback(async (): Promise<number> => {
    outbox.current = [];
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    hide();
    const r = await api<{ forgotten: number }>('/chat/lines/', { method: 'DELETE' });
    return r.data.forgotten ?? 0;
  }, [hide]);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  return { days, more, loading, keep, loadOlder, hide, flush, forgetAll };
}

/** "Today", "Yesterday", or the day as people say it ("Tue, 9 Dec"). */
export function dayHeading(day: string): string {
  const d = new Date(`${day}T00:00:00`);
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const diff = Math.round((today.getTime() - d.getTime()) / 86_400_000);
  if (diff === 0) return 'Today';
  if (diff === 1) return 'Yesterday';
  return d.toLocaleDateString('en-IN', { weekday: 'short', day: 'numeric', month: 'short' });
}
