import { useInFlight } from '../hooks/useInFlight';
import { Btn } from './Btn';
import './RefreshButton.css';

// The Refresh control of a panel that loads once (#287). `what` names the data
// for screen readers ("Refresh secrets"). `row` puts it on a line of its own,
// right-aligned, at the top of a panel that has no header row to put it in.
// `retry` is for a panel whose last load failed: the same control, labelled
// Retry ("Retry storage summary"), so it says what clicking it does.
// While it loads (or is `disabled`) it is aria-disabled, not disabled: a disabled
// button loses the keyboard focus. A click then does nothing.
export function RefreshButton({ onClick, refreshing = false, disabled = false, what, row = false, retry = false }) {
  const verb = retry ? 'Retry' : 'Refresh';
  const off = disabled || refreshing;
  const clicks = useInFlight(); // two clicks before `refreshing` renders
  const button = (
    <Btn
      size="sm"
      onClick={(event) => { if (!off) clicks.run('click', () => onClick(event)); }}
      aria-disabled={off || undefined}
      aria-label={what ? `${verb} ${what}` : undefined}
      aria-busy={refreshing || undefined}
    >
      {refreshing ? (retry ? 'Retrying…' : 'Refreshing…') : verb}
    </Btn>
  );
  return row ? <div className="refresh-row">{button}</div> : button;
}
