import './Btn.css';

// The text is the children, or `label` (several call sites pass `label="..."`;
// without this they rendered as empty buttons).
export function Btn({ variant = 'gray', size = 'md', disabled = false, label, children, ...props }) {
  return (
    <button 
      className={`btn btn-${variant} btn-${size}`}
      disabled={disabled}
      {...props}
    >
      {children ?? label}
    </button>
  );
}
