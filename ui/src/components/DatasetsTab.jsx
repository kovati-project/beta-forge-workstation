import { useState } from 'react';
import { Unavailable } from './Unavailable';
import { errorDetail } from '../utils/apiErrors';
import './DatasetsTab.css';

// Listing the files needs a backend route that does not exist yet (UI-1: the tab used
// to ask GET /api/storage/buckets/training; only GET /api/storage/buckets, the MinIO
// bucket list, exists, and the dataset layout is a product decision). Say so instead
// of showing empty sections that read as "no files".
export function DatasetsTab() {
  const [dragOver, setDragOver] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState(null);
  // One line per file of the last upload: {name, ok, detail} (#288).
  const [results, setResults] = useState([]);

  const handleDragOver = (e) => {
    e.preventDefault();
    setDragOver(true);
  };

  const handleDragLeave = () => {
    setDragOver(false);
  };

  const handleDrop = async (e) => {
    e.preventDefault();
    setDragOver(false);

    const files = Array.from(e.dataTransfer.files);
    if (files.length === 0) return;

    await uploadFiles(files);
  };

  // The keyboard and click path; drag-and-drop was the only way in (#288).
  const handlePick = async (e) => {
    const files = Array.from(e.target.files || []);
    e.target.value = '';                 // picking the same file again still fires
    if (files.length === 0) return;
    await uploadFiles(files);
  };

  const uploadFiles = async (fileList) => {
    setUploading(true);
    setUploadError(null);
    setResults([]);
    const done = [];

    for (const file of fileList) {
      try {
        const formData = new FormData();
        formData.append('file', file);

        // Determine path based on file type
        let path = 'text/formatted/';
        if (file.name.endsWith('.zip')) {
          path = 'images/';
        }

        formData.append('path', path);

        const response = await fetch('/api/storage/upload', {
          method: 'POST',
          body: formData,
        });

        if (!response.ok) {
          throw new Error(await errorDetail(response, `HTTP ${response.status}`));
        }
        done.push({ name: file.name, ok: true, detail: `uploaded to ${path}` });
      } catch (error) {
        done.push({ name: file.name, ok: false, detail: error.message });
      }
    }

    setResults(done);
    const failed = done.filter((r) => !r.ok).length;
    if (failed) setUploadError(`${failed} of ${done.length} file${done.length === 1 ? '' : 's'} failed to upload.`);
    setUploading(false);
  };

  return (
    <div className="datasets-tab">
      <div className="upload-zone" onDragOver={handleDragOver} onDragLeave={handleDragLeave} onDrop={handleDrop}>
        <div className={dragOver ? 'zone-content active' : 'zone-content'}>
          {uploading ? (
            <>
              <p>Uploading...</p>
              <div className="spinner" />
            </>
          ) : (
            <p>Drop .jsonl or .zip files here</p>
          )}
        </div>
      </div>
      <label className="upload-pick">
        <span>or choose files</span>
        <input type="file" multiple accept=".jsonl,.zip" onChange={handlePick} disabled={uploading} />
      </label>
      {results.length > 0 && (
        <ul className="upload-results" aria-label="Upload results">
          {results.map((r) => (
            <li key={r.name} className={r.ok ? 'ok' : 'failed'}>
              {r.ok ? '✓' : '✗'} {r.name}: {r.detail}
            </li>
          ))}
        </ul>
      )}

      {uploadError && <div role="alert" className="error-message">{uploadError}</div>}

      <Unavailable
        what="dataset listing"
        reason="Listing datasets is not available yet: the backend has no endpoint for it. Your files are not affected."
      />
    </div>
  );
}
