import { useState, useId } from 'react';
import { Btn } from '../Btn';
import { useDialogs } from '../../hooks/useDialogs';
import { deriveLocalName } from '../../utils/models';
import { getVllmLocalModels } from '../../utils/resourcesAPI';

export function DownloadByRepoForm({ dl, local }) {
  const repoId = useId();
  const nameId = useId();
  const [dlRepo, setDlRepo]           = useState('');
  // null: the name follows the repo id, also when the model list arrives later.
  const [typed, setTyped]             = useState(null);
  const suggested = deriveLocalName(dlRepo, local);
  const dlName = typed ?? suggested;
  const [checking, setChecking]       = useState(false);
  const { confirm } = useDialogs();

  const handleRepoChange = (val) => {
    setDlRepo(val);
    if (typed === '' || typed === suggested) setTyped(null);
  };

  // A suggested name is checked against the folders once more: the list may not have
  // arrived or could not be read, and a folder with capitals would then get a second
  // copy beside it, unasked. A typed name is the user's own choice.
  const download = async () => {
    const repo = dlRepo.trim();
    if (typed !== null) return dl.start(repo, dlName.trim());
    setChecking(true);
    const now = await getVllmLocalModels().catch(() => null);
    setChecking(false);
    const name = deriveLocalName(repo, now ?? local);
    if (!now && !(await confirm({
      title: `Download into ${name}?`,
      message: 'The list of models could not be read, so it is not known whether this model is already there under a name with capitals. It would then be downloaded a second time.',
      confirmLabel: 'Download',
    }))) return false;
    return dl.start(repo, name);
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
            readOnly={dl.busy || checking}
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
            readOnly={dl.busy || checking}
          />
        </div>
        <Btn
          size="sm"
          busy={dl.busy || checking}
          disabled={!dlRepo.trim() || !dlName.trim()}
          onClick={download}
        >
          {dl.running ? 'Downloading…' : dl.starting || checking ? 'Starting…' : 'Download'}
        </Btn>
      </div>
    </>
  );
}
