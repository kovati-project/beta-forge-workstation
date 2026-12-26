import { useSearchParams } from 'react-router-dom';
import { ResourcesTabs } from '../components/ResourcesTabs';
import { ModelsTab } from '../components/ModelsTab';
import { DatasetsTab } from '../components/DatasetsTab';
import { CheckpointsTab } from '../components/CheckpointsTab';
import { VectorsTab } from '../components/VectorsTab';
import { StorageTab } from '../components/StorageTab';
import { PageHeader } from '../components/PageHeader';
import { TabPanel } from '../components/TabList';
import './Resources.css';

const RESOURCE_TABS = ['models', 'datasets', 'checkpoints', 'vectors', 'storage'];

export function Resources() {
  // The tab is the URL's ?tab=, so a ?tab= link opens it and the URL always
  // says what is shown. Switching tabs replaces the history entry instead of
  // adding one, and opening /resources no longer pushes ?tab=models on top of
  // itself, so Back leaves the page (#287).
  const [searchParams, setSearchParams] = useSearchParams();
  const requested = searchParams.get('tab');
  const activeTab = RESOURCE_TABS.includes(requested) ? requested : 'models';
  const setActiveTab = (tab) => setSearchParams({ tab }, { replace: true });

  const renderTabContent = () => {
    switch (activeTab) {
      case 'models':
        return <ModelsTab />;
      case 'datasets':
        return <DatasetsTab />;
      case 'checkpoints':
        return <CheckpointsTab />;
      case 'vectors':
        return <VectorsTab />;
      case 'storage':
        return <StorageTab />;
      default:
        return <ModelsTab />;
    }
  };

  return (
    <div className="resources-page">
      <PageHeader title="Resources" />
      <ResourcesTabs activeTab={activeTab} onChange={setActiveTab} />
      <TabPanel idBase="resources" id={activeTab} className="tab-content">
        {renderTabContent()}
      </TabPanel>
    </div>
  );
}
