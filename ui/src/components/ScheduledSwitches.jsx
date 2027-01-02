import { useState } from 'react';
import { getSchedule } from '../utils/loadoutAPI';
import { localTime } from '../utils/localTime';
import { usePoll } from '../hooks/usePoll';
import { useSeen } from '../hooks/useSeen';
import { LiveStatus } from './LiveStatus';
import { Panel } from './Panel';
import { Tag } from './Tag';
import { Unavailable } from './Unavailable';
import './ScheduledSwitches.css';
import './StackedAlerts.css';

export const SCHEDULE_POLL_MS = 30000; // the scheduler looks every 30 s

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']; // main.py: Mon=0

// No days, or an empty list, is every day to the scheduler.
const daysText = (days) => (!days?.length || DAYS.every((_, i) => days.includes(i))
  ? 'Every day'
  : days.map((day) => DAYS[day] ?? `day ${day}`).join(', '));

// last_run and last_missed are Unix seconds.
const at = (seconds) => localTime(seconds * 1000);

// With the date when that was not today: the list stays for as long as reads fail.
const readTime = (ms) => {
  const date = new Date(ms);
  return date.toDateString() === new Date().toDateString() ? date.toLocaleTimeString() : date.toLocaleString();
};

// last_status is "running", "fired" or "failed"; a refused switch is a failed one
// whose last_error starts with "refused: ".
function LastResult({ entry }) {
  const { last_status: status, last_error: raw, last_run: ran } = entry;
  const error = raw && typeof raw !== 'string' ? JSON.stringify(raw) : raw; // from a file
  if (!status && !ran) return 'Not run yet';
  const refused = status === 'failed' && error?.startsWith('refused: ');
  const [variant, label] = {
    running: ['cyan', 'Switching'],
    fired: ['green', 'Switched'],
    failed: ['red', refused ? 'Refused' : 'Failed'],
  }[status] ?? ['gray', status || 'Result not recorded'];
  const reason = refused ? error.slice('refused: '.length) : error;
  return (
    <>
      <Tag variant={variant}>{label}</Tag>
      {ran && <span className="schedule-when">{at(ran)}</span>}
      {reason && <div className="schedule-reason">{reason}</div>}
    </>
  );
}

function lastMissed({ last_missed: missed, missed_count: count }) {
  if (!missed) return 'None recorded';
  return count > 1 ? `${count} runs, the latest ${at(missed)}` : at(missed);
}

// `loadouts` is the current list, or null while it is not known.
function ScheduleTable({ entries, loadouts }) {
  return (
    // The roles are explicit for the stacked layout on phones (StackedAlerts.css).
    <table className="schedule-table stacked-alerts" role="table" aria-label="Scheduled switches">
      <thead role="rowgroup">
        <tr role="row">
          <th role="columnheader">Loadout</th>
          <th role="columnheader">Time</th>
          <th role="columnheader">Days</th>
          <th role="columnheader">Last result</th>
          <th role="columnheader">Last missed run</th>
        </tr>
      </thead>
      <tbody role="rowgroup">
        {entries.map((entry) => (
          <tr role="row" key={entry.id}>
            <td role="cell" className="schedule-loadout stacked-title">
              {entry.profile}
              {loadouts && !loadouts.some((l) => l.name === entry.profile) && (
                <div className="schedule-reason">Unknown loadout: there is none with this name</div>
              )}
              {/* As the scheduler: an entry without the field is on. */}
              {'enabled' in entry && !entry.enabled && (
                <div><Tag>Off: does not run</Tag></div>
              )}
            </td>
            <td role="cell" data-label="Time">{entry.time}</td>
            <td role="cell" data-label="Days">{daysText(entry.days)}</td>
            <td role="cell" data-label="Last result"><LastResult entry={entry} /></td>
            <td role="cell" data-label="Last missed run">{lastMissed(entry)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function ScheduledSwitches({ loadouts }) {
  // The last answer that could be read, and when. A failed refresh leaves it on screen.
  const [list, setList] = useState(null); // { schedule, timezone, readAt }
  const [error, setError] = useState(null);
  const seen = useSeen(list !== null);

  usePoll(async ({ active, signal }) => {
    try {
      const data = await getSchedule({ signal });
      if (!active()) return;
      setList({ ...data, readAt: Date.now() });
      setError(null);
    } catch (e) {
      if (active()) setError(e.message || 'no answer');
    }
  }, SCHEDULE_POLL_MS);

  const notice = error && (
    <Unavailable
      what="scheduled switches"
      reason={list ? `${error}. Showing the list read at ${readTime(list.readAt)}.` : error}
    />
  );
  const rows = list?.schedule.length > 0;

  return (
    <Panel
      title="Scheduled switches"
      subtitle={rows && `Times of day are in ${list.timezone}; dates of past runs are in this browser's time.`}
    >
      {list === null && error === null && <div className="loading">Loading scheduled switches...</div>}
      <LiveStatus>{seen && notice}</LiveStatus>
      {!seen && notice}
      {list && !rows && <div className="schedule-none">No loadout switches are scheduled.</div>}
      {rows && <ScheduleTable entries={list.schedule} loadouts={loadouts} />}
    </Panel>
  );
}
