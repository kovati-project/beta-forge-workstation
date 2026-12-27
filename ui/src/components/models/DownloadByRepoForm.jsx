import { useState, useId } from 'react';
import { Btn } from '../Btn';
import { deriveLocalName } from '../../utils/models';

export function DownloadByRepoForm({ dl, local }) {
  const repoId = useId();
  const nameId = useId();
  const [dlRepo, setDlRepo]           = useState('');
  // null: the name follows the repo id, also when the model list arrives later.
  const [typed, setTyped]             = useState(null);
  const suggested = deriveLocalName(dlRepo, local);
  const dlName = typed ?? suggested;

  const handleRepoChange = (val) => {
    setDlRepo(val);
    if (typed === '' || typed === suggested) setTyped(null);
  };

  return (
    <>
      {/* Download by exact repo id */}
      <div className="vllm-subsection-label">Download by repo id</div>
      <div className="dl-form">
        <div className="dl-field">
          <label htmlFor={repoId}>Repo ID</label>
          <input
            id={repoId}
            type="text"
            placeholder="e.g. Qwen/Qwen2.5-32B-Instruct"
            value={dlRepo}
            onChange={e => handleRepoChange(e.target.value)}
            readOnly={dl.busy}
          />
        </div>
        <div className="dl-field">
          <label htmlFor={nameId}>Save as</label>
          <input
            id={nameId}
            type="text"
            placeholder="e.g. qwen2.5-32b"
            value={dlName}
            onChange={e => setTyped(e.target.value)}
            readOnly={dl.busy}
          />
        </div>
        <Btn
          size="sm"
          busy={dl.busy}
          disabled={!dlRepo.trim() || !dlName.trim()}
          onClick={() => dl.start(dlRepo.trim(), dlName.trim(), { suggested: typed === null })}
        >
          {dl.running ? 'Downloading…' : dl.starting ? 'Starting…' : 'Download'}
        </Btn>
      </div>
    </>
  );
}
