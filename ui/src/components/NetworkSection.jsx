import { useState, useEffect } from 'react';
import { getNetwork, updateJumpboxIP } from '../utils/settingsAPI';
import { DotStatus } from './DotStatus';
import { Unavailable } from './Unavailable';
import './NetworkSection.css';

export function NetworkSection({ isAppliance }) {
  const [network, setNetwork] = useState(null);
  const [loading, setLoading] = useState(true);
  const [editingIP, setEditingIP] = useState(false);
  const [tempIP, setTempIP] = useState('');
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);

  useEffect(() => {
    const loadNetwork = async () => {
      const data = await getNetwork();
      setNetwork(data);
      setTempIP(data.jumpbox_ip || '');
      setLoading(false);
    };
    loadNetwork();
  }, []);

  const handleEditIP = () => {
    setTempIP(network.jumpbox_ip || '');
    setEditingIP(true);
  };

  const handleSaveIP = async () => {
    try {
      const result = await updateJumpboxIP(tempIP);
      setNetwork((prev) => ({ ...prev, jumpbox_ip: result?.jumpbox_ip || tempIP }));
      setEditingIP(false);
      setError(null);
      // The server says when a saved value changed nothing at runtime.
      setNotice(result?.applied === false ? result.note : null);
    } catch (err) {
      setError(`Failed to update jumpbox IP: ${err.message}`);
    }
  };

  const handleCancelIP = () => {
    setEditingIP(false);
  };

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
      {error && <div className="error-banner">{error}</div>}
      {notice && <div className="info-banner">{notice}</div>}

      <div className="config-item">
        <span className="label">Jumpbox IP</span>
        {editingIP ? (
          <div className="edit-mode">
            <input
              type="text"
              value={tempIP}
              onChange={(e) => setTempIP(e.target.value)}
              className="ip-input"
            />
            <button className="save-btn" onClick={handleSaveIP}>
              Save
            </button>
            <button className="cancel-btn" onClick={handleCancelIP}>
              Cancel
            </button>
          </div>
        ) : (
          <div className="view-mode">
            <span className="value">{network.jumpbox_ip || 'not configured'}</span>
            {!isAppliance && (
              <button className="edit-btn" onClick={handleEditIP}>
                Edit
              </button>
            )}
          </div>
        )}
      </div>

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
