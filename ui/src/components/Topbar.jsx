import { useState, useEffect } from 'react';
import { useLocation } from 'react-router-dom';
import { useApp } from '../context/useApp';
import { Tag } from './Tag';
import { pageNameFor } from '../utils/pageName';
import { isErrorStatus } from '../utils/statusColor';
import { isOptedOut } from '../utils/serviceRegistry';
import { PRODUCT_NAME, documentTitle } from '../utils/productName';

// Statuses on their way to another one share a tag, named after those present.
const TRANSITIONAL = ['starting', 'restarting', 'stopping'];
// Only these are "idle"; a status not named here or above is "unknown".
const IDLE = new Set(['stopped', 'exited', 'created', 'not_deployed']);

// The one tag a service is counted in. A service in error or degraded is not "idle"
// (#288); one the host opted out of (DISABLED_SERVICES) and not in use is, not an error.
function countedAs(service) {
  const { status } = service;
  if (isOptedOut(service) || IDLE.has(status)) return 'idle';
  if (isErrorStatus(status)) return 'error';
  if (TRANSITIONAL.includes(status)) return 'transitional';
  return ['running', 'degraded', 'paused'].includes(status) ? status : 'unknown';
}

export function Topbar({ menuOpen = false, onMenuClick, menuButtonRef, menuControls }) {
  const { state } = useApp();
  const location = useLocation();
  const [clock, setClock] = useState(new Date().toLocaleTimeString('en-US', { hour12: false }));

  const pageName = pageNameFor(location.pathname);

  // Each route names the browser tab, so tabs and history entries are told apart (#288).
  useEffect(() => {
    document.title = documentTitle(pageName);
  }, [pageName]);

  // Update clock every second
  useEffect(() => {
    const interval = setInterval(() => {
      setClock(new Date().toLocaleTimeString('en-US', { hour12: false }));
    }, 1000);
    return () => clearInterval(interval);
  }, []);

  const services = Object.values(state.services || {});
  const counts = {};
  for (const service of services) {
    const key = countedAs(service);
    counts[key] = (counts[key] || 0) + 1;
  }
  const transitionalWords = TRANSITIONAL
    .filter(word => services.some(s => s.status === word))
    .join('/');

  return (
    <div className="topbar">
      <div className="topbar-left">
        {/* Narrow screens only (shell.css). It carries the Monitor alert count,
            which is otherwise out of sight inside the closed drawer. */}
        <button
          ref={menuButtonRef}
          type="button"
          className="topbar-menu"
          aria-label={state.alertCount ? `Navigation menu, active alerts: ${state.alertCount}` : 'Navigation menu'}
          aria-expanded={menuOpen}
          aria-controls={menuControls}
          onClick={onMenuClick}
        >
          <span aria-hidden="true">☰</span>
          {state.alertCount > 0 && (
            <span className="sidebar-nav-item-badge" aria-hidden="true">{state.alertCount}</span>
          )}
        </button>
        <span className="topbar-breadcrumb">{PRODUCT_NAME} ›</span>
        <span className="topbar-page-name">{pageName}</span>
      </div>

      <div className="topbar-right">
        {state.activeProfile && (
          <Tag variant="cyan">{state.activeProfile}</Tag>
        )}
        {counts.running > 0 && (
          <Tag variant="green">{counts.running} running</Tag>
        )}
        {counts.error > 0 && (
          <Tag variant="red">{counts.error} error{counts.error === 1 ? '' : 's'}</Tag>
        )}
        {counts.degraded > 0 && (
          <Tag variant="amber">{counts.degraded} degraded</Tag>
        )}
        {counts.transitional > 0 && (
          <Tag variant="amber">{counts.transitional} {transitionalWords}</Tag>
        )}
        {counts.paused > 0 && (
          <Tag variant="amber">{counts.paused} paused</Tag>
        )}
        {counts.unknown > 0 && (
          <Tag variant="gray">{counts.unknown} unknown</Tag>
        )}
        {counts.idle > 0 && (
          <Tag variant="amber">{counts.idle} idle</Tag>
        )}
        {/* The counts are from the last good /api/services answer. */}
        {state.servicesError && services.length > 0 && (
          <Tag variant="amber">service counts out of date</Tag>
        )}
        <div className="topbar-clock">{clock}</div>
      </div>
    </div>
  );
}
