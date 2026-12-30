import { useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useApp } from '../context/useApp';
import { useDialogs } from '../hooks/useDialogs';
import { apiError, asSentence, busyText, errorNotice, noticeKind } from '../utils/apiErrors';
import { Btn } from './Btn';
import { NoAnswerYet } from './NoAnswerYet';
import { Unavailable } from './Unavailable';
import { LoadoutError } from './LoadoutError';
import { Tag } from './Tag';
import { switchPhaseText } from '../utils/switchPhase';
import './ActiveLoadoutBanner.css';

function formatTimeSince(timestamp) {
  if (!timestamp) return '';
  const now = Date.now() / 1000;
  const diff = now - timestamp;
  
  const mins = Math.floor(diff / 60);
  const hours = Math.floor(diff / 3600);
  const days = Math.floor(diff / 86400);
  
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins}m ago`;
  if (hours < 24) {
    const remainingMins = mins % 60;
    return remainingMins > 0 ? `${hours}h ${remainingMins}m ago` : `${hours}h ago`;
  }
  return `${days}d ago`;
}

// /status health: the loadout's containers are started, its services not all healthy.
const HEALTH_TEXT = {
  waiting: 'Started, not healthy yet',
  not_healthy: 'Keeps restarting or has exited',
  unknown: 'Started, but Docker did not say whether this is healthy',
  job_finished: 'Training job finished',
  job_stopped: 'Training job stopped',
  job_failed: 'Training job failed or was killed',
};

export function ActiveLoadoutBanner() {
  const navigate = useNavigate();
  const { state } = useApp();
  const { confirm, notify } = useDialogs();
  const [stopping, setStopping] = useState(false);
  // A ref, not the state: two clicks in one tick both see the old state.
  const stoppingRef = useRef(false);

  const handleStopAll = async () => {
    if (stoppingRef.current) return;
    const name = state.activeProfile ? ` "${state.activeProfile}"` : '';
    const confirmed = await confirm({
      title: `Stop all services of the active loadout${name}?`,
      message: 'Anything using them stops working until a loadout is started again.',
      confirmLabel: 'Stop all',
      danger: true,
    });
    if (!confirmed || stoppingRef.current) return;
    stoppingRef.current = true;
    setStopping(true);
    try {
      const response = await fetch('/stop', { method: 'POST' });
      if (!response.ok) {
        const error = await apiError(response, `HTTP ${response.status}`);
        const busy = busyText(error);
        if (busy) notify(busy, { kind: 'warning' });
        // a gateway's 502/504 is no answer either
        else notify(errorNotice('stopping the services', error, 'Failed to stop services'), { kind: noticeKind(error) });
      }
    } catch (error) {
      // No answer: they may have been stopped. The /status poll (every 3 s) shows
      // what runs.
      notify(errorNotice('stopping the services', error, 'Error stopping services'), { kind: noticeKind(error) });
    } finally {
      stoppingRef.current = false;
      setStopping(false);
    }
  };

  // The /status poll is failing: what the banner shows is from the last good one.
  const stale = state.statusError ? (
    <Unavailable what="active loadout refresh" reason={`${asSentence(state.statusError)} This is the last status received.`} />
  ) : null;

  // Checked first: a switch from "no profile" (or a stop) is still a switch.
  if (state.switching) {
    return (
      <div className="loadout-banner loadout-banner-switching">
        <div className="loadout-banner-content">
          {stale}
          <div className="loadout-switching-header">
            <span className="loadout-switching-icon">⟳</span>
            <span>
              {state.switchTarget ? `SWITCHING TO ${state.switchTarget.name}` : 'SWITCHING LOADOUT'}
            </span>
          </div>
          <div className="loadout-switching-desc">
            {switchPhaseText(state.phase, { loadoutRunning: Boolean(state.activeProfile) })}
          </div>
          <div className="loadout-progress-bar">
            <div className="loadout-progress-fill"></div>
          </div>
        </div>
      </div>
    );
  }

  // GET /status failed and no profile was ever received: "No active profile" would be a guess.
  if (!state.activeProfile && state.statusError) {
    return (
      <div className="loadout-banner loadout-banner-empty">
        <Unavailable what="active loadout" reason={`${asSentence(state.statusError)} Retrying.`} />
      </div>
    );
  }

  // gpuTelemetry is null until the first /status answer: a loadout may well be running.
  if (!state.activeProfile && !state.gpuTelemetry) {
    return (
      <div className="loadout-banner loadout-banner-empty">
        <div className="loadout-empty-text">Loading the active loadout…</div>
      </div>
    );
  }

  if (!state.activeProfile) {
    return (
      <div className="loadout-banner loadout-banner-empty">
        <div className="loadout-banner-content">
          <div className="loadout-empty-text">
            No active loadout — select one to begin
          </div>
          <LoadoutError />
          <Btn variant="cyan" onClick={() => navigate('/loadout')}>
            Go to Loadout
          </Btn>
        </div>
      </div>
    );
  }

  const timeSince = formatTimeSince(state.lastSwitched);

  return (
    <div className="loadout-banner">
      <div className="loadout-banner-content">
        <div className="loadout-banner-title">ACTIVE LOADOUT</div>
        {stale}
        
        <div className="loadout-profile-name">{state.activeProfile}</div>
        
        <div className="loadout-profile-meta">
          {timeSince ? `switched ${timeSince}` : ''}
        </div>

        <div className="loadout-services">
          {state.runningServices && state.runningServices.map((service) => (
            <Tag key={service} variant="cyan">
              {service}
            </Tag>
          ))}
        </div>

        {HEALTH_TEXT[state.health?.state] && (
          <div className="loadout-health">
            {HEALTH_TEXT[state.health.state]}: {state.health.services.join(', ')}
          </div>
        )}

        {state.skippedServices.length > 0 && (
          <ul className="loadout-skipped">
            {state.skippedServices.map((s) => <li key={s.service}>{s.reason}</li>)}
          </ul>
        )}

        <LoadoutError />


        <div className="loadout-banner-buttons">
          <Btn variant="cyan" onClick={() => navigate('/loadout')}>
            Switch Loadout →
          </Btn>
          <Btn variant="red" onClick={handleStopAll} busy={stopping}>
            {stopping ? 'Stopping…' : 'Stop All'}
          </Btn>
        </div>
        <NoAnswerYet waiting={stopping} />
      </div>
    </div>
  );
}
