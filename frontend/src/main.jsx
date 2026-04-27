import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';

import { JarvisHUD } from './scene/JarvisHUD.js';
import { getJarvisClient } from './api/jarvisClient.js';
import { StatusBar } from './ui/StatusBar.jsx';
import { TranscriptOverlay } from './ui/TranscriptOverlay.jsx';
import { ConfirmDialog } from './ui/ConfirmDialog.jsx';

/**
 * App — wires the React overlay layer to the Three.js HUD and the
 * FastAPI client. The HUD reflects every state transition so the user
 * can read the assistant's mood from across the room.
 */
function App() {
  const hudRef = useRef(null);
  const clientRef = useRef(null);
  const abortRef = useRef(null);

  const [status, setStatus] = useState({});
  const [state, setState] = useState('idle');
  const [busy, setBusy] = useState(false);
  const [turns, setTurns] = useState([]);
  const [pendingConfirm, setPendingConfirm] = useState(null);
  const [tokenPrompt, setTokenPrompt] = useState(false);

  const sessionId = useMemo(() => 'desktop-' + Math.random().toString(36).slice(2, 8), []);

  // ----- Mount Three.js HUD -----
  useEffect(() => {
    const hud = new JarvisHUD();
    hudRef.current = hud;
    const canvas = document.getElementById('hud-canvas');
    const css2d = document.getElementById('hud-css2d');
    hud.mount(canvas, css2d);
    hud.attachMicrophone().catch(() => {});
    return () => hud.dispose();
  }, []);

  // ----- Boot client + websocket -----
  useEffect(() => {
    let alive = true;
    (async () => {
      const client = await getJarvisClient();
      clientRef.current = client;
      if (!client.token) {
        setTokenPrompt(true);
        return;
      }
      try {
        const s = await client.status();
        if (!alive) return;
        setStatus(s);
        hudRef.current?.setStatus(s);
      } catch (err) {
        console.warn('[jarvis] status failed:', err);
        setTokenPrompt(true);
        return;
      }
      client.connectEvents();
      client.on('event', (evt) => {
        switch (evt.type) {
          case 'thinking':
            setState('thinking');
            hudRef.current?.setState('thinking', { intent: evt.payload?.intent });
            break;
          case 'speaking':
            setState('speaking');
            hudRef.current?.setState('speaking');
            break;
          case 'error':
            setState('error');
            hudRef.current?.setState('error');
            break;
          case 'idle':
            setState('idle');
            hudRef.current?.setState('idle');
            break;
          case 'confirm':
            setPendingConfirm(evt.payload);
            break;
          case 'tool':
            // Surface timer expirations etc. via the native dialog.
            if (evt.payload?.event === 'expired' && window.jarvis?.notify) {
              window.jarvis.notify('Timer', `${evt.payload.label} expired`);
            }
            break;
          default:
            break;
        }
      });

      const interval = setInterval(async () => {
        try {
          const s = await client.status();
          if (!alive) return;
          setStatus(s);
          hudRef.current?.setStatus(s);
        } catch {
          // no-op; the websocket will surface major errors
        }
      }, 5000);
      return () => clearInterval(interval);
    })();
    return () => {
      alive = false;
      abortRef.current?.abort();
    };
  }, []);

  // ----- Send a chat directive -----
  const handleSend = async (text) => {
    const client = clientRef.current;
    if (!client) return;
    setBusy(true);
    setState('thinking');
    hudRef.current?.setState('thinking');

    setTurns((prev) => [...prev, { role: 'user', content: text }]);
    hudRef.current?.pushTurn('user', text);

    let acc = '';
    setTurns((prev) => [...prev, { role: 'assistant', content: '' }]);
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    try {
      const stream = client.chatStream(
        {
          messages: [{ role: 'user', content: text }],
          session_id: sessionId,
          use_rag: true,
          use_tools: true,
        },
        { signal: ctrl.signal },
      );
      for await (const chunk of stream) {
        if (chunk.error) {
          setState('error');
          hudRef.current?.setState('error');
          break;
        }
        if (chunk.delta) {
          acc += chunk.delta;
          setTurns((prev) => {
            const next = prev.slice();
            next[next.length - 1] = { role: 'assistant', content: acc };
            return next;
          });
          hudRef.current?.appendAssistantDelta(chunk.delta);
        }
        if (chunk.done) break;
      }
      hudRef.current?.finalizeAssistantTurn();
      // Speak the response (best-effort).
      if (acc) {
        try {
          const blob = await client.speak(acc.slice(0, 800));
          const url = URL.createObjectURL(blob);
          const el = new Audio(url);
          el.onended = () => URL.revokeObjectURL(url);
          await el.play().catch(() => {});
        } catch {
          // TTS is optional; ignore failures
        }
      }
      setState('idle');
      hudRef.current?.setState('idle');
    } catch (err) {
      console.error('[jarvis] chat failed:', err);
      setState('error');
      hudRef.current?.setState('error');
    } finally {
      setBusy(false);
    }
  };

  const onResolveConfirm = (accepted) => {
    if (!pendingConfirm) return;
    clientRef.current?.confirm(pendingConfirm.request_id, accepted);
    setPendingConfirm(null);
  };

  // First-run token prompt overlay.
  if (tokenPrompt) {
    return (
      <div className="j-confirm j-overlay">
        <h3>Authorize this window</h3>
        <div style={{ fontSize: 12, lineHeight: 1.6 }}>
          Paste your Jarvis bearer token. Generate one with:
          <pre>python -m backend.scripts.print_token</pre>
        </div>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const v = e.currentTarget.token.value.trim();
            if (!v) return;
            clientRef.current?.setToken(v);
            setTokenPrompt(false);
            setTimeout(() => location.reload(), 80);
          }}
        >
          <input
            name="token"
            placeholder="bearer token"
            style={{
              width: '100%',
              padding: 8,
              background: 'rgba(0,0,0,0.6)',
              color: 'inherit',
              border: '1px solid currentColor',
              borderRadius: 8,
              font: 'inherit',
            }}
            autoFocus
          />
          <div className="j-actions">
            <button type="submit" className="j-accept">Save</button>
          </div>
        </form>
      </div>
    );
  }

  return (
    <>
      <StatusBar
        state={state}
        name={status.name}
        model={status.primary_model}
        ollamaReady={status.ollama_ready}
      />
      <TranscriptOverlay turns={turns} onSend={handleSend} busy={busy} />
      <ConfirmDialog pending={pendingConfirm} onResolve={onResolveConfirm} />
    </>
  );
}

createRoot(document.getElementById('react-root')).render(<App />);
