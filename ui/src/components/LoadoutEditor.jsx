import { useEffect, useMemo, useState } from 'react';
import { Btn } from './Btn';
import { Modal } from './Modal';
import { createLoadout, getCatalog, updateLoadout } from '../utils/loadoutAPI';
import { LOADOUT_NAME_HINT, loadoutNameProblem } from '../utils/loadoutName';
import './LoadoutEditor.css';

// Create or edit a custom loadout. GPU assignments are derived server-side
// from each service's compose entry; this form only shows them.
export function LoadoutEditor({ profile, onClose, onSaved }) {
  const editing = Boolean(profile);
  const [catalog, setCatalog] = useState(null);
  const [name, setName] = useState(profile?.name || '');
  const [description, setDescription] = useState(profile?.description || '');
  const [services, setServices] = useState(profile?.services || []);
  const [vram, setVram] = useState(profile?.vram_required_gb ?? '');
  const [accent, setAccent] = useState(profile?.accent || 'cyan');
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    getCatalog().then(setCatalog).catch((e) => setError(e.message));
  }, []);

  const gpus = useMemo(() => {
    if (!catalog) return [];
    const set = new Set(services.flatMap((s) => catalog.services[s]?.gpus || []));
    return [...set].map(Number).sort();
  }, [catalog, services]);

  // An existing loadout's name can't change, so only a new one is checked.
  const nameProblem = editing ? null : loadoutNameProblem(name);

  const toggle = (svc) =>
    setServices((cur) => (cur.includes(svc) ? cur.filter((s) => s !== svc) : [...cur, svc]));

  const save = async () => {
    setSaving(true);
    setError(null);
    const spec = {
      description,
      services,
      vram_required_gb: vram === '' ? null : Number(vram),
      accent,
    };
    try {
      if (editing) await updateLoadout(profile.name, spec);
      else await createLoadout(name, spec);
      onSaved();
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  const grouped = useMemo(() => {
    const out = {};
    Object.entries(catalog?.services || {}).forEach(([svc, e]) => {
      (out[e.compose_file] = out[e.compose_file] || []).push([svc, e]);
    });
    return out;
  }, [catalog]);

  return (
    // Escape or Cancel closes; a click outside does not, or a slip of the
    // pointer would throw away everything typed (#286).
    <Modal labelledBy="loadout-editor-title" onClose={onClose}
           overlayClassName="loadout-editor-backdrop" className="loadout-editor">
      <h2 id="loadout-editor-title" className="loadout-editor-title">
        {editing ? `Edit ${profile.name}` : 'New custom loadout'}
      </h2>

      <label className="le-field">
        <span>Name</span>
        <input value={name} disabled={editing} placeholder="pair-b-comfy"
               aria-invalid={nameProblem ? true : undefined}
               aria-describedby={editing ? undefined
                 : `loadout-editor-name-hint${nameProblem ? ' loadout-editor-name-error' : ''}`}
               onChange={(e) => setName(e.target.value.toLowerCase())} />
      </label>
      {!editing && (
        <span id="loadout-editor-name-hint" className="le-muted">{LOADOUT_NAME_HINT}</span>
      )}
      {nameProblem && (
        <div id="loadout-editor-name-error" className="le-error" aria-live="polite">{nameProblem}</div>
      )}
      <label className="le-field">
        <span>Description</span>
        <input value={description} maxLength={200}
               onChange={(e) => setDescription(e.target.value)} />
      </label>

      <div className="le-field">
        <span>Services</span>
        {!catalog && !error && <div className="le-muted">Loading services…</div>}
        {Object.entries(grouped).map(([file, entries]) => (
          <div key={file} className="le-group">
            <div className="le-muted">{file}</div>
            <div className="le-services">
              {entries.map(([svc, e]) => (
                <label key={svc} className={`le-service ${services.includes(svc) ? 'on' : ''}`}>
                  <input type="checkbox" checked={services.includes(svc)}
                         onChange={() => toggle(svc)} />
                  {svc}
                  <span className="le-muted">
                    {e.gpus.length ? ` GPU ${e.gpus.join(',')}` : ' no GPU'}
                  </span>
                </label>
              ))}
            </div>
          </div>
        ))}
      </div>

      <div className="le-row">
        <label className="le-field">
          <span>VRAM required (GiB)</span>
          <input type="number" min="0" value={vram} onChange={(e) => setVram(e.target.value)} />
        </label>
        <label className="le-field">
          <span>Accent</span>
          <select value={accent} onChange={(e) => setAccent(e.target.value)}>
            {/* Without the catalog, offer the current one: a select with no match shows another. */}
            {(catalog?.accents || [accent]).map((a) => <option key={a}>{a}</option>)}
          </select>
        </label>
      </div>
      <div className="le-muted">
        {catalog
          ? `GPUs used: ${gpus.length ? gpus.join(', ') : 'none'} (from compose)`
          : 'GPUs used: unknown until the service list is read'}
      </div>

      {error && <pre className="le-error" role="alert">{error}</pre>}

      <div className="le-actions">
        <Btn variant="gray" onClick={onClose}>Cancel</Btn>
        <Btn variant="cyan" onClick={save} busy={saving} disabled={!services.length || !name || Boolean(nameProblem)}>
          {saving ? 'Saving…' : 'Save'}
        </Btn>
      </div>
    </Modal>
  );
}
