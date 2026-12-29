/**
 * Step 1: Hardware Probe
 */

import { useState, useEffect } from 'react';
import { setupAPI } from '../../utils/setupAPI';
import { useStepFocus } from '../../hooks/useStepFocus';
import './Step1Hardware.css';

export default function Step1Hardware({ onComplete, onData, hardware: stored }) {
  // Back from step 2 shows what was already detected instead of probing again.
  const [hardware, setHardware] = useState(stored || null);
  const [loading, setLoading] = useState(!stored);
  const [error, setError] = useState(null);
  // Retry probes again in place; it used to reload the whole page.
  const [attempt, setAttempt] = useState(stored ? -1 : 0);

  // Retry goes with the error it was under: the heading takes the focus.
  const stepRef = useStepFocus(attempt);

  useEffect(() => {
    if (attempt < 0) return undefined;
    let cancelled = false;
    const probe = async () => {
      setLoading(true);
      setError(null);
      try {
        const data = await setupAPI.probeHardware();
        if (cancelled) return;
        setHardware(data);
        // Step 2 reads it as its `hardware` prop; spread into the wizard's data it
        // arrived as cpu/gpus/... and Step 2 crashed on `hardware.total_vram_gb`.
        onData({ hardware: data });
      } catch (err) {
        if (!cancelled) setError(err.message);
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    probe();
    return () => { cancelled = true; };
  }, [onData, attempt]);

  if (loading) {
    return (
      <div className="setup-step" ref={stepRef}>
        <h2 tabIndex={-1}>Step 1: Hardware Detection</h2>
        <div className="loading-indicator">
          <div className="spinner"></div>
          <p>Detecting GPU configuration...</p>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="setup-step" ref={stepRef}>
        <h2 tabIndex={-1}>Step 1: Hardware Detection</h2>
        <div className="error-box">
          <p role="alert">⚠ GPU detection failed: {error}</p>
          <button onClick={() => setAttempt((n) => Math.max(n, 0) + 1)}>Retry</button>
        </div>
      </div>
    );
  }

  return (
    <div className="setup-step" ref={stepRef}>
      <h2 tabIndex={-1}>Step 1: Hardware Detection</h2>
      <div className="hardware-summary">
        <div className="hw-section">
          <h3>CPU</h3>
          <p>{hardware.cpu.model}</p>
          <p className="detail">{hardware.cpu.cores} cores / {hardware.cpu.threads} threads · {hardware.cpu.ram_gb} GiB RAM</p>
        </div>

        <div className="hw-section">
          <h3>GPUs ({hardware.gpus.length})</h3>
          {hardware.gpus.map((gpu, i) => (
            <div key={i} className="gpu-item">
              <span className="gpu-name">GPU {gpu.index}: {gpu.name}</span>
              <span className="gpu-vram">{gpu.vram_gb} GiB</span>
            </div>
          ))}
        </div>

        {hardware.nvlink_pairs.length > 0 && (
          <div className="hw-section">
            <h3>NVLink Topology</h3>
            {hardware.nvlink_pairs.map((pair, i) => (
              <p key={i} className="nvlink-item">
                GPU {pair[0]} ↔ GPU {pair[1]}
              </p>
            ))}
          </div>
        )}

        <div className="hw-section">
          <h3>Storage</h3>
          <p>{hardware.storage.total_gb ?? '—'} GiB total · {hardware.storage.free_gb ?? '—'} GiB free</p>
        </div>
      </div>

      <div className="step-actions">
        <button className="btn-primary" onClick={() => onComplete()}>
          Next: Loadout →
        </button>
      </div>
    </div>
  );
}
