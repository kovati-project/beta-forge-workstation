import { useEffect } from 'react';
import { useApp } from '../context/useApp';
import { bridgedGpus, loadGpuCount, saveGpuCount, unreadableGpus } from '../utils/gpus';
import { GpuCard } from './GpuCard';
import { Unavailable } from './Unavailable';
import './GpuStatusRow.css';
import { asSentence } from '../utils/apiErrors';

export function GpuStatusRow() {
  const { state } = useApp();
  const hasGpus = Boolean(state.gpus && state.gpus.length > 0);
  // `gpu_telemetry` from /status, kept by the shared reducer (null before the first poll).
  const telemetry = state.gpuTelemetry;
  const known = state.knownGpus.length;
  useEffect(() => { saveGpuCount(window.localStorage, known); }, [known]);

  if (hasGpus) {
    const bridged = bridgedGpus(state.knownGpus, state.gpuBridges);
    const unreadable = unreadableGpus(telemetry);
    const byIndex = new Map(state.gpus.map((gpu) => [gpu.index, gpu]));
    return (
      <div className="gpu-status-row">
        {state.statusError && (
          <Unavailable what="GPU status refresh" reason={`${asSentence(state.statusError)} The cards show the last reading received.`} />
        )}
        {state.knownGpus.map((i) => (byIndex.has(i) ? (
          <GpuCard key={i} gpu={byIndex.get(i)} bridged={bridged.includes(i)} activeProfile={state.activeProfile} />
        ) : (
          <GpuCard
            key={i}
            gpu={null}
            index={i}
            telemetryError={unreadable[i] || 'No reading: this GPU was reported earlier and is not reported now.'}
            announce
            activeProfile={null}
          />
        )))}
      </div>
    );
  }

  // GET /status itself failed and nothing has been received yet: the skeleton would
  // look like "still loading" forever. Retried on the next poll.
  const failure = !telemetry && state.statusError;
  if ((telemetry && telemetry.available === false) || failure) {
    const message = failure ? `GET /status failed: ${state.statusError}` : (telemetry.error || 'NVML could not be read');
    // A card for each GPU seen earlier; with none seen, one card that names none.
    const cards = state.knownGpus.length ? state.knownGpus : [undefined];
    return (
      <div className="gpu-status-row">
        {cards.map((index, i) => (
          <GpuCard
            key={`unavailable-${index ?? 'all'}`}
            gpu={null}
            index={index}
            telemetryError={message}
            // One failure, said once; a failed /status is said by the sidebar.
            announce={i === 0 && !failure}
            activeProfile={null}
          />
        ))}
      </div>
    );
  }

  // Not heard from the backend yet: skeleton cards, as many as the GPUs last
  // seen. 4 when this browser has not seen any.
  return (
    <div className="gpu-status-row">
      {Array.from({ length: known || loadGpuCount(window.localStorage) || 4 }).map((_, i) => (
        <GpuCard key={`skeleton-${i}`} gpu={null} activeProfile={null} />
      ))}
    </div>
  );
}
