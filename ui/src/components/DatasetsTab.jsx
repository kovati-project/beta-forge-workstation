import { Unavailable } from './Unavailable';
import './DatasetsTab.css';

// Listing the files needs a backend route that does not exist yet (UI-1: the tab used
// to ask GET /api/storage/buckets/training; only GET /api/storage/buckets, the MinIO
// bucket list, exists, and the dataset layout is a product decision). Say so instead
// of showing empty sections that read as "no files".
export function DatasetsTab() {
  return (
    <div className="datasets-tab">
      <Unavailable
        what="dataset listing"
        reason="Listing datasets is not available yet: the backend has no endpoint for it. Your files are not affected."
      />
    </div>
  );
}
