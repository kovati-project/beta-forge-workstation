import { useId, useState } from 'react';
import { flushSync } from 'react-dom';
import { getConfig, updateConfig } from '../utils/settingsAPI';
import { RefreshButton } from './RefreshButton';
import { BusyButton } from './BusyButton';
import { LiveStatus } from './LiveStatus';
import { NoAnswerYet } from './NoAnswerYet';
import { FieldProblem } from './FieldProblem';
import { useRefreshable } from '../hooks/useRefreshable';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { useDialogs } from '../hooks/useDialogs';
import { busyText, isAdminOnly, noticeKind } from '../utils/apiErrors';
import './StackedAlerts.css';
import './ConfigSection.css';

// Batch jobs (BATCH_SERVICES in loadout-manager/config.py): a stopped one is not
// recreated, so that its log is kept.
const TRAINING_JOBS = ['axolotl'];
const trainingJobs = (affects) => affects.filter((s) => TRAINING_JOBS.includes(s)).join(', ');

const MODE_SETTING = 'KOVATI_OS_MODE';
// The settings that can turn sign-in on: which values do, as the API reads them
// (loadout-manager/api/access.py), and what to say before saving one.
const word = (value) => value.trim().toLowerCase();
const SIGN_IN_SETTINGS = {
  LOADOUT_REQUIRE_AUTH: {
    turnsOn: (value) => ['1', 'true', 'yes', 'on'].includes(word(value)),
    warning: 'This turns sign-in on. From then on, to use this page you must sign in through https://ai.local/loadout/, and anything else needs an API key. Opened any other way, this page stops working.',
  },
  [MODE_SETTING]: {
    turnsOn: (value) => word(value) === 'appliance',
    warning: 'Appliance mode requires sign-in. From then on, to use this page you must sign in through https://ai.local/loadout/, and anything else needs an API key. Opened any other way, this page stops working. Of these settings, only the mode can then be changed here, by an admin.',
  },
};

// With these the API checks before saving: that an admin can still get in, or that
// this page stays reachable.
const CHECKED_SETTINGS = ['LOADOUT_ADMIN_GROUP', 'LOADOUT_TRUSTED_PROXIES',
  'LOADOUT_ALLOWED_HOSTS', 'LOADOUT_ALLOWED_ORIGINS'];

export function ConfigSection({ isAppliance }) {
  const [entries, setEntries] = useState([]);
  const { confirm, notifyIfGone } = useDialogs();
  const [loadError, setLoadError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState(null);
  const [draft, setDraft] = useState('');
  const [showValue, setShowValue] = useState(false);
  const [saving, setSaving] = useState(null);
  const [error, setError] = useState(null);  // { text, mayBeSaved, field? }
  const problemId = useId();
  const [busy, setBusy] = useState(null);  // a save refused because a switch runs
  const [saved, setSaved] = useState(null);
  const [note, setNote] = useState(null);  // { key, text }: saved, but not as typed

  // On mount, on Refresh and after a save; a late or superseded answer is
  // dropped (#287).
  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    const data = await getConfig();
    if (!isCurrent()) return;
    setEntries(data.config || []);
    setLoadError(data.error || null);
    setLoading(false);
  });
  const failed = useDeliveredFailure();
  const reloadAndTell = async () => {
    await reload();
    failed.deliver('config');
  };
  const refresh = (
    <RefreshButton row onClick={reloadAndTell} refreshing={refreshing} disabled={saving !== null} what="configuration" />
  );

  // A refused save's message goes with its edit. One about a save that may have
  // taken effect stays until the next save.
  const dropRefusal = () => {
    setError((e) => (e?.mayBeSaved ? e : null));
    setBusy(null);
  };

  function startEdit(entry) {
    setEditing(entry.key);
    setDraft(entry.sensitive ? '' : entry.current_value);
    setShowValue(false);
    setNote(null);
    dropRefusal();
  }

  // Closing the editor takes its field and Cancel off the page, and the keyboard
  // focus with them: it goes to the row's Edit button. Focus moved out of the row
  // while a save ran is left alone.
  function closeEditor() {
    dropRefusal();
    const row = document.activeElement?.closest('.config-entry.editing');
    flushSync(() => {
      setEditing(null);
      setDraft('');
      setShowValue(false);
    });
    row?.querySelector('.edit-btn')?.focus();
  }

  // A sensitive value is never sent to the browser, so the draft starts empty:
  // saving it as-is would write '' over the real secret (#288).
  function canSave(entry) {
    return !(entry.sensitive && draft.trim() === '');
  }

  async function handleSave(entry) {
    const { key } = entry;
    // Enter in the field reaches this while the Save button is busy or disabled.
    if (saving !== null || !canSave(entry)) return;
    const jobs = trainingJobs(entry.affects || []);
    if (entry.affects?.length > 0
        && !(await confirm({
          title: `Save ${key}?`,
          message: `This recreates ${entry.affects.join(', ')}. A running service restarts, which interrupts anything using it; a stopped one stays stopped and loses its old container log.`
            + (jobs ? ` A stopped training job (${jobs}) is not recreated, to keep its log: it keeps the old value until you recreate it.` : ''),
          confirmLabel: 'Save',
        }))) {
      return;
    }
    const signIn = SIGN_IN_SETTINGS[key];
    if (signIn?.turnsOn(draft) && !signIn.turnsOn(entry.current_value)
        && !(await confirm({ title: `Save ${key}?`, message: signIn.warning, confirmLabel: 'Save' }))) {
      return;
    }
    setSaving(key);
    setError(null);
    setBusy(null);
    setNote(null);
    try {
      // An entry without `affects` may recreate services: not limited (updateConfig).
      const result = await updateConfig(key, draft, { affects: entry.affects });
      if (result?.note) {
        setNote({ key, text: result.note });
        notifyIfGone(result.note, { kind: 'warning' });
      }
      setSaved(key);
      // Not the "Saved" of a row saved since.
      setTimeout(() => setSaved((k) => (k === key ? null : k)), 2000);
      closeEditor();
      // Refresh to update value_set indicator
      await reloadAndTell();
    } catch (err) {
      const refused = busyText(err);
      if (refused) {
        setBusy(refused);
        notifyIfGone(`${key} was not saved. ${refused}`, { kind: 'warning' });
      } else {
        // A 500, 502 or 504, or no answer at all, can come after docker/.env
        // was written. The API's 502 for "saved but not applied" says so itself.
        const mayBeSaved = !err.status || [500, 502, 504].includes(err.status);
        const saidSaved = err.status === 502 && err.message.startsWith(`${key} was saved`);
        const text = saidSaved ? err.message
          : mayBeSaved ? `${key} may not have been saved: ${err.message}`
            : `Failed to save ${key}: ${err.message}`;
        // A refusal of one of these checks says what to do: shown at the field.
        const atField = (signIn || CHECKED_SETTINGS.includes(key)) && !mayBeSaved;
        setError({ text, mayBeSaved, field: atField ? key : undefined });
        notifyIfGone(text, { kind: saidSaved ? 'error' : noticeKind(err) });
      }
    } finally {
      setSaving(null);
    }
  }

  const banner = error && !(error.field && error.field === editing && !loadError)
    && <div role="alert" className="error-banner">{error.text}</div>;

  // Appliance mode leaves one thing to change here, the mode itself, and only for
  // an admin. The settings are read by admins only (the API answers others 403),
  // so having the mode's entry is what tells the two apart. A read that failed
  // for another reason says so below, with Refresh.
  const shown = isAppliance ? entries.filter((e) => e.key === MODE_SETTING) : entries;
  const unread = loadError && !isAdminOnly(loadError);
  if (isAppliance && shown.length === 0 && !unread) {
    return (
      <div className="config-section appliance">
        {banner}
        <p>Configuration managed by administrator. Contact your administrator to update settings.</p>
      </div>
    );
  }

  if (loading) {
    return <div className="config-section loading">Loading configuration...</div>;
  }

  if (loadError) {
    return (
      <div className="config-section">
        {refresh}
        {banner}
        <Unavailable key={failed.key('config')} role={failed.role('config')} what="configuration" reason={loadError} />
      </div>
    );
  }

  // Group entries by category
  const grouped = shown.reduce((acc, entry) => {
    if (!acc[entry.category]) acc[entry.category] = [];
    acc[entry.category].push(entry);
    return acc;
  }, {});

  return (
    <div className="config-section">
      {refresh}
      {banner}
      <LiveStatus className="warning-banner">{busy}</LiveStatus>
      {isAppliance && (
        <p className="config-managed">
          Configuration managed by administrator. As an admin you can change the system mode here;
          the other settings cannot be changed on this page in appliance mode.
        </p>
      )}

      {Object.entries(grouped).map(([category, items]) => (
        <div key={category} className="config-category">
          <h4 className="config-category-title">{category}</h4>
          <table className="config-table stacked-alerts" role="table">
            <thead role="rowgroup">
              <tr role="row">
                <th role="columnheader">Key</th>
                <th role="columnheader">Description</th>
                <th role="columnheader">Value</th>
                <th role="columnheader">Action</th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {items.map((entry) => {
                const isEditing = editing === entry.key;
                const isSaving = saving === entry.key;
                const wasSaved = saved === entry.key;
                const problem = isEditing && error?.field === entry.key ? error.text : null;

                return (
                  <tr key={entry.key} role="row" className={isEditing ? 'config-entry editing' : 'config-entry'}>
                    <td role="cell" className="config-key stacked-title">{entry.key}</td>
                    <td role="cell" className="config-desc">{entry.description}</td>
                    <td role="cell" className="config-value">
                      {isEditing ? (
                        <div className="config-edit-row">
                          {entry.affects?.length > 0 && (
                            <div className="restart-notice">
                              Saving recreates: {entry.affects.join(', ')}
                              {trainingJobs(entry.affects) && (
                                <>. A stopped training job ({trainingJobs(entry.affects)}) is not recreated and keeps the old value.</>
                              )}
                            </div>
                          )}
                          <div className="config-input-row">
                            <input
                              className="config-input"
                              aria-label={`New value for ${entry.key}`}
                              aria-describedby={problem ? problemId : undefined}
                              aria-invalid={problem ? true : undefined}
                              type={entry.sensitive && !showValue ? 'password' : 'text'}
                              value={draft}
                              onChange={(e) => {
                                setDraft(e.target.value);
                                // A refusal at this field was about the value before.
                                setError((err) => (err?.field === entry.key ? null : err));
                              }}
                              placeholder={entry.sensitive ? 'Enter new value...' : 'Enter value...'}
                              autoFocus
                              onKeyDown={(e) => {
                                if (e.key === 'Enter') {
                                  // Or the same key press reaches the Cancel button of the
                                  // question handleSave asks, and answers it "no".
                                  e.preventDefault();
                                  handleSave(entry);
                                }
                                if (e.key === 'Escape' && !isSaving) closeEditor();
                              }}
                            />
                            {entry.sensitive && (
                              <button
                                className="toggle-vis-btn"
                                type="button"
                                onClick={() => setShowValue((v) => !v)}
                                title={showValue ? 'Hide' : 'Show'}
                                aria-label={showValue ? `Hide ${entry.key}` : `Show ${entry.key}`}
                                aria-pressed={showValue}
                              >
                                {showValue ? '🙈' : '👁'}
                              </button>
                            )}
                          </div>
                          <FieldProblem id={problemId} problem={problem} />
                          {draft.includes('$') && (
                            <div className="literal-notice">
                              A changed value is saved as typed: {'${NAME}'} in it is not filled in.
                              To use a variable, edit docker/.env on the host.
                            </div>
                          )}
                        </div>
                      ) : (
                        <>
                          <span className={entry.value_set ? 'value-set' : 'value-unset'}>
                            {entry.sensitive
                              ? (entry.value_set ? '••••••' : 'not set')
                              : (entry.current_value || 'not set')}
                          </span>
                          {note?.key === entry.key && (
                            <LiveStatus className="literal-notice">{note.text}</LiveStatus>
                          )}
                        </>
                      )}
                    </td>
                    <td role="cell" className="config-actions">
                      {isEditing ? (
                        <>
                          <BusyButton
                            className="save-btn"
                            onClick={() => handleSave(entry)}
                            busy={isSaving}
                            disabled={!canSave(entry)}
                            title={canSave(entry) ? undefined : 'Type a new value first'}
                          >
                            {isSaving ? 'Saving...' : 'Save'}
                          </BusyButton>
                          {/* A save that recreates services (or may: no `affects`) waits for
                              them, minutes: not limited, so it says when it is slow. */}
                          <NoAnswerYet waiting={isSaving && !(Array.isArray(entry.affects) && entry.affects.length === 0)} />
                          <button
                            className="cancel-btn"
                            onClick={closeEditor}
                            disabled={isSaving}
                          >
                            Cancel
                          </button>
                        </>
                      ) : (
                        // The same component as Save, so it is the same element and keeps
                        // the focus when the editor closes, while the list still reloads.
                        <BusyButton
                          className="edit-btn"
                          onClick={() => startEdit(entry)}
                          busy={isSaving}
                          disabled={editing !== null || saving !== null}
                          title="Edit value"
                        >
                          {wasSaved ? 'Saved' : 'Edit'}
                        </BusyButton>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ))}
    </div>
  );
}
