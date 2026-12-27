import { Component } from 'react';
import { useLocation } from 'react-router-dom';
import { Btn } from './Btn';
import './ErrorBoundary.css';
import { PRODUCT_NAME } from '../utils/productName';
import { PageLoadError } from '../utils/pageLoadError';

// Catches an error thrown while rendering its children and shows the message with a
// reload button instead of letting React unmount the whole app (a blank page).
// A page whose code could not be fetched (PageLoadError) gets its own wording. The
// reload is left to the user: an automatic one could loop for ever.
// `resetKey`: when it changes the error is cleared, so a page boundary recovers when
// the user navigates somewhere else.
export class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    console.error('Render error:', error, info?.componentStack);
  }

  componentDidUpdate(prevProps) {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ error: null });
    }
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    const message = (error && error.message) || String(error);
    const inShell = this.props.scope === 'page';
    let title = inShell ? 'This page failed to render' : `${PRODUCT_NAME} failed to render`;
    let hint = inShell
      ? 'The rest of the app is still working: use the sidebar to go elsewhere, or reload.'
      : 'Reloading the page usually clears this.';
    if (error instanceof PageLoadError) {
      title = 'This page could not be loaded';
      hint = `${PRODUCT_NAME} may have been updated since this tab was opened, or the server cannot be reached. Reload to try again.`;
    }
    return (
      <div className={`error-boundary error-boundary--${this.props.scope || 'app'}`} role="alert">
        <div className="error-boundary-title">{title}</div>
        <div className="error-boundary-message">{message}</div>
        <div className="error-boundary-hint">{hint}</div>
        <Btn variant="cyan" onClick={this.props.onReload || (() => window.location.reload())}>Reload</Btn>
      </div>
    );
  }
}

// The boundary around the routed page: the shell (sidebar, top bar) stays up, and the
// error clears when the route changes.
export function PageBoundary({ children }) {
  const location = useLocation();
  return (
    <ErrorBoundary scope="page" resetKey={location.pathname + location.search}>
      {children}
    </ErrorBoundary>
  );
}
