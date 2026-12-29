// Saving a service's logs as a file, for the service card and the log viewer.
import { errorDetail } from './apiErrors';
import { SCAN_TIMEOUT_MS, withReadLimit } from './readLimit';

// Fetches the last `lines` lines as the raw (redacted) ?download=1 text and hands
// them to the browser as <service>-<stamp>.log. The JSON lines are not used: they
// drop what a carriage return overwrote (#480). Throws, saving nothing, when the
// request fails, the answer is not text/plain (e.g. a sign-in page answering 200)
// or there are no lines.
// The limit covers the transfer of the whole file, which is slow over a slow link.
export async function downloadServiceLogs(serviceName, lines) {
  const text = await withReadLimit(async (signal) => {
    const response = await fetch(`/api/services/${encodeURIComponent(serviceName)}/logs?n=${lines}&download=1`, { signal });
    if (!response.ok) {
      throw new Error(await errorDetail(response, `HTTP ${response.status}`));
    }
    const type = response.headers.get('content-type') || '';
    if (!type.toLowerCase().startsWith('text/plain')) {
      throw new Error('The server did not return a text log');
    }
    return response.text();
  }, SCAN_TIMEOUT_MS);
  if (!text) throw new Error('No log lines returned');

  const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
  const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `${serviceName}-${stamp}.log`;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}
