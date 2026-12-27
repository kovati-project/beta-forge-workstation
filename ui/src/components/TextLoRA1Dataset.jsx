import { useState, useEffect, useCallback, useRef } from 'react';
import { Btn } from './Btn';
import { getStorageList } from '../utils/trainingAPI';
import { alpacaRowProblem } from '../utils/alpaca';
import { errorDetail } from '../utils/apiErrors';
import { TEXT_DATASET_DIR } from '../utils/trainingHandover';
import './TextLoRA1Dataset.css';

// List items carry name/size/is_dir/modified (seconds since 1970), not a path.
const filePath = (file) => `${TEXT_DATASET_DIR}/${file.name}`;

// The first lines of a file: { lines } or { error }.
async function fetchPreview(path) {
  try {
    const response = await fetch(
      `/api/storage/preview?path=${encodeURIComponent(path)}&n=3`
    );
    if (!response.ok) {
      // A validation error's detail is an array: errorDetail makes it readable.
      return { error: `Failed to load preview: ${await errorDetail(response, `HTTP ${response.status}`)}` };
    }
    const data = await response.json();
    return { lines: data.lines || [] };
  } catch (err) {
    return { error: `Failed to load preview: ${err.message}` };
  }
}

const NO_PREVIEW = { lines: [], columns: false };

// How much of a local file the check reads: a dataset can be many GB and only
// three rows are checked. 1 MiB holds three rows of about 340 KB each.
const CHECK_BYTES = 1024 * 1024;

export function TextLoRA1Dataset({ values, onChange, onNext }) {
  const [mode, setMode] = useState('browse');
  const [files, setFiles] = useState([]);
  const selected = values.dataset_path || null;
  // `columns`: the lines are "instruction | input | output" (a checked local file)
  // rather than the file's own lines.
  const [preview, setPreview] = useState(NO_PREVIEW);
  const [error, setError] = useState(null);
  const [listError, setListError] = useState(null);
  // Only the newest preview may land: an older answer would show another file's lines.
  const latestPreview = useRef(0);
  const [loading, setLoading] = useState(mode === 'browse');
  // The folder could not be listed: not the same as an empty one.
  const [listFailed, setListFailed] = useState(false);

  // List the folder whenever Browse is shown. State is set only when the answer
  // arrives (and not after unmount).
  useEffect(() => {
    if (mode !== 'browse') return undefined;
    let cancelled = false;
    getStorageList(TEXT_DATASET_DIR).then(({ files: list, error: failure }) => {
      if (cancelled) return;
      setListError(!failure ? null : failure === 'Path not found'
        ? `${TEXT_DATASET_DIR}/ does not exist on this host yet. Create it and put your .jsonl files there.`
        : `Failed to load files: ${failure}`);
      setListFailed(Boolean(failure));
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
    setListError(null);
    setMode('browse');
  };

  const showPreview = useCallback((path) => {
    latestPreview.current += 1;
    const request = latestPreview.current;
    fetchPreview(path).then(({ lines, error: failure }) => {
      if (request !== latestPreview.current) return;
      if (failure) setError(failure);
      else setPreview({ lines, columns: false });
    });
  }, []);

  useEffect(() => () => { latestPreview.current += 1; }, []);

  // Coming back to this step: show the chosen file's lines again.
  const [chosenOnArrival] = useState(selected);
  useEffect(() => {
    if (chosenOnArrival) showPreview(chosenOnArrival);
  }, [chosenOnArrival, showPreview]);

  const handleFileSelect = (file) => {
    const path = filePath(file);
    onChange({ dataset_path: path });
    setError(null);
    // Drop the previous file's preview so a failed request can't leave stale
    // lines on screen next to the newly selected row.
    setPreview(NO_PREVIEW);
    showPreview(path);
  };

  const handleUpload = async (e) => {
    const input = e.target;
    const file = input.files?.[0];
    // Empty the field so choosing the same file again (after fixing it) is a
    // change too: the browser fires onChange only when the value differs.
    input.value = '';
    if (!file) return;

    latestPreview.current += 1;
    const request = latestPreview.current;
    // So that the same result for this choice is announced again.
    setError(null);
    // Validate JSONL
    let text;
    let readFailure;
    try {
      // Two bytes more, for the line end (LF or CRLF) of a line that ends at
      // the limit.
      text = await file.slice(0, CHECK_BYTES + 2).text();
    } catch (err) {
      readFailure = `Could not read ${file.name}: ${err.message}`;
    }
    // A file picked meanwhile, or leaving the step, wins over a slow read.
    if (request !== latestPreview.current) return;
    // The previous file's lines must not stay under this file's error.
    setPreview(NO_PREVIEW);
    if (readFailure) {
      setError(readFailure);
      return;
    }
    const parts = text.split('\n');
    // The last piece of a partly read file is cut off (maybe inside a character).
    const cut = file.size > CHECK_BYTES + 2;
    if (cut) parts.pop();
    const lines = parts.filter((l) => l.trim());
    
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
    if (lines.length === 0) {
      if (!cut) setError(`${file.name} has no rows.`);
      else if (!text.trim()) setError(`The first 1 MiB of ${file.name} is blank, so it cannot be checked.`);
      else setError(`The first row of ${file.name} does not end within the first 1 MiB, the most that is read here, so it cannot be checked.`);
      return;
    }

    // The file is only read here, never uploaded, so there is no server path to
    // select: a bare file name would reach the trainer as a path that doesn't exist.
    onChange({ dataset_path: '' });
    setPreview({ lines: previewLines, columns: true });
    const checked = previewLines.length === 1 ? 'row' : `${previewLines.length} rows`;
    setError(
      `${file.name} looks valid in its first ${checked}, but uploading is not supported yet. Copy it to ${TEXT_DATASET_DIR}/ and pick it under Browse.`
    );
  };

  const canNext = !!selected;
  // A failed listing is Browse's business: it must not hide what a file check says.
  const shownError = (mode === 'browse' && listError) || error;

  return (
    <div className="text-lora-dataset">
      <h2 className="dataset-header" tabIndex={-1}>DATASET SOURCE</h2>

      <div className="dataset-mode-tabs">
        <button
          className={`mode-tab ${mode === 'upload' ? 'active' : ''}`}
          aria-pressed={mode === 'upload'}
          onClick={() => setMode('upload')}
        >
          {mode === 'upload' ? '●' : '○'} Check a local .jsonl file
        </button>
        <button
          className={`mode-tab ${mode === 'browse' ? 'active' : ''}`}
          aria-pressed={mode === 'browse'}
          onClick={showBrowse}
        >
          {mode === 'browse' ? '●' : '○'} Browse {TEXT_DATASET_DIR}/
        </button>
      </div>

      {mode === 'upload' ? (
        <div className="upload-zone">
          <label className="upload-input">
            <input type="file" accept=".jsonl" onChange={handleUpload} />
            Click to select a .jsonl file to check. It is not uploaded.
          </label>
        </div>
      ) : (
        <div className="browse-list">
          {loading ? (
            <div className="loading">Loading files...</div>
          ) : listFailed ? null : files.length === 0 ? (
            <div className="empty">No files found in {TEXT_DATASET_DIR}/</div>
          ) : (
            <table className="files-table">
              <thead>
                <tr>
                  <th>Name</th>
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
                    <td>{file.modified ? new Date(file.modified * 1000).toLocaleString() : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {shownError && <div className="error-message" role="alert">{shownError}</div>}

      {preview.lines.length > 0 && (
        <div className="preview-section">
          <div className="preview-header">
            {preview.columns ? 'FORMAT PREVIEW' : 'FILE PREVIEW'} (first {preview.lines.length}{' '}
            {preview.lines.length === 1 ? 'line' : 'lines'}):
          </div>
          <div className="preview-table">
            {preview.columns && <div className="preview-header-row">instruction | input | output</div>}
            {preview.lines.map((line, idx) => (
              <div key={idx} className="preview-row">{line}</div>
            ))}
          </div>
        </div>
      )}

      <div className="button-row">
        <Btn
          variant="cyan"
          size="sm"
          onClick={onNext}
          disabled={!canNext}
        >
          Next →
        </Btn>
      </div>
    </div>
  );
}
