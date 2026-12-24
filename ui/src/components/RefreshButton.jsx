import { Btn } from './Btn';
import './RefreshButton.css';

// The Refresh control of a panel that loads once (#287). `what` names the data
// for screen readers ("Refresh secrets"). `row` puts it on a line of its own,
// right-aligned, at the top of a panel that has no header row to put it in.
export function RefreshButton({ onClick, refreshing = false, disabled = false, what, row = false }) {
  const button = (
    <Btn
      size="sm"
      onClick={onClick}
      disabled={disabled || refreshing}
      aria-label={what ? `Refresh ${what}` : undefined}
      aria-busy={refreshing || undefined}
    >
      {refreshing ? 'Refreshing…' : 'Refresh'}
    </Btn>
  );
  return row ? <div className="refresh-row">{button}</div> : button;
}
