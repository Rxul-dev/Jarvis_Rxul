import React from 'react';

/**
 * Small fixed-position status pill that mirrors the Three.js header but
 * remains readable when the camera moves.
 */
export function StatusBar({ state, name, model, ollamaReady }) {
  const cls = `j-statusbar j-overlay state-${state}`;
  return (
    <div className={cls} role="status" aria-live="polite">
      <span className="j-dot" aria-hidden="true" />
      <span>{name || 'JARVIS'}</span>
      <span>·</span>
      <span>{state}</span>
      <span>·</span>
      <span>{model || '—'}</span>
      <span>·</span>
      <span>{ollamaReady ? 'ollama online' : 'ollama offline'}</span>
    </div>
  );
}
