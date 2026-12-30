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
  // Two clicks in one tick both see deleting=false; the ref sees the first.
  const deletingRef = useRef(false);
  // A delete got no answer: closing the dialog then reads the list again.
  const unconfirmed = useRef(false);
  // A delete got no answer and the list has not been read since.
  const unread = useRef(false);
  const [staleReason, setStaleReason] = useState(null);
  const reading = useRef(null); // the AbortController of the newest read
  const { notify } = useDialogs();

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

    deletingRef.current = true;
    setDeleting(true);
    try {
      await deleteVectorCollection(deleteConfirm);
      setDeleteConfirm(null);
      unconfirmed.current = false; // the list is read again below
      // Not awaited: the next delete dialog must not stay locked for this read.
      reloadAndTell();
    } catch (error) {
      if (noAnswer(error)) {
        unconfirmed.current = true;
        unread.current = true;
        notify(errorNotice(`deleting collection ${deleteConfirm}`, error), { kind: 'warning' });
      } else {
        notify(`Delete of ${deleteConfirm} failed: ${error.message}`, { kind: 'error' });
      }
    } finally {
      deletingRef.current = false;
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
