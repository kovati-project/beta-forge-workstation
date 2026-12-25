import { Panel } from '../components/Panel';
import { OpenAIEndpointsSection } from '../components/OpenAIEndpointsSection';
import { MCPServersSection } from '../components/MCPServersSection';
import { APIKeysSection } from '../components/APIKeysSection';
import { ExternalAccessSection } from '../components/ExternalAccessSection';
import { PageHeader } from '../components/PageHeader';
import './Expose.css';

export function Expose() {
  return (
    <div className="expose-page">
      <PageHeader title="Expose" />

      <Panel title="OpenAI-Compatible Endpoints">
        <OpenAIEndpointsSection />
      </Panel>

      <Panel title="MCP Servers">
        <MCPServersSection />
      </Panel>

      <Panel title="API Keys">
        <APIKeysSection />
      </Panel>

      <Panel title="External Access">
        <ExternalAccessSection />
      </Panel>
    </div>
  );
}
