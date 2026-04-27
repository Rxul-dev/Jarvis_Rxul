import * as THREE from 'three';

/**
 * OrbitalRings — three TorusGeometry rings orbiting the energy core on
 * different axes, each carrying a PointLight that grazes the core.
 */
export class OrbitalRings {
  /**
   * @param {{ scene: THREE.Scene }} opts
   */
  constructor({ scene }) {
    this.group = new THREE.Group();
    scene.add(this.group);

    const ringMat = (color, opacity) =>
      new THREE.MeshBasicMaterial({
        color,
        transparent: true,
        opacity,
        blending: THREE.AdditiveBlending,
      });

    this.rings = [
      this._makeRing(1.45, 0.011, 0xff7b39, 0.72, ringMat),
      this._makeRing(1.82, 0.009, 0xffb067, 0.48, ringMat),
      this._makeRing(2.20, 0.008, 0x64d7ff, 0.34, ringMat),
    ];

    this.rings[0].rotation.x = Math.PI / 2.5;
    this.rings[1].rotation.y = Math.PI / 3;
    this.rings[2].rotation.z = Math.PI / 4;

    this.rings.forEach((r) => this.group.add(r));

    // Roving lights that keep the core lit from the orbit plane.
    this.lights = [
      new THREE.PointLight(0xff7b39, 1.1, 6),
      new THREE.PointLight(0xffb067, 0.75, 6),
      new THREE.PointLight(0x64d7ff, 0.55, 6),
    ];
    this.lights.forEach((l) => this.group.add(l));
  }

  _makeRing(radius, tube, color, opacity, matFactory) {
    const geom = new THREE.TorusGeometry(radius, tube, 16, 256);
    const mesh = new THREE.Mesh(geom, matFactory(color, opacity));
    mesh.userData.spin = (Math.random() * 0.4 + 0.2) * (Math.random() < 0.5 ? -1 : 1);
    return mesh;
  }

  /**
   * @param {number} dt seconds since last frame
   * @param {number} t  total elapsed seconds
   */
  update(dt, t) {
    this.rings.forEach((r, i) => {
      r.rotation.z += dt * r.userData.spin;
      r.rotation.x += dt * r.userData.spin * 0.4;
      const radius = 1.55 + i * 0.35;
      const angle = t * (0.6 + i * 0.2) + i * 2.1;
      const light = this.lights[i];
      light.position.set(
        Math.cos(angle) * radius,
        Math.sin(angle * 0.7) * radius * 0.4,
        Math.sin(angle) * radius,
      );
    });
  }

  dispose() {
    this.rings.forEach((r) => {
      r.geometry.dispose();
      r.material.dispose();
    });
  }
}
