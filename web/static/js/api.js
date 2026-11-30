// Client side of API.md: JSON requests with the write header, German errors, event stream.

export class ApiError extends Error {
  constructor(status, { code = 'internal', message = 'Unbekannter Fehler.', title = null, field = null, details = null } = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.title = title;
    this.field = field;
    this.details = details;
  }
}

const NETWORK_ERROR = { code: 'network', message: 'Keine Verbindung zu netzpi. Ist Tailscale an?' };

export async function request(method, path, body) {
  const headers = { Accept: 'application/json' };
  if (method !== 'GET' && method !== 'HEAD') headers['X-MakerSlice'] = '1';
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res;
  try {
    res = await fetch(path, {
      method, headers, credentials: 'same-origin', cache: 'no-store',
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, NETWORK_ERROR);
  }
  if (res.status === 204) return null;
  let data = null;
  try { data = await res.json(); } catch { /* not JSON */ }
  if (!res.ok) throw new ApiError(res.status, data?.error ?? { code: 'internal', message: `Fehler ${res.status}` });
  return data;
}

export const get = (path) => request('GET', path);
export const post = (path, body = {}) => request('POST', path, body);
export const put = (path, body) => request('PUT', path, body);
export const patch = (path, body) => request('PATCH', path, body);
export const del = (path) => request('DELETE', path);

// Server-sent events (API.md 10). handlers: { hello, state, printers, upload, log, logCleared, open, error } and the
// 0.2 events library, import, sliceJob, share, funnel, preview.
export const EVENT_NAMES = ['hello', 'state', 'printers', 'upload', 'log', 'logCleared', 'library', 'import', 'sliceJob', 'share', 'funnel', 'preview'];
export function connectEvents(handlers) {
  const es = new EventSource('/api/events');
  for (const name of EVENT_NAMES) {
    es.addEventListener(name, (e) => {
      try { handlers[name]?.(JSON.parse(e.data)); } catch (err) { console.error(name, err); }
    });
  }
  es.onopen = () => handlers.open?.();
  es.onerror = () => handlers.error?.();
  return es;
}
