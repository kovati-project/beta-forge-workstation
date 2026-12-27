import { useState, useCallback } from 'react';
import { TabList, TabPanel } from './TabList';
import { useVllmDownload } from '../hooks/useVllmDownload';
import { VllmModelsSection } from './models/VllmModelsSection';
import { LocalModelsSection } from './models/LocalModelsSection';
import { HfBrowseSection } from './models/HfBrowseSection';
import { DownloadAnnouncement } from './models/DownloadStatus';
import './ModelsTab.css';

// Ollama was removed: every model is a vLLM checkpoint under /data/models/vllm,
// downloaded from Hugging Face and assigned to a slot below.
export function ModelsTab() {
  const [mode, setMode] = useState('installed');   // 'installed' | 'hf'
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = useCallback(() => setRefreshKey(k => k + 1), []);
  // After a Register or a Rescan only the vLLM list is left to read: the local list
  // has been scanned by that action itself, and a second scan would repeat its error.
  const [scans, setScans] = useState(0);
  const onScan = useCallback(() => setScans(k => k + 1), []);
  const dl = useVllmDownload(refresh);

  return (
    <div className="models-tab">
      <TabList
        idBase="models-mode"
        label="Models"
        className="models-mode"
        tabClassName="models-mode-btn"
        active={mode}
        onChange={setMode}
        tabs={[
          { id: 'installed', label: 'Installed' },
          { id: 'hf', label: 'Browse Hugging Face' },
        ]}
      />

      <TabPanel idBase="models-mode" id={mode}>
        {mode === 'installed' ? (
          <>
            <VllmModelsSection refreshKey={`${refreshKey}.${scans}`} dl={dl} />
            <LocalModelsSection refreshKey={refreshKey} onScan={onScan} />
          </>
        ) : (
          <HfBrowseSection dl={dl} />
        )}
      </TabPanel>
      <DownloadAnnouncement dl={dl} />
    </div>
  );
}
