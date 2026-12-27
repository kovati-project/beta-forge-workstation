import { useState, useEffect, useRef } from 'react';
import {
  getVllmLocalModels, downloadVllmModel, getVllmDownloadStatus, cancelVllmDownload,
} from '../utils/resourcesAPI';
import { useDialogs } from './useDialogs';
import { usePoll } from './usePoll';
import { ACTIVE_DL, slotsServing } from '../utils/models';

// One vLLM download at a time (the backend enforces it); shared by the
// by-repo form and the Hugging Face browser so both show the same progress.
export function useVllmDownload(onDone) {
  const [dlStatus, setDlStatus] = useState({});
  const [dlError, setDlError]   = useState(null);
  const [stale, setStale]       = useState(false);  // the last status poll failed
  const [starting, setStarting] = useState(false);
  const [ended, setEnded]       = useState(null);   // the status of a download seen to end here
  const startingRef = useRef(false);  // two clicks in one tick both see the old state
  const statusRef = useRef(null);     // the last status; null until the backend has answered
  const writesRef = useRef(0);        // our own changes: an answer asked for before one is stale
  const onDoneRef = useRef(onDone);
  // Updated after render, not during it (#288 lint: react-hooks/refs).
  useEffect(() => { onDoneRef.current = onDone; });
  const { confirm, notifyIfGone } = useDialogs();

  const show = (status) => {
    setStale(false);
    // One that had ended before the page was opened is not news.
    setEnded(ACTIVE_DL.has(statusRef.current?.status) && !ACTIVE_DL.has(status.status) ? status : null);
    statusRef.current = status;
    setDlStatus(status);
  };

  // Asks until the first answer (a download may have been started before this
  // page was opened), then only while one is active.
  usePoll(async ({ active, signal }) => {
    const before = statusRef.current;
    if (before && !ACTIVE_DL.has(before.status)) return;
    const writes = writesRef.current;
    const s = await getVllmDownloadStatus({ signal });
    if (!active() || writes !== writesRef.current) return;
    // A failed poll (null) keeps the last status and says it is old: the next one tries again.
    if (!s) {
      setStale(true);
      return;
    }
    show(s);
    // done, error or cancelled: the model lists have changed
    if (before && !ACTIVE_DL.has(s.status)) onDoneRef.current?.();
  }, 2000);

  const start = async (repoId, localName) => {
    if (startingRef.current) return false;
    startingRef.current = true;
    setStarting(true);
    setDlError(null);
    try {
      // Ask before downloading into a finished model (#398). Without the list,
      // or for a registered (linked) model, the backend refuses with its reason.
      const local = await getVllmLocalModels().catch(() => null);
      const existing = local?.models?.find(m => m.name === localName);
      const overwrite = Boolean(existing && !existing.registered_from);
      if (overwrite) {
        const slots = slotsServing(local, localName);
        const served = slots.length ? `, and ${slots.join(' and ')} serves it` : '';
        if (!(await confirm({
          title: `Replace ${localName}?`,
          message: `${localName} is already in the vLLM model directory${served}. Downloading ${repoId} into it overwrites files of the same name. Until the download finishes, also after a cancel or failure partway, it cannot be loaded into a slot.`,
          confirmLabel: 'Replace',
          danger: true,
        }))) return false;
      }
      await downloadVllmModel(repoId, localName, { overwrite });
      writesRef.current += 1;
      show({ status: 'running', repo_id: repoId, local_name: localName });
      return true;
    } catch (e) {
      setDlError(e.message);
      notifyIfGone(`Download of ${repoId} not started: ${e.message}`, { kind: 'error' });
      return false;
    } finally {
      startingRef.current = false;
      setStarting(false);
    }
  };

  const cancel = async () => {
    setDlError(null);
    try {
      await cancelVllmDownload();
      // Not when the poll has already seen the end of it (#398).
      if (statusRef.current?.status === 'running') {
        writesRef.current += 1;
        show({ ...statusRef.current, status: 'cancelling' });
      }
    } catch (e) {
      setDlError(e.message);
    }
  };

  const running = ACTIVE_DL.has(dlStatus?.status);
  // `busy`: no other download can be started.
  return { dlStatus, dlError, stale, ended, start, cancel, running, starting, busy: running || starting };
}
