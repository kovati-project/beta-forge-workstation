import '../shell.css';
import { Sidebar } from './Sidebar';
import { Topbar } from './Topbar';
import { useGpuStatus } from '../hooks/useGpuStatus';
import { useServices } from '../hooks/useServices';
import { useAlerts } from '../hooks/useAlerts';

export function Shell({ children }) {
  // Start polling hooks
  useGpuStatus();
  useServices();
  useAlerts();

  return (
    <div className="shell">
      {/* Keyboard users skip the sidebar's dozen links (#286). Hash routing, so
          the link must not change the URL: focus the main region instead. */}
      <a
        href="#main-content"
        className="skip-link"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById('main-content')?.focus();
        }}
      >
        Skip to content
      </a>
      <Sidebar />
      <div className="main-column">
        <Topbar />
        <main id="main-content" className="main-content" tabIndex={-1}>
          {children}
        </main>
      </div>
    </div>
  );
}
