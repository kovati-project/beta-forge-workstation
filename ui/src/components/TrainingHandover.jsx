import './TrainingHandover.css';

// The last step's settings to copy: a heading, what to do with them, and the text.
export function TrainingHandover({ title, code, children }) {
  return (
    <div className="training-handover">
      <div className="handover-title">{title}</div>
      <p className="handover-text">{children}</p>
      {code && (
        // Focusable, so that a long line can be scrolled with the keyboard.
        <pre className="handover-code" role="region" aria-label={title} tabIndex={0}>{code}</pre>
      )}
    </div>
  );
}
