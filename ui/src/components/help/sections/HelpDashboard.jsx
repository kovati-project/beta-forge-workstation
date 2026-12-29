import { Panel } from '../../Panel';

export function HelpDashboard() {
  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Dashboard</h2>
        <p className="help-section-subtitle">
          The Dashboard is your real-time system overview. It shows GPU status, service health, system metrics, and recent activity at a glance.
        </p>
      </div>

      <Panel title="GPU Status Cards">
        <div className="help-body">
          <p>Each card represents one GPU (GPU 0–3). Cards show:</p>
          <ul>
            <li><strong>VRAM</strong> — current memory usage vs. total (24 GiB per A5500)</li>
            <li><strong>Util</strong> — compute load at the current moment</li>
            <li><strong>Temp</strong> — GPU core temperature in °C</li>
            <li><strong>Power</strong> — current power draw in watts</li>
            <li><strong>NVLink bridge</strong> — a badge naming the bridge the GPU is on (GPUs 0+3 and 1+2 are linked)</li>
            <li><strong>Service</strong> — the service of the active loadout that runs on the GPU, if any</li>
          </ul>
          <div className="help-tip">
            <strong>Tip:</strong> vLLM reserves most of a GPU&apos;s memory when it starts (up to 92%), so a full VRAM bar on an inference GPU is normal. On a training or image GPU, a bar that stays near full means the job is close to its memory limit.
          </div>
        </div>
      </Panel>

      <Panel title="Active Loadout Banner">
        <div className="help-body">
          <p>The banner below the GPU cards shows the active loadout&apos;s name (e.g., <span className="help-code">inference-pair-a</span>), when it was switched to and its running services. <strong>Switch Loadout →</strong> opens the Loadout page; <strong>Stop All</strong> stops every service of the loadout after you confirm. If no loadout is active, the banner says so and offers <strong>Go to Loadout</strong>.</p>
          <p>A spinning indicator and a progress bar appear while a loadout switch is in progress — avoid starting new workloads during this time.</p>
        </div>
      </Panel>

      <Panel title="System Metrics">
        <div className="help-body">
          <p>Shows host-level resource utilization:</p>
          <ul>
            <li><strong>CPU Load</strong> — percentage across all cores (Threadripper Pro 5955WX, 16 cores)</li>
            <li><strong>RAM</strong> — memory in use vs. total, in GiB (the total is what the kernel reports, a little below the installed RAM)</li>
            <li><strong>VRAM Used</strong> — GPU memory in use across all four GPUs</li>
            <li><strong>Data Storage</strong> — space used on the <span className="help-code">/data</span> disk</li>
          </ul>
          <p>These update automatically every 10 seconds. A dash means the value could not be read.</p>
        </div>
      </Panel>

      <Panel title="Service Health Grid">
        <div className="help-body">
          <p>A compact grid showing the run state and port of every managed service. Colors:</p>
          <ul>
            <li><strong style={{color: 'var(--green)'}}>Green dot</strong> — service is running</li>
            <li><strong style={{color: 'var(--amber)'}}>Amber dot</strong> — service is starting, stopping, restarting, paused or degraded (a degraded tile says why)</li>
            <li><strong style={{color: 'var(--red)'}}>Red dot</strong> — service is in error, dead, unhealthy or in a crash loop (the tile says how often Docker has restarted it)</li>
            <li><strong>Gray dot</strong> — service is stopped or not deployed, or <strong>opted out</strong> (listed in <span className="help-code">DISABLED_SERVICES</span>)</li>
          </ul>
          <p>Click any service to jump to its card on the Tools page for detailed controls.</p>
        </div>
      </Panel>

      <Panel title="Activity Feed">
        <div className="help-body">
          <p>A chronological log of recent events the Loadout Manager records: alerts firing and resolving, failed or test alert notifications, model downloads and deleted incomplete downloads, changes to custom loadouts and assistant settings, switches and stops confirmed through the loadout assistant, loadout starts that left a service out or raised a warning, scheduled switches that were missed or cut short by a restart of the Loadout Manager, deletions of dataset and output files, Qdrant collections and backups (also ones that failed), service restarts from the Tools or Operations pages, and automatic Whisper restarts. It is not a full audit log: an ordinary loadout switch and a training run do not appear in it.</p>
        </div>
      </Panel>

      <Panel title="Topbar Alert Indicator">
        <div className="help-body">
          <p>When active alerts are present, the Monitor link in the sidebar shows a red badge with the count. The topbar also shows a service status summary: counts of running, error (including crash loops), degraded, paused, unknown and idle (stopped, not deployed or opted out) services, and one count for those starting, restarting or stopping. A count appears only when it is above zero; on a narrow screen the alert count is on the menu button. Go to Monitor → Alerts to review them. An alert cannot be dismissed there: it goes away when its condition clears.</p>
        </div>
      </Panel>
    </div>
  );
}
