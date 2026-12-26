import { useRef, useState } from 'react';
import { getNetwork } from '../utils/settingsAPI';
import { DotStatus } from './DotStatus';
import { Unavailable } from './Unavailable';
import { LiveStatus } from './LiveStatus';
import { useSeen } from '../hooks/useSeen';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { RefreshButton } from './RefreshButton';
import { useRefreshable } from '../hooks/useRefreshable';
import { SLOW_POLL_TIMEOUT_MS } from '../utils/poll';
import './NetworkSection.css';

// WireGuard peers and Caddy come and go without anything done in this UI, so
// the panel polls (paused while the tab is hidden) as well as having Refresh.
const NETWORK_POLL_MS = 30000;

export function NetworkSection({ isAppliance }) {
  const [network, setNetwork] = useState(null);
  const [loading, setLoading] = useState(true);
  const failed = useDeliveredFailure(); // what a Refresh found
  const asked = useRef(false); // the next answer is one the user asked for
  const alerted = useRef(null); // the reason the last alert gave
  const { reload, refreshing } = useRefreshable(async (isCurrent, signal) => {
    const data = await getNetwork({ signal });
    if (!isCurrent()) return;
    setNetwork(data);
    setLoading(false);
    if (!data || data.unavailable) {
      const reason = data?.unavailable;
      if (asked.current) {
        alerted.current = reason;
        failed.deliver('network');
      } else if (reason !== alerted.current) {
        failed.forget(); // a poll's new reason is not an alert: the status region
      }
    } else {
      failed.forget();
    }
    asked.current = false;
  }, { pollMs: NETWORK_POLL_MS, timeoutMs: SLOW_POLL_TIMEOUT_MS }); // Docker and `wg`
  const reloadAndTell = () => {
    asked.current = true;
    return reload();
  };
  const refresh = <RefreshButton row onClick={reloadAndTell} refreshing={refreshing} what="network status" />;

  const down = !network || Boolean(network.unavailable);
  const seen = useSeen(!loading && !down);

  if (loading) {
    return <div className="network-section loading">Loading network config...</div>;
  }

  const notice = down && (
    <Unavailable
      key={failed.key('network')}
      role={failed.role('network')}
      what="network configuration"
      reason={network?.unavailable || 'no data returned'}
    />
  );
  // A poll's news goes in the status region; a Refresh's is an alert, outside it.
  const polled = seen && !failed.role('network');
  // One frame for both states, so the status region is there before a poll fails.
  const frame = (content) => (
    <div className="network-section">
      {refresh}
      <LiveStatus>{polled && notice}</LiveStatus>
      {content}
    </div>
  );
  if (down) return frame(!polled && notice);

  // null means "could not be determined": shown as unknown, never as down.
  const wireGuardText = network.wireguard_connected === null
    ? `unknown${network.wireguard_reason ? ` (${network.wireguard_reason})` : ''}`
    : `${network.wireguard_connected ? 'connected' : 'not connected'} · ${network.wireguard_peers ?? 0} peers`;
  const wireGuardDot = network.wireguard_connected === null ? 'gray'
    : network.wireguard_connected ? 'green' : 'red';
  const caddyText = network.caddy_running === null
    ? `unknown${network.caddy_reason ? ` (${network.caddy_reason})` : ''}`
    : (network.caddy_status === 'not_deployed' ? 'not deployed' : network.caddy_status);
  const caddyDot = network.caddy_running === null ? 'gray' : network.caddy_running ? 'green' : 'red';
  const interfaces = network.interfaces || {};

  return frame(
    <>
      <div className="config-item">
        <span className="label">WireGuard</span>
        <span className="status">
          <DotStatus status={wireGuardDot} />
          {wireGuardText}
        </span>
      </div>

      <div className="config-item">
        <span className="label">Caddy Proxy</span>
        <span className="status">
          <DotStatus status={caddyDot} />
          {caddyText}
        </span>
      </div>

      <div className="config-item">
        <span className="label">Interfaces</span>
        {interfaces.available === false ? (
          <Unavailable what="network interfaces" reason={interfaces.reason} />
        ) : (
          <span className="value">
            {(interfaces.items || []).length === 0 && 'none'}
            {(interfaces.items || []).map((nic) => (
              <div key={nic.name}>
                {nic.name} · {nic.ip || 'no IPv4 address'}
                {nic.speed_mbps ? ` · ${nic.speed_mbps} Mb/s` : ''}
                {nic.is_up === false ? ' · down' : ''}
              </div>
            ))}
            {interfaces.scope === 'container' && (
              <div className="muted">
                as seen from inside the loadout-manager container, not the host's NICs
              </div>
            )}
          </span>
        )}
      </div>

      <div className="config-item">
        <span className="label">Mode</span>
        <span className={`mode-badge ${isAppliance ? 'appliance' : 'workstation'}`}>
          [{isAppliance ? 'appliance' : 'workstation'}]
        </span>
      </div>
    </>
  );
}
