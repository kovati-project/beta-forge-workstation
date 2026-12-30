import { useState, useEffect, useRef, useCallback } from 'react';
import { getLocalModels, registerLocalModel } from '../../utils/resourcesAPI';
import { Btn } from '../Btn';
import { LiveStatus } from '../LiveStatus';
import { distinctWarnings } from '../../utils/models';
import { SkippedEntries, WarningLine, WarningNotes } from './ModelWarnings';
import { errorNotice, noAnswer, noticeKind } from '../../utils/apiErrors';
import { useDialogs } from '../../hooks/useDialogs';
import { useDeliveredFailure } from '../../hooks/useDeliveredFailure';

const FORMAT_LABELS = {
  hf: 'HF',
  adapter: 'LoRA adapter',
  gguf: 'GGUF',
  safetensors: 'safetensors',
};

export function LocalModelsSection({ refreshKey, onScan }) {
  const [data, setData]         = useState(null);    // null until a scan is answered
  const [scanFailed, setScanFailed] = useState(false);  // the last scan: `data` may be an older one
  const [scannedFor, setScannedFor] = useState(null);  // refreshKey of the last finished scan
  const [rescanning, setRescanning] = useState(false);
  const [error, setError]       = useState(null);
  const [names, setNames]       = useState({});      // { path: name to register as }
  const [busy, setBusy]         = useState(null);    // path being registered
  const [warning, setWarning]   = useState(null);    // what the last Register answered with
  // An error that follows the user's action (Rescan, Register, a finished
  // download) is an alert, read again when it repeats; the first scan's is page
  // content.
  const failed = useDeliveredFailure();
  const { notifyIfGone } = useDialogs();
  const { deliver, forget } = failed;
  const latest = useRef(0);                          // the newest scan
  const current = useRef(refreshKey);                // refreshKey now, also for a Register begun earlier

  // The effect's scan sets no state synchronously (#288): "Scanning…" is derived
  // from whether the scan for the current refreshKey has finished. Only the newest
  // scan counts: an older one that ends later, failed or not, is dropped.
  const scan = useCallback((asked) => {
    latest.current += 1;
    const mine = latest.current;
    return getLocalModels().then((d) => {
      if (mine !== latest.current) return;
      setData(d);
      setScanFailed(false);
      setError(null);
      forget();
      setScannedFor(current.current);
    }, (e) => {
      if (mine !== latest.current) return;
      setScanFailed(true);
      setError(e.message);
      if (asked) deliver('error');
      else forget();
      setScannedFor(current.current);
    });
  }, [deliver, forget]);

  const mountKey = useRef(refreshKey);
  useEffect(() => {
    current.current = refreshKey;
    scan(refreshKey !== mountKey.current);
  }, [scan, refreshKey]);

  const rescan = async () => {
    setRescanning(true);
    setError(null);
    try {
      await scan(true);
    } finally {
      setRescanning(false);
    }
  };
  const scanning = rescanning || scannedFor !== refreshKey;

  const handleRegister = async (m) => {
    const name = (names[m.path] ?? m.name).trim();
    setBusy(m.path);
    setError(null);
    setWarning(null);
    try {
      const result = await registerLocalModel(m.path, name);
      const said = result?.warning ? `Registered "${name}". ${result.warning}` : null;
      setWarning(said && { said, text: result.warning });
      await rescan();
      onScan?.();
      if (said) notifyIfGone(said, { kind: 'warning' });
    } catch (e) {
      const said = errorNotice(`registering "${name}"`, e);
      notifyIfGone(said, { kind: noticeKind(e) });
      if (!noAnswer(e)) {
        setError(e.message);
        deliver('error');
        return;
      }
      // No answer: it may be registered. Said in amber, where a scan does not
      // clear it, and the scan says whether it is there.
      setWarning({ said });
      await rescan();
      onScan?.();
    } finally {
      setBusy(null);
    }
  };

  const warnings = distinctWarnings(data?.models);
  const roots = data?.roots?.length ? data.roots : ['/data/models', '/data/checkpoints'];
  let emptyText = `No models found under ${roots.join(' or ')}`;
  if (scanning) emptyText = 'Scanning…';
  else if (scanFailed) emptyText = 'Local models could not be read';

  return (
    <div className="vllm-section">
      <div className="local-header">
        <div className="vllm-section-header">Local Models</div>
        <Btn size="sm" onClick={() => { setWarning(null); onScan?.(); return rescan(); }} busy={scanning}>
          {scanning ? 'Scanning…' : 'Rescan'}
        </Btn>
      </div>

      <div className="local-note">
        Models already on the workstation, including fine-tuned checkpoints. To use your
        own with vLLM, copy its folder (Hugging Face format, with a{' '}
        <code>config.json</code>) onto the host (scp, rsync or a USB drive) under{' '}
        <code>/data/models/vllm/&lt;name&gt;/</code>. When the copy has finished, press
        Rescan: the model is then listed under Ready for vLLM. Folders with{' '}
        <code>config.json</code>,{' '}
        <code>*.safetensors</code> or <code>*.gguf</code> files elsewhere under{' '}
        <code>{roots[0]}</code> or <code>{roots[1]}</code> are listed here too, but vLLM
        cannot load them from there. Registering one only adds a link to its folder.
      </div>

      {error && (
        <div key={failed.key('error')} className="error-message" role={failed.role('error')}>{error}</div>
      )}
      <LiveStatus className="warning-banner">{warning?.said}</LiveStatus>
      {/* Not twice: Register's answer above may be saying the same. */}
      <WarningNotes warnings={warnings} shown={warning?.text} />
      <SkippedEntries skipped={data?.skipped} />

      <table className="models-table">
        <thead>
          <tr>
            <th>Name</th>
            <th>Format</th>
            <th>Size</th>
            <th>Use with vLLM</th>
          </tr>
        </thead>
        <tbody>
          {!data?.models.length ? (
            <tr>
              <td colSpan="4" className="empty">
                {emptyText}
              </td>
            </tr>
          ) : (
            data.models.map((m) => (
              <tr key={m.path}>
                <td className="model-name">
                  {m.name}
                  <div className="model-path">{m.path}</div>
                </td>
                <td>{FORMAT_LABELS[m.format] || m.format}</td>
                <td>{m.size_gb} GB</td>
                <td>
                  {m.registered_as ? (
                    <span className="registered">Registered as {m.registered_as}</span>
                  ) : m.registerable ? (
                    <div className="load-row">
                      <input
                        className="register-name"
                        type="text"
                        value={names[m.path] ?? m.name}
                        onChange={e => setNames(prev => ({ ...prev, [m.path]: e.target.value }))}
                        readOnly={busy !== null}
                        aria-label={`Name to register ${m.name} as`}
                      />
                      <Btn
                        size="sm"
                        busy={busy === m.path}
                        disabled={busy !== null || !(names[m.path] ?? m.name).trim()}
                        onClick={() => handleRegister(m)}
                      >
                        {busy === m.path ? 'Registering…' : 'Register'}
                      </Btn>
                    </div>
                  ) : (
                    <span
                      className="empty-slot"
                      title="vLLM loads Hugging Face format (config.json) directories"
                    >
                      —
                    </span>
                  )}
                  {m.warning && <WarningLine warnings={warnings} warning={m.warning} />}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
