import { useEffect, useState } from 'react';
import SetupWizard from '../components/setup/SetupWizard';
import { setupAPI } from '../utils/setupAPI';
import { withBase } from '../utils/basePath';

export function Setup() {
  const [isComplete, setIsComplete] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    let redirect = null;
    const checkStatus = async () => {
      try {
        const status = await setupAPI.getStatus();
        if (cancelled) return;
        setIsComplete(status.complete);
        
        // If already complete, redirect to dashboard
        if (status.complete) {
          redirect = setTimeout(() => {
            window.location.href = withBase('/#/dashboard');
          }, 1000);
        }
      } catch (err) {
        console.error('Failed to check setup status:', err);
        if (!cancelled) setError(err.message);
      }
    };

    checkStatus();
    // Leaving the page (or unmounting) cancels the redirect: it must not pull the
    // user off whatever page they went to in the meantime.
    return () => {
      cancelled = true;
      if (redirect) clearTimeout(redirect);
    };
  }, []);

  if (error) {
    return (
      <div style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: '12px',
        minHeight: '100vh',
        background: 'var(--bg)',
        color: 'var(--text)',
      }}>
        <p role="alert">Could not read the setup status: {error}</p>
        <button onClick={() => window.location.reload()}>Retry</button>
      </div>
    );
  }

  if (isComplete === null) {
    return (
      <div style={{ 
        display: 'flex', 
        alignItems: 'center', 
        justifyContent: 'center', 
        minHeight: '100vh',
        background: 'var(--bg)',
      }}>
        <div className="spinner"></div>
      </div>
    );
  }

  if (isComplete) {
    return (
      <div style={{ 
        display: 'flex', 
        alignItems: 'center', 
        justifyContent: 'center', 
        minHeight: '100vh',
        background: 'var(--bg)',
        color: 'var(--text)',
      }}>
        <p>Setup already complete. Redirecting to dashboard...</p>
      </div>
    );
  }

  return <SetupWizard />;
}
