import { useInFlight } from '../hooks/useInFlight';

// A button for an action that takes a while. While `busy` it is aria-disabled,
// not disabled: a disabled button loses the keyboard focus. A click then does
// nothing (Enter and Space are clicks, and so is Enter in a field of a form), and
// neither does a second click before `busy` has rendered, as long as `onClick`
// returns the action's promise. `disabled` is for every other reason; `busy` wins
// over it. Without `busy` this is a plain button.
export function BusyButton({ busy, disabled = false, onClick, ...props }) {
  const clicks = useInFlight();
  if (busy === undefined) return <button {...props} disabled={disabled} onClick={onClick} />;
  return (
    <button
      {...props}
      disabled={disabled && !busy}
      aria-disabled={busy || props['aria-disabled'] || undefined}
      aria-busy={busy || undefined}
      onClick={(event) => {
        if (busy) event.preventDefault();
        else clicks.run('click', () => onClick?.(event));
      }}
    />
  );
}
