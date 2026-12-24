import { useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useApp } from '../context/AppContext';
import { Btn } from './Btn';
import { Unavailable } from './Unavailable';
import { Tag } from './Tag';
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

// /status `phase` (loadout-manager SWITCH_PHASES): the step a switch or stop is on.
const PHASE_TEXT = {
  pulling: 'downloading images (the running loadout keeps serving)',
  stopping: 'stopping services',
  checking_vram: 'checking free VRAM',
  starting: 'starting services',
  cleaning_up: 'start failed: stopping what was started',
  rolling_back: 'start failed: restarting the previous loadout',
};

export function ActiveLoadoutBanner() {
  const navigate = useNavigate();
  const { state } = useApp();
  const [stopping, setStopping] = useState(false);
  // A ref, not the state: two clicks in one tick both see the old state.
  const stoppingRef = useRef(false);

  const handleStopAll = async () => {
    if (stoppingRef.current) return;
    const confirmed = window.confirm(
      `Stop all services of the active loadout${state.activeProfile ? ` "${state.activeProfile}"` : ''}?`);
    if (confirmed) {
      stoppingRef.current = true;
      setStopping(true);
      try {
        const response = await fetch('/stop', { method: 'POST' });
        if (!response.ok) {
          const body = await response.json().catch(() => null);
          alert(`Failed to stop services${body?.detail ? `: ${body.detail}` : ''}`);
        }
      } catch (error) {
        alert(`Error stopping services: ${error.message}`);
      } finally {
        stoppingRef.current = false;
        setStopping(false);
      }
    }
  };

  // Checked first: a switch from "no profile" (or a stop) is still a switch.
  if (state.switching) {
    return (
      <div className="loadout-banner loadout-banner-switching">
        <div className="loadout-banner-content">
          <div className="loadout-switching-header">
            <span className="loadout-switching-icon">⟳</span>
            <span>
              {state.switchTarget ? `SWITCHING TO ${state.switchTarget.name}` : 'SWITCHING PROFILE'}
            </span>
          </div>
          <div className="loadout-switching-desc">
            {PHASE_TEXT[state.phase] || 'stopping services → draining VRAM → starting services'}
          </div>
          <div className="loadout-progress-bar">
            <div className="loadout-progress-fill"></div>
          </div>
        </div>
      </div>
    );
  }

  const lastError = state.lastError ? (
    <div className="loadout-error" role="alert">⚠ {state.lastError}</div>
  ) : null;

  // GET /status failed and no profile was ever received: "No active profile" would be a guess.
  if (!state.activeProfile && state.statusError) {
    return (
      <div className="loadout-banner loadout-banner-empty">
        <Unavailable what="active loadout" reason={`${state.statusError}. Retrying.`} />
      </div>
    );
  }

  if (!state.activeProfile) {
    return (
      <div className="loadout-banner loadout-banner-empty">
        <div className="loadout-banner-content">
          <div className="loadout-empty-text">
            No active profile — select a loadout to begin
          </div>
          {lastError}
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

        {lastError}


        <div className="loadout-banner-buttons">
          <Btn variant="cyan" onClick={() => navigate('/loadout')}>
            Switch Profile →
          </Btn>
          <Btn variant="red" onClick={handleStopAll} disabled={stopping}>
            {stopping ? 'Stopping…' : 'Stop All'}
          </Btn>
        </div>
      </div>
    </div>
  );
}
