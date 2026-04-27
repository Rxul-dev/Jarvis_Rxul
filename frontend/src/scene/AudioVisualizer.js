import * as THREE from 'three';

/**
 * AudioVisualizer — radial bar chart that wraps the base of the core and
 * reacts to the microphone via a Web Audio AnalyserNode.
 */
export class AudioVisualizer {
  /**
   * @param {{ scene: THREE.Scene, bars?: number, radius?: number }} opts
   */
  constructor({ scene, bars = 96, radius = 2.6 }) {
    this.bars = bars;
    this.radius = radius;
    this.analyser = null;
    this.frequencyData = null;
    this._stream = null;
    this._audioCtx = null;

    const positions = new Float32Array(bars * 2 * 3);
    const colors = new Float32Array(bars * 2 * 3);
    for (let i = 0; i < bars; i++) {
      const a = (i / bars) * Math.PI * 2;
      const x = Math.cos(a) * radius;
      const z = Math.sin(a) * radius;
      positions[i * 6 + 0] = x;
      positions[i * 6 + 1] = -1.4;
      positions[i * 6 + 2] = z;
      positions[i * 6 + 3] = x;
      positions[i * 6 + 4] = -1.4;
      positions[i * 6 + 5] = z;
      const tint = i / bars;
      const c = new THREE.Color().setHSL(0.55 - tint * 0.1, 1.0, 0.55);
      colors[i * 6 + 0] = c.r;
      colors[i * 6 + 1] = c.g;
      colors[i * 6 + 2] = c.b;
      colors[i * 6 + 3] = c.r;
      colors[i * 6 + 4] = c.g;
      colors[i * 6 + 5] = c.b;
    }
    const geom = new THREE.BufferGeometry();
    geom.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    geom.setAttribute('color', new THREE.BufferAttribute(colors, 3));
    const mat = new THREE.LineBasicMaterial({
      vertexColors: true,
      transparent: true,
      opacity: 0.85,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    this.lines = new THREE.LineSegments(geom, mat);
    scene.add(this.lines);
    this.amplitude = 0;
  }

  /**
   * Acquire the microphone and start feeding the analyser.
   * Returns false if permission is denied.
   */
  async attachMicrophone() {
    if (this.analyser) return true;
    try {
      this._stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: false,
        },
      });
      this._audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const src = this._audioCtx.createMediaStreamSource(this._stream);
      const analyser = this._audioCtx.createAnalyser();
      analyser.fftSize = 1024;
      analyser.smoothingTimeConstant = 0.7;
      src.connect(analyser);
      this.analyser = analyser;
      this.frequencyData = new Uint8Array(analyser.frequencyBinCount);
      return true;
    } catch (err) {
      console.warn('[jarvis] microphone unavailable:', err?.message || err);
      this.analyser = null;
      return false;
    }
  }

  /**
   * Feed an HTMLAudioElement (e.g. TTS output) into the visualizer alongside
   * the mic so the speaking state pulses too.
   */
  attachAudioElement(element) {
    if (!this._audioCtx) {
      this._audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    }
    const src = this._audioCtx.createMediaElementSource(element);
    src.connect(this._audioCtx.destination);
    if (this.analyser) src.connect(this.analyser);
  }

  /** Returns last computed normalized amplitude in [0, 1]. */
  get currentAmplitude() {
    return this.amplitude;
  }

  /**
   * @param {number} dt
   */
  update(dt) {
    if (!this.analyser) return;
    this.analyser.getByteFrequencyData(this.frequencyData);
    const positions = this.lines.geometry.attributes.position;
    const usable = Math.min(this.bars, this.frequencyData.length);
    let sum = 0;
    for (let i = 0; i < usable; i++) {
      const v = this.frequencyData[i] / 255;
      sum += v;
      const a = (i / this.bars) * Math.PI * 2;
      const baseY = -1.4;
      const targetY = baseY + 0.08 + v * 1.6;
      const idx = i * 6 + 4; // y of segment-end vertex
      const cur = positions.array[idx];
      positions.array[idx] = cur + (targetY - cur) * Math.min(1, dt * 12);
      // Subtle outward wobble of the base x/z too.
      const r = this.radius + v * 0.12;
      positions.array[i * 6 + 0] = Math.cos(a) * r;
      positions.array[i * 6 + 2] = Math.sin(a) * r;
      positions.array[i * 6 + 3] = Math.cos(a) * r;
      positions.array[i * 6 + 5] = Math.sin(a) * r;
    }
    positions.needsUpdate = true;
    this.amplitude = sum / Math.max(1, usable);
  }

  dispose() {
    this.lines.geometry.dispose();
    this.lines.material.dispose();
    if (this._stream) this._stream.getTracks().forEach((t) => t.stop());
    if (this._audioCtx) this._audioCtx.close();
  }
}
