import { useEffect, useState } from 'react';
import { DotStatus } from './DotStatus';
import { Tag } from './Tag';
import { Unavailable } from './Unavailable';
import { LiveStatus } from './LiveStatus';
import { RefreshButton } from './RefreshButton';
import { useDialogs } from '../hooks/useDialogs';
import { useSharedServices } from '../hooks/useSharedServices';
import { copyText } from '../utils/clipboard';
import { statusColor, statusDetail } from '../utils/statusColor';
import './OpenAIEndpointsSection.css';

// Since #213 the vLLM ports are bound to 127.0.0.1 on the workstation (vLLM has no
// API key). LAN clients use one base URL, Caddy's https://ai.local/v1 (loadout-manager's
// stable LLM endpoint), with the LAN key, and pick the server by model name. The table
// lists the servers and their loopback address, for use on the workstation itself.
// whisper-stt (9099) has no LAN route (SSH tunnel, scripts/whisper-realtime.py); it is
// listed for its status. piper-tts (5000) is loopback only too; Open WebUI reaches both
// by container name.
export const LAN_BASE_URL = 'https://ai.local/v1';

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
];

export function OpenAIEndpointsSection() {
  // The app's /api/services poll, not a request of this panel's own (#287).
  const { services, loading, error, staleReason, refresh, refreshing } = useSharedServices();
  // { url } of the copy marked as done: a new object for each copy, so each one
  // gets its own two seconds.
  const [copied, setCopied] = useState(null);
  const { notify } = useDialogs();

  useEffect(() => {
    if (!copied) return undefined;
    const timer = setTimeout(() => setCopied(null), 2000);
    return () => clearTimeout(timer);
  }, [copied]);

  const getURL = (endpoint) => `http://localhost:${endpoint.port}${endpoint.path}`;

  const handleCopy = async (url) => {
    if (await copyText(url)) {
      setCopied({ url });
    } else {
      notify(`Could not copy ${url}. Select it in the table and copy it by hand.`, { kind: 'error' });
    }
  };

  return (
    <div className="openai-section">
      <p className="lan-endpoint">
        From another machine: base URL <code className="url-cell">{LAN_BASE_URL}</code>{' '}
        <button
          className="copy-btn"
          onClick={() => handleCopy(LAN_BASE_URL)}
          title="Copy URL"
          aria-label="Copy LAN base URL"
        >
          {copied?.url === LAN_BASE_URL ? '✓ copied' : '📋'}
        </button>
        <br />
        API key: <code>LLM_PROXY_LAN_API_KEY</code> from <code>docker/.env</code>. Model:{' '}
        <code>kovati-chat</code> (the active loadout&apos;s chat model) or a served model&apos;s
        name, embeddings included. The ports below answer on the workstation only.
      </p>
      <RefreshButton row onClick={refresh} refreshing={refreshing} what="endpoint status" />
      <LiveStatus>
        {staleReason && <Unavailable what="endpoint status" reason={staleReason} />}
      </LiveStatus>
      {loading ? (
        <div className="loading">Loading endpoints...</div>
      ) : error ? (
        <Unavailable what="endpoint status" reason={error} />
      ) : (
        <table className="endpoints-table">
          <thead>
            <tr>
              <th>Service</th>
              <th>On the workstation</th>
              <th>Status</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {OPENAI_ENDPOINTS.map((endpoint) => {
              const svc = services[endpoint.name];
              const url = getURL(endpoint);
              // The real status (#246): "degraded" used to show as "stopped". One the
              // backend did not report is unknown, not stopped.
              const status = svc?.status || 'unknown';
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
                      {copied?.url === url ? '✓ copied' : '📋'}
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
