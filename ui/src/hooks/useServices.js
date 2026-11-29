import { useEffect, useRef } from 'react';
import { useApp } from '../context/AppContext';
import { errorDetail } from '../utils/apiErrors';

export function useServices() {
  const { setServices, setServicesError } = useApp();
  const intervalRef = useRef(null);

  useEffect(() => {
    const pollServices = async () => {
      try {
        const response = await fetch('/api/services');
        if (response.ok) {
          const data = await response.json();
          setServices({ services: data });
        } else {
          setServicesError(await errorDetail(response, `GET /api/services answered HTTP ${response.status}`));
        }
      } catch (error) {
        console.error('Failed to fetch services:', error);
        setServicesError(error.message || 'GET /api/services failed');
      }
    };

    // Initial poll
    pollServices();

    // Set up polling: 10s interval (a failed poll is simply retried on the next one)
    intervalRef.current = setInterval(pollServices, 10000);

    return () => {
      if (intervalRef.current) {
        clearInterval(intervalRef.current);
      }
    };
  }, [setServices, setServicesError]);
}
