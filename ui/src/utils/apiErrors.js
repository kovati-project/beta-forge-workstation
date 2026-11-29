// Readable text for a FastAPI `detail`: a string as is; a validation error array of
// {loc, msg} as "field: message" joined with "; "; an object by its `message`, else
// as JSON. null when there is no detail.
export function formatDetail(d) {
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) {
    return d.map((item) => {
      if (typeof item === 'string') return item;
      if (item && typeof item === 'object' && item.msg) {
        const where = Array.isArray(item.loc)
          ? item.loc.filter((p) => p !== 'body' && p !== 'query').join('.')
          : '';
        return where ? `${where}: ${item.msg}` : item.msg;
      }
      return JSON.stringify(item);
    }).join('; ');
  }
  if (d && typeof d === 'object') return d.message || JSON.stringify(d);
  return null;
}

// Turn a failed fetch Response into the message the API gave (FastAPI's `detail`:
// a string, a validation error array, or an object such as the admin status 503's
// {authentik, message}).
export async function errorDetail(response, fallback) {
  try {
    const body = await response.json();
    const text = formatDetail(body.detail);
    if (text) return text;
  } catch {
    // body was not JSON
  }
  return fallback;
}
