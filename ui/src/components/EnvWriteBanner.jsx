import { useApp } from '../context/useApp';
import { LiveStatus } from './LiveStatus';
import './EnvWriteBanner.css';

const copyFacts = (c) => [
  `${c.size ?? '?'} bytes`,
  `written ${c.modified ?? '?'}`,
  c.same_as_env ? 'same content as docker/.env now' : null,
].filter(Boolean).join(', ');

// Shown while a write of docker/.env by a host script is unfinished (/status
// env_write_pending): the API then refuses to start or apply anything, so this
// says why and how to fix it. Each refused action still says so where it was
// triggered. File names, sizes and times only; the API sends no contents.
export function EnvWriteBanner() {
  const { state } = useApp();
  const pending = state.envWritePending;
  return (
    <LiveStatus className="warning-banner env-write-banner">
      {pending && (
        <>
          <strong>A write of docker/.env did not finish, so it may be cut short.</strong>
          <p>
            Nothing is started or applied until this is fixed on the host: loadouts, services,
            restarts, updates, rollbacks, image pulls, secrets and settings. You can still stop
            services on the Tools page. Stop All and switching to idle usually work too, but can
            fail if the file is cut off inside a quoted value. What you stop cannot be started
            again until then.
          </p>
          <p>{pending.copies.length > 1 ? 'Copies kept, oldest first:' : 'Copy kept:'}</p>
          <ul>
            {pending.copies.map((c) => (
              <li key={c.name}><code>{c.name}</code> ({copyFacts(c)})</li>
            ))}
          </ul>
          <p>
            To fix it, run this in the repository directory on the host. It prints how to
            restore or remove the copy (the copies hold secrets).
          </p>
          <code className="env-write-command">{pending.command}</code>
          {pending.copies.length > 1 && <p>Do not restore a copy without comparing them.</p>}
        </>
      )}
    </LiveStatus>
  );
}
