import { useApp } from '../context/AppContext';
import { Unavailable } from './Unavailable';

// Why the service list cannot be trusted, or nothing when it can: GET /api/services
// failed (the next 10 s poll retries), or it answered with no services at all, which
// the backend does when it cannot reach Docker (api/services.py list_services).
export function ServicesNotice() {
  const { state } = useApp();
  if (state.servicesError) {
    const stale = state.servicesLoaded && Object.keys(state.services).length > 0;
    return (
      <Unavailable
        what="services"
        reason={`${state.servicesError}. ${stale ? 'Showing the last list received; r' : 'R'}etrying every 10 seconds.`}
      />
    );
  }
  if (state.servicesLoaded && Object.keys(state.services).length === 0) {
    return <Unavailable what="services" reason="The backend returned no services, which it does when it cannot reach Docker." />;
  }
  return null;
}
