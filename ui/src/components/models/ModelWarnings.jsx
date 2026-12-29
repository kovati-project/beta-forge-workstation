// The API's `warning` of a model row is long and the same in many rows, so each
// distinct text stands once above the table and the rows point to it.
export function WarningNotes({ warnings, idBase, shown }) {
  return warnings.map((text, i) => text !== shown && (
    <div key={text} id={idBase && `${idBase}-${i}`} className="warning-banner">
      {warnings.length > 1 && `Note ${i + 1}: `}{text}
    </div>
  ));
}

export function WarningLine({ warnings, warning }) {
  const where = warnings.length > 1 ? `note ${warnings.indexOf(warning) + 1}` : 'see';
  return <div className="model-warning">vLLM cannot load this model ({where} above)</div>;
}

// The API's `skipped` of a model list: entries it could not list (a link loop,
// a broken link, a folder it cannot read), each with a fixed `reason` that reads
// after the name. The rest of the list is shown as usual.
export function SkippedEntries({ skipped }) {
  if (!skipped?.length) return null;
  return (
    <div className="warning-banner skipped-entries">
      Not listed here:
      <ul>
        {skipped.map((s) => (
          <li key={s.name}><code>{s.name}</code> {s.reason}</li>
        ))}
      </ul>
    </div>
  );
}
