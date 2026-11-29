/** One short line about an item, the way JARVIS says it when he taps one (29 Nov 2026): what it is and when, in
 *  English and in Hindi, never more. "Meeting with Sharma ji, today 6 PM." / "Meeting with Sharma ji, आज 6 बजे।" */
import { dayLabel, dayLabelHi, timeLabelHi, timeOf } from './format';
import type { TaskItem } from './types';

const KIND_HI: Record<string, string> = { MEETING: 'मीटिंग', CALL: 'कॉल', TASK: 'काम', PAYMENT: 'पेमेंट', FOLLOW_UP: 'फ़ॉलो-अप', APPROVAL: 'अप्रूवल' };

function hhmm(iso: string): string {
  const d = new Date(iso);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

export function describeItem(item: TaskItem): { en: string; hi: string } {
  const at = item.scheduled_start ?? item.due_at;
  const day = item.due_date ?? (at ? at.slice(0, 10) : '');
  const whenEn = at ? `${dayLabel(day)} ${timeOf(at)}`.trim() : item.due_label || (day ? dayLabel(day) : '');
  const whenHi = at ? `${dayLabelHi(day)} ${timeLabelHi(hhmm(at))}`.trim() : day ? dayLabelHi(day) : item.due_label || '';
  const who = item.assignee?.type !== 'MD' && item.assignee?.staff_name ? item.assignee.staff_name : '';
  const late = item.overdue ? { en: ', late', hi: ', लेट' } : { en: '', hi: '' };
  const whoEn = who ? ` · ${who}` : '';
  const whoHi = who ? ` · ${who} के पास` : '';
  const kindHi = KIND_HI[item.kind] ?? 'काम';
  return {
    en: `${item.title}${whenEn ? `, ${whenEn}` : ''}${late.en}${whoEn}.`,
    hi: `${item.title}, ${kindHi}${whenHi ? `, ${whenHi}` : ''}${late.hi}${whoHi}।`,
  };
}
