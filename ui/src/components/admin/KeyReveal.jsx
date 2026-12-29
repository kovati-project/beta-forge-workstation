// A key that was just made. It is shown this once, so whatever else the page shows,
// it has to show this.
export function KeyReveal({ createdKey }) {
  if (!createdKey) return null;
  return (
    <div className="key-reveal">
      <p>Key generated — copy it now, it will not be shown again:</p>
      <code className="key-value">{createdKey.key}</code>
    </div>
  );
}
