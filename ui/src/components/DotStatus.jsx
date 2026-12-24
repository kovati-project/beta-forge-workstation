import { COLOUR_NAMES, statusColor } from '../utils/statusColor';
import './DotStatus.css';

// Takes a colour name ('green', 'gray', ...) or a service status ('running',
// 'stopped', ...). Callers passed statuses, which had no CSS class, so the dot
// was invisible (#288).
export function DotStatus({ status = 'gray' }) {
  const colour = COLOUR_NAMES.includes(status) ? status : statusColor(status);
  return <span className={`dot-status dot-${colour}`}></span>;
}
