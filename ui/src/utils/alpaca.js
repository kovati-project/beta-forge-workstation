// Why an Alpaca row is unusable, or null. `input` may be an empty string (rows
// with no extra context), so only its presence is required.
export function alpacaRowProblem(obj) {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return 'not a JSON object';
  const missing = ['instruction', 'input', 'output'].filter((k) => typeof obj[k] !== 'string');
  if (missing.length) return `missing required fields (${missing.join(', ')})`;
  if (!obj.instruction.trim() || !obj.output.trim()) return 'instruction and output must not be empty';
  return null;
}
