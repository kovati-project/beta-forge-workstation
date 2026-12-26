import { useCallback, useEffect, useRef, useState } from 'react';
import { getVectorCollections, deleteVectorCollection } from '../utils/resourcesAPI';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { Modal } from './Modal';
import { BusyButton } from './BusyButton';
import { useDialogs } from '../hooks/useDialogs';
import './VectorsTab.css';

export function VectorsTab() {
  const [collections, setCollections] = useState([]);
  const [loadError, setLoadError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [deleteConfirm, setDeleteConfirm] = useState(null);
  const [deleteInput, setDeleteInput] = useState('');
  const [deleting, setDeleting] = useState(false);
  // Two clicks in one tick both see deleting=false; the ref sees the first.
  const deletingRef = useRef(false);
  const { notify } = useDialogs();

  // Declared before the effect that calls it (#288). `loading` starts true and
  // only covers the first load; a reload after delete keeps the list on screen.
  const loadCollections = useCallback(() => getVectorCollections().then(
    (data) => {
      setCollections(data.collections || []);
      setLoadError(null);
    },
    (error) => {
      setCollections([]);
      setLoadError(error.message);
    },
  ).finally(() => setLoading(false)), []);

  useEffect(() => {
    loadCollections();
  }, [loadCollections]);

  const failed = useDeliveredFailure(); // the list, read again after an action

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
      await loadCollections();
      failed.deliver('list');
    } catch (error) {
      notify(`Delete of ${deleteConfirm} failed: ${error.message}`, { kind: 'error' });
    } finally {
      deletingRef.current = false;
      setDeleting(false);
    }
  };

  const closeDelete = () => {
    if (!deleting) setDeleteConfirm(null);
  };

  return (
    <div className="vectors-tab">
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
