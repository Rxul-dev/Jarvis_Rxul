import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { FilmPass } from 'three/addons/postprocessing/FilmPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { CSS2DRenderer } from 'three/addons/renderers/CSS2DRenderer.js';

import { ParticleCore } from './ParticleCore.js';
import { OrbitalRings } from './OrbitalRings.js';
import { AudioVisualizer } from './AudioVisualizer.js';
import { HUDPanels } from './HUDPanels.js';

/**
 * JarvisHUD — the top-level Three.js scene.
 *
 * Responsibilities:
 *   * Boot the WebGL + CSS2D renderers and the post-processing chain.
 *   * Drive the per-frame update of every sub-component.
 *   * Translate high-level assistant states into visual signals.
 *
 * Public API:
 *   - mount(canvas, css2dHost): start rendering into the provided elements.
 *   - setState(state): one of idle|listening|thinking|speaking|error.
 *   - setStatus(status): JSON from /status endpoint.
 *   - pushTurn(role, content): append to the right-hand panel.
 *   - attachMicrophone(): request mic permission and feed the analyser.
 *   - dispose(): clean up.
 */
export class JarvisHUD {
  constructor() {
    this.state = 'idle';
    this._turns = [];
    this._mounted = false;
    this._raf = null;
    this._lastT = 0;
  }

  mount(canvas, css2dHost) {
    if (this._mounted) return;
    this._mounted = true;

    const scene = new THREE.Scene();
    scene.background = null;
    scene.fog = new THREE.FogExp2(0x070707, 0.05);

    const camera = new THREE.PerspectiveCamera(
      55,
      window.innerWidth / window.innerHeight,
      0.1,
      100,
    );
    camera.position.set(0, 0.4, 6.2);

    const renderer = new THREE.WebGLRenderer({
      canvas,
      antialias: true,
      alpha: true,
      powerPreference: 'high-performance',
    });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(window.innerWidth, window.innerHeight);
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 0.96;

    const css2d = new CSS2DRenderer({ element: css2dHost });
    css2d.setSize(window.innerWidth, window.innerHeight);

    // Subtle ambient + key fill so panels are readable.
    scene.add(new THREE.AmbientLight(0x22180f, 0.52));
    const key = new THREE.DirectionalLight(0xffb067, 0.33);
    key.position.set(4, 6, 5);
    scene.add(key);

    // Hex grid floor — deeply faded for that schematic vibe.
    scene.add(this._makeHexFloor());

    this.scene = scene;
    this.camera = camera;
    this.renderer = renderer;
    this.css2d = css2d;

    this.core = new ParticleCore({ scene });
    this.rings = new OrbitalRings({ scene });
    this.audio = new AudioVisualizer({ scene });
    this.panels = new HUDPanels({ scene });

    // Post-FX chain: render -> bloom -> film grain -> output.
    const composer = new EffectComposer(renderer);
    composer.setSize(window.innerWidth, window.innerHeight);
    composer.addPass(new RenderPass(scene, camera));
    composer.addPass(
      new UnrealBloomPass(
        new THREE.Vector2(window.innerWidth, window.innerHeight),
        0.64, // strength
        0.72, // radius
        0.24, // threshold
      ),
    );
    composer.addPass(new FilmPass(0.1, false));
    composer.addPass(new OutputPass());
    this.composer = composer;

    window.addEventListener('resize', this._onResize);

    this.panels.setHeader({ state: 'IDLE', intent: '—', name: 'JARVIS' });

    this._lastT = performance.now() / 1000;
    this._loop();
  }

  _makeHexFloor() {
    const size = 30;
    const grid = new THREE.GridHelper(size, 60, 0x00d4ff, 0x002233);
    grid.position.y = -3;
    grid.material.transparent = true;
    grid.material.opacity = 0.18;
    return grid;
  }

  _onResize = () => {
    if (!this.renderer) return;
    this.camera.aspect = window.innerWidth / window.innerHeight;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(window.innerWidth, window.innerHeight);
    this.composer.setSize(window.innerWidth, window.innerHeight);
    this.css2d.setSize(window.innerWidth, window.innerHeight);
  };

  _loop = () => {
    const now = performance.now() / 1000;
    const dt = Math.min(0.05, now - this._lastT);
    this._lastT = now;

    this.audio.update(dt);
    this.core.setAmplitude(this.audio.currentAmplitude);
    this.core.update(dt, now);
    this.rings.update(dt, now);

    // Slow camera lull — feels alive without being distracting.
    const t = now * 0.15;
    this.camera.position.x = Math.sin(t) * 0.5;
    this.camera.position.y = 0.4 + Math.sin(t * 0.7) * 0.1;
    this.camera.lookAt(0, 0, 0);

    this.composer.render();
    this.css2d.render(this.scene, this.camera);
    this._raf = requestAnimationFrame(this._loop);
  };

  /** @param {'idle'|'listening'|'thinking'|'speaking'|'error'} state */
  setState(state, extra = {}) {
    this.state = state;
    this.core.setState(state);
    this.panels.setHeader({
      state,
      name: extra.name,
      intent: extra.intent,
    });
  }

  setStatus(status) {
    this.panels.setStatus(status);
  }

  pushTurn(role, content) {
    this._turns.push({ role, content });
    if (this._turns.length > 25) this._turns.shift();
    this.panels.setTurns(this._turns);
  }

  appendAssistantDelta(delta) {
    const last = this._turns[this._turns.length - 1];
    if (last && last.role === 'assistant' && last.streaming) {
      last.content += delta;
    } else {
      this._turns.push({ role: 'assistant', content: delta, streaming: true });
    }
    this.panels.setTurns(this._turns);
  }

  finalizeAssistantTurn() {
    const last = this._turns[this._turns.length - 1];
    if (last && last.streaming) delete last.streaming;
  }

  async attachMicrophone() {
    return this.audio.attachMicrophone();
  }

  dispose() {
    if (!this._mounted) return;
    cancelAnimationFrame(this._raf);
    window.removeEventListener('resize', this._onResize);
    this.core.dispose();
    this.rings.dispose();
    this.audio.dispose();
    this.panels.dispose();
    this.renderer.dispose();
    this._mounted = false;
  }
}
