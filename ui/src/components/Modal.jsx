import { useEffect, useId, useRef } from 'react';
import { focusables, returnFocus, trapTab } from '../utils/focus';
import './Modal.css';

// The one dialog shell (#286): role="dialog" + aria-modal, labelled by its title,
// Escape closes, Tab stays inside, and focus goes back to whatever opened it, or
// to the main region if a confirmed action removes that control.
//
// A click on the backdrop does nothing unless `closeOnBackdrop` is set: a form or a
// one-time token must not vanish because the pointer slipped outside the box.
//
// `title` renders an <h2> that labels the dialog; a caller with its own heading
// passes `labelledBy` with that heading's id instead. `describedBy` is the id of the
// text to read out with the title, for when focus starts below it.
export function Modal({
  title,
  labelledBy,
  describedBy,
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
    // Back to the opener, or to the page when the opener is gone (utils/focus.js).
    return () => returnFocus(opener);
  }, []);

  const onKeyDown = (e) => {
    if (e.key === 'Escape') {
      e.stopPropagation();
      onClose?.();
      return;
    }
    trapTab(e, ref.current);
  };

  // Focus can fall to <body>: a notice over the dialog is dismissed, or the focused
  // button is disabled or removed. Keys then miss the dialog, so take them here.
  const keyHandler = useRef(onKeyDown);
  useEffect(() => { keyHandler.current = onKeyDown; });
  useEffect(() => {
    const onLostKey = (e) => {
      const onTop = [...document.querySelectorAll('.modal-box')].pop() === ref.current;
      if (e.target === document.body && onTop) keyHandler.current(e);
    };
    document.addEventListener('keydown', onLostKey);
    return () => document.removeEventListener('keydown', onLostKey);
  }, []);

  return (
    <div
      className={`modal-backdrop ${overlayClassName}`.trim()}
      onMouseDown={(e) => {
        if (e.target !== e.currentTarget) return;
        e.preventDefault(); // else the press takes the focus out of the dialog
        if (closeOnBackdrop) onClose?.();
      }}
    >
      <div
        ref={ref}
        className={`modal-box ${className}`.trim()}
        role="dialog"
        aria-modal="true"
        aria-labelledby={labelledBy || (title ? titleId : undefined)}
        aria-describedby={describedBy}
        tabIndex={-1}
        onKeyDown={onKeyDown}
      >
        {title && <h2 id={titleId} className="modal-title">{title}</h2>}
        {children}
      </div>
    </div>
  );
}
