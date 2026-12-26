import { BACKFILL_LINES, MAX_LINES } from '../../../utils/logTail';
import { Panel } from '../../Panel';

export function HelpMonitor() {
  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Monitor</h2>
        <p className="help-section-subtitle">
          The Monitor page is the observability hub. It provides live GPU and host status, GPU and host usage history, container health, a live log viewer, LLM traces, and an alert history — organized into four tabs.
        </p>
      </div>

      <Panel title="Tabs">
        <div className="help-body">
          <p>The page has four tabs. The tab is part of the address, so <strong>#/monitor/logs</strong> links straight to the log viewer.</p>
          <ul>
            <li><strong>Overview</strong> — graphs and live status only (below)</li>
            <li><strong>Alerts</strong> — active alerts in full, and the alert history</li>
            <li><strong>Logs</strong> — the log viewer, full width</li>
            <li><strong>Traces</strong> — LLM traces, full width</li>
          </ul>
          <p>The Monitor entry in the sidebar shows how many alerts are firing. On the Overview a single line gives the same count and links to the Alerts tab.</p>
        </div>
      </Panel>

      <Panel title="Overview: Hotspots">
        <div className="help-body">
          <p>What is hot right now, from live readings:</p>
          <ul>
            <li><strong>GPUs</strong> — temperature, power, utilization and VRAM per GPU against their limits. Temperature turns amber above 83°C and red above 90°C (the same limits as the GPUHighTemperature and GPUCriticalTemperature alerts). Power is drawn against each card&apos;s power limit as the driver reports it (230 W for this workstation&apos;s A5500s); a card that reports none has no power bar. VRAM turns red under 1 GiB free.</li>
            <li><strong>CPU cores</strong> — one cell per core, darker red for busier cores. Point at a cell to read its load, or open <em>Load per core as a list</em> for all of them.</li>
            <li><strong>Top containers</strong> — the five containers using the most memory, and the five using the most CPU (percent of one core, from cAdvisor). A dash means the value could not be read.</li>
          </ul>
        </div>
      </Panel>

      <Panel title="Overview: Resource history">
        <div className="help-body">
          <p>Line graphs of GPU utilization, VRAM used, temperature and power for every GPU, and host CPU, RAM and storage. Dashed lines mark the alert thresholds, and the power limit when every GPU in the graph has the same one. Move the pointer over a graph to read the values at that time. With a keyboard, also with a screen reader on a computer, Tab to the graph and use the arrow keys (Page Up and Page Down for bigger steps, Home and End for the oldest and newest point, Escape to close the values). A time picked with the keys keeps its values until you move.</p>
          <ul>
            <li><strong>Time range</strong> — 1h, 4h, 8h, 12h or 24h. One selector drives every graph, and your choice is remembered in this browser.</li>
            <li><strong>Where it comes from</strong> — Prometheus, not the browser tab. History therefore covers times when this page was closed and survives a restart of the Loadout Manager. Each point is the average (utilization, power) or the peak (VRAM, temperature, RAM, storage) of its time step, so short spikes still show on the longer ranges.</li>
            <li><strong>Gaps</strong> — where Prometheus has no samples the line is broken; it is never filled in.</li>
          </ul>
          <div className="help-warn">
            <strong>Unavailable:</strong> if Prometheus cannot be reached, the graphs say so and give the reason. The live Hotspots and Monitors keep working, because they read the GPUs and the host directly.
          </div>
        </div>
      </Panel>

      <Panel title="Overview: Monitors">
        <div className="help-body">
          <p>Compact status tiles for the live values: one per GPU (utilization, active or idle, VRAM), the host (CPU, RAM, disk), the containers cAdvisor reports, and the number of active alerts. Under the tiles is the container table.</p>
        </div>
      </Panel>

      <Panel title="Logs tab">
        <div className="help-body">
          <p>Streams live log output from a service&apos;s container.</p>
          <ol className="help-steps">
            <li className="help-step">
              <span className="help-step-number">1</span>
              <div className="help-step-body">Select a service from the dropdown. It lists the services the Loadout Manager manages that have a container, running or stopped. <span className="help-code">axolotl</span>, the default, is always listed and shows as unavailable if it has no container. Services the Tools page cannot start or stop are listed too, and Dify has one entry per container (for example <span className="help-code">dify-api</span> and <span className="help-code">dify-worker</span>). If the service list cannot be read, a short built-in list is offered instead.</div>
            </li>
            <li className="help-step">
              <span className="help-step-number">2</span>
              <div className="help-step-body">The last {BACKFILL_LINES} lines of the log are loaded first, then new lines appear as the service writes them. The panel keeps up to {MAX_LINES} lines.</div>
            </li>
            <li className="help-step">
              <span className="help-step-number">3</span>
              <div className="help-step-body">Use the <span className="help-code">grep</span> filter to show only the lines containing some text, or write <span className="help-code">/pattern/</span> for a regular expression. Use the level filter (ALL / INFO / WARN / ERROR) to focus on issues.</div>
            </li>
            <li className="help-step">
              <span className="help-step-number">4</span>
              <div className="help-step-body">Click the Download button to save the last {MAX_LINES} lines of the selected service&apos;s log as a text file for offline analysis. The level and grep filters do not apply to the file.</div>
            </li>
          </ol>
        </div>
      </Panel>

      <Panel title="Traces tab">
        <div className="help-body">
          <p>Shows inference request telemetry from Langfuse. Each row is one trace and includes:</p>
          <ul>
            <li><strong>Name</strong> — the name the trace was logged with; a dash if it has none</li>
            <li><strong>Latency</strong> — total time of the trace</li>
            <li><strong>Scores</strong> — how many scores the trace has, a dash for none; their names and values are in Langfuse</li>
            <li><strong>Prompt and completion</strong> — hidden until you expand a trace and press Reveal</li>
          </ul>
          <p>The model that served a request and its token counts are not in Langfuse&apos;s list of traces, so the <em>in</em> and <em>out</em> columns show a dash: look them up in Langfuse.</p>
          <p>The name filter shows the traces whose name is exactly what you type, capitals included; part of a name finds nothing. The latency filter shows the traces that took at least that many seconds.</p>
          <p>Traces come 50 to a page, newest first. Previous and Next below the list move between pages, and the line between them shows which traces are on screen and how many there are. Changing a filter goes back to the first page. When a page cannot be loaded, Retry asks for it again.</p>
          <p>Langfuse must be running (Storage & Vector group in Tools) for traces to appear. Configure your inference clients to send telemetry to the Langfuse endpoint.</p>
        </div>
      </Panel>

      <Panel title="Alerts tab">
        <div className="help-body">
          <p>Displays all active and historical alerts raised by the monitoring system:</p>
          <ul>
            <li><strong>Active alerts</strong> — listed in full at the top of the tab. The count is also shown on the Monitor nav badge in the sidebar and on the Overview summary line. When Alertmanager does not answer, the list comes from the alert history and each alert reads <em>Not confirmed</em>, with when it was last seen</li>
            <li><strong>Alert history</strong> — the last 7 days, in the table below the active alerts, with when each fired (your local time), how long it lasted (or <em>firing</em>, with the time so far and when Alertmanager last sent it, up to 4 hours ago for an alert that keeps firing) and its description. It is read again every 30 seconds while the page is visible; if that fails, the last list stays on screen with a note saying why</li>
            <li><strong>Alert channels</strong> — where notifications are sent. They are set in <span className="help-code">docker/.env</span> (<span className="help-code">ALERT_*</span>); <strong>Send test</strong> sends one through each, and needs the admin role when API enforcement is on</li>
          </ul>
          <p>Alerts cannot be dismissed or fixed from this tab. An alert clears by itself once its condition goes away, so fix the cause (for example, restart a service from Operations → Services).</p>
          <p>What each alert means, what to check first and how to fix it is in <span className="help-code">docs/runbooks/alerts.md</span> in the repository, one section per alert. The notifications link to the alert&apos;s section.</p>
        </div>
      </Panel>
    </div>
  );
}
