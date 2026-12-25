import { useState, useCallback, useMemo } from 'react';
import { useApp } from '../context/useApp';
import { ServiceGroup } from '../components/ServiceGroup';
import { ServicesNotice } from '../components/ServicesNotice';
import { LiveStatus } from '../components/LiveStatus';
import { displayGroups } from '../utils/serviceRegistry';
import { apiError, busyText } from '../utils/apiErrors';
import { withService } from '../utils/serviceActions';
import { PageHeader } from '../components/PageHeader';
import './Tools.css';

export function Tools() {
  // refreshServices() asks the app's /api/services poll for the list now
  // (after a start/stop) instead of a request of this page's own (#287). It
  // never throws: a failed poll keeps the list and records why.
  const { state, refreshServices, serviceActionStarted, serviceActionEnded } = useApp();
  const [error, setError] = useState(null);  // { text, busy }

  const handleToggleService = useCallback(
    (serviceName, shouldStart) => withService(serviceName, async (send) => {
      const action = shouldStart ? 'start' : 'stop';

      // Optimistic: the reducer shows 'starting' / 'stopping' for this service
      // until the action ends, whatever a poll answers meanwhile, and touches
      // no other service, so two quick toggles do not overwrite each other (#287).
      // It also keeps the card busy when it is remounted meanwhile.
      serviceActionStarted(serviceName, shouldStart ? 'starting' : 'stopping');

      try {
        const response = await send(action);

        if (!response.ok) {
          // GPU services are refused (409) outside the active loadout; the
          // API's detail says which loadout to activate.
          throw await apiError(response, `Failed to ${action} service`);
        }

        setError(null);
      } catch (err) {
        const busy = busyText(err, serviceName);
        setError({ text: busy || `Error ${action}ing ${serviceName}: ${err.message}`, busy: Boolean(busy) });
      } finally {
        // Back to what the server says: fetch the list, then drop the pending
        // status (either way, so a failed action is never stuck on "starting").
        await refreshServices();
        serviceActionEnded(serviceName);
      }
    }),
    [serviceActionStarted, serviceActionEnded, refreshServices]
  );

  const { groups, count: totalServices } = useMemo(() => displayGroups(state.services), [state.services]);

  return (
    <div className="tools-page">
      <PageHeader title="Tools" hidden />
      <div className="tools-header">
        <span className="tools-title">Service Catalog</span>
        {/* No count of a list that has not been read. */}
        {state.servicesLoaded && (
          <span className="tools-subtitle">
            {groups.length} groups · {totalServices} services
          </span>
        )}
      </div>

      <ServicesNotice className="tools-notice" />

      {error && !error.busy && (
        <div className="tools-error" role="alert">
          <span className="error-icon" aria-hidden="true">⚠</span>
          <span className="error-message">{error.text}</span>
          <button onClick={() => setError(null)} aria-label="Dismiss error">×</button>
        </div>
      )}
      <LiveStatus className="tools-busy">
        {error?.busy && (
          <>
            <span className="error-icon" aria-hidden="true">⚠</span>
            <span className="busy-message">{error.text}</span>
            <button onClick={() => setError(null)} aria-label="Dismiss notice">×</button>
          </>
        )}
      </LiveStatus>

      <div className="tools-groups">
        {groups.map((group) => (
          <ServiceGroup
            key={group.name}
            group={group}
            onToggleService={handleToggleService}
          />
        ))}
      </div>
    </div>
  );
}
