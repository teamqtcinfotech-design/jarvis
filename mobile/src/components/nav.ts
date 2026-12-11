/** The task lists, as menu items (phone drawer) or rail icons (tablet). One place, so counts never differ. */
import type { DrawerItem } from './Drawer';
import type { EngineValueLite } from './navTypes';
import { mdWord } from '@/lib/names';
import { colors } from '@/lib/theme';
import type { Dashboard, SessionUser } from '@/lib/types';

const open = (items: { status: string }[] | undefined) => (items ?? []).filter((t) => t.status !== 'COMPLETED' && t.status !== 'CANCELLED').length;

export function navItems(user: SessionUser, data: Dashboard | null, engine: EngineValueLite): DrawerItem[] {
  const isMD = user.role === 'MD';
  const md = mdWord(data);
  const pending = data?.requests.filter((r) => r.state === 'PENDING').length ?? 0;
  const privateCount = data ? [...data.overdue, ...data.today, ...data.upcoming, ...data.anytime].filter((t) => t.scope === 'private').length : 0;
  // Plain words a child can follow (his ask, 10 Dec 2026), in three groups: my work, my team, inbox.
  return [
    { key: 'today', label: 'Today', icon: 'today-outline', count: data?.today.length, group: 'work' },
    { key: 'late', label: 'Late', icon: 'alert-circle-outline', count: data?.overdue.length, tone: colors.danger, group: 'work' },
    { key: 'upcoming', label: 'Coming up', icon: 'calendar-outline', count: data?.upcoming.length, group: 'work' },
    { key: 'nodate', label: 'No date yet', icon: 'infinite-outline', count: data?.anytime.length, group: 'work' },
    // Everyone has personal items now (theirs alone), and everyone can give work to anyone on the team.
    { key: 'private', label: 'Personal', icon: 'lock-closed-outline', count: privateCount, detail: 'Only you see these', group: 'work' },
    { key: 'given', label: 'Work I gave', icon: 'people-outline', count: open(data?.given_tasks), detail: 'With how far each one got', group: 'team' },
    // Work for the MD goes straight onto his list now; a request from before that still waits is listed until it is settled.
    ...(pending
      ? [{ key: 'requests', label: isMD ? 'Waiting for my OK' : `Waiting for ${md}`, icon: 'hand-left-outline', count: pending, tone: colors.accent, group: 'team' as const }]
      : []),
    ...(isMD
      ? [
          { key: 'team', label: 'Team’s work', icon: 'git-network-outline', count: open(data?.team_tasks), detail: 'Everyone’s work in one list', group: 'team' as const },
        ]
      : [
          { key: 'md_tasks', label: `${md}’s work from me`, icon: 'person-outline', count: open(data?.md_tasks), group: 'team' as const },
          { key: 'busy', label: `When ${md} is busy`, icon: 'time-outline', group: 'team' as const },
        ]),
    { key: 'staff', label: 'Given to staff', icon: 'briefcase-outline', count: open(data?.delegated), group: 'team' },
    // The company's staff panel and its partner / franchise records (TaskPanel, Nov 2026).
    { key: 'staff_panel', label: 'Staff list', icon: 'id-card-outline', detail: 'Everyone, their work and progress', group: 'team' },
    ...(isMD ? [{ key: 'company_panel', label: 'Partners & franchise', icon: 'business-outline', detail: 'Company records, view only', group: 'team' as const }] : []),
    { key: 'messages', label: 'Messages', icon: 'chatbubbles-outline', count: data?.messages_unseen || undefined, detail: 'Sent and received', group: 'inbox' },
    { key: 'held', label: 'Missed while busy', icon: 'notifications-outline', count: engine.held.length, tone: colors.danger, detail: 'Kept quiet for you', group: 'inbox' },
    { key: 'updates', label: 'Updates', icon: 'newspaper-outline', count: engine.news?.length, detail: 'Small news and decisions', group: 'inbox' },
    { key: 'cancelled', label: 'Deleted', icon: 'trash-outline', detail: 'Last 30 days · bring back', group: 'inbox' },
    { key: 'briefing', label: 'Morning brief', icon: 'sunny-outline', group: 'foot' },
    { key: 'settings', label: 'Settings', icon: 'settings-outline', group: 'foot' },
  ];
}

/** Which server data view a list key maps to (for the tablet workspace). */
export const VIEW_FOR_KEY: Record<string, string> = {
  today: 'today', late: 'late', upcoming: 'upcoming', nodate: 'nodate', private: 'private', requests: 'requests',
  pa: 'pa', mg: 'pa', given: 'pa', md_tasks: 'pa', team: 'pa', busy: 'busy', staff: 'staff', cancelled: 'cancelled',
  messages: 'messages',
};
