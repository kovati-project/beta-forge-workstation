import { BusyButton } from './BusyButton';
import './Btn.css';

// The text is the children, or `label` (several call sites pass `label="..."`;
// without this they rendered as empty buttons). `busy` is BusyButton's.
export function Btn({ variant = 'gray', size = 'md', label, children, ...props }) {
  return (
    <BusyButton
      className={`btn btn-${variant} btn-${size}`}
      {...props}
    >
      {children ?? label}
    </BusyButton>
  );
}
