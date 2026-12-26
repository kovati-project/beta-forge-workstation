import { Btn } from './Btn';
import './RefreshButton.css';

// The Refresh control of a panel that loads once (#287). `what` names the data
// for screen readers ("Refresh secrets"). `row` puts it on a line of its own,
// right-aligned, at the top of a panel that has no header row to put it in.
// `retry` is for a panel whose last load failed: the same control, labelled
// Retry ("Retry storage summary"), so it says what clicking it does.
export function RefreshButton({ onClick, refreshing = false, disabled = false, what, row = false, retry = false }) {
  const verb = retry ? 'Retry' : 'Refresh';
  const button = (
    <Btn
      size="sm"
      onClick={onClick}
      disabled={disabled || refreshing}
      aria-label={what ? `${verb} ${what}` : undefined}
      aria-busy={refreshing || undefined}
    >
      {refreshing ? (retry ? 'Retrying…' : 'Refreshing…') : verb}
    </Btn>
  );
  return row ? <div className="refresh-row">{button}</div> : button;
}
