// Read a text/event-stream fetch Response to its end and return its `data:`
// lines, in order. `onLine` (optional) is called for each line as it arrives, with
// the name its event carries (`event:`), undefined for an unnamed one.
export async function readSSE(response, onLine) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  const lines = [];
  let buffer = '';

  const take = (event) => {
    let name;
    for (const l of event.split('\n')) {
      if (l.startsWith('event:')) name = l.slice(6).trim();
      if (!l.startsWith('data:')) continue;
      const text = l.slice(5).replace(/^ /, '');
      lines.push(text);
      if (onLine) onLine(text, name);
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const events = buffer.split('\n\n');
    buffer = events.pop();
    events.forEach(take);
  }
  if (buffer.trim()) take(buffer);
  return lines;
}
