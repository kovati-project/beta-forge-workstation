/**
 * Step 2: Profile Selection
 *
 * The profile the user picks (not only the recommended one) is what the wizard
 * stores and what Step 7 offers to start.
 */

import { useState, useEffect } from 'react';
import { setupAPI } from '../../utils/setupAPI';

// Profiles in loadout-manager/profiles.yaml (there is no single-GPU LLM profile;
// the old 'inference-small' card named one that does not exist).
const PROFILES = [
  { id: 'inference-pair-a', name: 'NVLink Pair A', desc: '32B-40B models, fast inference' },
  { id: 'inference-pair-b', name: 'NVLink Pair B', desc: '32B-40B models, fast inference' },
  { id: 'inference-4gpu', name: 'All 4 GPUs', desc: 'Tensor parallel 70B+ models' },
  { id: 'inference-huihui-fp8-dual', name: 'Two Models', desc: 'Two 27B models at once; needs their converted FP8 copies' },
  { id: 'idle', name: 'Idle', desc: 'No model loaded; start one later from Loadout' },
];

// Activation does not refuse such a loadout (vLLM takes a fraction of whatever the
// card has), so this does not say "Cannot start here".
const memoryNote = ({ required_gb, gpus, min_per_gpu_gb, short }) =>
  `Not enough GPU memory: needs ${required_gb} GiB over GPUs ${gpus.join(', ')}, `
  + `at least ${min_per_gpu_gb} GiB on each; `
  + `${short.map((s) => `GPU ${s.gpu} has ${s.vram_gb} GiB`).join(', ')}.`;

export default function Step2Profile({ onComplete, onData, hardware, profile }) {
  const [loading, setLoading] = useState(true);
  const [recommended, setRecommended] = useState(null);
  // Coming back to this step keeps the earlier choice.
  const [selected, setSelected] = useState(profile || null);
  const [failure, setFailure] = useState(null);
  // {profile id: GPU indices it needs that the probe did not find}
  const [missing, setMissing] = useState({});
  // {profile id: {required_gb, gpus, min_per_gpu_gb, short: [{gpu, vram_gb}]}}
  const [shortMemory, setShortMemory] = useState({});

  useEffect(() => {
    let cancelled = false;
    const recommend = async () => {
      try {
        const data = await setupAPI.recommendProfile(hardware);
        if (cancelled) return;
        // A name with no card here cannot be starred or shown as chosen: none.
        const id = PROFILES.some((p) => p.id === data.recommended) ? data.recommended : null;
        setRecommended(id);
        setMissing(data.missing_gpus || {});
        setShortMemory(data.short_memory || {});
        setSelected((current) => current || id);
      } catch (err) {
        console.error('Profile recommendation failed:', err);
        if (!cancelled) setFailure(err.message);
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    recommend();
    return () => { cancelled = true; };
  }, [hardware]);

  const next = () => {
    onData({ profile: selected });
    onComplete();
  };

  const gpus = hardware?.gpus?.length ?? 0;

  return (
    <div className="setup-step">
      <h2>Step 2: Recommended Loadout</h2>

      {loading ? (
        <p>Analyzing hardware...</p>
      ) : (
        <>
          {!recommended && (
            <div className="step-error" role="alert">
              No loadout recommendation could be made{failure ? `: ${failure}` : '.'}
            </div>
          )}

          <p className="step-description">
            {hardware && recommended
              ? `Based on your hardware (${hardware.total_vram_gb} GiB VRAM, ${gpus} GPU${gpus === 1 ? '' : 's'}), we recommend the starred loadout. Pick the one to start with:`
              : 'Pick the loadout to start with:'}
          </p>

          <div className="profiles-grid" role="radiogroup" aria-label="Profile">
            {PROFILES.map(p => {
              // Still selectable (cards can be added later), but not without a word.
              const lacking = missing[p.id];
              const small = shortMemory[p.id];
              const noteId = lacking || small ? `setup-profile-${p.id}-note` : undefined;
              return (
                <label
                  key={p.id}
                  className={`profile-card ${p.id === recommended ? 'recommended' : ''} ${p.id === selected ? 'selected' : ''}`}
                >
                  <input
                    type="radio"
                    name="setup-profile"
                    value={p.id}
                    checked={p.id === selected}
                    onChange={() => setSelected(p.id)}
                    aria-label={p.name}
                    aria-describedby={noteId}
                  />
                  {p.id === recommended && <span className="badge">★ Recommended</span>}
                  <h3>{p.name}</h3>
                  <p>{p.desc}</p>
                  {lacking && (
                    <p id={noteId}>
                      Cannot start here: {lacking.length === 1 ? `GPU ${lacking[0]} was` : `GPUs ${lacking.join(', ')} were`} not found.
                    </p>
                  )}
                  {small && <p id={noteId}>{memoryNote(small)}</p>}
                </label>
              );
            })}
          </div>

          <div className="step-actions">
            <button className="btn-primary" onClick={next} disabled={!selected}>
              Next: Secrets →
            </button>
          </div>
        </>
      )}
    </div>
  );
}
