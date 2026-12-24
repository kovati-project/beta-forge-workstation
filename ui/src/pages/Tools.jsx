import { useState, useCallback, useMemo } from 'react';
import { useApp } from '../context/AppContext';
import { ServiceGroup } from '../components/ServiceGroup';
import { ServicesNotice } from '../components/ServicesNotice';
import { displayGroups } from '../utils/serviceRegistry';
import { errorDetail } from '../utils/apiErrors';
import './Tools.css';

export function Tools() {
  const { state, setServices, serviceActionStarted, serviceActionEnded } = useApp();
  const [error, setError] = useState(null);

  // Ask for the list now (after a start/stop). Never throws: on failure the
  // next regular poll brings it.
  const refreshServices = useCallback(async () => {
    try {
      const servicesResponse = await fetch('/api/services');
      if (servicesResponse.ok) {
        const data = await servicesResponse.json();
        setServices({ services: data });
      }
    } catch {
      // keep the list we have
    }
  }, [setServices]);

  const handleToggleService = useCallback(
    async (serviceName, shouldStart) => {
      const action = shouldStart ? 'start' : 'stop';

      // Optimistic: the reducer shows 'starting' / 'stopping' for this service
      // until the action ends, whatever a poll answers meanwhile, and touches
      // no other service, so two quick toggles do not overwrite each other (#287).
      serviceActionStarted(serviceName, shouldStart ? 'starting' : 'stopping');

      try {
        const response = await fetch(
          `/api/services/${serviceName}/${action}`,
          { method: 'POST' }
        );

        if (!response.ok) {
          // GPU services are refused (409) outside the active loadout; the
          // API's detail says which loadout to activate.
          throw new Error(await errorDetail(response, `Failed to ${action} service`));
        }

        setError(null);
      } catch (err) {
        setError(`Error ${action}ing ${serviceName}: ${err.message}`);
      } finally {
        // Back to what the server says: fetch the list, then drop the pending
        // status (either way, so a failed action is never stuck on "starting").
        await refreshServices();
        serviceActionEnded(serviceName);
      }
    },
    [serviceActionStarted, serviceActionEnded, refreshServices]
  );

  const { groups, count: totalServices } = useMemo(() => displayGroups(state.services), [state.services]);

  return (
    <div className="tools-page">
      <div className="tools-header">
        <span className="tools-title">Service Catalog</span>
        <span className="tools-subtitle">
          {groups.length} groups · {totalServices} services
        </span>
      </div>

      <ServicesNotice />

      {error && (
        <div className="tools-error" role="alert">
          <span className="error-icon" aria-hidden="true">⚠</span>
          <span className="error-message">{error}</span>
          <button onClick={() => setError(null)} aria-label="Dismiss error">×</button>
        </div>
      )}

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
