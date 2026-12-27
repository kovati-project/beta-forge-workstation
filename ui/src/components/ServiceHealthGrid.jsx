import { useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { useApp } from '../context/useApp';
import { DotStatus } from './DotStatus';
import { ServicesNotice } from './ServicesNotice';
import { statusColor, statusDetail } from '../utils/statusColor';
import { isOptedOut } from '../utils/serviceRegistry';
import './ServiceHealthGrid.css';

// Service categories for ordering
const SERVICE_CATEGORIES = {
  'vllm-pair-a': 'inference',
  'vllm-pair-b': 'inference',
  'vllm-4gpu': 'inference',
  'vllm-embed': 'inference',
  'vllm-huihui': 'inference',
  'vllm-huihui-coder': 'inference',
  'vllm-huihui-fp8': 'inference',
  'vllm-huihui-coder-fp8': 'inference',
  'comfyui': 'image',
  'kohya': 'training',
  'axolotl': 'training',
  'unsloth': 'training',
  'label-studio': 'training',
  'jupyterlab': 'training',
  'openhands': 'agentic',
  'openhands-overseer': 'agentic',
  'mcp-relay': 'agentic',
  'mcp-egress': 'agentic',
  'dify-web': 'agentic',
  'dify-api': 'agentic',
  'dify-worker': 'agentic',
  'dify-beat': 'agentic',
  'dify-plugin-daemon': 'agentic',
  'dify-sandbox': 'agentic',
  'dify-ssrf-proxy': 'agentic',
  'dify-db': 'agentic',
  'dify-redis': 'agentic',
  'whisper-stt': 'voice',
  'piper-tts': 'voice',
  'piper-openai': 'voice',
  'qdrant': 'storage',
  'minio': 'storage',
  'postgres': 'storage',
  'redis': 'storage',
  'open-webui': 'inference',
  'searxng': 'search',
  'caddy': 'networking',
  'grafana': 'monitoring',
  'prometheus': 'monitoring',
  'loki': 'monitoring',
  'alertmanager': 'monitoring',
  'dcgm-exporter': 'monitoring',
  'node-exporter': 'monitoring',
  'cadvisor': 'monitoring',
  'authentik': 'auth',
  'authentik-worker': 'auth',
  'authentik-postgres': 'auth',
  'loadout-manager': 'platform',
};

// Category display order: the order in which categories first appear above,
// then anything not listed ("other").
const CATEGORY_ORDER = [...new Set(Object.values(SERVICE_CATEGORIES)), 'other'];
const categoryRank = (name) => CATEGORY_ORDER.indexOf(SERVICE_CATEGORIES[name] || 'other');

export function ServiceHealthGrid() {
  const { state } = useApp();
  const navigate = useNavigate();

  const orderedServices = useMemo(() => {
    if (!state.services) return [];
    
    const entries = Object.entries(state.services);
    
    // Sort by category, then name
    return entries.sort(([nameA], [nameB]) =>
      (categoryRank(nameA) - categoryRank(nameB)) || nameA.localeCompare(nameB));
  }, [state.services]);

  // A router path, not a URL: under the HashRouter "/#/tools" was the path "/",
  // which redirected straight back to the dashboard.
  const handleServiceClick = (serviceName) => {
    navigate(`/tools?focus=${encodeURIComponent(serviceName)}`);
  };

  return (
    <div className="service-health-grid">
      <ServicesNotice className="service-grid-notice" />
      {orderedServices.length === 0 ? (
        // Nothing to show: loading, or the notice above says why there is nothing.
        !state.servicesError && !state.servicesLoaded && <div className="service-grid-empty">Loading services…</div>
      ) : (
        orderedServices.map(([name, service]) => {
          // Off on purpose (DISABLED_SERVICES): gray and "opted out", whatever its container's state.
          const optedOut = isOptedOut(service);
          const detail = optedOut ? 'opted out' : statusDetail(service);
          const status = optedOut ? 'opted out' : (service.status || 'unknown').replace(/_/g, ' ');
          return (
            <button
              type="button"
              key={name}
              className={`service-tile${optedOut ? ' opted-out' : ''}`}
              onClick={() => handleServiceClick(name)}
              aria-label={`${name}: ${status}${!optedOut && detail ? ` (${detail})` : ''}. Show in Tools`}
              title={optedOut ? service.disabled_reason : (detail || undefined)}
            >
              <div className="service-tile-header">
                <DotStatus status={optedOut ? 'gray' : statusColor(service?.status)} />
                <span className="service-tile-name">{name}</span>
              </div>
              <div className="service-tile-port">
                {service.port ? `:${service.port}` : '—'}
              </div>
              {detail && (
                <div className="service-tile-detail">{detail}</div>
              )}
            </button>
          );
        })
      )}
    </div>
  );
}
