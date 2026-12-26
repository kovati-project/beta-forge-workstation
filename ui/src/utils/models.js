export const distinctWarnings = (models) =>
  [...new Set((models || []).map((m) => m.warning).filter(Boolean))];

export const SLOT_LABELS = {
  'pair-a': 'Pair A',
  'pair-b': 'Pair B',
  '4gpu':   '4-GPU',
};

// Labels of the slots that point at the model directory `name`.
export const slotsServing = (data, name) => Object.entries(data?.slots || {})
  .filter(([, model]) => model === name)
  .map(([slot]) => SLOT_LABELS[slot] || slot);

export const deriveLocalName = (repoId) => (repoId.includes('/') ? repoId.split('/').pop() : repoId);

// While these hold, the backend is still working on the download (polling
// continues and no second download can start).
export const ACTIVE_DL = new Set(['running', 'cancelling']);
