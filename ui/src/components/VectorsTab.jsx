import { useRef, useState } from 'react';
import { getVectorCollections, deleteVectorCollection } from '../utils/resourcesAPI';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { useRefreshable } from '../hooks/useRefreshable';
import { RefreshButton } from './RefreshButton';
import { Modal } from './Modal';
import { BusyButton } from './BusyButton';
import { useDialogs } from '../hooks/useDialogs';
import { errorNotice, noAnswer } from '../utils/apiErrors';
import { startDeadline } from '../utils/poll';
import { SCAN_TIMEOUT_MS } from '../utils/readLimit';
import { StaleList } from './StaleList';
import './VectorsTab.css';

// The API asks Qdrant about each collection (8 at a time, up to 5 s each), so with
// many of them the list takes long: a read of it has the limit of a scan. After a
// delete that got no answer it has a shorter one, as Refresh is busy until then.
const UNREAD_LIST_TIMEOUT_MS = 60000;

export function VectorsTab() {
  const [collections, setCollections] = useState([]);
  const [loadError, setLoadError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [deleteConfirm, setDeleteConfirm] = useState(null);
  const [deleteInput, setDeleteInput] = useState('');
  const [deleting, setDeleting] = useState(false);
  // Two clicks in one tick both see deleting=false; the ref sees the first. It
  // holds the name being sent.
  const deletingRef = useRef(null);
  // A delete was not confirmed: closing the dialog then reads the list again.
  const unconfirmed = useRef(false);
  // A delete was not confirmed and the list has not been read since.
  const unread = useRef(false);
  // The names of those deletes: the next list that is read says what became of them.
  const toTell = useRef(new Set());
  const nameField = useRef(null);
  const [staleReason, setStaleReason] = useState(null);
  const reading = useRef(null); // the AbortController of the newest read
  const { notify } = useDialogs();

  // What became of a delete that was not confirmed. Both notices are warnings:
  // they stay, next to the one that said so.
  const tellWhatIsListed = (name, list) => {
    if (list.some((c) => c.name === name)) {
      notify(`Collection ${name} is still listed. The delete may still go through, or you can try it again.`,
        { kind: 'warning' });
      return;
    }
    // Nothing is left to confirm: the open dialog could only delete a new one.
    unconfirmed.current = false;
    setDeleteConfirm((open) => (open === name ? null : open));
    notify(`Collection ${name} is gone: it is no longer in the list.`, { kind: 'warning' });
  };

  // On mount, on Refresh (or Retry) and after a delete: one loader, so each
  // load supersedes the one before it and a late or older answer is dropped
  // (#287). What is on screen stays there while it reloads; `loading` only
  // covers the first load.
  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    // The read under way is superseded: given up, or it could keep Refresh busy.
    reading.current?.abort();
    const request = new AbortController();
    reading.current = request;
    const callOff = startDeadline(request, unread.current ? UNREAD_LIST_TIMEOUT_MS : SCAN_TIMEOUT_MS);
    let data = null;
    let error = null;
    try {
      data = await getVectorCollections({ signal: request.signal });
    } catch (err) {
      error = err;
    } finally {
      callOff();
    }
    if (!isCurrent()) return;
    setLoading(false);
    if (!error) {
      toTell.current.forEach((name) => {
        // Being sent again: its answer comes first, and its dialog stays for it.
        if (name === deletingRef.current) return;
        tellWhatIsListed(name, data.collections || []);
        toTell.current.delete(name);
      });
    }
    // Until the list is read after such a delete, a failed read keeps the old rows.
    if (error && unread.current && !loadError) {
      setStaleReason(error.message);
      return;
    }
    if (!error) unread.current = false;
    setStaleReason(null);
    setCollections(error ? [] : data.collections || []);
    setLoadError(error ? error.message : null);
  });

  // What a Refresh, or the reload after a delete, found is announced; a failure
  // there when the tab is opened is page content (see useDeliveredFailure).
  const failed = useDeliveredFailure();
  const reloadAndTell = async () => {
    await reload();
    failed.deliver('list');
  };

  const handleDeleteClick = (name) => {
    setDeleteConfirm(name);
    setDeleteInput('');
  };

  const handleConfirmDelete = async () => {
    // The Delete button is disabled until the name matches; Enter is the other way in.
    if (deleteInput !== deleteConfirm || deletingRef.current) return;

    const name = deleteConfirm;
    deletingRef.current = name;
    setDeleting(true);
    try {
      await deleteVectorCollection(name);
      toTell.current.delete(name);
      setDeleteConfirm(null);
      unconfirmed.current = false; // the list is read again below
      // Not awaited: the next delete dialog must not stay locked for this read.
      reloadAndTell();
    } catch (error) {
      if (noAnswer(error)) {
        unconfirmed.current = true;
        unread.current = true;
        toTell.current.add(name);
        // The typed name confirmed this one attempt: a collection made again
        // under it is not deleted before the name is typed again. The focus goes
        // to the field, as Delete is disabled once it is empty.
        setDeleteInput('');
        nameField.current?.focus();
        notify(errorNotice(`deleting collection ${name}`, error), { kind: 'warning' });
        reloadAndTell();
      } else if (error.status === 404 && !error.noDetail) {
        toTell.current.delete(name);
        setDeleteConfirm(null);
        unconfirmed.current = false; // the list is read again below
        notify(`Collection ${name} was already gone: there was nothing left to delete.`, { kind: 'info' });
        reloadAndTell();
      } else {
        notify(`Delete of ${name} failed: ${error.message}`, { kind: 'error' });
        setDeleteInput('');
        nameField.current?.focus();
        // An earlier try is still to be told of, and its read may have passed.
        if (toTell.current.has(name)) reloadAndTell();
      }
    } finally {
      deletingRef.current = null;
      setDeleting(false);
    }
  };

  const closeDelete = () => {
    if (deleting) return;
    setDeleteConfirm(null);
    if (unconfirmed.current) {
      unconfirmed.current = false;
      reloadAndTell();
    }
  };

  return (
    <div className="vectors-tab">
      {!loading && (
        <RefreshButton
          row
          onClick={reloadAndTell}
          refreshing={refreshing}
          retry={Boolean(loadError)}
          what="vector collections"
        />
      )}
      <StaleList key={`stale-${failed.key('list')}`} what="vector collections" reason={staleReason} />
      {loading ? (
        <div className="loading">Loading collections...</div>
      ) : loadError ? (
        <Unavailable key={failed.key('list')} role={failed.role('list')} what="vector collections" reason={loadError} />
      ) : collections.length === 0 ? (
        <div className="empty">No vector collections</div>
      ) : (
        <table className="vectors-table">
          <thead>
            <tr>
              <th>Collection</th>
              <th>Points</th>
              <th>Dimension</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {collections.map((coll) => (
              <tr key={coll.name}>
                <td className="collection-name">{coll.name}</td>
                <td>{coll.count == null ? '—' : coll.count.toLocaleString()}</td>
                <td>{coll.dimension ?? '—'}</td>
                <td className="actions">
                  <button
                    className="action-btn delete"
                    onClick={() => handleDeleteClick(coll.name)}
                    title="Delete collection"
                    aria-label={`Delete ${coll.name}`}
                  >
                    ✕
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {deleteConfirm && (
        <Modal labelledBy="vector-delete-title" onClose={closeDelete}
               overlayClassName="delete-modal" className="delete-dialog">
          <h3 id="vector-delete-title">Delete collection {deleteConfirm}?</h3>
          <p id="vector-delete-help">
            This removes every vector in it. Type the collection name to confirm:
          </p>
          <p className="confirm-name">{deleteConfirm}</p>
          <input
            ref={nameField}
            type="text"
            placeholder="Enter collection name"
            aria-label="Collection name"
            aria-describedby="vector-delete-help"
            value={deleteInput}
            onChange={(e) => setDeleteInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && handleConfirmDelete()}
            readOnly={deleting}
          />
          <div className="dialog-buttons">
            <button className="btn-cancel" onClick={closeDelete} disabled={deleting}>
              Cancel
            </button>
            <BusyButton
              className="btn-delete"
              onClick={handleConfirmDelete}
              busy={deleting}
              disabled={deleteInput !== deleteConfirm}
            >
              {deleting ? 'Deleting…' : 'Delete'}
            </BusyButton>
          </div>
        </Modal>
      )}
    </div>
  );
}
