import { HashRouter, Routes, Route, Navigate } from 'react-router-dom';
import { Shell } from './components/Shell';
import { ErrorBoundary, PageBoundary } from './components/ErrorBoundary';
import { Dashboard } from './pages/Dashboard';
import { Loadout } from './pages/Loadout';
import { Tools } from './pages/Tools';
import { Training } from './pages/Training';
import { Resources } from './pages/Resources';
import { Expose } from './pages/Expose';
import { Monitor } from './pages/Monitor';
import { Settings } from './pages/Settings';
import { Voice } from './pages/Voice';
import { Admin } from './pages/Admin';
import { Operations } from './pages/Operations';
import { Help } from './pages/Help';
import { Setup } from './pages/Setup';
import { DialogProvider } from './components/Dialogs';
import { FirstRunGate } from './components/FirstRunGate';

export function App() {
  return (
    <ErrorBoundary scope="app">
      <DialogProvider>
        <HashRouter>
          <Routes>
            <Route path="/setup" element={<Setup />} />
            <Route
              path="/*"
              element={
                <FirstRunGate>
                  <Shell>
                    <PageBoundary>
                      <Routes>
                        <Route path="/" element={<Navigate to="/dashboard" replace />} />
                        <Route path="/dashboard" element={<Dashboard />} />
                        <Route path="/loadout" element={<Loadout />} />
                        <Route path="/tools" element={<Tools />} />
                        <Route path="/training" element={<Training />} />
                        <Route path="/resources" element={<Resources />} />
                        <Route path="/expose" element={<Expose />} />
                        <Route path="/monitor/:tab?" element={<Monitor />} />
                        <Route path="/settings" element={<Settings />} />
                        <Route path="/voice" element={<Voice />} />
                        <Route path="/admin" element={<Admin />} />
                        <Route path="/operations" element={<Operations />} />
                        <Route path="/help" element={<Help />} />
                      </Routes>
                    </PageBoundary>
                  </Shell>
                </FirstRunGate>
              }
            />
          </Routes>
        </HashRouter>
      </DialogProvider>
    </ErrorBoundary>
  );
}
