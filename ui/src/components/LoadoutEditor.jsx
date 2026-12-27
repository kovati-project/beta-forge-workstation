import { useEffect, useMemo, useRef, useState } from 'react';
import { Btn } from './Btn';
import { Modal } from './Modal';
import { useDialogs } from '../hooks/useDialogs';
import { asSentence, errorNotice } from '../utils/apiErrors';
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
  const [error, setError] = useState(null); // { text, unsure }: unsure is shown amber
  const [saving, setSaving] = useState(false);
  const { notifyIfGone } = useDialogs();
  // A save got no answer: closing then tells the page to read the list again.
  const unconfirmed = useRef(false);
  // Names whose create got no answer.
  const unsureNames = useRef(new Set());
  const close = () => onClose(unconfirmed.current);

  useEffect(() => {
    getCatalog().then(setCatalog).catch((e) => setError({ text: e.message }));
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
      // Hand-written in custom-profiles.yaml; the form has no field for them. An empty
      // list is not sent: it would remove entries added since this list was read.
      incompatible_with: profile?.declared_incompatible_with?.length
        ? profile.declared_incompatible_with : undefined,
    };
    try {
      if (editing) await updateLoadout(profile.name, spec);
      else await createLoadout(name, spec);
      onSaved();
    } catch (e) {
      // 409 to a create whose earlier try got no answer: that try may have made it.
      const taken = !editing && e.status === 409 && unsureNames.current.has(name);
      if (e.unanswered) {
        unconfirmed.current = true;
        unsureNames.current.add(name);
      }
      const said = taken ? `${asSentence(e.message)} The earlier save that got no answer may have created it.` : e.message;
      const unsure = Boolean(e.unanswered) || taken;
      setError({ text: unsure ? `${said} Close this form to see the loadouts as they are now.` : said, unsure });
      // Back can still leave the page, and this dialog with it.
      const doing = `saving loadout "${editing ? profile.name : name}"`;
      notifyIfGone(taken ? `Not confirmed, ${doing}: ${said}` : errorNotice(doing, e),
        { kind: unsure ? 'warning' : 'error' });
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
    // pointer would throw away everything typed (#286). Neither closes during a
    // save: a failure would have nowhere to show, and the input would be gone.
    // The save has a time limit, so the form cannot stay locked (saveLimit.js).
    <Modal labelledBy="loadout-editor-title" onClose={() => { if (!saving) close(); }}
           overlayClassName="loadout-editor-backdrop" className="loadout-editor">
      <h2 id="loadout-editor-title" className="loadout-editor-title">
        {editing ? `Edit ${profile.name}` : 'New custom loadout'}
      </h2>

      {/* The fields are locked while saving: a change made then would not be sent. */}
      <label className="le-field">
        <span>Name</span>
        <input value={name} disabled={editing} readOnly={saving} placeholder="pair-b-comfy"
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
        <input value={description} maxLength={200} readOnly={saving}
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
                  <input type="checkbox" checked={services.includes(svc)} disabled={saving}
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
          <input type="number" min="0" value={vram} readOnly={saving} onChange={(e) => setVram(e.target.value)} />
        </label>
        <label className="le-field">
          <span>Accent</span>
          <select value={accent} disabled={saving} onChange={(e) => setAccent(e.target.value)}>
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

      {error && <pre className={error.unsure ? 'le-error le-unconfirmed' : 'le-error'} role="alert">{error.text}</pre>}

      <div className="le-actions">
        <Btn variant="gray" onClick={close} disabled={saving}>Cancel</Btn>
        <Btn variant="cyan" onClick={save} busy={saving} disabled={!services.length || !name || Boolean(nameProblem)}>
          {saving ? 'Saving…' : 'Save'}
        </Btn>
      </div>
    </Modal>
  );
}
