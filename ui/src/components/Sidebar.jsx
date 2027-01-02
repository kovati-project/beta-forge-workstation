import { useEffect, useRef, useState } from 'react';
import { useApp } from '../context/useApp';
import { useSystemMetrics } from '../hooks/useSystemMetrics';
import { useVersion } from '../hooks/useVersion';
import { NavItem } from './NavItem';
import { DotStatus } from './DotStatus';
import { PRODUCT_NAME } from '../utils/productName';
import { focusables, trapTab } from '../utils/focus';

// `drawerOpen` is only ever true on a narrow screen, where this is an overlay.
export function Sidebar({ id, drawerOpen = false, onClose }) {
  const ref = useRef(null);
  useEffect(() => {
    if (drawerOpen) focusables(ref.current)[0]?.focus();
  }, [drawerOpen]);

  const onKeyDown = (e) => {
    if (!drawerOpen) return;
    if (e.key === 'Escape') onClose();
    else trapTab(e, ref.current);
  };

  const { state } = useApp();
  const { metrics, error: metricsError } = useSystemMetrics();
  const { version, info } = useVersion();
  // Tooltip: whatever build info the deploy recorded (GET /api/version).
  const buildInfo = [info?.build, info?.commit].filter((v) => v && v !== 'unknown');
  const buildTitle = buildInfo.length ? buildInfo.join(' · ') : undefined;
  const productName = PRODUCT_NAME;

  // Determine uptime display
  const formatUptime = (seconds) => {
    if (seconds == null) return '—';
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor((seconds % 86400) / 3600);
    const mins = Math.floor((seconds % 3600) / 60);
    if (days > 0) return `${days}d ${hours}h ${mins}m`;
    if (hours > 0) return `${hours}h ${mins}m`;
    return `${mins}m`;
  };

  // Only what telemetry reports: nothing is assumed when it is empty.
  const gpus = state.gpus || [];
  const gpuCount = gpus.length;
  const totalVram = Math.round(gpus.reduce((sum, g) => sum + (g.vram_total_gb || 0), 0));
  // gpuTelemetry is null until the first /status answer: nothing is known yet.
  const waiting = gpuCount === 0 && !state.gpuTelemetry;
  let gpuSummary = waiting ? 'Checking GPUs…' : 'GPUs unavailable';
  const unread = state.gpuTelemetry?.unreadable?.length || 0;
  if (gpuCount > 0) {
    const all = gpuCount + unread;
    gpuSummary = `${unread ? `${gpuCount} of ` : ''}${all} GPU${all === 1 ? '' : 's'} · ${totalVram} GiB`;
  }
  let footerDot = waiting ? 'gray' : 'green';
  if (state.statusError) footerDot = 'red';
  const isAppliance = state.systemMode === 'appliance';
  // Announced from outside the drawer: on a narrow screen the closed drawer is
  // visibility:hidden, and a live region in it says nothing.
  const [wasDown, setWasDown] = useState(false);
  if (state.statusError && !wasDown) setWasDown(true);
  // No answer, signed out, or the server's reason (useGpuStatus).
  const down = state.statusError ? state.statusShown || 'Backend unreachable' : null;
  let backendNews = '';
  if (down) backendNews = down;
  else if (wasDown) backendNews = gpuSummary;

  return (
    <>
      <div
        ref={ref}
        id={id}
        className={`sidebar ${drawerOpen ? 'open' : ''}`}
        role={drawerOpen ? 'dialog' : undefined}
        aria-modal={drawerOpen ? 'true' : undefined}
        aria-label={drawerOpen ? 'Navigation' : undefined}
        tabIndex={drawerOpen ? -1 : undefined}
        onKeyDown={onKeyDown}
        // The link to the page already shown changes no route but still closes it.
        // Not on a click that opens a new tab or window: this page stays as it is.
        // (defaultPrevented says nothing here: the router's Link sets it on a plain click.)
        onClick={(e) => {
          const plain = e.button === 0 && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey);
          if (drawerOpen && plain && e.target.closest('a')) onClose();
        }}
      >
        <button type="button" className="sidebar-close" aria-label="Close navigation menu" onClick={onClose}>
          ✕
        </button>
        <div className="sidebar-logo">
          <div className="sidebar-logomark">◆</div>
          <div className="sidebar-product-name">{productName}</div>
          <div
            className="sidebar-product-sub"
            title={buildTitle}
          >
            {isAppliance
              ? ['Managed Appliance', version && `v${version}`].filter(Boolean).join(' · ')
              : [version && `v${version}`, gpuCount > 0 && `${gpuCount} GPU${gpuCount === 1 ? '' : 's'}`].filter(Boolean).join(' · ')}
          </div>
        </div>

        <nav className="sidebar-nav" aria-label="Primary">
          <div className="sidebar-section">
            <div className="sidebar-section-header">CONTROL</div>
            <NavItem to="/dashboard">Dashboard</NavItem>
            <NavItem to="/loadout">Loadout</NavItem>
            <NavItem to="/tools">Tools</NavItem>
          </div>

          <div className="sidebar-section">
            <div className="sidebar-section-header">WORKLOADS</div>
            <NavItem to="/training">Training</NavItem>
            <NavItem to="/resources">Resources</NavItem>
          </div>

          <div className="sidebar-section">
            <div className="sidebar-section-header">PLATFORM</div>
            <NavItem to="/expose">Expose</NavItem>
            <NavItem to="/voice">Voice</NavItem>
            <NavItem to="/monitor" badge={state.alertCount || null}>
              Monitor
            </NavItem>
            <NavItem to="/operations">Operations</NavItem>
            <NavItem to="/admin">Admin</NavItem>
            <NavItem to="/settings">Settings</NavItem>
          </div>
        </nav>

        <nav className="sidebar-help" aria-label="Help">
          <NavItem to="/help">Help</NavItem>
        </nav>

        <div className="sidebar-footer">
          {/* Backend reachability from the /status poll: the dot was always green (#287).
              The title adds the request's own error to what the line says. */}
          <div
            className="sidebar-footer-item"
            title={down && !down.includes(state.statusError) ? `${down} (${state.statusError})` : down || undefined}
          >
            <DotStatus status={footerDot} />
            <span>{down || gpuSummary}</span>
          </div>
          <div className="sidebar-footer-item">
            uptime {formatUptime(metricsError ? null : metrics?.uptime_seconds)}
          </div>
        </div>
      </div>
    <div className="live-empty" aria-live="polite">{backendNews}</div>
    </>
  );
}
