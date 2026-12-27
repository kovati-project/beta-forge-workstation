import { lazy, Suspense } from 'react';
import { HashRouter, Routes, Route, Navigate } from 'react-router-dom';
import { Shell } from './components/Shell';
import { ErrorBoundary, PageBoundary } from './components/ErrorBoundary';
import { Dashboard } from './pages/Dashboard';
import { CloseQuestionOnLeave, DialogProvider } from './components/Dialogs';
import { FirstRunGate } from './components/FirstRunGate';
import { LiveStatus } from './components/LiveStatus';
import { RouteFocus } from './components/RouteFocus';
import { PageLoadError } from './utils/pageLoadError';

// Every page but the Dashboard (where the app opens) is its own chunk, loaded
// the first time it is opened (#287). The pages use named exports. A chunk that
// cannot be fetched is marked, so that the error boundary can say so.
const page = (load, name) => lazy(() => load().then(
  (m) => ({ default: m[name] }),
  (cause) => { throw new PageLoadError(cause); },
));
const Loadout = page(() => import('./pages/Loadout'), 'Loadout');
const Tools = page(() => import('./pages/Tools'), 'Tools');
const Training = page(() => import('./pages/Training'), 'Training');
const Resources = page(() => import('./pages/Resources'), 'Resources');
const Expose = page(() => import('./pages/Expose'), 'Expose');
const Monitor = page(() => import('./pages/Monitor'), 'Monitor');
const Settings = page(() => import('./pages/Settings'), 'Settings');
const Voice = page(() => import('./pages/Voice'), 'Voice');
const Admin = page(() => import('./pages/Admin'), 'Admin');
const Operations = page(() => import('./pages/Operations'), 'Operations');
const Help = page(() => import('./pages/Help'), 'Help');
const Setup = page(() => import('./pages/Setup'), 'Setup');
const NotFound = page(() => import('./pages/NotFound'), 'NotFound');

// Shown in place of a page while its chunk loads (once per page); the shell stays.
// LiveStatus puts the text in a moment after the region, so that it is announced,
// and a quick load shows no flash of it.
function PageLoading() {
  return (
    <div className="page-loading">
      <LiveStatus className="loading">Loading…</LiveStatus>
    </div>
  );
}

export function App() {
  return (
    <ErrorBoundary scope="app">
      <DialogProvider>
        {/* React Router 7 navigates in a React transition unless told not to: a
            click on a slow page would then change nothing until it has loaded. */}
        <HashRouter useTransitions={false}>
          <CloseQuestionOnLeave />
          <Routes>
            <Route
              path="/setup"
              element={
                <Suspense fallback={<PageLoading />}>
                  <Setup />
                </Suspense>
              }
            />
            <Route
              path="/*"
              element={
                <FirstRunGate>
                  <Shell>
                    <PageBoundary>
                      <Suspense fallback={<PageLoading />}>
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
                          <Route path="/admin/:tab?" element={<Admin />} />
                          <Route path="/operations" element={<Operations />} />
                          <Route path="/help/:section?" element={<Help />} />
                          <Route path="*" element={<NotFound />} />
                        </Routes>
                      </Suspense>
                    </PageBoundary>
                  </Shell>
                </FirstRunGate>
              }
            />
          </Routes>
          <RouteFocus />
        </HashRouter>
      </DialogProvider>
    </ErrorBoundary>
  );
}
