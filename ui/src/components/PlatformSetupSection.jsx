import { useState, useEffect } from 'react';
import { getPlatformSetup } from '../utils/settingsAPI';
import './PlatformSetupSection.css';

export function PlatformSetupSection({ isAppliance }) {
  const [setup, setSetup] = useState(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const loadSetup = async () => {
      const data = await getPlatformSetup();
      setSetup(data);
      setLoading(false);
    };
    loadSetup();
  }, []);

  if (loading) {
    return <div className="platform-section loading">Loading platform setup...</div>;
  }

  if (!setup) {
    return <div className="platform-section empty">Platform setup status could not be read</div>;
  }

  const secrets = setup.secrets_generated;

  return (
    <div className="platform-section">
      <div className="wizard-status">
        <span className="label">First-boot wizard:</span>
        {setup.complete ? (
          <span className="completed">
            ✓ Completed
            {setup.completed_date
              ? ` ${setup.completed_date}`
              : setup.source === 'derived' ? ' (host configured by scripts)' : ''}
          </span>
        ) : (
          <span className="pending">○ Pending setup</span>
        )}
      </div>

      <div className="setup-details">
        <div className="detail-row">
          <span className="label">Active loadout:</span>
          <span className="value">{setup.profile || '—'}</span>
        </div>

        <div className="detail-row">
          <span className="label">Secrets:</span>
          {secrets === null || secrets === undefined ? (
            <span className="value">—</span>
          ) : (
            <span className={`status ${secrets ? 'ok' : 'pending'}`}>
              {secrets ? '✓' : '○'} generated
            </span>
          )}
        </div>
      </div>

      {!isAppliance && setup.complete && (
        <button className="rerun-wizard-btn">
          Re-run First-Boot Wizard
        </button>
      )}
    </div>
  );
}
