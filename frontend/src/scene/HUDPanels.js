import * as THREE from 'three';
import { CSS2DObject } from 'three/addons/renderers/CSS2DRenderer.js';

/**
 * HUDPanels — three CSS2DObjects pinned to world-space anchors:
 *
 *   left   — system stats (CPU, RAM, model, ollama health)
 *   right  — last 5 conversation turns
 *   top    — status indicator and active model
 *
 * The DOM is plain HTML so React/Three never have to fight over the same
 * subtree. We just mutate `innerHTML` here.
 */
export class HUDPanels {
  /**
   * @param {{ scene: THREE.Scene }} opts
   */
  constructor({ scene }) {
    this.scene = scene;

    this.left = this._mountPanel('hud-panel left', `
      <h4>System</h4>
      <div class="row"><span>Model</span><span class="v" data-k="model">—</span></div>
      <div class="row"><span>CPU</span><span class="v" data-k="cpu">—</span></div>
      <div class="row"><span>RAM</span><span class="v" data-k="ram">—</span></div>
      <div class="row"><span>Ollama</span><span class="v" data-k="ollama">—</span></div>
      <div class="row"><span>Uptime</span><span class="v" data-k="uptime">—</span></div>
    `);
    this.left.position.set(-3.6, 0.6, 0);

    this.right = this._mountPanel('hud-panel right', `
      <h4>Recent</h4>
      <ul data-k="turns"></ul>
    `);
    this.right.position.set(3.6, 0.6, 0);

    this.top = this._mountPanel('hud-panel top', `
      <h4 data-k="title">JARVIS — IDLE</h4>
      <div class="row"><span>Intent</span><span class="v" data-k="intent">—</span></div>
    `);
    this.top.position.set(0, 2.6, 0);

    [this.left, this.right, this.top].forEach((p) => scene.add(p));
  }

  _mountPanel(className, html) {
    const el = document.createElement('div');
    el.className = className;
    el.innerHTML = html;
    return new CSS2DObject(el);
  }

  /**
   * @param {object} status
   */
  setStatus(status) {
    if (!status) return;
    const set = (k, v) => {
      const el = this.left.element.querySelector(`[data-k="${k}"]`);
      if (el) el.textContent = v;
    };
    set('model', status.primary_model || '—');
    set('cpu', `${status.cpu_percent?.toFixed(1) ?? '—'}%`);
    set('ram', `${status.ram_percent?.toFixed(1) ?? '—'}%`);
    set('ollama', status.ollama_ready ? 'online' : 'offline');
    set('uptime', `${Math.round(status.uptime_s ?? 0)}s`);
  }

  /**
   * @param {{role: string, content: string}[]} turns
   */
  setTurns(turns) {
    const ul = this.right.element.querySelector('ul');
    if (!ul) return;
    ul.innerHTML = '';
    for (const t of turns.slice(-5)) {
      const li = document.createElement('li');
      li.className = t.role;
      li.textContent = `[${t.role.slice(0, 3).toUpperCase()}] ${t.content.slice(0, 80)}`;
      ul.appendChild(li);
    }
  }

  /**
   * @param {{ state: string, intent?: string, name?: string }} info
   */
  setHeader({ state, intent, name }) {
    const title = this.top.element.querySelector('[data-k="title"]');
    if (title) title.textContent = `${name || 'JARVIS'} — ${state.toUpperCase()}`;
    const intentEl = this.top.element.querySelector('[data-k="intent"]');
    if (intentEl && intent) intentEl.textContent = intent;
  }

  dispose() {
    [this.left, this.right, this.top].forEach((p) => {
      this.scene.remove(p);
      p.element.remove();
    });
  }
}
