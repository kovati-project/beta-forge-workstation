import { useState, useEffect } from 'react';
import { getPlatformSetup } from '../utils/settingsAPI';
import { Unavailable } from './Unavailable';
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

  if (!setup || setup.unavailable) {
    return (
      <div className="platform-section">
        <Unavailable what="platform setup" reason={setup?.unavailable || 'no data returned'} />
      </div>
    );
  }

  return (
    <div className="platform-section">
      <div className="wizard-status">
        <span className="label">First-boot wizard:</span>
        {setup.completed ? (
          <span className="completed">✓ Completed</span>
        ) : (
          <span className="pending">○ Pending setup</span>
        )}
      </div>

      <div className="setup-details">
        {setup.source && (
          <div className="detail-row">
            <span className="label">Decided by:</span>
            <span className="value">{setup.source}</span>
          </div>
        )}
        {setup.flag_path && (
          <div className="detail-row">
            <span className="label">Completion marker:</span>
            <span className="value">{setup.flag_path}</span>
          </div>
        )}
      </div>

      {!isAppliance && setup.completed && (
        <button className="rerun-wizard-btn">
          Re-run First-Boot Wizard
        </button>
      )}
    </div>
  );
}
