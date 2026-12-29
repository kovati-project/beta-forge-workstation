import { useActivity } from '../hooks/useActivity';
import { Tag } from './Tag';
import { Panel } from './Panel';
import { retryNote } from '../utils/apiErrors';
import './ActivityFeed.css';

function formatTimestamp(ts) {
  if (!ts) return '—';
  
  const date = new Date(ts * 1000);
  const now = new Date();
  const diff = Math.floor((now - date) / 1000);
  
  const days = Math.floor(diff / 86400);
  
  // Same day, different time
  if (date.toDateString() === now.toDateString()) {
    return date.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hour12: false });
  }
  
  // Yesterday
  const yesterday = new Date(now);
  yesterday.setDate(yesterday.getDate() - 1);
  if (date.toDateString() === yesterday.toDateString()) {
    return 'Yest';
  }
  
  // Older
  if (days > 0) return `${days}d`;
  
  return date.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hour12: false });
}

// Tag colour of each event type the Loadout Manager logs (log_event in
// loadout-manager/); test_ui_activity_types.py checks that none is missing. A
// type not listed (an old one in a saved log) is gray.
const TYPE_VARIANTS = {
  alert: 'amber',
  alert_notify: 'amber',
  backup: 'green',
  loadout: 'cyan',
  model: 'purple',
  service: 'amber',
  storage: 'red',
  vector: 'red',
};

export function ActivityFeed() {
  const { activity, error } = useActivity();

  const events = activity?.events || [];

  return (
    <Panel title="ACTIVITY">
      <div className="activity-feed">
        {error && (
          <div className="activity-error">{retryNote(error)}</div>
        )}
        {events.length === 0 ? (
          // `activity` is null until the first answer: nothing is known yet.
          !error && <div className="activity-empty">{activity ? 'No recent activity' : 'Loading activity…'}</div>
        ) : (
          events.map((event, idx) => (
            <div key={idx} className="activity-item">
              <div className="activity-timestamp">
                {formatTimestamp(event.ts)}
              </div>
              <Tag variant={TYPE_VARIANTS[event.type]}>
                {event.type}
              </Tag>
              <div className="activity-detail">
                {event.detail}
              </div>
            </div>
          ))
        )}
      </div>
    </Panel>
  );
}
