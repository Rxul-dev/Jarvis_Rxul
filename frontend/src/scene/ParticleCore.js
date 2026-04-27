import * as THREE from 'three';

/**
 * ParticleCore — the glowing icosahedron + ambient particle field at the
 * centre of the HUD. Pulsates with audio amplitude and shifts hue to
 * indicate the assistant's high-level state.
 *
 * State -> base color:
 *   idle      -> arc-reactor blue
 *   listening -> electric cyan
 *   thinking  -> amber
 *   speaking  -> emerald
 *   error     -> red
 */
export class ParticleCore {
  /**
   * @param {{ scene: THREE.Scene, particleCount?: number }} opts
   */
  constructor({ scene, particleCount = 2000 }) {
    this.scene = scene;
    this.amplitude = 0;
    this.target = new THREE.Color(0x64d7ff);
    this.current = this.target.clone();

    this.coreUniforms = {
      uTime: { value: 0 },
      uAmp: { value: 0 },
      uColorA: { value: this.current.clone() },
      uColorB: { value: new THREE.Color(0xff8a3d) },
    };

    const geom = new THREE.IcosahedronGeometry(0.92, 5);
    const mat = new THREE.ShaderMaterial({
      uniforms: this.coreUniforms,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      vertexShader: /* glsl */ `
        uniform float uTime;
        uniform float uAmp;
        varying vec3 vNormal;
        varying float vDispl;

        // 3D simplex-ish noise (cheap, good enough for a wobble).
        vec3 mod289(vec3 x){return x - floor(x*(1.0/289.0))*289.0;}
        vec4 mod289(vec4 x){return x - floor(x*(1.0/289.0))*289.0;}
        vec4 permute(vec4 x){return mod289(((x*34.0)+1.0)*x);}
        float snoise(vec3 v){
          const vec2 C = vec2(1.0/6.0, 1.0/3.0);
          const vec4 D = vec4(0.0, 0.5, 1.0, 2.0);
          vec3 i = floor(v + dot(v, C.yyy));
          vec3 x0 = v - i + dot(i, C.xxx);
          vec3 g = step(x0.yzx, x0.xyz);
          vec3 l = 1.0 - g;
          vec3 i1 = min(g.xyz, l.zxy);
          vec3 i2 = max(g.xyz, l.zxy);
          vec3 x1 = x0 - i1 + C.xxx;
          vec3 x2 = x0 - i2 + C.yyy;
          vec3 x3 = x0 - D.yyy;
          i = mod289(i);
          vec4 p = permute(permute(permute(
                       i.z + vec4(0.0, i1.z, i2.z, 1.0))
                     + i.y + vec4(0.0, i1.y, i2.y, 1.0))
                     + i.x + vec4(0.0, i1.x, i2.x, 1.0));
          float n_ = 1.0/7.0;
          vec3 ns = n_ * D.wyz - D.xzx;
          vec4 j = p - 49.0 * floor(p * ns.z * ns.z);
          vec4 x_ = floor(j * ns.z);
          vec4 y_ = floor(j - 7.0 * x_);
          vec4 x = x_ * ns.x + ns.yyyy;
          vec4 y = y_ * ns.x + ns.yyyy;
          vec4 h = 1.0 - abs(x) - abs(y);
          vec4 b0 = vec4(x.xy, y.xy);
          vec4 b1 = vec4(x.zw, y.zw);
          vec4 s0 = floor(b0)*2.0 + 1.0;
          vec4 s1 = floor(b1)*2.0 + 1.0;
          vec4 sh = -step(h, vec4(0.0));
          vec4 a0 = b0.xzyw + s0.xzyw*sh.xxyy;
          vec4 a1 = b1.xzyw + s1.xzyw*sh.zzww;
          vec3 g0 = vec3(a0.xy, h.x);
          vec3 g1 = vec3(a0.zw, h.y);
          vec3 g2 = vec3(a1.xy, h.z);
          vec3 g3 = vec3(a1.zw, h.w);
          vec4 norm = inversesqrt(vec4(dot(g0,g0), dot(g1,g1), dot(g2,g2), dot(g3,g3)));
          g0 *= norm.x; g1 *= norm.y; g2 *= norm.z; g3 *= norm.w;
          vec4 m = max(0.6 - vec4(dot(x0,x0), dot(x1,x1), dot(x2,x2), dot(x3,x3)), 0.0);
          m = m*m;
          return 42.0 * dot(m*m, vec4(dot(g0,x0), dot(g1,x1), dot(g2,x2), dot(g3,x3)));
        }

        void main() {
          vNormal = normalize(normal);
          float n = snoise(normal * 1.7 + uTime * 0.6);
          float pulse = 0.05 * sin(uTime * 2.0) + uAmp * 0.45;
          float disp = 0.18 * n + pulse;
          vDispl = disp;
          vec3 displaced = position + normal * disp;
          gl_Position = projectionMatrix * modelViewMatrix * vec4(displaced, 1.0);
        }
      `,
      fragmentShader: /* glsl */ `
        uniform vec3 uColorA;
        uniform vec3 uColorB;
        uniform float uAmp;
        varying vec3 vNormal;
        varying float vDispl;
        void main() {
          float fresnel = pow(1.0 - abs(dot(normalize(vNormal), vec3(0.0, 0.0, 1.0))), 2.0);
          vec3 color = mix(uColorA, uColorB, clamp(vDispl * 2.0 + uAmp, 0.0, 1.0));
          float alpha = 0.55 + fresnel * 0.6;
          gl_FragColor = vec4(color * (1.0 + fresnel * 1.4), alpha);
        }
      `,
    });

    this.mesh = new THREE.Mesh(geom, mat);
    scene.add(this.mesh);

    // Subtle wireframe shell for that schematic feel.
    const wire = new THREE.Mesh(
      new THREE.IcosahedronGeometry(1.12, 1),
      new THREE.MeshBasicMaterial({
        color: 0xff8a3d,
        wireframe: true,
        transparent: true,
        opacity: 0.13,
      }),
    );
    this.wire = wire;
    scene.add(wire);

    // Heart silhouette in the reactor center (visual only).
    const heartShape = new THREE.Shape();
    heartShape.moveTo(0, -0.22);
    heartShape.bezierCurveTo(-0.52, -0.64, -1.02, -0.02, 0, 0.72);
    heartShape.bezierCurveTo(1.02, -0.02, 0.52, -0.64, 0, -0.22);
    const heartGeom = new THREE.ShapeGeometry(heartShape, 42);
    const heartMat = new THREE.MeshBasicMaterial({
      color: 0xff7b39,
      transparent: true,
      opacity: 0.20,
      side: THREE.DoubleSide,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    this.heart = new THREE.Mesh(heartGeom, heartMat);
    this.heart.scale.setScalar(0.95);
    this.heart.position.z = 0.08;
    scene.add(this.heart);

    this.particles = this._buildParticleField(particleCount);
    scene.add(this.particles);
  }

  _buildParticleField(count) {
    const positions = new Float32Array(count * 3);
    const drift = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      // Distribute on a thick spherical shell around the core.
      const r = 2.5 + Math.random() * 5.5;
      const theta = Math.random() * Math.PI * 2;
      const phi = Math.acos(2 * Math.random() - 1);
      positions[i * 3 + 0] = r * Math.sin(phi) * Math.cos(theta);
      positions[i * 3 + 1] = r * Math.sin(phi) * Math.sin(theta);
      positions[i * 3 + 2] = r * Math.cos(phi);
      drift[i * 3 + 0] = (Math.random() - 0.5) * 0.05;
      drift[i * 3 + 1] = (Math.random() - 0.5) * 0.05;
      drift[i * 3 + 2] = (Math.random() - 0.5) * 0.05;
    }
    const geom = new THREE.BufferGeometry();
    geom.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    geom.setAttribute('drift', new THREE.BufferAttribute(drift, 3));
    const mat = new THREE.PointsMaterial({
      size: 0.025,
      color: 0x64d7ff,
      transparent: true,
      opacity: 0.48,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      sizeAttenuation: true,
    });
    return new THREE.Points(geom, mat);
  }

  /**
   * @param {number} amp 0..1 mic amplitude
   */
  setAmplitude(amp) {
    this.amplitude = THREE.MathUtils.clamp(amp, 0, 1);
  }

  /**
   * @param {'idle'|'listening'|'thinking'|'speaking'|'error'} state
   */
  setState(state) {
    const palette = {
      idle: 0x64d7ff,
      listening: 0x87f2ff,
      thinking: 0xff8a3d,
      speaking: 0xffb067,
      error: 0xff3b3b,
    };
    this.target.setHex(palette[state] ?? palette.idle);
  }

  /**
   * @param {number} dt seconds since last frame
   * @param {number} t  total elapsed seconds
   */
  update(dt, t) {
    this.coreUniforms.uTime.value = t;
    // smooth amplitude follower
    const smoothed = THREE.MathUtils.damp(
      this.coreUniforms.uAmp.value,
      this.amplitude,
      6.0,
      dt,
    );
    this.coreUniforms.uAmp.value = smoothed;

    // hue lerp
    this.current.lerp(this.target, Math.min(1, dt * 2.5));
    this.coreUniforms.uColorA.value.copy(this.current);

    this.mesh.rotation.y += dt * 0.25;
    this.mesh.rotation.x += dt * 0.12;
    this.wire.rotation.y -= dt * 0.18;
    this.heart.rotation.z += dt * 0.04;
    const heartPulse = 0.88 + this.coreUniforms.uAmp.value * 0.32 + Math.sin(t * 1.8) * 0.02;
    this.heart.scale.setScalar(heartPulse);

    // Drift the particle field; scatter outward on loud input.
    const positions = this.particles.geometry.attributes.position;
    const drift = this.particles.geometry.attributes.drift;
    const scatter = this.amplitude > 0.65 ? this.amplitude : 0;
    for (let i = 0; i < positions.count; i++) {
      positions.array[i * 3] += drift.array[i * 3] * dt + (positions.array[i * 3] * scatter * dt * 0.6);
      positions.array[i * 3 + 1] += drift.array[i * 3 + 1] * dt + (positions.array[i * 3 + 1] * scatter * dt * 0.6);
      positions.array[i * 3 + 2] += drift.array[i * 3 + 2] * dt + (positions.array[i * 3 + 2] * scatter * dt * 0.6);
      // Soft wrap to keep the cloud bounded.
      const r2 =
        positions.array[i * 3] ** 2 +
        positions.array[i * 3 + 1] ** 2 +
        positions.array[i * 3 + 2] ** 2;
      if (r2 > 90) {
        positions.array[i * 3] *= 0.5;
        positions.array[i * 3 + 1] *= 0.5;
        positions.array[i * 3 + 2] *= 0.5;
      }
    }
    positions.needsUpdate = true;
  }

  dispose() {
    this.mesh.geometry.dispose();
    this.mesh.material.dispose();
    this.wire.geometry.dispose();
    this.wire.material.dispose();
    this.heart.geometry.dispose();
    this.heart.material.dispose();
    this.particles.geometry.dispose();
    this.particles.material.dispose();
  }
}
