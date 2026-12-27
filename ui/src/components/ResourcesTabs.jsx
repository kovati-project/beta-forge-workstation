import { TabList } from './TabList';
import './ResourcesTabs.css';

const TABS = ['models', 'datasets', 'checkpoints', 'vectors', 'storage']
  .map((id) => ({ id, label: id.charAt(0).toUpperCase() + id.slice(1) }));

// The page owns the URL (?tab=); this only reports the choice. The page renders
// the panel with <TabPanel idBase="resources">.
export function ResourcesTabs({ activeTab, onChange }) {
  return (
    <TabList
      idBase="resources"
      label="Resource types"
      tabs={TABS}
      active={activeTab}
      onChange={(tab) => onChange?.(tab)}
      className="resources-tabs"
      tabClassName="resources-tab"
    />
  );
}
