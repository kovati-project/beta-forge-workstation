export const distinctWarnings = (models) =>
  [...new Set((models || []).map((m) => m.warning).filter(Boolean))];

export const SLOT_LABELS = {
  'pair-a': 'Pair A',
  'pair-b': 'Pair B',
  '4gpu':   '4-GPU',
};

// The vLLM service that serves from each slot. The huihui services are not here:
// they name a model directory, not a slot.
export const SLOT_TO_SERVICE = {
  'pair-a': 'vllm-pair-a',
  'pair-b': 'vllm-pair-b',
  '4gpu':   'vllm-4gpu',
};

// The slot of the default loadout, inference-4gpu (loadout-manager/profiles.yaml).
const DEFAULT_SLOT = '4gpu';

// The slot "Load to Slot" starts on: one the active loadout serves from (the
// first listed, if it has two), else the default loadout's: none is active, its
// servers use no slot, or /status has not answered yet.
export const preselectedSlot = (runningServices) => Object.keys(SLOT_LABELS)
  .find((slot) => runningServices.includes(SLOT_TO_SERVICE[slot])) || DEFAULT_SLOT;

// Labels of the slots that point at the model directory `name`.
export const slotsServing = (data, name) => Object.entries(data?.slots || {})
  .filter(([, model]) => model === name)
  .map(([slot]) => SLOT_LABELS[slot] || slot);

export const deriveLocalName = (repoId) => (repoId.includes('/') ? repoId.split('/').pop() : repoId);

// While these hold, the backend is still working on the download (polling
// continues and no second download can start).
export const ACTIVE_DL = new Set(['running', 'cancelling']);
