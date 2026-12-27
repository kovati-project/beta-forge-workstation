import { useState, useMemo } from 'react';
import { useApp } from '../context/useApp';
import { ServiceCard } from './ServiceCard';
import './ServiceGroup.css';

export function ServiceGroup({ group, onToggleService, onRestartService }) {
  const [expanded, setExpanded] = useState(true);
  const { state } = useApp();

  // Get services from this group
  const groupServices = useMemo(() => {
    if (!state.services) return [];
    return group.services
      .map((serviceName) => {
        if (!state.services[serviceName]) return null;
        return {
          name: serviceName,
          ...state.services[serviceName],
        };
      })
      .filter(Boolean);
  }, [state.services, group.services]);

  return (
    <div className="service-group">
      <button
        type="button"
        className="service-group-header"
        onClick={() => setExpanded(!expanded)}
        aria-expanded={expanded}
      >
        {/* aria-expanded says it; read out, the triangle would only repeat it. */}
        <span className="group-arrow" aria-hidden="true">{expanded ? '▾' : '▸'}</span>
        <span className="group-name">{group.name}</span>
        {state.servicesLoaded && <span className="group-count">({groupServices.length} services)</span>}
      </button>

      {expanded && (
        <div className="service-group-content">
          {groupServices.length === 0 ? (
            <div className="group-empty">
              {state.servicesLoaded
                ? 'No services in this group'
                : state.servicesError ? 'Services could not be loaded' : 'Loading services…'}
            </div>
          ) : (
            groupServices.map((service) => (
              <ServiceCard
                key={service.name}
                serviceName={service.name}
                service={service}
                onToggleService={onToggleService}
                onRestartService={onRestartService}
                switching={state.switching}
                pending={state.pendingServices[service.name]}
              />
            ))
          )}
        </div>
      )}
    </div>
  );
}
