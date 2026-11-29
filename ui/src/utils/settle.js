// Resolve a promise to {value} or {reason} so Promise.all over several loads never
// rejects as a whole: each section shows its own result or its own failure.
export const settle = (promise) => promise.then(
  (value) => ({ value }),
  (err) => ({ reason: err.message || String(err) })
);

// Why a settled section has no data: its request failed, or the API said available: false.
export const reasonOf = (result) => result.reason
  ?? (result.value?.available === false ? (result.value.reason || 'unavailable') : null);
