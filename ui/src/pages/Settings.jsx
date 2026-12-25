import { useApp } from '../context/AppContext';
import { Panel } from '../components/Panel';
import { SecretsSection } from '../components/SecretsSection';
import { NetworkSection } from '../components/NetworkSection';
import { AuthSection } from '../components/AuthSection';
import { StackManagementSection } from '../components/StackManagementSection';
import { BackupsSection } from '../components/BackupsSection';
import { PlatformSetupSection } from '../components/PlatformSetupSection';
import { ConfigSection } from '../components/ConfigSection';
import { PageHeader } from '../components/PageHeader';
import './Settings.css';

export function Settings() {
  const { state } = useApp();
  const isAppliance = state?.systemMode === 'appliance';

  return (
    <div className="settings-page">
      <PageHeader title="Settings">
        <span className="mode-indicator">
          [{isAppliance ? 'appliance' : 'workstation'}]
        </span>
      </PageHeader>

      <div className="settings-grid">
        <div className="left-column">
          <Panel title="Secrets">
            <SecretsSection isAppliance={isAppliance} />
          </Panel>
        </div>

        <div className="right-column">
          <Panel title="Network">
            <NetworkSection isAppliance={isAppliance} />
          </Panel>

          <Panel title="Auth">
            <AuthSection isAppliance={isAppliance} />
          </Panel>
        </div>
      </div>

      <div className="full-width-sections">
        <Panel title="Configuration">
          <ConfigSection isAppliance={isAppliance} />
        </Panel>

        <Panel title="Stack Management">
          <StackManagementSection isAppliance={isAppliance} />
        </Panel>

        <Panel title="Backups">
          <BackupsSection isAppliance={isAppliance} />
        </Panel>

        <Panel title="Platform Setup">
          <PlatformSetupSection isAppliance={isAppliance} />
        </Panel>
      </div>
    </div>
  );
}
