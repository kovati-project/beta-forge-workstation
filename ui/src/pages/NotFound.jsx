import { Link, useLocation } from 'react-router-dom';
import { PageHeader } from '../components/PageHeader';
import { Panel } from '../components/Panel';
import './NotFound.css';

// Any address no other route matches (a typo, an old bookmark).
export function NotFound() {
  const { pathname, search } = useLocation();

  return (
    <div className="not-found-page">
      <PageHeader title="Page not found" />
      <Panel>
        <p>There is no page at this address:</p>
        <p className="not-found-address">{pathname + search}</p>
        <Link to="/dashboard" className="not-found-link">Go to the Dashboard</Link>
      </Panel>
    </div>
  );
}
