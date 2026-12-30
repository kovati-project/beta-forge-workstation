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

// Steps by 1024, so the units are binary: KiB, MiB, GiB, TiB.
export function formatBytes(n) {
  if (n == null) return '?';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
  return `${i === 0 ? v : v.toFixed(1)} ${units[i]}`;
}

// For a folder that was there before. True for an update of a model (old and new
// files mixed) and for a resumed first download, which the status does not tell
// apart.
export const KEPT_FILES = 'Files already finished stay, and have replaced any old files of the same name, '
  + 'so a model that was there before may not load until the download is completed.';

// Where an unfinished download is carried on or deleted.
export const GO_ON = 'Incomplete downloads, on the Installed view: Resume there carries on from what is downloaded, '
  + 'Delete removes the folder and frees the space.';

// The question before a running download is cancelled, from its status. A cancel
// keeps what is downloaded; `new_folder` says whether there may be older files
// in the folder.
export function cancelQuestion({ repo_id: repo, local_name: name, new_folder: newFolder, bytes_done: done }) {
  const soFar = done > 0 ? ` Downloaded so far: ${formatBytes(done)}.` : '';
  let message;
  if (newFolder === true) {
    message = `What is downloaded into the folder ${name} is kept, finished files included.${soFar} `
      + `The unfinished model is listed under ${GO_ON} A cancel before anything is downloaded keeps no folder, unless something else was put into it.`;
  } else if (newFolder === false) {
    message = `The folder ${name} was there before this download. It is kept, with what this download has `
      + `written into it.${soFar} ${KEPT_FILES} Once files are being downloaded into the folder, it is listed `
      + `under ${GO_ON}`;
  } else {
    message = `What is downloaded into the folder ${name} is kept.${soFar} ${KEPT_FILES} `
      + `The unfinished model is listed under ${GO_ON}`;
  }
  return {
    title: `Cancel the download of ${repo}?`,
    message,
    confirmLabel: 'Cancel download',
    cancelLabel: 'Keep downloading',
    danger: true,
  };
}

// The folder already there that differs from `name` only in upper and lower case:
// the lower-case one, else the one spelled as the repo, else any; `name` itself when
// there is none. `local` is the GET /api/models/vllm/local answer: its finished,
// unfinished and weightless folders. A registered (linked) model is not a folder to
// download into.
export const matchFolderCase = (name, repoId, local) => {
  const lower = name.toLowerCase();
  const folders = [...(local?.models ?? []).filter((m) => !m.registered_from), ...(local?.not_ready ?? [])]
    .map((m) => m.name)
    .concat(local?.incomplete ?? [])
    .filter((n) => n.toLowerCase() === lower);
  const own = repoId.trim().split('/').pop();
  return [lower, own].find((n) => folders.includes(n)) ?? folders[0] ?? name;
};

// The folder a repo is saved as: lower case, as the training wizard and the loadouts
// name models. A folder already there in another case keeps its name, so it is not
// downloaded a second time.
export const deriveLocalName = (repoId, local) => matchFolderCase(
  repoId.trim().split('/').pop().toLowerCase(), repoId, local);

// While these hold, the backend is still working on the download (polling
// continues and no second download can start).
export const ACTIVE_DL = new Set(['running', 'cancelling']);
