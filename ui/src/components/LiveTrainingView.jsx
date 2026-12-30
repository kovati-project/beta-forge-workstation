import { useMemo, useState } from 'react';
import { Btn } from './Btn';
import { useDialogs } from '../hooks/useDialogs';
import { VBar } from './VBar';
import { useApp } from '../context/useApp';
import { useLogStream } from '../hooks/useTraining';
import { useConfirmedStreamNews } from '../hooks/useStreamAnnouncement';
import { LiveStatus } from './LiveStatus';
import { stopTraining, exportCheckpoint } from '../utils/trainingAPI';
import { errorNotice, noticeKind } from '../utils/apiErrors';
import { unreadableGpus } from '../utils/gpus';
import { currentEpoch, parseTrainingMetrics } from '../utils/trainingMetrics';
import './LiveTrainingView.css';

export function LiveTrainingView({ mode, config, onStop }) {
  const { state, refreshServices } = useApp();
  const service = mode === 'text' ? 'axolotl' : 'kohya';
  const { lines, firstSeq, containerRef, error: streamError, announcement } = useLogStream(service);
  // The log stream also ends when the job's container exits or is stopped, and
  // the last service poll may be from before that.
  const status = state.services?.[service]?.status;
  const { checked, lost, news } = useConfirmedStreamNews(announcement, {
    expected: status !== 'stopped' && status !== 'stopping',
    refresh: refreshServices,
  });
  const ended = checked && status === 'stopped';
  const streamNews = ended ? `Log stream ended: ${service} is stopped` : news;
  const [stopping, setStopping] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState(null);
  const { confirm, notify, notifyIfGone } = useDialogs();

  // Latest value of each metric across the shown lines, not just the last line;
  // null until the log reports it (#288).
  const metrics = useMemo(() => parseTrainingMetrics(lines), [lines]);
  const epochs = config?.num_epochs || 1;
  const epoch = currentEpoch(metrics, epochs);

  const handleStop = async () => {
    if (!(await confirm({
      title: 'Stop training?',
      message: 'This halts the current job.',
      confirmLabel: 'Stop training',
      danger: true,
    }))) return;

    setStopping(true);
    try {
      await stopTraining();
      onStop?.();
    } catch (error) {
      console.error('Failed to stop training:', error);
      // 501: the API cannot stop jobs, so the run goes on. The view stays open:
      // closing it would look like a stop.
      const refused = error.status === 501 ? `The run was not stopped. ${error.message}` : null;
      setExportError(refused ?? errorNotice('stopping training', error, 'Stop failed'));
      notifyIfGone(refused ?? errorNotice('stopping training', error), { kind: refused ? 'error' : noticeKind(error) });
    } finally {
      setStopping(false);
    }
  };

  const handleExport = async () => {
    setExporting(true);
    setExportError(null);
    try {
      const result = await exportCheckpoint(config?.run_name || 'training-export');
      notify(`Checkpoint exported to: ${result.path || '/data/checkpoints/'}`);
    } catch (error) {
      setExportError(`Export failed: ${error.message}`);
      notifyIfGone(errorNotice('exporting the checkpoint', error), { kind: 'error' });
    } finally {
      setExporting(false);
    }
  };

  const modelLabel = mode === 'text' ? config?.base_model || 'Model' : 'Image Model';
  const epochProgress = metrics.totalSteps
    ? Math.min(100, Math.round((metrics.step / metrics.totalSteps) * 100))
    : 0;

  return (
    <div className="live-training-view">
      <div className="training-header">
        <span className="training-title">
          Training: {modelLabel} · LoRA rank {config?.lora_r ?? config?.network_dim ?? '—'}
        </span>
        <span className="training-epoch">
          epoch {epoch ?? '—'} / {epochs}
        </span>
      </div>

      <div className="training-progress">
        <div className="progress-section">
          <span className="progress-label">EPOCH PROGRESS</span>
          <div className="progress-bar-wrapper">
            <VBar pct={epochProgress} variant="cyan" />
          </div>
          <span className="progress-text">
            {metrics.totalSteps ? `${metrics.step} / ${metrics.totalSteps}` : '—'}
          </span>
        </div>
      </div>

      {/* GPU VRAM */}
      <div className="gpu-section">
        <div className="section-title">GPU VRAM:</div>
        <div className="gpu-bars">
          {state.gpus?.map((gpu) => (
            <div key={gpu.index} className="gpu-bar-item">
              <span className="gpu-label">GPU{gpu.index}</span>
              <div className="gpu-bar-wrapper">
                <VBar
                  pct={gpu.vram_total_gb ? Math.round((gpu.vram_used_gb / gpu.vram_total_gb) * 100) : 0}
                  variant="cyan"
                />
              </div>
              <span className="gpu-value">
                {gpu.vram_used_gb.toFixed(1)}/{gpu.vram_total_gb} GiB
              </span>
            </div>
          ))}
          {Object.entries(unreadableGpus(state.gpuTelemetry)).map(([index, error]) => (
            <div key={index} className="gpu-bar-item">
              <span className="gpu-label">GPU{index}</span>
              <span className="gpu-value">no reading: {error}</span>
            </div>
          ))}
        </div>
      </div>

      {/* Metrics */}
      <div className="metrics-section">
        <div className="metrics-row">
          <span className="metric-label">LOSS:</span>
          <span className="metric-value">{metrics.loss == null ? '—' : metrics.loss.toFixed(4)}</span>
          <span className="metric-label">GRAD NORM:</span>
          <span className="metric-value">{metrics.gradNorm == null ? '—' : metrics.gradNorm.toFixed(3)}</span>
          <span className="metric-label">LR:</span>
          <span className="metric-value">{config?.learning_rate ?? '—'}</span>
          <span className="metric-label">ETA:</span>
          <span className="metric-value">{metrics.eta ?? '—'}</span>
        </div>
      </div>

      {/* Log Output */}
      <div className="logs-section">
        <div className="logs-header">
          LOG OUTPUT
          {ended && <span className="logs-stream-ended">ended: {service} is stopped</span>}
          {lost && streamError && (
            <span className="logs-stream-lost">disconnected, reconnecting...</span>
          )}
        </div>
        <div className="live-training-logs" ref={containerRef}>
          {lines.map((line, idx) => (
            <div key={firstSeq + idx} className="log-line">
              {line}
            </div>
          ))}
        </div>
        <LiveStatus className="visually-hidden">{streamNews}</LiveStatus>
      </div>

      {/* Actions */}
      <div className="training-actions">
        <Btn
          variant="gray"
          size="sm"
          onClick={handleExport}
          busy={exporting}
        >
          {exporting ? 'Exporting...' : 'Export Checkpoint'}
        </Btn>
        <Btn
          variant="red"
          size="sm"
          onClick={handleStop}
          busy={stopping}
        >
          {stopping ? 'Stopping...' : 'Stop Training'}
        </Btn>
      </div>

      {exportError && (
        <div className="export-error" role="alert">
          ⚠ {exportError}
        </div>
      )}
    </div>
  );
}
