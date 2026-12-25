// Training metrics from trainer log lines (#288).
//
// Each value is the latest one any line reports, not just the last line's: a
// step line followed by an unrelated line (a checkpoint save, a warning) must
// not hide the step. Values the log has not reported yet are null, so the view
// shows "—" instead of a number it made up (the step total used to start at
// the epoch count).
const PATTERNS = {
  step: /step\s+(\d+)\/(\d+)/,
  loss: /loss:\s+([\d.]+)/,
  gradNorm: /grad_norm:\s+([\d.]+)/,
  eta: /ETA\s+(\d+h\s+\d+m)/i,
};

export function parseTrainingMetrics(lines) {
  const out = { step: null, totalSteps: null, loss: null, gradNorm: null, eta: null };
  const found = new Set();
  const keys = Object.keys(PATTERNS);
  for (let i = (lines?.length || 0) - 1; i >= 0 && found.size < keys.length; i -= 1) {
    const line = String(lines[i] ?? '');
    for (const key of keys) {
      if (found.has(key)) continue;
      const m = line.match(PATTERNS[key]);
      if (!m) continue;
      found.add(key);
      if (key === 'step') {
        out.step = parseInt(m[1], 10);
        out.totalSteps = parseInt(m[2], 10);
      } else if (key === 'eta') {
        out.eta = m[1];
      } else {
        const value = parseFloat(m[1]);
        out[key] = Number.isFinite(value) ? value : null;
      }
    }
  }
  return out;
}

// Current epoch (1-based) from the step counter, or null when the log has not
// reported steps yet.
export function currentEpoch({ step, totalSteps }, epochs) {
  if (step == null || !totalSteps || !epochs) return null;
  const perEpoch = totalSteps / epochs;
  return Math.min(epochs, Math.max(1, Math.ceil(step / perEpoch)));
}
