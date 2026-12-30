import { useApp } from '../context/useApp';
import { Unavailable } from './Unavailable';
import { LiveStatus } from './LiveStatus';
import { asSentence, needsSignIn } from '../utils/apiErrors';

// Why the service list cannot be trusted, or nothing when it can: GET /api/services
// failed (the next 10 s poll retries; without Docker the API answers 503 with the
// reason, #289; signed out, it says so: useServices), or it answered with no services at all, which is how a backend from
// before #289 said it could not reach Docker. It comes and goes with the polls, so
// it is in a status region that stays; `className` is the region's when filled.
export function ServicesNotice({ className }) {
  const { state } = useApp();
  return <LiveStatus className={className}>{notice(state)}</LiveStatus>;
}

function notice(state) {
  if (state.servicesError) {
    const stale = state.servicesLoaded && Object.keys(state.services).length > 0;
    // Trying again does not help until the user signs in (utils/apiErrors.js).
    const signIn = needsSignIn(state.servicesError);
    const then = signIn
      ? (stale ? ' Showing the last list received.' : '')
      : ` ${stale ? 'Showing the last list received; r' : 'R'}etrying every 10 seconds.`;
    return <Unavailable what="services" reason={`${asSentence(state.servicesError)}${then}`} />;
  }
  if (state.servicesLoaded && Object.keys(state.services).length === 0) {
    return <Unavailable what="services" reason="The backend returned no services, which it does when it cannot reach Docker." />;
  }
  return null;
}
