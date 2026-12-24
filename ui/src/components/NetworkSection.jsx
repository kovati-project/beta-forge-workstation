import { useState, useEffect } from 'react';
import { getNetwork } from '../utils/settingsAPI';
import { DotStatus } from './DotStatus';
import { Unavailable } from './Unavailable';
import './NetworkSection.css';

export function NetworkSection({ isAppliance }) {
  const [network, setNetwork] = useState(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    const loadNetwork = async () => {
      const data = await getNetwork();
      setNetwork(data);
      setLoading(false);
    };
    loadNetwork();
  }, []);

  if (loading) {
    return <div className="network-section loading">Loading network config...</div>;
  }

  if (!network || network.unavailable) {
    return (
      <div className="network-section">
        <Unavailable what="network configuration" reason={network?.unavailable || 'no data returned'} />
      </div>
    );
  }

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

  return (
    <div className="network-section">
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
    </div>
  );
}
