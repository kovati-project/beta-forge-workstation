import { useState } from 'react';
import { deleteIncompleteDownload } from '../../utils/resourcesAPI';
import { errorNotice, noticeKind } from '../../utils/apiErrors';
import { Btn } from '../Btn';
import { useDialogs } from '../../hooks/useDialogs';
import { useInFlight } from '../../hooks/useInFlight';
import { slotsServing } from '../../utils/models';

export function IncompleteDownloads({ vllmData, dl, loadVllm }) {
  const deletion = useInFlight();
  const resuming = useInFlight();
  const [deleteError, setDeleteError] = useState(null);
  const { confirm, notifyIfGone } = useDialogs();

  const handleDelete = (d) => deletion.run(d.name, async () => {
    if (!(await confirm({
      title: `Delete ${d.name}?`,
      message: `The incomplete download${d.repo_id ? ` of ${d.repo_id}` : ''} (${d.size_gb} GB) is removed from the vLLM model directory, finished files included. This cannot be undone.`,
      confirmLabel: 'Delete',
      danger: true,
    }))) return;
    setDeleteError(null);
    try {
      await deleteIncompleteDownload(d.name);
      // The backend drops the ended download's "is kept" status with the folder.
      dl.refresh();
    } catch (e) {
      // The list read below shows whether it is gone.
      const said = errorNotice(`deleting ${d.name}`, e, `Delete failed: ${d.name}`);
      setDeleteError(said);
      notifyIfGone(said, { kind: noticeKind(e) });
    }
    await loadVllm(true);
  });

  // The download in progress has its own progress box, not a row here.
  const incomplete = (vllmData?.incomplete_downloads || [])
    .filter(d => !(dl.running && d.name === dl.dlStatus.local_name));

  return (
    <>
      {deleteError && <div className="error-message" role="alert">{deleteError}</div>}
      {incomplete.length > 0 && (
        <>
          <div className="vllm-subsection-label">Incomplete downloads</div>
          <div className="local-note">
            These models are unfinished and cannot be loaded into a slot. Resume, or a new download of the
            same repo under the same name, carries on from the files already there. Until then they take
            disk space; Delete frees it.
          </div>
          <table className="models-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Size</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {incomplete.map((d) => {
                const slots = slotsServing(vllmData, d.name);
                return (
                  <tr key={d.name}>
                    <td className="model-name">
                      {d.name}
                      <div className="model-path">
                        {d.repo_id ? `from ${d.repo_id}` : 'Repo unknown: delete it and download again'}
                      </div>
                      {slots.length > 0 && (
                        <div className="model-path">
                          {slots.join(' and ')} points at it: load another model there before deleting.
                        </div>
                      )}
                    </td>
                    <td>{d.size_gb} GB</td>
                    <td>
                      <div className="load-row">
                        <Btn
                          size="sm"
                          busy={resuming.isBusy(d.name)}
                          disabled={!d.repo_id || dl.busy || deletion.isBusy(d.name)}
                          onClick={() => resuming.run(d.name, () => dl.start(d.repo_id, d.name))}
                          aria-label={`Resume ${d.name}`}
                        >
                          Resume
                        </Btn>
                        <Btn
                          size="sm"
                          variant="red"
                          busy={deletion.isBusy(d.name)}
                          disabled={slots.length > 0}
                          onClick={() => handleDelete(d)}
                          aria-label={`Delete ${d.name}`}
                        >
                          {deletion.isBusy(d.name) ? 'Deleting…' : 'Delete'}
                        </Btn>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </>
      )}
    </>
  );
}
