import { useState } from 'react';
import { DotStatus } from './DotStatus';
import { Tag } from './Tag';
import { Unavailable } from './Unavailable';
import { RefreshButton } from './RefreshButton';
import { useDialogs } from '../hooks/useDialogs';
import { useSharedServices } from '../hooks/useSharedServices';
import { copyText } from '../utils/clipboard';
import { statusColor, statusDetail } from '../utils/statusColor';
import './OpenAIEndpointsSection.css';

const OPENAI_ENDPOINTS = [
  { name: 'vllm-4gpu', port: 8002, path: '/v1' },
  { name: 'vllm-embed', port: 8003, path: '/v1' },
  { name: 'vllm-pair-a', port: 8000, path: '/v1' },
  { name: 'vllm-pair-b', port: 8001, path: '/v1' },
  { name: 'vllm-huihui', port: 8014, path: '/v1' },
  { name: 'vllm-huihui-coder', port: 8015, path: '/v1' },
  { name: 'vllm-huihui-fp8', port: 8004, path: '/v1' },
  { name: 'vllm-huihui-coder-fp8', port: 8005, path: '/v1' },
  { name: 'whisper-stt', port: 9099, path: '/v1/audio' },
  // piper-tts (5000) is published on 127.0.0.1 only since #213; Open WebUI uses piper-openai:8000.
];

export function OpenAIEndpointsSection() {
  // The app's /api/services poll, not a request of this panel's own (#287).
  const { services, loading, error, staleReason, refresh, refreshing } = useSharedServices();
  const [copied, setCopied] = useState(null);
  const { notify } = useDialogs();

  const getURL = (endpoint) => {
    const host = window.location.hostname;
    return `http://${host}:${endpoint.port}${endpoint.path}`;
  };

  const handleCopy = async (url) => {
    if (await copyText(url)) {
      setCopied(url);
      setTimeout(() => setCopied(null), 2000);
    } else {
      notify(`Could not copy ${url}. Select it in the table and copy it by hand.`, { kind: 'error' });
    }
  };

  return (
    <div className="openai-section">
      <RefreshButton row onClick={refresh} refreshing={refreshing} what="endpoint status" />
      {staleReason && <Unavailable what="endpoint status" reason={staleReason} />}
      {loading ? (
        <div className="loading">Loading endpoints...</div>
      ) : error ? (
        <Unavailable what="endpoint status" reason={error} />
      ) : (
        <table className="endpoints-table">
          <thead>
            <tr>
              <th>Service</th>
              <th>Base URL</th>
              <th>Status</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {OPENAI_ENDPOINTS.map((endpoint) => {
              const svc = services[endpoint.name];
              const url = getURL(endpoint);
              // The real status (#246): "degraded" used to show as "stopped".
              const status = svc?.status || 'stopped';
              const detail = statusDetail(svc);

              return (
                <tr key={endpoint.name}>
                  <td className="service-name">{endpoint.name}</td>
                  <td className="url-cell">{url}</td>
                  <td className="status-cell">
                    <div className="status-indicator" title={detail || undefined}>
                      <DotStatus status={status} />
                      <Tag variant={statusColor(status)}>
                        {status.replace(/_/g, ' ')}
                      </Tag>
                    </div>
                    {detail && <div className="endpoint-status-detail">{detail}</div>}
                  </td>
                  <td>
                    <button
                      className="copy-btn"
                      onClick={() => handleCopy(url)}
                      title="Copy URL"
                      aria-label={`Copy ${endpoint.name} URL`}
                    >
                      {copied === url ? '✓ copied' : '📋'}
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}
