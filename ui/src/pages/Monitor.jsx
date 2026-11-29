import { useState, useEffect } from 'react';
import { Link, Navigate, useParams } from 'react-router-dom';
import { useApp } from '../context/AppContext';
import { Panel } from '../components/Panel';
import { AlertSummary } from '../components/AlertSummary';
import { ActiveAlertsList } from '../components/ActiveAlertsList';
import { AlertChannelsSection } from '../components/AlertChannelsSection';
import { AlertHistorySection } from '../components/AlertHistorySection';
import { Hotspots } from '../components/Hotspots';
import { LLMTracesSection } from '../components/LLMTracesSection';
import { LogViewerSection } from '../components/LogViewerSection';
import { MonitorTiles } from '../components/MonitorTiles';
import { ResourceHistory } from '../components/ResourceHistory';
import { useMonitorLive } from '../hooks/useMonitorLive';
import { getAlerts } from '../utils/monitorAPI';
import {
  MONITOR_TABS,
  loadRange,
  saveRange,
  tabFromParam,
  tabPath,
} from '../utils/historyChart';
import './Monitor.css';

const ALERT_POLL_MS = 30000;

function Overview({ alerts }) {
  const live = useMonitorLive();
  const [range, setRange] = useState(() => loadRange(window.localStorage));

  const changeRange = (next) => {
    setRange(next);
    saveRange(window.localStorage, next);
  };

  return (
    <div className="monitor-overview">
      <AlertSummary alerts={alerts} />

      <Panel title="Hotspots" subtitle="What is hot right now">
        <Hotspots gpu={live.gpu} system={live.system} containers={live.containers} />
      </Panel>

      <Panel title="Resource history" subtitle="From Prometheus; one range for every graph">
        <ResourceHistory range={range} onRangeChange={changeRange} />
      </Panel>

      <Panel title="Monitors" subtitle="Live status">
        <MonitorTiles gpu={live.gpu} system={live.system} containers={live.containers} alerts={alerts} />
      </Panel>
    </div>
  );
}

export function Monitor() {
  const { state } = useApp();
  const { tab: tabParam } = useParams();
  const [alerts, setAlerts] = useState(null);

  useEffect(() => {
    let cancelled = false;
    const loadAlerts = async () => {
      const data = await getAlerts();
      if (cancelled) return;
      setAlerts({ active: data.active || [], available: data.available !== false });
    };
    loadAlerts();
    const interval = setInterval(loadAlerts, ALERT_POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, []);

  const tab = tabFromParam(tabParam);
  if (tab === null) return <Navigate to={tabPath('overview')} replace />;

  return (
    <div className="monitor-page">
      <header className="page-header">
        <h1>Monitor</h1>
        <span className="system-mode">{state?.systemMode || 'workstation'}</span>
      </header>

      <nav className="monitor-tabs" role="tablist" aria-label="Monitor sections">
        {MONITOR_TABS.map((t) => (
          <Link
            key={t.id}
            to={tabPath(t.id)}
            role="tab"
            aria-selected={t.id === tab}
            className={`monitor-tab ${t.id === tab ? 'active' : ''}`}
          >
            {t.label}
            {t.id === 'alerts' && alerts?.available && alerts.active.length > 0 && (
              <span className="monitor-tab-badge">{alerts.active.length}</span>
            )}
          </Link>
        ))}
      </nav>

      {tab === 'overview' && <Overview alerts={alerts} />}

      {tab === 'alerts' && (
        <div className="monitor-stack">
          <Panel title="Active alerts">
            <ActiveAlertsList alerts={alerts} />
          </Panel>
          <Panel title="Alert history">
            <AlertHistorySection />
          </Panel>
          <Panel title="Alert channels">
            <AlertChannelsSection />
          </Panel>
        </div>
      )}

      {tab === 'logs' && (
        <Panel title="Log viewer">
          <LogViewerSection />
        </Panel>
      )}

      {tab === 'traces' && (
        <Panel title="LLM traces">
          <LLMTracesSection />
        </Panel>
      )}
    </div>
  );
}
