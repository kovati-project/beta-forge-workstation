import { useEffect, useId, useRef } from 'react';
import { focusables, trapTab } from '../utils/focus';
import './Modal.css';

// The one dialog shell (#286): role="dialog" + aria-modal, labelled by its title,
// Escape closes, Tab stays inside, and focus goes back to whatever opened it.
//
// A click on the backdrop does nothing unless `closeOnBackdrop` is set: a form or a
// one-time token must not vanish because the pointer slipped outside the box.
//
// `title` renders an <h2> that labels the dialog; a caller with its own heading
// passes `labelledBy` with that heading's id instead.
export function Modal({
  title,
  labelledBy,
  onClose,
  closeOnBackdrop = false,
  className = '',
  overlayClassName = '',
  children,
}) {
  const ref = useRef(null);
  const titleId = useId();

  useEffect(() => {
    const opener = document.activeElement;
    const box = ref.current;
    // First focusable field or button, else the dialog itself.
    const first = focusables(box)[0];
    (first || box)?.focus();
    return () => {
      if (opener && typeof opener.focus === 'function' && document.contains(opener)) opener.focus();
    };
  }, []);

  const onKeyDown = (e) => {
    if (e.key === 'Escape') {
      e.stopPropagation();
      onClose?.();
      return;
    }
    trapTab(e, ref.current);
  };

  return (
    <div
      className={`modal-backdrop ${overlayClassName}`.trim()}
      onMouseDown={(e) => {
        if (closeOnBackdrop && e.target === e.currentTarget) onClose?.();
      }}
    >
      <div
        ref={ref}
        className={`modal-box ${className}`.trim()}
        role="dialog"
        aria-modal="true"
        aria-labelledby={labelledBy || (title ? titleId : undefined)}
        tabIndex={-1}
        onKeyDown={onKeyDown}
      >
        {title && <h2 id={titleId} className="modal-title">{title}</h2>}
        {children}
      </div>
    </div>
  );
}
