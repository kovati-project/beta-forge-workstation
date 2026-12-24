import { useEffect, useRef, useState } from 'react';

export function useLogStream(serviceName) {
  const [lines, setLines] = useState([]);
  const [error, setError] = useState(null);
  const eventSourceRef = useRef(null);
  const autoScrollRef = useRef(true);

  useEffect(() => {
    if (!serviceName) return;

    const connectStream = () => {
      try {
        // Only the last 200 lines are ever kept (below), so ask for no more.
        const es = new EventSource(`/api/services/${serviceName}/logs/stream?tail=200`);

        es.onmessage = (event) => {
          const line = event.data;
          setLines((prev) => [...prev.slice(-199), line]);
          
          // Auto-scroll unless user scrolled up
          if (autoScrollRef.current) {
            setTimeout(() => {
              const logElement = document.querySelector('.live-training-logs');
              if (logElement) {
                logElement.scrollTop = logElement.scrollHeight;
              }
            }, 0);
          }
        };

        es.onerror = () => {
          es.close();
          setError('Log stream disconnected');
        };

        eventSourceRef.current = es;
      } catch (err) {
        setError(err.message);
      }
    };

    connectStream();

    return () => {
      if (eventSourceRef.current) {
        eventSourceRef.current.close();
      }
    };
  }, [serviceName]);

  return { lines, error, autoScrollRef };
}
