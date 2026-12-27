import { useState, useEffect } from 'react';
import { useLocation } from 'react-router-dom';
import { useApp } from '../context/useApp';
import { Tag } from './Tag';
import { pageNameFor } from '../utils/pageName';
import { isErrorStatus } from '../utils/statusColor';
import { isOptedOut } from '../utils/serviceRegistry';
import { PRODUCT_NAME, documentTitle } from '../utils/productName';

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

  // Running, failed, degraded and the rest. A service in error or degraded is not "idle"
  // (#288); one the host opted out of (DISABLED_SERVICES) is not in error, whatever its
  // container's state.
  const services = Object.values(state.services || {});
  const runningCount = services.filter(s => s.status === 'running').length;
  const errorCount = services.filter(s => isErrorStatus(s.status) && !isOptedOut(s)).length;
  const degradedCount = services.filter(s => s.status === 'degraded').length;
  const idleCount = services.length - runningCount - errorCount - degradedCount;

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
        {runningCount > 0 && (
          <Tag variant="green">{runningCount} running</Tag>
        )}
        {errorCount > 0 && (
          <Tag variant="red">{errorCount} error{errorCount === 1 ? '' : 's'}</Tag>
        )}
        {degradedCount > 0 && (
          <Tag variant="amber">{degradedCount} degraded</Tag>
        )}
        {idleCount > 0 && (
          <Tag variant="amber">{idleCount} idle</Tag>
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
