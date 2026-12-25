import { useState, useEffect } from 'react';
import { useLocation } from 'react-router-dom';
import { useApp } from '../context/AppContext';
import { Tag } from './Tag';
import { pageNameFor } from '../utils/pageName';
import { isErrorStatus } from '../utils/statusColor';
import { PRODUCT_NAME, documentTitle } from '../utils/productName';

export function Topbar() {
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

  // Running, failed and the rest. A service in error is not "idle" (#288).
  const services = Object.values(state.services || {});
  const runningCount = services.filter(s => s.status === 'running').length;
  const errorCount = services.filter(s => isErrorStatus(s.status)).length;
  const idleCount = services.length - runningCount - errorCount;

  return (
    <div className="topbar">
      <div className="topbar-left">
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
        {idleCount > 0 && (
          <Tag variant="amber">{idleCount} idle</Tag>
        )}
        <div className="topbar-clock">{clock}</div>
      </div>
    </div>
  );
}
