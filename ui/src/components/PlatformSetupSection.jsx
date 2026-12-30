import { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { getPlatformSetup } from '../utils/settingsAPI';
import { setupAPI, clearWizardState } from '../utils/setupAPI';
import { Unavailable } from './Unavailable';
import { BusyButton } from './BusyButton';
import { useDialogs } from '../hooks/useDialogs';
import { errorNotice, noAnswer, noticeKind } from '../utils/apiErrors';
import './PlatformSetupSection.css';

// What the confirmation says. Checked against api/setup.py: DELETE /api/setup/completion-flag
// removes the completion marker (and the older copy of it) and writes a "reset" marker, nothing
// else. What the wizard does once it is open is described too, because that is where the risk is.
const RERUN_WIZARD_TITLE = 'Re-open the first-boot wizard?';
const RERUN_WIZARD_CONFIRMATION = [
  'This only deletes the setup completion marker so the wizard shows again. It does not delete or change any secret, configuration file, data or running service.',
  '',
  'The wizard itself, if you go through it:',
  '- Secrets: only generates secrets that are missing; existing ones are kept.',
  '- Network: keeps the saved Caddy choice (CADDY_ENABLED; on when none is saved) unless you change it, and writes the WireGuard public key to docker/.env; the existing WireGuard key is reused.',
  '- Provision: pulls the images of every stack.',
  '',
  'Until it is finished (or you leave it), this page reports the wizard as pending. Needs the admin role when API enforcement is on.',
].join('\n');

export function PlatformSetupSection({ isAppliance }) {
  const navigate = useNavigate();
  const [setup, setSetup] = useState(null);
  const [loading, setLoading] = useState(true);
  const [resetting, setResetting] = useState(false);
  const [resetError, setResetError] = useState(null);
  const { confirm, notifyIfGone } = useDialogs();

  const handleRerun = async () => {
    if (resetting) return;
    if (!(await confirm({
      title: RERUN_WIZARD_TITLE, message: RERUN_WIZARD_CONFIRMATION, confirmLabel: 'Re-open wizard',
    }))) return;
    setResetting(true);
    setResetError(null);
    try {
      await setupAPI.deleteCompletionFlag();
      // Start at step 1: a step or data left in this tab by an earlier run would resume it.
      clearWizardState();
      navigate('/setup');
    } catch (error) {
      console.error('Failed to reset the setup wizard:', error);
      const said = errorNotice('re-opening the setup wizard', error, 'Could not re-open the setup wizard');
      setResetError(noAnswer(error) ? said : error.message);
      notifyIfGone(said, { kind: noticeKind(error) });
      setResetting(false);
      // No answer: the marker may be gone. What the server says now; a read that
      // fails leaves what was shown.
      if (noAnswer(error)) {
        const now = await getPlatformSetup();
        if (!now.unavailable) setSetup(now);
      }
    }
  };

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
        <BusyButton className="rerun-wizard-btn" onClick={handleRerun} busy={resetting}>
          {resetting ? 'Re-opening…' : 'Re-run First-Boot Wizard'}
        </BusyButton>
      )}
      {resetError && <Unavailable what="wizard reset" reason={resetError} role="alert" />}
    </div>
  );
}
