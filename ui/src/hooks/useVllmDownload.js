import { useState, useEffect, useRef } from 'react';
import {
  getVllmLocalModels, downloadVllmModel, getVllmDownloadStatus, cancelVllmDownload,
} from '../utils/resourcesAPI';
import { useDialogs } from './useDialogs';
import { errorNotice, noAnswer, noticeKind } from '../utils/apiErrors';
import { usePoll } from './usePoll';
import { ACTIVE_DL, cancelQuestion, matchFolderCase, slotsServing } from '../utils/models';

export const DOWNLOAD_POLL_MS = 2000;
// With nothing running: another tab, or another person, may start one.
export const DOWNLOAD_IDLE_POLL_MS = 10000;

// `status` still is the running download that `asked` was.
const stillRunning = (asked, status) => status?.status === 'running'
  && status.repo_id === asked.repo_id
  && status.local_name === asked.local_name
  && status.new_folder === asked.new_folder;

// One vLLM download at a time (the backend enforces it); shared by the
// by-repo form and the Hugging Face browser so both show the same progress.
export function useVllmDownload(onDone) {
  const [dlStatus, setDlStatus] = useState({});
  const [dlError, setDlError]   = useState(null);
  const [stale, setStale]       = useState(false);  // the last status poll failed
  const [starting, setStarting] = useState(false);
  const [sending, setSending]   = useState(false);  // the start's POST, without an answer yet
  const [cancelSent, setCancelSent] = useState(false);  // confirmed, not yet answered
  const [ended, setEnded]       = useState(null);   // the status of a download seen to end here
  const startingRef = useRef(false);  // two clicks in one tick both see the old state
  const statusRef = useRef(null);     // the last status; null until the backend has answered
  const writesRef = useRef(0);        // our own changes: an answer asked for before one is stale
  const askedRef = useRef(null);      // the download whose Cancel is being asked about
  const onDoneRef = useRef(onDone);
  // Updated after render, not during it (#288 lint: react-hooks/refs).
  useEffect(() => { onDoneRef.current = onDone; });
  const { confirm, notifyIfGone, withdraw } = useDialogs();

  const show = (status) => {
    setStale(false);
    // One that had ended before the page was opened is not news.
    setEnded(ACTIVE_DL.has(statusRef.current?.status) && !ACTIVE_DL.has(status.status) ? status : null);
    statusRef.current = status;
    setDlStatus(status);
    // It finished, failed or was cancelled elsewhere: nothing left to ask about.
    if (askedRef.current && !stillRunning(askedRef.current, status)) withdraw();
  };

  // Every 2 s until the first answer and while one is active, then every 10 s.
  // Paused while the tab is hidden (utils/poll.js).
  const refresh = usePoll(async ({ active, signal }) => {
    const before = statusRef.current;
    const writes = writesRef.current;
    const s = await getVllmDownloadStatus({ signal });
    if (!active() || writes !== writesRef.current) return;
    // A failed poll (null) keeps the last status and says it is old: the next one tries again.
    if (!s) {
      setStale(true);
      return;
    }
    // With nothing running, the same answer again is no news.
    if (before && !ACTIVE_DL.has(s.status) && JSON.stringify(s) === JSON.stringify(before)) {
      setStale(false);
      return;
    }
    show(s);
    // done, error or cancelled: the model lists have changed
    if (before && !ACTIVE_DL.has(s.status)) onDoneRef.current?.();
  }, () => (statusRef.current && !ACTIVE_DL.has(statusRef.current.status)
    ? DOWNLOAD_IDLE_POLL_MS : DOWNLOAD_POLL_MS));

  // Back from another window: the tab stayed visible, so ask now.
  useEffect(() => {
    window.addEventListener('focus', refresh);
    return () => window.removeEventListener('focus', refresh);
  }, [refresh]);

  // `suggested`: localName is the page's suggestion, not typed by hand, so a folder
  // that has it in another case is the one meant.
  const start = async (repoId, localName, { suggested = false } = {}) => {
    if (startingRef.current) return false;
    startingRef.current = true;
    setStarting(true);
    setDlError(null);
    try {
      // Ask before downloading into a finished model (#398). Without the list,
      // or for a registered (linked) model, the backend refuses with its reason.
      const local = await getVllmLocalModels().catch(() => null);
      const name = suggested ? matchFolderCase(localName, repoId, local) : localName;
      const existing = [...(local?.models ?? []), ...(local?.not_ready ?? [])]
        .find(m => m.name === name);
      const overwrite = Boolean(existing && !existing.registered_from);
      if (overwrite) {
        const slots = slotsServing(local, name);
        const served = slots.length ? `, and ${slots.join(' and ')} serves it` : '';
        if (!(await confirm({
          title: `Replace ${name}?`,
          message: `${name} is already in the vLLM model directory${served}. Downloading ${repoId} into it overwrites files of the same name. Until the download finishes, also after a cancel or failure partway, it cannot be loaded into a slot.`,
          confirmLabel: 'Replace',
          danger: true,
        }))) return false;
      }
      setSending(true);
      const started = await downloadVllmModel(repoId, name, { overwrite });
      writesRef.current += 1;
      show({ status: 'running', repo_id: repoId, local_name: name, new_folder: started?.new_folder });
      refresh();                      // the next poll is up to 10 s away
      return true;
    } catch (e) {
      refresh();                      // e.g. refused because another one is running: show it
      // No answer: it may have started; the status read above says.
      setDlError(noAnswer(e) ? errorNotice(`starting the download of ${repoId}`, e) : e.message);
      notifyIfGone(errorNotice(`starting the download of ${repoId}`, e, `Download of ${repoId} not started`),
        { kind: noticeKind(e) });
      return false;
    } finally {
      startingRef.current = false;
      setStarting(false);
      setSending(false);
    }
  };

  const cancel = async () => {
    const asked = statusRef.current;
    if (askedRef.current || asked?.status !== 'running') return;
    askedRef.current = asked;
    const yes = await confirm(cancelQuestion(asked));
    askedRef.current = null;
    if (!yes) return;
    setCancelSent(true);              // busy at once, also while the status is read
    setDlError(null);
    try {
      // It may have ended since the last poll, and another one started.
      await refresh();
      if (!stillRunning(asked, statusRef.current)) return;
      await cancelVllmDownload();
      // Not when the poll has already seen the end of it (#398).
      if (statusRef.current?.status === 'running') {
        writesRef.current += 1;
        show({ ...statusRef.current, status: 'cancelling' });
      }
    } catch (e) {
      setDlError(e.message);
    } finally {
      setCancelSent(false);
    }
  };

  const running = ACTIVE_DL.has(dlStatus?.status);
  // `busy`: no other download can be started.
  return {
    dlStatus, dlError, stale, ended, start, cancel, cancelSent, running, starting, sending, refresh,
    busy: running || starting,
  };
}
