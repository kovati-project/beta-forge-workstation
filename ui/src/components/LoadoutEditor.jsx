import { useEffect, useMemo, useRef, useState } from 'react';
import { Btn } from './Btn';
import { LiveStatus } from './LiveStatus';
import { Modal } from './Modal';
import { useDialogs } from '../hooks/useDialogs';
import { asSentence, errorNotice, noAnswer } from '../utils/apiErrors';
import { createLoadout, getCatalog, getLoadouts, updateLoadout } from '../utils/loadoutAPI';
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
  // Of the loadout as the form holds it; the server refuses a save over a newer one.
  const [version, setVersion] = useState(profile?.version);
  const [conflict, setConflict] = useState(false); // so refused: offer the current one
  const [loading, setLoading] = useState(false);   // ... which is being read
  const [loaded, setLoaded] = useState('');        // ... or has been
  const descriptionBox = useRef(null);
  const { notifyIfGone } = useDialogs();
  // A save got no answer, or the loadout is no longer as the list behind the
  // form has it: closing then tells the page to read the list again.
  const unconfirmed = useRef(false);
  // Names whose save got no answer.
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

  const locked = saving || loading;

  const toggle = (svc) =>
    setServices((cur) => (cur.includes(svc) ? cur.filter((s) => s !== svc) : [...cur, svc]));

  const save = async () => {
    setSaving(true);
    setError(null);
    setLoaded('');
    const spec = {
      description,
      services,
      vram_required_gb: vram === '' ? null : Number(vram),
      accent,
    };
    try {
      if (editing) await updateLoadout(profile.name, { ...spec, version });
      else await createLoadout(name, spec);
      onSaved();
    } catch (e) {
      // 409 to a create whose earlier try got no answer: that try may have made it.
      const taken = !editing && e.status === 409 && unsureNames.current.has(name);
      // Changed or deleted elsewhere since the form was filled: nothing was saved.
      // The change may be this form's own earlier save, if that got no answer.
      const changed = editing && e.code === 'changed';
      const own = changed && unsureNames.current.has(name);
      const gone = editing && e.status === 404;
      if (noAnswer(e) || changed || gone) unconfirmed.current = true;
      if (noAnswer(e)) unsureNames.current.add(name);
      // A save given up on says itself that it may have been made; fetch's own
      // words ("Failed to fetch") do not.
      const said = taken ? `${asSentence(e.message)} The earlier save that got no answer may have created it.`
        : noAnswer(e) && !e.unanswered ? `No answer came (${e.message}). It is not known whether it was saved.`
          : own ? `${asSentence(e.message)} An earlier save from this form got no answer and may have made that change; Load current version shows what is saved.`
            : changed ? `${asSentence(e.message)} What you typed is still here; Load current version replaces it.`
              : gone ? `${asSentence(e.message)} It may have been deleted since this form was opened. Nothing was saved.`
                : e.message;
      const unsure = noAnswer(e) || taken || own;
      // With `own` the form can show what is saved by itself: Load current version.
      const closeToSee = noAnswer(e) || taken;
      setError({ text: closeToSee ? `${said} Close this form to see the loadouts as they are now.` : said, unsure });
      setConflict(changed);
      // Back can still leave the page, and this dialog with it.
      const doing = `saving loadout "${editing ? profile.name : name}"`;
      notifyIfGone(taken || own ? `Not confirmed, ${doing}: ${said}` : errorNotice(doing, e),
        { kind: unsure ? 'warning' : 'error' });
    } finally {
      setSaving(false);
    }
  };

  // Only when asked for: it replaces what was typed.
  const loadCurrent = async () => {
    setLoading(true);
    setError(null);
    try {
      const current = (await getLoadouts())?.[profile.name];
      if (!current?.custom) {
        setError({ text: `${profile.name} can no longer be edited: it was deleted, or it cannot be used now.` });
      } else {
        setDescription(current.description || '');
        setServices(current.services || []);
        setVram(current.vram_required_gb ?? '');
        setAccent(current.accent || 'cyan');
        setVersion(current.version);
        unsureNames.current.delete(profile.name);
        setLoaded(`Loaded the current version of ${profile.name}.`);
      }
      // The button goes: the focus moves to the first field that was filled.
      setConflict(false);
      descriptionBox.current?.focus();
    } catch (e) {
      setError({ text: `The current version could not be read: ${e.message}` });
    } finally {
      setLoading(false);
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
        <input value={name} disabled={editing} readOnly={locked} placeholder="pair-b-comfy"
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
        <input ref={descriptionBox} value={description} maxLength={200} readOnly={locked}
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
                  <input type="checkbox" checked={services.includes(svc)} disabled={locked}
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
          <input type="number" min="0" value={vram} readOnly={locked} onChange={(e) => setVram(e.target.value)} />
        </label>
        <label className="le-field">
          <span>Accent</span>
          <select value={accent} disabled={locked} onChange={(e) => setAccent(e.target.value)}>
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
      {conflict && (
        <div className="le-reload">
          <Btn variant="gray" size="sm" onClick={loadCurrent} busy={loading} disabled={saving}
               aria-describedby="loadout-editor-reload-hint">
            {loading ? 'Loading…' : 'Load current version'}
          </Btn>
          <span id="loadout-editor-reload-hint" className="le-muted">Replaces what you typed.</span>
        </div>
      )}
      <LiveStatus className="le-muted">{loaded}</LiveStatus>

      <div className="le-actions">
        <Btn variant="gray" onClick={close} disabled={saving}>Cancel</Btn>
        <Btn variant="cyan" onClick={save} busy={saving}
             disabled={loading || !services.length || !name || Boolean(nameProblem)}>
          {saving ? 'Saving…' : 'Save'}
        </Btn>
      </div>
    </Modal>
  );
}
