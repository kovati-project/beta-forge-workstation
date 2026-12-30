import { useState, useRef } from 'react';
import { getAlertChannels, sendAlertTest } from '../utils/monitorAPI';
import {
  CHANNEL_LABELS, SEVERITY_LABELS, describeChannel, describeLastResult, canTest,
} from '../utils/alertChannels';
import { Btn } from './Btn';
import { Tag } from './Tag';
import { Unavailable } from './Unavailable';
import { StaleList } from './StaleList';
import { RefreshButton } from './RefreshButton';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { useRefreshable } from '../hooks/useRefreshable';
import { LiveStatus } from './LiveStatus';
import { errorNotice, noAnswer } from '../utils/apiErrors';
import './AlertChannelsSection.css';

const KIND_TAG = { on: ['green', 'enabled'], off: ['gray', 'off'], error: ['red', 'misconfigured'] };

// Read-only: which off-box alert channels (email, webhook) are configured, and a
// test button. The settings live in docker/.env.
export function AlertChannelsSection() {
  const [data, setData] = useState(null);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null); // { results } | { error }

  const failed = useDeliveredFailure(); // the channels, read again
  const asked = useRef(false); // false for the read on opening: page content

  // A read that fails keeps the list already shown, with why it may be old
  // (`staleReason`): the test result stands next to it. Only the newest read lands.
  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    const next = await getAlertChannels();
    if (!isCurrent()) return;
    setData((prev) => (!next.available && prev?.available ? { ...prev, staleReason: next.reason } : next));
    if (asked.current) failed.deliver('channels');
  });
  const readAgain = () => {
    asked.current = true;
    reload();
  };

  const handleTest = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      setTestResult({ results: await sendAlertTest() });
    } catch (err) {
      // No answer: it may have been sent all the same (the channels' last
      // results, read again below, may say so).
      setTestResult({ error: noAnswer(err) ? errorNotice('sending the test notification', err) : `Test failed: ${err.message}` });
    } finally {
      setTesting(false);
      // the test updates each channel's last result
      readAgain();
    }
  };

  if (data === null) {
    return <div className="loading">Loading alert channels...</div>;
  }
  // One button for both, at the same place, so that it keeps the keyboard focus
  // when a retry works.
  const retryRead = (
    <RefreshButton row onClick={readAgain} refreshing={refreshing}
      retry={!data.available || Boolean(data.staleReason)} what="alert channels" />
  );
  if (!data.available) {
    return (
      <div className="alert-channels-section">
        {retryRead}
        <Unavailable key={failed.key('channels')} role={failed.role('channels')} what="alert channels" reason={data.reason} />
      </div>
    );
  }

  const channels = data.channels || {};
  const testable = canTest(channels);

  return (
    <div className="alert-channels-section">
      {retryRead}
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
        <div className="alert-channels-result failed" role="alert">{testResult.error}</div>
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
