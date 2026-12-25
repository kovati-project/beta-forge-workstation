import { useState, useEffect } from 'react';
import { Btn } from './Btn';
import { getStorageList } from '../utils/trainingAPI';
import { alpacaRowProblem } from '../utils/alpaca';
import { errorDetail } from '../utils/apiErrors';
import './TextLoRA1Dataset.css';

const DATASET_DIR = '/data/training/text/formatted';

// List items carry name/size/is_dir/modified, not a path.
const filePath = (file) => `${DATASET_DIR}/${file.name}`;

export function TextLoRA1Dataset({ onNext, initialValue }) {
  const [mode, setMode] = useState('browse');
  const [files, setFiles] = useState([]);
  const [selected, setSelected] = useState(initialValue?.path || null);
  const [preview, setPreview] = useState([]);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(mode === 'browse');
  // The folder could not be listed: not the same as an empty one.
  const [listFailed, setListFailed] = useState(false);

  // List the folder whenever Browse is shown. State is set only when the answer
  // arrives (and not after unmount).
  useEffect(() => {
    if (mode !== 'browse') return undefined;
    let cancelled = false;
    getStorageList(DATASET_DIR).then(({ files: list, error: listError }) => {
      if (cancelled) return;
      setError(listError ? `Failed to load files: ${listError}` : null);
      setListFailed(Boolean(listError));
      setFiles(list.filter((f) => !f.is_dir));
      setLoading(false);
    });
    return () => { cancelled = true; };
  }, [mode]);

  // Back to Browse lists the folder again: the last answer no longer counts.
  const showBrowse = () => {
    if (mode === 'browse') return;
    setLoading(true);
    setError(null);
    setMode('browse');
  };

  const handleFileSelect = async (file) => {
    const path = filePath(file);
    setSelected(path);
    setError(null);
    // Drop the previous file's preview so a failed request can't leave stale
    // lines on screen next to the newly selected row.
    setPreview([]);

    try {
      const response = await fetch(
        `/api/storage/preview?path=${encodeURIComponent(path)}&n=3`
      );
      if (!response.ok) {
        // A validation error's detail is an array: errorDetail makes it readable.
        setError(`Failed to load preview: ${await errorDetail(response, `HTTP ${response.status}`)}`);
        return;
      }
      const data = await response.json();
      setPreview(data.lines || []);
    } catch (err) {
      setError(`Failed to load preview: ${err.message}`);
    }
  };

  const handleUpload = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;

    // Validate JSONL
    const text = await file.text();
    const lines = text.split('\n').filter((l) => l.trim());
    
    const previewLines = [];
    const errors = [];

    for (let i = 0; i < Math.min(3, lines.length); i++) {
      try {
        const obj = JSON.parse(lines[i]);
        const problem = alpacaRowProblem(obj);
        if (problem) {
          errors.push(`Line ${i + 1}: ${problem}`);
          continue;
        }
        previewLines.push(
          `"${obj.instruction.substring(0, 40)}..." | "${obj.input.substring(0, 20)}..." | "${obj.output.substring(0, 20)}..."`
        );
      } catch (err) {
        errors.push(`Line ${i + 1}: ${err.message}`);
      }
    }

    if (errors.length > 0) {
      setError(errors[0]);
      return;
    }

    // The file is only read here, never uploaded, so there is no server path to
    // select: a bare file name would reach the trainer as a path that doesn't exist.
    setSelected(null);
    setPreview(previewLines);
    setError(
      `${file.name} looks valid, but uploading is not supported yet. Copy it to ${DATASET_DIR}/ and pick it under Browse.`
    );
  };

  const canNext = !!selected;

  return (
    <div className="text-lora-dataset">
      <div className="dataset-header">DATASET SOURCE</div>

      <div className="dataset-mode-tabs">
        <button
          className={`mode-tab ${mode === 'upload' ? 'active' : ''}`}
          aria-pressed={mode === 'upload'}
          onClick={() => setMode('upload')}
        >
          ○ Upload .jsonl file
        </button>
        <button
          className={`mode-tab ${mode === 'browse' ? 'active' : ''}`}
          aria-pressed={mode === 'browse'}
          onClick={showBrowse}
        >
          ● Browse /data/training/text/formatted/
        </button>
      </div>

      {mode === 'upload' ? (
        <div className="upload-zone">
          <label className="upload-input">
            <input type="file" accept=".jsonl" onChange={handleUpload} />
            Click to select or drag & drop .jsonl file
          </label>
        </div>
      ) : (
        <div className="browse-list">
          {loading ? (
            <div className="loading">Loading files...</div>
          ) : listFailed ? null : files.length === 0 ? (
            <div className="empty">No files found in /data/training/text/formatted/</div>
          ) : (
            <table className="files-table">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Records</th>
                  <th>Modified</th>
                </tr>
              </thead>
              <tbody>
                {files.map((file) => (
                  <tr
                    key={file.name}
                    className={`file-row ${selected === filePath(file) ? 'selected' : ''}`}
                    onClick={() => handleFileSelect(file)}
                  >
                    <td>
                      {/* The row is clickable with a mouse; the button is the
                          keyboard and screen-reader way to pick the file (#286). */}
                      <button
                        type="button"
                        className="file-pick"
                        aria-pressed={selected === filePath(file)}
                        onClick={(e) => { e.stopPropagation(); handleFileSelect(file); }}
                      >
                        {file.name}
                      </button>
                    </td>
                    <td>{file.records?.toLocaleString() || '—'}</td>
                    <td>{file.modified || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {error && <div className="error-message" role="alert">{error}</div>}

      {preview.length > 0 && (
        <div className="preview-section">
          <div className="preview-header">FORMAT PREVIEW (first 3 rows):</div>
          <div className="preview-table">
            <div className="preview-header-row">instruction | input | output</div>
            {preview.map((line, idx) => (
              <div key={idx} className="preview-row">{line}</div>
            ))}
          </div>
        </div>
      )}

      <div className="button-row">
        <Btn
          variant="cyan"
          size="sm"
          onClick={() => onNext({ path: selected })}
          disabled={!canNext}
        >
          Next →
        </Btn>
      </div>
    </div>
  );
}
