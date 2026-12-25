import './Toggle.css';

// `disabled` normally takes the switch out of the tab order. With `keepFocus` it
// is only aria-disabled and ignores changes: a browser drops focus to <body> when
// the focused control is disabled.
export function Toggle({ checked = false, disabled = false, keepFocus = false, busy = false, onChange, title, ...props }) {
  const handleChange = (e) => {
    if (!disabled) onChange?.(e.target.checked);
  };
  return (
    <label className={`toggle ${checked ? 'toggle-checked' : ''} ${disabled ? 'toggle-disabled' : ''}`} title={title}>
      {/* A switch to assistive tech; the caller names it with aria-label (#286). */}
      <input
        type="checkbox"
        role="switch"
        checked={checked}
        disabled={disabled && !keepFocus}
        aria-disabled={(disabled && keepFocus) || undefined}
        aria-busy={busy || undefined}
        onChange={handleChange}
        {...props}
      />
      <span className="toggle-track">
        <span className="toggle-thumb"></span>
      </span>
    </label>
  );
}
