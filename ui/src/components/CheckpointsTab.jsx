import { Unavailable } from './Unavailable';
import './CheckpointsTab.css';

// Listing checkpoints needs a backend route that does not exist yet (UI-1: the tab
// used to ask GET /api/storage/buckets/checkpoints; only GET /api/storage/buckets,
// the MinIO bucket list, exists, and what a "run" is is a product decision). Say so
// instead of showing an empty list that reads as "no checkpoints".
export function CheckpointsTab() {
  return (
    <div className="checkpoints-tab">
      <Unavailable
        what="checkpoint listing"
        reason="Listing checkpoints is not available yet: the backend has no endpoint for it. Your checkpoint files are not affected."
      />
    </div>
  );
}
