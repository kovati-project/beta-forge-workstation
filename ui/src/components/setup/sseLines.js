import { apiError } from '../../utils/apiErrors.js';

/**
 * Read an SSE response body and call onMessage for each "data: " line.
 * Buffers across chunks, so a line split between two reads is not lost.
 */
export async function readSSE(response, onMessage) {
  // a refusal before the stream starts carries the API's message and code
  if (!response.ok) throw await apiError(response, `HTTP ${response.status}`);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const { done, value } = await reader.read();
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
    const lines = buffer.split('\n');
    buffer = done ? '' : lines.pop();
    for (const line of lines) {
      if (line.startsWith('data: ')) onMessage(line.slice(6));
    }
    if (done) break;
  }
}
