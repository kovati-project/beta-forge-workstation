import { useState, useCallback } from 'react';
import { TabList, TabPanel } from './TabList';
import { useVllmDownload } from '../hooks/useVllmDownload';
import { VllmModelsSection } from './models/VllmModelsSection';
import { LocalModelsSection } from './models/LocalModelsSection';
import { HfBrowseSection } from './models/HfBrowseSection';
import './ModelsTab.css';

// Ollama was removed: every model is a vLLM checkpoint under /data/models/vllm,
// downloaded from Hugging Face and assigned to a slot below.
export function ModelsTab() {
  const [mode, setMode] = useState('installed');   // 'installed' | 'hf'
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = useCallback(() => setRefreshKey(k => k + 1), []);
  // A Register changes only the vLLM list: the local list has been scanned again
  // by the Register itself, and a second scan would repeat its error.
  const [registered, setRegistered] = useState(0);
  const onRegistered = useCallback(() => setRegistered(k => k + 1), []);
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
            <VllmModelsSection refreshKey={`${refreshKey}.${registered}`} dl={dl} />
            <LocalModelsSection refreshKey={refreshKey} onRegistered={onRegistered} />
          </>
        ) : (
          <HfBrowseSection dl={dl} />
        )}
      </TabPanel>
    </div>
  );
}
