/**
 * Tiny event-emitter client for the Jarvis FastAPI backend.
 *
 * Responsibilities:
 *  - REST helpers (status, tools, memory, voice).
 *  - SSE streaming for /chat (delta -> done events).
 *  - Single shared websocket for /ws/events (bidirectional).
 *
 * The bearer token is stored in `localStorage` only after the user pastes
 * it from `~/Library/Application Support/Jarvis/token.txt`. We never embed
 * secrets in source.
 */

const TOKEN_KEY = 'jarvis.authToken';

class Emitter {
  constructor() {
    this.handlers = new Map();
  }
  on(event, fn) {
    if (!this.handlers.has(event)) this.handlers.set(event, new Set());
    this.handlers.get(event).add(fn);
    return () => this.handlers.get(event)?.delete(fn);
  }
  emit(event, payload) {
    this.handlers.get(event)?.forEach((fn) => {
      try {
        fn(payload);
      } catch (err) {
        // Never let a misbehaving listener crash the bus.
        console.error('[jarvis] listener error', err);
      }
    });
  }
}

export class JarvisClient extends Emitter {
  constructor({ baseUrl, token } = {}) {
    super();
    this.baseUrl = baseUrl || 'http://127.0.0.1:8000';
    this.token = token || localStorage.getItem(TOKEN_KEY) || '';
    this.ws = null;
    this._wsRetry = 0;
  }

  setToken(t) {
    this.token = t || '';
    if (t) localStorage.setItem(TOKEN_KEY, t);
    else localStorage.removeItem(TOKEN_KEY);
  }

  authHeaders(extra = {}) {
    return this.token
      ? { Authorization: `Bearer ${this.token}`, ...extra }
      : { ...extra };
  }

  // -------------------------- REST --------------------------

  async status() {
    const r = await fetch(`${this.baseUrl}/status`, { headers: this.authHeaders() });
    if (!r.ok) throw new Error(`status: HTTP ${r.status}`);
    return r.json();
  }

  async listTools() {
    const r = await fetch(`${this.baseUrl}/tools`, { headers: this.authHeaders() });
    if (!r.ok) throw new Error(`tools: HTTP ${r.status}`);
    return r.json();
  }

  async runTool(name, params) {
    const r = await fetch(`${this.baseUrl}/tools/${encodeURIComponent(name)}`, {
      method: 'POST',
      headers: this.authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(params || {}),
    });
    if (!r.ok) throw new Error(await r.text());
    return r.json();
  }

  async transcribe(blob) {
    const fd = new FormData();
    fd.append('file', blob, 'mic.wav');
    const r = await fetch(`${this.baseUrl}/voice/transcribe`, {
      method: 'POST',
      headers: this.authHeaders(),
      body: fd,
    });
    if (!r.ok) throw new Error(`transcribe: HTTP ${r.status}`);
    return r.json();
  }

  async speak(text) {
    const r = await fetch(`${this.baseUrl}/voice/speak`, {
      method: 'POST',
      headers: this.authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ text }),
    });
    if (!r.ok) throw new Error(`speak: HTTP ${r.status}`);
    return r.blob();
  }

  async memorySearch(q, k = 5) {
    const url = new URL(`${this.baseUrl}/memory/search`);
    url.searchParams.set('q', q);
    url.searchParams.set('k', String(k));
    const r = await fetch(url, { headers: this.authHeaders() });
    if (!r.ok) throw new Error(`memorySearch: HTTP ${r.status}`);
    return r.json();
  }

  async memorySave(text, metadata = {}) {
    const r = await fetch(`${this.baseUrl}/memory/save`, {
      method: 'POST',
      headers: this.authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ text, metadata }),
    });
    if (!r.ok) throw new Error(`memorySave: HTTP ${r.status}`);
    return r.json();
  }

  // -------------------------- SSE chat --------------------------

  /**
   * Stream a chat response. Returns an async generator that yields
   * { delta?, done?, error?, model? } objects until the stream ends.
   */
  async *chatStream(payload, { signal } = {}) {
    const r = await fetch(`${this.baseUrl}/chat`, {
      method: 'POST',
      headers: this.authHeaders({
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
      }),
      body: JSON.stringify(payload),
      signal,
    });
    if (!r.ok) throw new Error(`chat: HTTP ${r.status}`);
    if (!r.body) throw new Error('chat: no stream body');

    const reader = r.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buf = '';
    while (true) {
      const { value, done } = await reader.read();
      if (done) return;
      buf += decoder.decode(value, { stream: true });
      // Starlette may frame SSE blocks with "\r\n\r\n" while some browsers
      // expose chunks with "\n\n". Accept both separators.
      let match;
      while ((match = /(?:\r?\n){2}/m.exec(buf)) !== null) {
        const idx = match.index;
        const raw = buf.slice(0, idx);
        buf = buf.slice(idx + match[0].length);
        const evt = parseSSE(raw);
        if (!evt) continue;
        try {
          yield JSON.parse(evt.data);
        } catch {
          // ignore malformed events; the server only emits JSON
        }
        if (evt.event === 'done') return;
      }
    }
  }

  // -------------------------- WebSocket --------------------------

  connectEvents() {
    if (this.ws) return;
    const wsUrl = new URL(this.baseUrl.replace(/^http/, 'ws') + '/ws/events');
    if (this.token) wsUrl.searchParams.set('token', this.token);
    const ws = new WebSocket(wsUrl);
    this.ws = ws;
    ws.onopen = () => {
      this._wsRetry = 0;
      this.emit('open');
    };
    ws.onmessage = (msg) => {
      try {
        const data = JSON.parse(msg.data);
        this.emit('event', data);
        if (data?.type) this.emit(`event:${data.type}`, data);
      } catch {
        // ignore non-JSON pings
      }
    };
    ws.onclose = () => {
      this.ws = null;
      this.emit('close');
      const delay = Math.min(15000, 500 * 2 ** this._wsRetry++);
      setTimeout(() => this.connectEvents(), delay);
    };
    ws.onerror = (e) => this.emit('error', e);
  }

  sendEvent(payload) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload));
    }
  }

  confirm(requestId, accepted) {
    this.sendEvent({ type: 'confirm_response', request_id: requestId, accepted });
  }
}

function parseSSE(block) {
  let event = 'message';
  const dataLines = [];
  for (const raw of block.split(/\r?\n/)) {
    const line = raw.trimEnd();
    if (line.startsWith('event:')) event = line.slice(6).trim();
    else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
  }
  const data = dataLines.join('\n');
  if (!data) return null;
  return { event, data };
}

let singleton = null;

export async function getJarvisClient() {
  if (singleton) return singleton;
  let baseUrl = 'http://127.0.0.1:8000';
  if (window.jarvis?.getBackendBase) {
    try {
      baseUrl = await window.jarvis.getBackendBase();
    } catch {
      // fall back to default
    }
  }
  singleton = new JarvisClient({ baseUrl });
  return singleton;
}
