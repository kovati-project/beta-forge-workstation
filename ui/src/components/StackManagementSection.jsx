import { useState, useEffect } from 'react';
import { getStackImages, updateAllServices, rollbackService } from '../utils/settingsAPI';
import { readSSE } from '../utils/sse';
import { Unavailable } from './Unavailable';
import { useDialogs } from '../hooks/useDialogs';
import { useInFlight } from '../hooks/useInFlight';
import './StackManagementSection.css';

// Start of an update stream line about a database to recreate by hand
// (MANUAL_PREFIX in loadout-manager/api/stack.py).
const MANUAL_PREFIX = 'Manual update needed: ';

export function StackManagementSection({ isAppliance }) {
  const [images, setImages] = useState([]);
  const [imagesError, setImagesError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [updating, setUpdating] = useState(false);
  const [updateLines, setUpdateLines] = useState([]);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const { confirm } = useDialogs();
  const rollingBack = useInFlight();

  // Databases the update pulled a new image for but never recreates (#233).
  const manualLines = updateLines
    .filter((line) => line.startsWith(MANUAL_PREFIX))
    .map((line) => line.slice(MANUAL_PREFIX.length));

  useEffect(() => {
    const loadImages = async () => {
      const data = await getStackImages();
      setImages(data.images || []);
      setImagesError(data.error || null);
      setLoading(false);
    };
    loadImages();
  }, []);

  const handleUpdateAll = async () => {
    if (updating) return;
    if (!(await confirm({
      title: 'Update all services?',
      message: 'Pulls the latest images and restarts all services. Brief downtime.',
      confirmLabel: 'Update all',
    }))) return;

    setUpdating(true);
    setUpdateLines(['Starting update process...']);
    setError(null);
    setNotice(null);

    try {
      const response = await updateAllServices();
      // The stream is HTTP 200 once it starts; its last line says how it went.
      const lines = await readSSE(response, (line) => setUpdateLines((prev) => [...prev, line]));
      const last = lines[lines.length - 1];
      if (last === undefined) {
        setError('Update failed: the stream ended without a result');
      } else if (last === 'Update complete') {
        setNotice('Update complete.');
      } else if (last.startsWith('Update finished with')) {
        setError(last);
      } else {
        setError(`Update did not finish: ${last}`);
      }

      // Reload images, whatever the outcome: some services may have been updated
      const data = await getStackImages();
      setImages(data.images || []);
      setImagesError(data.error || null);
    } catch (err) {
      setError(`Update failed: ${err.message}`);
    } finally {
      setUpdating(false);
    }
  };

  const handleRollback = async (serviceName) => {
    if (rollingBack.isBusy(serviceName)) return;
    if (!(await confirm({
      title: `Roll back ${serviceName}?`,
      message: 'It is recreated from its previous image.',
      confirmLabel: 'Roll back',
      danger: true,
    }))) return;

    await rollingBack.run(serviceName, async () => {
      setError(null);
      setNotice(null);
      try {
        const result = await rollbackService(serviceName);
        setNotice(`${result.service} rolled back to ${result.image} (${result.image_id.slice(0, 19)})${result.verified ? ', verified running' : ''}.`);
        const data = await getStackImages();
        setImages(data.images || []);
        setImagesError(data.error || null);
      } catch (err) {
        setError(`Rollback failed: ${err.message}`);
      }
    });
  };

  if (loading) {
    return <div className="stack-section loading">Loading stack images...</div>;
  }

  const truncateDigest = (digest) => {
    if (!digest) return '—';
    return `${digest.substring(0, 8)}...${digest.substring(digest.length - 4)}`;
  };

  if (isAppliance) {
    return (
      <div className="stack-section appliance">
        <p>Updates managed via validated stack snapshots. Contact your administrator.</p>
      </div>
    );
  }

  return (
    <div className="stack-section">
      {error && <div className="error-banner" role="alert">{error}</div>}
      {notice && <div className="success-banner" role="status">{notice}</div>}
      {manualLines.length > 0 && (
        <div className="warning-banner" role="alert">
          <strong>Databases not recreated, manual update needed</strong>
          <ul>
            {manualLines.map((line) => <li key={line}>{line}</li>)}
          </ul>
        </div>
      )}

      <button
        className="update-all-btn"
        onClick={handleUpdateAll}
        disabled={updating}
      >
        {updating ? '⟳ Updating all services...' : 'Update All Services'}
      </button>

      {updateLines.length > 0 && (
        <div className="update-progress">
          <pre>{updateLines.join('\n')}</pre>
        </div>
      )}

      {imagesError && <Unavailable what="image list" reason={imagesError} />}

      {!imagesError && (
      <table className="stack-table">
        <thead>
          <tr>
            <th>Service</th>
            <th>Image</th>
            <th>Digest</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {images.length === 0 ? (
            <tr>
              <td colSpan="4" className="empty">
                No images
              </td>
            </tr>
          ) : (
            images.map((image) => (
              <tr key={image.service}>
                <td className="service-name">{image.service}</td>
                <td className="image-name">{image.image}</td>
                <td className="digest" title={image.digest}>
                  {truncateDigest(image.digest)}
                </td>
                <td className="actions">
                  {image.previous_digest && (
                    <button
                      className="rollback-btn"
                      onClick={() => handleRollback(image.service)}
                      disabled={rollingBack.isBusy(image.service)}
                      title="Rollback to previous digest"
                      aria-label={`Roll back ${image.service}`}
                    >
                      {rollingBack.isBusy(image.service) ? '…' : 'RB'}
                    </button>
                  )}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
      )}
    </div>
  );
}
