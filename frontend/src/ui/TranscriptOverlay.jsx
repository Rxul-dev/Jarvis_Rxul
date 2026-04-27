import React, { useEffect, useRef } from 'react';

/**
 * Bottom-of-screen transcript with a text input fallback. Voice is the
 * primary modality, but a typed prompt always works as a backup.
 */
export function TranscriptOverlay({ turns, onSend, onMic, busy, recording = false }) {
  const inputRef = useRef(null);
  const listRef = useRef(null);

  useEffect(() => {
    if (listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [turns]);

  const submit = (e) => {
    e.preventDefault();
    const value = inputRef.current?.value?.trim();
    if (!value || busy) return;
    onSend(value);
    inputRef.current.value = '';
  };

  return (
    <div className="j-transcript j-overlay">
      <div ref={listRef} style={{ overflow: 'auto', maxHeight: '24vh' }}>
        {turns.map((t, i) => (
          <div key={i} className={`j-row ${t.role}`}>
            <span className="j-role">{t.role}</span>
            <span>{t.content}</span>
          </div>
        ))}
      </div>
      <form className="j-input" onSubmit={submit}>
        <button
          type="button"
          onClick={onMic}
          disabled={busy}
          title={recording ? 'Stop recording' : 'Start recording'}
        >
          {recording ? 'Rec' : 'Mic'}
        </button>
        <input
          ref={inputRef}
          type="text"
          placeholder={busy ? 'Thinking…' : 'Voice mode active — speak or type a directive…'}
          disabled={busy}
          autoFocus
          spellCheck={false}
        />
        <button type="submit" disabled={busy}>Send</button>
      </form>
    </div>
  );
}
