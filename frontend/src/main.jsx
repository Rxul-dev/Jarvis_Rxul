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
  const activeAudioRef = useRef(null);
  const activeAudioUrlRef = useRef(null);
  const micStreamRef = useRef(null);
  const recordStopTimerRef = useRef(null);
  const manualStopRef = useRef(false);
  const autoListenTimerRef = useRef(null);
  const voiceOnlyModeRef = useRef(true);

  const [status, setStatus] = useState({});
  const [state, setState] = useState('idle');
  const [busy, setBusy] = useState(false);
  const [turns, setTurns] = useState([]);
  const [pendingConfirm, setPendingConfirm] = useState(null);
  const [tokenPrompt, setTokenPrompt] = useState(false);
  const [recording, setRecording] = useState(false);
  const mediaRecorderRef = useRef(null);
  const mediaChunksRef = useRef([]);
  const busyRef = useRef(false);
  const recordingRef = useRef(false);

  const sessionId = useMemo(() => 'desktop-' + Math.random().toString(36).slice(2, 8), []);

  useEffect(() => {
    busyRef.current = busy;
  }, [busy]);
  useEffect(() => {
    recordingRef.current = recording;
  }, [recording]);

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

  const stopCurrentTTS = () => {
    if (activeAudioRef.current) {
      try {
        activeAudioRef.current.pause();
        activeAudioRef.current.currentTime = 0;
      } catch {
        // no-op
      }
      activeAudioRef.current = null;
    }
    if (activeAudioUrlRef.current) {
      URL.revokeObjectURL(activeAudioUrlRef.current);
      activeAudioUrlRef.current = null;
    }
  };

  const scheduleAutoListen = (delayMs = 700) => {
    if (!voiceOnlyModeRef.current) return;
    if (autoListenTimerRef.current) clearTimeout(autoListenTimerRef.current);
    autoListenTimerRef.current = setTimeout(() => {
      if (!busyRef.current && !recordingRef.current) handleMic();
    }, delayMs);
  };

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
          case 'status_update':
            setStatus(evt.payload || {});
            hudRef.current?.setStatus(evt.payload || {});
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

      // Voice-first mode: start listening automatically so the user can use
      // the assistant hands-free without typing.
      scheduleAutoListen(900);

    })();
    return () => {
      alive = false;
      abortRef.current?.abort();
      if (activeAudioRef.current) {
        try {
          activeAudioRef.current.pause();
        } catch {
          // no-op
        }
        activeAudioRef.current = null;
      }
      if (activeAudioUrlRef.current) {
        URL.revokeObjectURL(activeAudioUrlRef.current);
        activeAudioUrlRef.current = null;
      }
      if (recordStopTimerRef.current) clearTimeout(recordStopTimerRef.current);
      if (autoListenTimerRef.current) clearTimeout(autoListenTimerRef.current);
      if (micStreamRef.current) {
        micStreamRef.current.getTracks().forEach((t) => t.stop());
        micStreamRef.current = null;
      }
    };
  }, []);

  // ----- Send a chat directive -----
  const handleSend = async (text) => {
    const client = clientRef.current;
    if (!client) return;
    // Never overlap two TTS playbacks.
    stopCurrentTTS();
    setBusy(true);
    setState('thinking');
    hudRef.current?.setState('thinking');

    setTurns((prev) => [...prev, { role: 'user', content: text }]);
    hudRef.current?.pushTurn('user', text);

    let acc = '';
    let chunkCount = 0;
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
        chunkCount += 1;
        if (chunk.error) {
          console.error('[jarvis] chat stream error:', chunk.error);
          setTurns((prev) => {
            const next = prev.slice();
            next[next.length - 1] = {
              role: 'assistant',
              content: `(error: ${chunk.error})`,
            };
            return next;
          });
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
      // If the entire stream produced nothing, surface it loud and clear
      // instead of leaving an empty assistant bubble that looks like the
      // app froze.
      if (!acc.trim()) {
        const msg =
          '(no response — the local model returned 0 tokens. ' +
          'Run `ollama list` and `ollama run <model>` to verify it works.)';
        console.warn('[jarvis] empty stream:', { chunkCount });
        setTurns((prev) => {
          const next = prev.slice();
          next[next.length - 1] = { role: 'assistant', content: msg };
          return next;
        });
      }
      hudRef.current?.finalizeAssistantTurn();
      // Speak the response (best-effort).
      if (acc) {
        try {
          const blob = await client.speak(acc.slice(0, 800));
          const url = URL.createObjectURL(blob);
          const el = activeAudioRef.current || new Audio();
          activeAudioRef.current = el;
          if (activeAudioUrlRef.current) URL.revokeObjectURL(activeAudioUrlRef.current);
          activeAudioUrlRef.current = url;
          el.src = url;
          await el.play().catch(() => {});
          await new Promise((resolve) => {
            const done = () => resolve();
            el.onended = done;
            el.onerror = done;
          });
        } catch {
          // TTS is optional; ignore failures
        } finally {
          stopCurrentTTS();
        }
      }
      setState('idle');
      hudRef.current?.setState('idle');
      scheduleAutoListen();
    } catch (err) {
      console.error('[jarvis] chat failed:', err);
      // Put the error message in the transcript so the user can see WHAT
      // broke — staring at an empty bubble doesn't tell them whether it's
      // their token, a network issue, or a model crash.
      const detail = err?.message || String(err);
      setTurns((prev) => {
        const next = prev.slice();
        next[next.length - 1] = {
          role: 'assistant',
          content: `(chat failed: ${detail})`,
        };
        return next;
      });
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

  const handleMic = async () => {
    const client = clientRef.current;
    if (!client || busyRef.current) return;
    if (recording && mediaRecorderRef.current) {
      manualStopRef.current = true;
      mediaRecorderRef.current.stop();
      return;
    }
    try {
      const stream =
        micStreamRef.current ||
        await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
        });
      micStreamRef.current = stream;
      mediaChunksRef.current = [];
      const mr = new MediaRecorder(stream);
      mediaRecorderRef.current = mr;
      mr.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) mediaChunksRef.current.push(e.data);
      };
      mr.onstop = async () => {
        try {
          if (recordStopTimerRef.current) clearTimeout(recordStopTimerRef.current);
          const blob = new Blob(mediaChunksRef.current, { type: 'audio/webm' });
          if (blob.size < 2048) return;
          setState('listening');
          hudRef.current?.setState('listening');
          const tr = await client.transcribe(blob);
          const text = tr?.text?.trim();
          if (text && text.length >= 2) {
            await handleSend(text);
          } else if (!manualStopRef.current) {
            scheduleAutoListen(450);
          }
        } catch (err) {
          console.error('[jarvis] mic transcribe failed:', err);
          if (!manualStopRef.current) scheduleAutoListen(900);
        } finally {
          manualStopRef.current = false;
          setRecording(false);
          if (state !== 'error') {
            setState('idle');
            hudRef.current?.setState('idle');
          }
        }
      };
      mr.start();
      // Hands-free chunk size: stop capture automatically to process turns.
      recordStopTimerRef.current = setTimeout(() => {
        if (mr.state === 'recording') mr.stop();
      }, 7000);
      setRecording(true);
      setState('listening');
      hudRef.current?.setState('listening');
    } catch (err) {
      console.error('[jarvis] mic access denied:', err);
      setState('error');
      hudRef.current?.setState('error');
    }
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
      <TranscriptOverlay
        turns={turns}
        onSend={handleSend}
        onMic={handleMic}
        busy={busy}
        recording={recording}
      />
      <ConfirmDialog pending={pendingConfirm} onResolve={onResolveConfirm} />
    </>
  );
}

createRoot(document.getElementById('react-root')).render(<App />);
