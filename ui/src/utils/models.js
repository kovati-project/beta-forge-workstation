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
// first listed, if it has two), else the default loadout's: none is active, or
// its servers use no slot.
export const preselectedSlot = (runningServices) => Object.keys(SLOT_LABELS)
  .find((slot) => runningServices.includes(SLOT_TO_SERVICE[slot])) || DEFAULT_SLOT;

// Labels of the slots that point at the model directory `name`.
export const slotsServing = (data, name) => Object.entries(data?.slots || {})
  .filter(([, model]) => model === name)
  .map(([slot]) => SLOT_LABELS[slot] || slot);

// The folder a repo is saved as: lower case, as the training wizard and the loadouts
// name models. A folder already there in another case keeps its name (`local`: the
// GET /api/models/vllm/local answer), so it is not downloaded a second time. Of
// several: the lower-case one, else the one spelled as the repo.
export const deriveLocalName = (repoId, local) => {
  const own = repoId.trim().split('/').pop();
  const name = own.toLowerCase();
  const onDisk = [...(local?.models ?? []).map((m) => m.name), ...(local?.incomplete ?? [])];
  return [name, own].find((n) => onDisk.includes(n))
    ?? onDisk.find((n) => n.toLowerCase() === name) ?? name;
};

// While these hold, the backend is still working on the download (polling
// continues and no second download can start).
export const ACTIVE_DL = new Set(['running', 'cancelling']);
