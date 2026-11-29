// Turn a failed fetch Response into the message the API gave (FastAPI's `detail`:
// a string, or an object such as the admin status 503's {authentik, message}).
export async function errorDetail(response, fallback) {
  try {
    const body = await response.json();
    const d = body.detail;
    if (typeof d === 'string') return d;
    if (d && typeof d === 'object') return d.message || JSON.stringify(d);
  } catch {
    // body was not JSON
  }
  return fallback;
}
