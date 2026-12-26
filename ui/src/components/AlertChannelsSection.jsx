import { useState, useEffect, useCallback } from 'react';
import { getAlertChannels, sendAlertTest } from '../utils/monitorAPI';
import {
  CHANNEL_LABELS, SEVERITY_LABELS, describeChannel, describeLastResult, canTest,
} from '../utils/alertChannels';
import { Btn } from './Btn';
import { Tag } from './Tag';
import { Unavailable } from './Unavailable';
import { StaleList } from './StaleList';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { LiveStatus } from './LiveStatus';
import './AlertChannelsSection.css';

const KIND_TAG = { on: ['green', 'enabled'], off: ['gray', 'off'], error: ['red', 'misconfigured'] };

// Read-only: which off-box alert channels (email, webhook) are configured, and a
// test button. The settings live in docker/.env.
export function AlertChannelsSection() {
  const [data, setData] = useState(null);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null); // { results } | { error }

  const failed = useDeliveredFailure(); // the channels, read again after a test
  // A read that fails keeps the list already shown, with why it may be old
  // (`staleReason`): the test result stands next to it.
  const load = useCallback(async () => {
    const next = await getAlertChannels();
    setData((prev) => (!next.available && prev?.available ? { ...prev, staleReason: next.reason } : next));
  }, []);

  useEffect(() => {
    let live = true;
    getAlertChannels().then((d) => { if (live) setData(d); });
    return () => { live = false; };
  }, []);

  const handleTest = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      setTestResult({ results: await sendAlertTest() });
    } catch (err) {
      setTestResult({ error: err.message });
    } finally {
      setTesting(false);
      // the test updates each channel's last result
      load().then(() => failed.deliver('channels'));
    }
  };

  if (data === null) {
    return <div className="loading">Loading alert channels...</div>;
  }
  if (!data.available) {
    return <Unavailable what="alert channels" reason={data.reason} />;
  }

  const channels = data.channels || {};
  const testable = canTest(channels);

  return (
    <div className="alert-channels-section">
      <p className="alert-channels-note">
        Alerts are always recorded in Alert History. These channels also forward them off the box.
        They are configured in <code>docker/.env</code> (<code>ALERT_*</code>) and applied by
        recreating loadout-manager; see <code>docs/runbooks/alert-notifications.md</code>.
        This panel is read-only.
      </p>

      {/* A new region for each read, so that a second failure is announced too. */}
      <StaleList key={`stale-${failed.key('channels')}`} what="alert channels" reason={data.staleReason} />

      <div className="alert-channels-meta">
        Sends: {SEVERITY_LABELS[data.min_severity] || data.min_severity}
        {' · '}resolved notifications {data.send_resolved ? 'on' : 'off'}
      </div>

      <ul className="alert-channels-list">
        {Object.keys(CHANNEL_LABELS).map((name) => {
          const state = channels[name];
          const desc = describeChannel(state);
          const last = describeLastResult(state?.last_result);
          const [variant, tagText] = KIND_TAG[desc.kind];
          return (
            <li key={name} className="alert-channel">
              <div className="alert-channel-head">
                <span className="alert-channel-name">{CHANNEL_LABELS[name]}</span>
                <Tag variant={variant}>{tagText}</Tag>
              </div>
              <div className={`alert-channel-summary${desc.kind === 'error' ? ' alert-channel-error' : ''}`}>
                {desc.summary}
              </div>
              {last && (
                <div className={`alert-channel-last ${last.ok ? 'ok' : 'failed'}`}>{last.text}</div>
              )}
            </li>
          );
        })}
      </ul>

      <div className="alert-channels-actions">
        <Btn variant="cyan" size="sm" onClick={handleTest} busy={testing} disabled={!testable}
             title={testable ? undefined : 'No channel is configured'}>
          {testing ? 'Sending...' : 'Send test'}
        </Btn>
        {!testable && <span className="alert-channels-hint">Nothing to test: no channel is configured.</span>}
      </div>

      {testResult?.error && (
        <div className="alert-channels-result failed" role="alert">Test failed: {testResult.error}</div>
      )}
      <LiveStatus>
        {testResult?.results && (
          <ul className="alert-channels-result-list">
            {Object.entries(testResult.results).map(([name, r]) => (
              <li key={name} className={r.ok ? 'ok' : 'failed'}>
                {CHANNEL_LABELS[name] || name}: {r.ok ? 'delivered' : `failed${r.error ? ` (${r.error})` : ''}`}
              </li>
            ))}
          </ul>
        )}
      </LiveStatus>
    </div>
  );
}
