import React from 'react';

/**
 * Render the destructive-tool confirmation. The backend will not run the
 * action until the user accepts here; the deny path is the safe default.
 */
export function ConfirmDialog({ pending, onResolve }) {
  if (!pending) return null;
  return (
    <div className="j-confirm j-overlay" role="alertdialog">
      <h3>Confirm action</h3>
      <div>
        <strong>{pending.tool}</strong> — {pending.summary}
      </div>
      <pre>{JSON.stringify(pending.params || {}, null, 2)}</pre>
      <div className="j-actions">
        <button className="j-deny" onClick={() => onResolve(false)}>Deny</button>
        <button className="j-accept" onClick={() => onResolve(true)}>Authorize</button>
      </div>
    </div>
  );
}
