import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useApp } from '../context/useApp';
import { useDialogs } from '../hooks/useDialogs';
import { useInFlight } from '../hooks/useInFlight';
import { apiError, asSentence, busyText, errorNotice, noAnswer, noticeKind } from '../utils/apiErrors';
import { ProfileCard } from './ProfileCard';
import { LoadoutEditor } from './LoadoutEditor';
import { Btn } from './Btn';
import { LiveStatus } from './LiveStatus';
import { RefreshButton } from './RefreshButton';
import { deleteLoadout, getCatalog } from '../utils/loadoutAPI';
import { LOADOUTS_POLL_MS } from '../hooks/useLoadouts';
import './ProfileGrid.css';

// Why the list could not be read: the server's own reason (`detail.message`, or
// "HTTP <status>" without one), or that there was no HTTP answer at all. Local
// for now; it can move to a shared helper in utils/ once there is one.
const loadFailureReason = (error, unreachable) => (unreachable ? 'the API is unreachable' : error);

const every = (ms) => (ms % 60000 === 0
  ? (ms === 60000 ? 'every minute' : `every ${ms / 60000} minutes`)
  : `every ${Math.round(ms / 1000)} seconds`);

// The first load failed: what went wrong, that it is tried again by itself, and
// a Retry that tries at once. Retry stays focusable while it runs (aria-disabled,
// see RefreshButton). When a load that works replaces this while Retry has the
// focus, `onFocusLeaves` is called before the button goes, so that the grid can
// give the focus to something that is still there rather than to <body>.
function LoadFailed({ reason, onRetry, onFocusLeaves }) {
  const [retrying, setRetrying] = useState(false);
  const box = useRef(null);
  const mounted = useRef(true);
  useLayoutEffect(() => {
    const el = box.current;
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (el && el.contains(document.activeElement)) onFocusLeaves?.();
    };
  }, [onFocusLeaves]);
  const retry = async () => {
    setRetrying(true);
    try {
      await onRetry?.();
    } finally {
      if (mounted.current) setRetrying(false);
    }
  };
  return (
    <div className="profile-grid-error" ref={box}>
      <div className="error-message">⚠ Failed to load loadouts: {asSentence(reason)}</div>
      <div className="profile-grid-error-retry">
        <span>This is tried again automatically {every(LOADOUTS_POLL_MS)}.</span>
        <RefreshButton retry what="loadouts" refreshing={retrying} onClick={retry} />
      </div>
    </div>
  );
}

export function ProfileGrid({ profiles, loading, error, unreachable = false, onRetry, onChanged }) {
  const { state, startSwitch } = useApp();
  const { confirm, notify } = useDialogs();
  // The /activate request in flight: blocks a second click before the switch
  // state arrives (a second request would get a 409).
  const [activating, setActivating] = useState(null);
  const activatingRef = useRef(false);   // two clicks in one tick both see old state
  const deleting = useInFlight();        // by loadout name
  // null = closed, {} = new loadout, profile = editing that custom loadout
  const [editing, setEditing] = useState(null);
  // What the server left out: stored loadouts that no longer validate, entries
  // of profiles.yaml it cannot use and compose services it cannot read.
  const [skipped, setSkipped] = useState({});
  // About the custom loadouts file, with nothing left out: a copy it keeps.
  const [notes, setNotes] = useState([]);
  // Set when the Retry of a failed first load had the focus as the list arrived:
  // the focus then goes to the toolbar (or the list) instead of being dropped.
  const focusAfterRetry = useRef(false);
  const toolbar = useRef(null);
  const listBox = useRef(null);
  const [focusLeaves] = useState(() => () => { focusAfterRetry.current = true; });
  useLayoutEffect(() => {
    if (!focusAfterRetry.current || !profiles) return;
    focusAfterRetry.current = false;
    const active = document.activeElement;
    if (active && active !== document.body) return; // moved on meanwhile
    (toolbar.current?.querySelector('button') ?? listBox.current)?.focus();
  });

  // After every read of the list: an edit can change these too, not only the number of loadouts.
  useEffect(() => {
    let current = true;
    getCatalog().then((c) => {
      if (!current) return;
      setSkipped(c.skipped || {});
      setNotes(c.notes || []);
    }).catch(() => {});
    return () => { current = false; };
  }, [profiles]);

  const handleDelete = async (profile) => {
    if (deleting.isBusy(profile.name)) return;
    if (!(await confirm({
      title: `Delete custom loadout "${profile.name}"?`,
      confirmLabel: 'Delete',
      danger: true,
    }))) return;
    await deleting.run(profile.name, async () => {
      try {
        await deleteLoadout(profile.name);
        await onChanged?.(); // busy until the card is gone: a second DELETE would be a 404
      } catch (e) {
        notify(errorNotice(`deleting loadout "${profile.name}"`, e, 'Could not delete'), { kind: noticeKind(e) });
        // No answer: it may be gone. The list says.
        if (noAnswer(e)) await onChanged?.();
      }
    });
  };

  const handleActivate = async (profileName) => {
    if (activatingRef.current) return;
    // A switch stops the running loadout's services first: say so. With nothing
    // active there is nothing to lose, so no question; that has to be known,
    // though, and it is not before /status answers or after it fails.
    const unknown = !state.activeProfile && (!state.gpuTelemetry || Boolean(state.statusError));
    // A vLLM service whose model slot leads nowhere starts and then fails: ask,
    // also when there is nothing to stop.
    const warnings = profiles.find((p) => p.name === profileName)?.model_warnings || [];
    const stops = unknown
      ? `${state.statusError ? 'The stack status could not be read.' : 'The stack status has not been read yet.'} A switch stops the services of the active loadout first.`
      : state.activeProfile && `This stops the services of the active loadout "${state.activeProfile}" first.`;
    if ((stops || warnings.length > 0) && !(await confirm({
      title: `Switch to "${profileName}"?`,
      message: [...warnings.map((w) => `⚠ ${w}.`), stops].filter(Boolean).join('\n\n'),
      confirmLabel: warnings.length > 0 ? 'Switch anyway' : 'Switch',
    }))) {
      return;
    }
    if (activatingRef.current) return;
    activatingRef.current = true;
    setActivating(profileName);
    try {
      await activateProfile(profileName, warnings);
    } finally {
      activatingRef.current = false;
      setActivating(null);
    }
  };

  const activateProfile = async (profileName, shown) => {
    try {
      const response = await fetch(`/activate/${encodeURIComponent(profileName)}`, { method: 'POST' });
      if (response.ok) {
        startSwitch(profileName);
        // Services the host opted out of (DISABLED_SERVICES): say what is left out.
        const body = await response.json().catch(() => null);
        // A model warning is news only when the dialog did not show it: the list
        // it comes from can be a minute old.
        const news = (body?.model_warnings || []).filter((w) => !shown.includes(w));
        if (news.length > 0) notify(body.message, { kind: 'warning' });
        else if (body?.skipped_services?.length) notify(body.message);
      } else {
        // 409s carry the reason (switch in progress, not enough VRAM, telemetry down).
        const error = await apiError(response, `HTTP ${response.status}`);
        const busy = busyText(error);
        if (busy) notify(busy, { kind: 'warning' });
        // a gateway's 502/504 is no answer either
        else {
          notify(errorNotice(`activating loadout "${profileName}"`, error, 'Failed to activate loadout'),
            { kind: noticeKind(error) });
        }
      }
    } catch (e) {
      // No answer: the switch may have started; the /status poll shows it if so.
      notify(errorNotice(`activating loadout "${profileName}"`, e, 'Error activating loadout'), { kind: noticeKind(e) });
    }
  };

  if (error && !profiles) {
    return (
      <LoadFailed reason={loadFailureReason(error, unreachable)} onRetry={onRetry}
                  onFocusLeaves={focusLeaves} />
    );
  }

  if (loading || !profiles) {
    return (
      <div className="profile-grid">
        {Array.from({ length: 8 }).map((_, i) => (
          <div key={`skeleton-${i}`} className="profile-card skeleton">
            <div className="skeleton-bar"></div>
            <div className="skeleton-bar" style={{ width: '70%' }}></div>
          </div>
        ))}
      </div>
    );
  }

  // A later poll that fails leaves the last list (and an open editor) in place.
  const stale = (
    <LiveStatus className="warning-banner">
      {error && `⚠ Could not refresh the loadouts (${error}). This is the last list received, so recent changes can be missing. Custom loadouts can be edited again once it is refreshed; that is tried every minute.`}
    </LiveStatus>
  );

  if (profiles.length === 0) {
    return (
      <>
      {stale}
      <div className="profile-grid-empty" ref={listBox} tabIndex={-1}>
        No loadouts found — check profiles.yaml
      </div>
      </>
    );
  }

  const activeDef = profiles.find((p) => p.name === state.activeProfile);

  return (
    <>
    {stale}
    <div className="profile-grid-toolbar" ref={toolbar}>
      <Btn variant="gray" size="sm" onClick={() => setEditing({})}>+ New loadout</Btn>
    </div>
    {Object.keys(skipped).length > 0 && (
      <div className="profile-grid-error">
        <div className="error-message">
          ⚠ Left out, cannot be used:{' '}
          {Object.entries(skipped).map(([n, why]) => `${n} (${why})`).join('; ')}
        </div>
      </div>
    )}
    <LiveStatus className="profile-grid-notes">
      {notes.length > 0 && (
        <>
          About the custom loadouts file:
          <ul>{notes.map((note) => <li key={note}>{note}</li>)}</ul>
        </>
      )}
    </LiveStatus>
    {editing && (
      <LoadoutEditor profile={editing.name ? editing : null}
                     onClose={(unconfirmed) => { setEditing(null); if (unconfirmed) onChanged?.(); }}
                     onSaved={() => { setEditing(null); onChanged?.(); }} />
    )}
    <div className="profile-grid">
      {profiles.map((profile) => {
        // A list that could not be refreshed may still mark the loadout that was active before.
        const isActive = (!error && profile.active) || profile.name === state.activeProfile;
        const isIncompatible =
          !isActive &&
          state.activeProfile &&
          // Symmetric, like the backend's _incompatible(): either side may declare it.
          (profile.incompatible_with?.includes(state.activeProfile) ||
            activeDef?.incompatible_with?.includes(profile.name));

        return (
          <ProfileCard
            key={profile.name}
            profile={profile}
            isActive={isActive}
            isIncompatible={isIncompatible}
            onActivate={handleActivate}
            canEdit={!error}
            onEdit={setEditing}
            onDelete={handleDelete}
            deleting={deleting.isBusy(profile.name)}
            switching={state.switching || !!activating}
            asking={activating === profile.name}
            busy={activating === profile.name
              || (state.switching && state.switchTarget?.name === profile.name)}
          />
        );
      })}
    </div>
    </>
  );
}
