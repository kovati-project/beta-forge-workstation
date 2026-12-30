import { useEffect, useState, useRef } from 'react';
import { testMCP, toggleMCPService } from '../utils/exposeAPI';
import { DotStatus } from './DotStatus';
import { isSwitchedOn, statusDetail, statusLabel } from '../utils/statusColor';
import { Btn } from './Btn';
import { BusyButton } from './BusyButton';
import { Unavailable } from './Unavailable';
import { RefreshButton } from './RefreshButton';
import { LiveStatus } from './LiveStatus';
import { NoAnswerYet } from './NoAnswerYet';
import { useDialogs } from '../hooks/useDialogs';
import { useSharedServices } from '../hooks/useSharedServices';
import { useInFlight } from '../hooks/useInFlight';
import { useApp } from '../context/useApp';
import { copyText } from '../utils/clipboard';
import { withService } from '../utils/serviceActions';
import { busyText, errorNotice, noticeKind } from '../utils/apiErrors';
import './MCPServersSection.css';

// None of the four is published on the host (#138, #164): they are reachable by
// container name on the ai-workstation network, with `Authorization: Bearer
// <token>`, each server its own (`tokenVar` in docker/.env, #215). The token
// itself is never put in the UI or in exported files.
// The entries are in the form of Claude Code's .mcp.json. Claude Desktop cannot
// use them: its config file only starts programs.
// How long a test result stays on its card.
const RESULT_MS = 10000;

const MCP_SERVERS = [
  {
    name: 'mcp-filesystem',
    port: 3100,
    tokenVar: 'MCP_FILESYSTEM_TOKEN',
    role: 'Read-only /data (documents, datasets, outputs, notebooks)',
  },
  {
    name: 'mcp-browser',
    port: 3101,
    tokenVar: 'MCP_BROWSER_TOKEN',
    role: 'Playwright headless browsing',
  },
  {
    name: 'mcp-code-exec',
    port: 3102,
    tokenVar: 'MCP_CODE_EXEC_TOKEN',
    role: 'Sandboxed Python execution (no network)',
  },
  {
    name: 'mcp-fetch',
    port: 3103,
    tokenVar: 'MCP_FETCH_TOKEN',
    role: 'HTTP fetch, pages as markdown',
  },
];

export function MCPServersSection() {
  // The app's /api/services poll, not a request of this panel's own (#287).
  const { services, loading, error, staleReason, refresh, refreshing } = useSharedServices();
  const [testResults, setTestResults] = useState({});
  const [copied, setCopied] = useState(null);
  const toggles = useInFlight();   // per server
  // A start/stop in flight shows in the app state, so no poll flips it back early.
  const { state, serviceActionStarted, serviceActionEnded } = useApp();
  const [testing, setTesting] = useState(null);
  const testingRef = useRef(false);  // a double click lands before the re-render
  // A test result is shown for RESULT_MS. Its timer is kept per server and keyed
  // to the test's number, so an older test's timer cannot clear a newer result.
  const testSeq = useRef(0);
  const clearTimers = useRef({});
  const copiedTimer = useRef(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    const timers = clearTimers.current;
    return () => {
      mounted.current = false;
      Object.values(timers).forEach(clearTimeout);
      clearTimeout(copiedTimer.current);
    };
  }, []);
  const { confirm, notify } = useDialogs();

  // The export lists the running servers: without their status it would be empty.
  const reported = MCP_SERVERS.some((server) => services[server.name]);

  const getServerEntry = (server) => ({
    type: 'http',
    url: `http://${server.name}:${server.port}/mcp`,
    headers: { Authorization: `Bearer <${server.tokenVar} from docker/.env>` },
  });

  const getConnectionString = (server) => JSON.stringify(getServerEntry(server));

  const handleCopyConnection = async (server) => {
    if (await copyText(getConnectionString(server))) {
      if (!mounted.current) return;
      setCopied(server.name);
      clearTimeout(copiedTimer.current);
      copiedTimer.current = setTimeout(() => setCopied(null), 2000);
    } else {
      notify(`Could not copy the ${server.name} connection string. Select it on the card and copy it by hand.`, { kind: 'error' });
    }
  };

  const dropResult = (name) => {
    clearTimeout(clearTimers.current[name]);
    delete clearTimers.current[name];
  };

  const showResult = (name, seq, result) => {
    if (!mounted.current) return;
    dropResult(name);
    setTestResults((prev) => ({ ...prev, [name]: { ...result, seq } }));
    clearTimers.current[name] = setTimeout(() => {
      delete clearTimers.current[name];
      setTestResults((prev) => {
        if (prev[name]?.seq !== seq) return prev;
        const copy = { ...prev };
        delete copy[name];
        return copy;
      });
    }, RESULT_MS);
  };

  const handleTest = async (name) => {
    if (testingRef.current) return;  // one test at a time; the button is busy meanwhile
    testingRef.current = true;
    const seq = ++testSeq.current;
    // A new test replaces the last result, and the last result's timer with it.
    dropResult(name);
    setTestResults((prev) => {
      if (!(name in prev)) return prev;
      const copy = { ...prev };
      delete copy[name];
      return copy;
    });
    setTesting(name);
    try {
      const result = await testMCP(name);
      showResult(name, seq, { success: true, message: result.message || `up on port ${result.port}` });
    } catch (error) {
      showResult(name, seq, { success: false, message: error.message });
    } finally {
      testingRef.current = false;
      if (mounted.current) setTesting(null);
    }
  };

  const handleToggle = (name, currentStatus) => toggles.run(name, async () => {
    const start = currentStatus === 'stopped';
    // Stopping cuts off every agent client, so ask first (#270).
    if (!start && !(await confirm({
      title: `Stop ${name}?`,
      message: 'Anything using it stops working until it is started again.',
      confirmLabel: 'Stop',
      danger: true,
    }))) return;
    await withService(name, async (send) => {
      serviceActionStarted(name, start ? 'starting' : 'stopping');
      try {
        await toggleMCPService(name, start, send);
      } catch (error) {
        console.error('Toggle failed:', error);
        const busy = busyText(error, name);
        if (busy) notify(busy, { kind: 'warning' });
        else {
          notify(errorNotice(`${start ? 'starting' : 'stopping'} ${name}`, error, `Failed to ${start ? 'start' : 'stop'} ${name}`),
            { kind: noticeKind(error) });
        }
      } finally {
        await refresh();
        serviceActionEnded(name);
      }
    });
  });

  const handleExportConfig = () => {
    const config = {
      mcpServers: {},
    };

    MCP_SERVERS.forEach((server) => {
      const svc = services[server.name];
      if (svc?.status === 'running') {
        config.mcpServers[`kovati-${server.name.split('-').slice(1).join('-')}`] = getServerEntry(server);
      }
    });

    const dateStr = new Date().toISOString().split('T')[0];
    const filename = `kovati-mcp-config-${dateStr}.json`;
    const blob = new Blob([JSON.stringify(config, null, 2)], {
      type: 'application/json',
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="mcp-section">
      <div className="mcp-header">
        <span>MCP spec 2025-03 · Streamable HTTP</span>
        <RefreshButton onClick={refresh} refreshing={refreshing} what="MCP server status" />
      </div>
      {/* Not a status region: on Expose the endpoints panel above announces the
          same /api/services failure. */}
      {staleReason && <Unavailable what="MCP server status" reason={staleReason} />}

      {loading ? (
        <div className="loading">Loading MCP servers...</div>
      ) : error ? (
        <Unavailable what="MCP server status" reason={error} />
      ) : (
        <div className="mcp-cards">
          {MCP_SERVERS.map((server) => {
            const svc = services[server.name];
            const isOn = isSwitchedOn(svc?.status);
            // Opted out on this host (DISABLED_SERVICES): no start, but stop while it runs.
            const optedOut = svc?.disabled_reason;
            const reasonId = optedOut ? `${server.name}-opted-out` : undefined;
            const testResult = testResults[server.name];
            // its start or stop, sent (after the question to stop)
            const pending = state.pendingServices[server.name];
            const connStr = getConnectionString(server);

            return (
              <div key={server.name} className="mcp-card">
                <div className="card-header">
                  <DotStatus status={pending || (isOn ? svc.status : 'stopped')} />
                  <span className="card-name">{server.name}</span>
                  <span className="card-port">:{server.port}</span>
                </div>

                <div className="card-connection">
                  {connStr}
                </div>

                <div className="card-role">Role: {server.role}</div>
                {optedOut && <div className="card-role" id={reasonId}>Opted out: {optedOut}</div>}
                {/* The card has no status text: a red dot alone would not say it. */}
                {svc?.status === 'crash_loop' && (
                  <div className="card-role">{statusLabel(svc.status)}: {statusDetail(svc)}</div>
                )}

                {/* Always there, so a screen reader is told the result. */}
                <LiveStatus className={`test-result ${testResult?.success ? 'success' : 'error'}`}>
                  {testResult && `${testResult.success ? '✓' : '✗'} ${testResult.message}`}
                </LiveStatus>

                <div className="card-actions">
                  <button
                    className="action-btn"
                    onClick={() => handleCopyConnection(server)}
                    title="Copy its entry for Claude Code's .mcp.json"
                  >
                    {copied === server.name ? '✓ Copied' : 'Copy'}
                  </button>
                  {/* Busy, not disabled, while its own action runs: it keeps the focus. */}
                  <Btn
                    label={testing === server.name ? 'Testing…' : 'Test'}
                    onClick={() => handleTest(server.name)}
                    busy={testing === server.name}
                    disabled={testing !== null}
                    size="sm"
                  />
                  <BusyButton
                    className={`toggle-btn ${isOn ? 'active' : ''}`}
                    onClick={() => handleToggle(server.name, isOn ? 'running' : 'stopped')}
                    busy={toggles.isBusy(server.name) || Boolean(pending)}
                    disabled={Boolean(optedOut && !isOn)}
                    title={isOn ? 'Stop' : optedOut || 'Start'}
                    aria-label={`${server.name} running`}
                    aria-pressed={isOn}
                    aria-describedby={reasonId}
                  >
                    {isOn ? '●' : '○'}
                  </BusyButton>
                  {/* the button is only a dot: the action is said in words */}
                  {pending && (
                    <span className="card-busy">{pending === 'stopping' ? 'Stopping…' : 'Starting…'}</span>
                  )}
                </div>
                <NoAnswerYet waiting={pending && toggles.isBusy(server.name)} />
              </div>
            );
          })}
        </div>
      )}

      <Btn
        label="Export config for Claude Code (.mcp.json)"
        onClick={handleExportConfig}
        disabled={!reported}
        variant="amber"
      />
      <div className="mcp-export-note">Before use, put each token in place of its placeholder. Outside the Docker network, change the addresses too: see Help → Expose.</div>
    </div>
  );
}
