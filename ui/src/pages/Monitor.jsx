import { useState } from 'react';
import { Link, Navigate, useParams } from 'react-router-dom';
import { useApp } from '../context/useApp';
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
import {
  MONITOR_TABS,
  loadRange,
  saveRange,
  tabFromParam,
  tabPath,
} from '../utils/historyChart';
import { PageHeader } from '../components/PageHeader';
import './Monitor.css';

function Overview({ alerts, knownGpus }) {
  const live = useMonitorLive();
  const [range, setRange] = useState(() => loadRange(window.localStorage));

  const changeRange = (next) => {
    setRange(next);
    saveRange(window.localStorage, next);
  };

  const vramTotal = Math.max(0, ...Object.values(live.gpu || {}).map((g) => g?.vram_total_gb || 0));

  return (
    <div className="monitor-overview">
      <AlertSummary alerts={alerts} />

      <Panel title="Hotspots" subtitle="What is hot right now">
        <Hotspots gpu={live.gpu} knownGpus={knownGpus} system={live.system} containers={live.containers} />
      </Panel>

      <Panel title="Resource history" subtitle="From Prometheus; one range for every graph">
        <ResourceHistory range={range} onRangeChange={changeRange} vramTotal={vramTotal} />
      </Panel>

      <Panel title="Monitors" subtitle="Live status">
        <MonitorTiles gpu={live.gpu} knownGpus={knownGpus} system={live.system} containers={live.containers} alerts={alerts} />
      </Panel>
    </div>
  );
}

export function Monitor() {
  const { state } = useApp();
  const { tab: tabParam } = useParams();
  // The app-wide poller (useAlerts, mounted in Shell) keeps these fresh; the
  // page just reads them — no second /api/alerts timer of its own.
  const alerts = state.alerts;

  const tab = tabFromParam(tabParam);
  if (tab === null) return <Navigate to={tabPath('overview')} replace />;

  return (
    <div className="monitor-page">
      <PageHeader title="Monitor">
        <span className="system-mode">{state?.systemMode || 'workstation'}</span>
      </PageHeader>

      {/* Each tab is a route (/monitor/alerts, ...), so these are links in a nav
          with aria-current, not an ARIA tablist: role="tab" promises arrow-key
          movement and tabpanels that a set of links does not have (#286). */}
      <nav className="monitor-tabs" aria-label="Monitor sections">
        {MONITOR_TABS.map((t) => (
          <Link
            key={t.id}
            to={tabPath(t.id)}
            aria-current={t.id === tab ? 'page' : undefined}
            className={`monitor-tab ${t.id === tab ? 'active' : ''}`}
          >
            {t.label}
            {t.id === 'alerts' && alerts?.available && alerts.active.length > 0 && (
              <span className="monitor-tab-badge">{alerts.active.length}</span>
            )}
          </Link>
        ))}
      </nav>

      {tab === 'overview' && <Overview alerts={alerts} knownGpus={state.knownGpus} />}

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
