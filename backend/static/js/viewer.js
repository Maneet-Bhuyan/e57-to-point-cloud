/**
 * E57 Meshify — Interactive Three.js 3D Mesh & Confidence Viewer
 * Author: Maneet Bhuyan (MIT License)
 */

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';

// Perceptually legible 4-stop confidence ramp (sRGB hex converted via THREE.Color)
const RAMP_STOPS = [
  { t: 0.0, color: new THREE.Color(0xef4444) }, // Coral Red
  { t: 0.35, color: new THREE.Color(0xf59e0b) }, // Amber
  { t: 0.7, color: new THREE.Color(0x06b6d4) }, // Cyan
  { t: 1.0, color: new THREE.Color(0x10b981) }, // Emerald
];

const CLAY_COLOR = new THREE.Color(0xcfd8e3);
const FALLBACK_MESH_COLOR = new THREE.Color(0xb8c6d8);
const WHITE = new THREE.Color(0xffffff);

function readNormalizedComponent(attr, rawVal) {
  if (!Number.isFinite(rawVal)) return 0;
  if (!attr.normalized) return rawVal;
  const arr = attr.array;
  if (arr instanceof Uint8Array) return rawVal / 255;
  if (arr instanceof Uint16Array) return rawVal / 65535;
  if (arr instanceof Int8Array) return Math.max(rawVal / 127, -1);
  if (arr instanceof Int16Array) return Math.max(rawVal / 32767, -1);
  return rawVal;
}

function sampleConfidenceRamp(value, outColor) {
  const v = Number.isFinite(value) ? Math.min(Math.max(value, 0), 1) : 1;
  for (let i = 0; i < RAMP_STOPS.length - 1; i++) {
    const a = RAMP_STOPS[i];
    const b = RAMP_STOPS[i + 1];
    if (v <= b.t || i === RAMP_STOPS.length - 2) {
      const span = b.t - a.t || 1;
      const alpha = Math.min(Math.max((v - a.t) / span, 0), 1);
      outColor.lerpColors(a.color, b.color, alpha);
      return outColor;
    }
  }
  outColor.copy(RAMP_STOPS[RAMP_STOPS.length - 1].color);
  return outColor;
}

function findConfidenceAttribute(geometry) {
  if (!geometry || !geometry.attributes) return null;
  if (geometry.attributes._confidence) return geometry.attributes._confidence;
  if (geometry.attributes._CONFIDENCE) return geometry.attributes._CONFIDENCE;

  const keys = Object.keys(geometry.attributes);
  for (const key of keys) {
    const lower = key.toLowerCase();
    if (lower === '_confidence' || lower === 'confidence') {
      return geometry.attributes[key];
    }
  }
  return null;
}

function buildBaseIndices(geometry) {
  const posAttr = geometry.attributes.position;
  const vertexCount = posAttr ? posAttr.count : 0;
  if (geometry.index && geometry.index.count > 0) {
    const src = geometry.index.array;
    const copy = vertexCount <= 65535 ? new Uint16Array(src.length) : new Uint32Array(src.length);
    copy.set(src);
    return copy;
  }
  const copy = vertexCount <= 65535 ? new Uint16Array(vertexCount) : new Uint32Array(vertexCount);
  for (let i = 0; i < vertexCount; i++) {
    copy[i] = i;
  }
  return copy;
}

export class MeshViewer {
  /**
   * @param {HTMLElement} container
   * @param {object} [options]
   * @param {(stats: object) => void} [options.onStatsChange]
   * @param {(url: string) => void} [options.onLoadStart]
   * @param {(stats: object) => void} [options.onLoadComplete]
   * @param {(err: Error) => void} [options.onLoadError]
   */
  constructor(container, options = {}) {
    if (!container) {
      throw new Error('MeshViewer requires a valid container element.');
    }

    this.container = container;
    this.options = options;

    this.shadingMode = 'color'; // 'color' | 'confidence' | 'clay'
    this.wireframe = false;
    this.confidenceThreshold = 0;

    this.loadedRoot = null;
    this.meshRecords = [];
    this.hasFramedOnce = false;
    this.loadToken = 0;
    this.currentUrl = null;
    this.currentBbox = new THREE.Box3();
    this.disposed = false;
    this.rafId = null;

    this.stats = {
      totalTris: 0,
      visibleTris: 0,
      keptPct: 100,
      hasConfidence: false,
      hasVertexColor: false,
      threshold: 0,
      meshCount: 0,
      vertexCount: 0,
      bbox: null,
    };

    this._initScene();
    this._initEvents();
    this._animate();
  }

  _initScene() {
    const width = Math.max(this.container.clientWidth, 1);
    const height = Math.max(this.container.clientHeight, 1);

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0x0b1019);

    this.camera = new THREE.PerspectiveCamera(42, width / height, 0.001, 10000);
    this.camera.position.set(2.4, 1.7, 2.8);

    this.renderer = new THREE.WebGLRenderer({
      antialias: true,
      alpha: false,
      powerPreference: 'high-performance',
    });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setSize(width, height, false);
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.06;

    this.renderer.domElement.setAttribute('aria-label', 'Interactive 3D mesh viewport');
    this.container.appendChild(this.renderer.domElement);

    // Controls
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.screenSpacePanning = true;
    this.controls.minDistance = 0.02;
    this.controls.maxDistance = 5000;

    // Studio CAD Key / Fill / Rim Lighting
    this.hemiLight = new THREE.HemisphereLight(0xdbeafe, 0x1e293b, 0.8);
    this.scene.add(this.hemiLight);

    this.keyLight = new THREE.DirectionalLight(0xffffff, 1.35);
    this.keyLight.position.set(5, 8, 6);
    this.scene.add(this.keyLight);

    this.fillLight = new THREE.DirectionalLight(0x93c5fd, 0.6);
    this.fillLight.position.set(-6, 3, -4);
    this.scene.add(this.fillLight);

    this.rimLight = new THREE.DirectionalLight(0x22d3ee, 0.48);
    this.rimLight.position.set(-2, 4, 8);
    this.scene.add(this.rimLight);

    // Precision Reference Grid
    this.gridGroup = new THREE.Group();
    this.gridHelper = this._createGrid(4);
    this.gridGroup.add(this.gridHelper);
    this.scene.add(this.gridGroup);

    this.loader = new GLTFLoader();
  }

  _createGrid(size) {
    const divisions = 20;
    const grid = new THREE.GridHelper(size, divisions, 0x2a4562, 0x162235);
    const mats = Array.isArray(grid.material) ? grid.material : [grid.material];
    for (const mat of mats) {
      mat.transparent = true;
      mat.opacity = 0.65;
      mat.depthWrite = false;
    }
    return grid;
  }

  _rebuildGridForBox(box) {
    if (this.gridHelper) {
      this.gridGroup.remove(this.gridHelper);
      this.gridHelper.geometry.dispose();
      const mats = Array.isArray(this.gridHelper.material)
        ? this.gridHelper.material
        : [this.gridHelper.material];
      mats.forEach((m) => m.dispose());
    }

    const sizeVec = new THREE.Vector3();
    const center = new THREE.Vector3();
    box.getSize(sizeVec);
    box.getCenter(center);

    const maxHoriz = Math.max(sizeVec.x, sizeVec.z, sizeVec.y * 0.8, 0.5);
    const gridSize = maxHoriz * 1.65;
    this.gridHelper = this._createGrid(gridSize);
    this.gridHelper.position.set(center.x, box.min.y, center.z);
    this.gridGroup.add(this.gridHelper);
  }

  _initEvents() {
    this._resizeObserver = new ResizeObserver(() => {
      this.resize();
    });
    this._resizeObserver.observe(this.container);
  }

  _animate() {
    if (this.disposed) return;
    this.rafId = requestAnimationFrame(() => this._animate());
    this.controls.update();
    this.renderer.render(this.scene, this.camera);
  }

  resize() {
    if (this.disposed) return;
    const width = this.container.clientWidth;
    const height = this.container.clientHeight;
    if (width <= 0 || height <= 0) return;

    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(width, height, false);
  }

  _disposeCurrentModel() {
    if (this.loadedRoot) {
      this.scene.remove(this.loadedRoot);
      this.loadedRoot = null;
    }

    for (const rec of this.meshRecords) {
      rec.geometry.dispose();
      if (rec.material) {
        if (rec.material.map) rec.material.map.dispose();
        rec.material.dispose();
      }
      if (rec.originalMap && rec.originalMap !== rec.material?.map) {
        rec.originalMap.dispose();
      }
    }
    this.meshRecords = [];
    this.currentBbox.makeEmpty();
  }

  /**
   * Load a GLB mesh URL into the viewer.
   * @param {string} url
   * @param {{ preserveCamera?: boolean }} [opts]
   * @returns {Promise<object>}
   */
  loadGlb(url, opts = {}) {
    const token = ++this.loadToken;
    const preserveCamera = Boolean(opts.preserveCamera && this.hasFramedOnce);

    if (this.options.onLoadStart) {
      this.options.onLoadStart(url);
    }

    return new Promise((resolve, reject) => {
      this.loader.load(
        url,
        (gltf) => {
          if (this.disposed || token !== this.loadToken) {
            // Stale load — dispose silently
            gltf.scene.traverse((obj) => {
              if (obj.isMesh && obj.geometry) obj.geometry.dispose();
            });
            return;
          }

          this._disposeCurrentModel();
          this.currentUrl = url;
          const root = gltf.scene;
          root.updateMatrixWorld(true);

          const records = [];
          const tmpColor = new THREE.Color();
          let anyConfidence = false;
          let anyVertexColor = false;
          let totalVerts = 0;

          root.traverse((obj) => {
            if (!obj.isMesh || !obj.geometry) return;

            const geometry = obj.geometry;
            const posAttr = geometry.attributes.position;
            if (!posAttr || posAttr.count === 0) return;

            const vertexCount = posAttr.count;
            totalVerts += vertexCount;

            if (!geometry.attributes.normal) {
              geometry.computeVertexNormals();
            }

            // Preserve original indices or synthesize sequential indices for non-indexed meshes
            const baseIndices = buildBaseIndices(geometry);
            const is16Bit = vertexCount <= 65535;
            geometry.setIndex(
              is16Bit
                ? new THREE.Uint16BufferAttribute(baseIndices.slice(), 1)
                : new THREE.Uint32BufferAttribute(baseIndices.slice(), 1)
            );

            // Extract confidence defensively (_confidence or _CONFIDENCE)
            const confAttr = findConfidenceAttribute(geometry);
            const confidence = new Float32Array(vertexCount);
            const hasConfidence = Boolean(confAttr && confAttr.count === vertexCount);
            if (hasConfidence) {
              anyConfidence = true;
              for (let i = 0; i < vertexCount; i++) {
                const raw = confAttr.getX(i);
                const val = readNormalizedComponent(confAttr, raw);
                confidence[i] = Number.isFinite(val) ? Math.min(Math.max(val, 0), 1) : 1.0;
              }
            } else {
              confidence.fill(1.0);
            }

            // Precompute confidence heatmap vertex colors
            const confColors = new Float32Array(vertexCount * 3);
            for (let i = 0; i < vertexCount; i++) {
              sampleConfidenceRamp(confidence[i], tmpColor);
              confColors[i * 3] = tmpColor.r;
              confColors[i * 3 + 1] = tmpColor.g;
              confColors[i * 3 + 2] = tmpColor.b;
            }
            const confColorAttr = new THREE.BufferAttribute(confColors, 3);

            // Preserve original vertex colors if present
            const origColorAttrRaw = geometry.attributes.color;
            let origColorAttr = null;
            const hasVertexColor = Boolean(origColorAttrRaw && origColorAttrRaw.count === vertexCount);
            if (hasVertexColor) {
              anyVertexColor = true;
              const arr = new Float32Array(vertexCount * 3);
              for (let i = 0; i < vertexCount; i++) {
                arr[i * 3] = readNormalizedComponent(origColorAttrRaw, origColorAttrRaw.getX(i));
                arr[i * 3 + 1] = readNormalizedComponent(origColorAttrRaw, origColorAttrRaw.getY(i));
                arr[i * 3 + 2] = readNormalizedComponent(origColorAttrRaw, origColorAttrRaw.getZ(i));
              }
              origColorAttr = new THREE.BufferAttribute(arr, 3);
            }

            // Clone material cleanly and ensure DoubleSide for open surfaces
            const srcMat = Array.isArray(obj.material) ? obj.material[0] : obj.material;
            const originalMap = srcMat?.map || null;
            const originalBaseColor = srcMat?.color ? srcMat.color.clone() : FALLBACK_MESH_COLOR.clone();

            const material = new THREE.MeshStandardMaterial({
              color: originalBaseColor.clone(),
              map: originalMap,
              side: THREE.DoubleSide,
              roughness: 0.62,
              metalness: 0.08,
              wireframe: this.wireframe,
              vertexColors: false,
            });
            obj.material = material;

            records.push({
              mesh: obj,
              geometry,
              material,
              baseIndices,
              is16Bit,
              confidence,
              hasConfidence,
              confColorAttr,
              origColorAttr,
              hasVertexColor,
              originalMap,
              originalBaseColor,
            });
          });

          this.scene.add(root);
          this.loadedRoot = root;
          this.meshRecords = records;

          // Compute bounding box
          const bbox = new THREE.Box3().setFromObject(root);
          if (!bbox.isEmpty()) {
            this.currentBbox.copy(bbox);
            this._rebuildGridForBox(bbox);
          }

          // Re-apply active shading, wireframe, and threshold states
          this._applyShading();
          this._applyWireframe();
          this._applyThreshold();

          // Frame camera unless user explicitly preserved angle during comparison switch
          if (!preserveCamera && !bbox.isEmpty()) {
            this.resetCamera();
          }

          this.stats.hasConfidence = anyConfidence;
          this.stats.hasVertexColor = anyVertexColor;
          this.stats.meshCount = records.length;
          this.stats.vertexCount = totalVerts;
          this.stats.bbox = bbox.isEmpty() ? null : bbox.clone();

          this._emitStats();
          if (this.options.onLoadComplete) {
            this.options.onLoadComplete(this.getStats());
          }
          resolve(this.getStats());
        },
        undefined,
        (err) => {
          if (this.disposed || token !== this.loadToken) return;
          const error = err instanceof Error ? err : new Error('Failed to load GLB mesh.');
          if (this.options.onLoadError) {
            this.options.onLoadError(error);
          }
          reject(error);
        }
      );
    });
  }

  _applyShading() {
    for (const rec of this.meshRecords) {
      const { geometry, material, hasVertexColor, origColorAttr, confColorAttr, originalMap, originalBaseColor } = rec;

      if (this.shadingMode === 'confidence') {
        geometry.setAttribute('color', confColorAttr);
        material.vertexColors = true;
        material.map = null;
        material.color.copy(WHITE);
        material.roughness = 0.74;
        material.metalness = 0.04;
      } else if (this.shadingMode === 'clay') {
        if (geometry.attributes.color) {
          geometry.deleteAttribute('color');
        }
        material.vertexColors = false;
        material.map = null;
        material.color.copy(CLAY_COLOR);
        material.roughness = 0.84;
        material.metalness = 0.02;
      } else {
        // 'color' (Vertex Color default)
        if (hasVertexColor && origColorAttr) {
          geometry.setAttribute('color', origColorAttr);
          material.vertexColors = true;
          material.map = originalMap || null;
          material.color.copy(WHITE);
        } else {
          if (geometry.attributes.color) {
            geometry.deleteAttribute('color');
          }
          material.vertexColors = false;
          material.map = originalMap || null;
          material.color.copy(originalMap ? WHITE : (originalBaseColor || FALLBACK_MESH_COLOR));
        }
        material.roughness = 0.62;
        material.metalness = 0.08;
      }

      material.needsUpdate = true;
    }
  }

  _applyWireframe() {
    for (const rec of this.meshRecords) {
      rec.material.wireframe = this.wireframe;
      rec.material.needsUpdate = true;
    }
  }

  _applyThreshold() {
    const threshold = this.confidenceThreshold;
    let totalTris = 0;
    let visibleTris = 0;

    for (const rec of this.meshRecords) {
      const { geometry, baseIndices, is16Bit, confidence } = rec;
      const meshTotalTris = Math.floor(baseIndices.length / 3);
      totalTris += meshTotalTris;

      if (threshold <= 0.0001) {
        visibleTris += meshTotalTris;
        geometry.setIndex(
          is16Bit
            ? new THREE.Uint16BufferAttribute(baseIndices.slice(), 1)
            : new THREE.Uint32BufferAttribute(baseIndices.slice(), 1)
        );
        geometry.index.needsUpdate = true;
        continue;
      }

      // First count kept triangles to allocate exact typed array (minimal GC)
      let keptCount = 0;
      for (let i = 0; i < meshTotalTris * 3; i += 3) {
        const i0 = baseIndices[i];
        const i1 = baseIndices[i + 1];
        const i2 = baseIndices[i + 2];
        const minC = Math.min(confidence[i0], confidence[i1], confidence[i2]);
        if (minC >= threshold) keptCount++;
      }

      const filtered = is16Bit
        ? new Uint16Array(keptCount * 3)
        : new Uint32Array(keptCount * 3);

      let ptr = 0;
      for (let i = 0; i < meshTotalTris * 3; i += 3) {
        const i0 = baseIndices[i];
        const i1 = baseIndices[i + 1];
        const i2 = baseIndices[i + 2];
        if (Math.min(confidence[i0], confidence[i1], confidence[i2]) >= threshold) {
          filtered[ptr++] = i0;
          filtered[ptr++] = i1;
          filtered[ptr++] = i2;
        }
      }

      visibleTris += keptCount;
      geometry.setIndex(
        is16Bit
          ? new THREE.Uint16BufferAttribute(filtered, 1)
          : new THREE.Uint32BufferAttribute(filtered, 1)
      );
      geometry.index.needsUpdate = true;
    }

    const keptPct = totalTris > 0 ? (visibleTris / totalTris) * 100 : 100;
    this.stats.totalTris = totalTris;
    this.stats.visibleTris = visibleTris;
    this.stats.keptPct = keptPct;
    this.stats.threshold = threshold;
  }

  _emitStats() {
    if (this.options.onStatsChange) {
      this.options.onStatsChange(this.getStats());
    }
  }

  setShadingMode(mode) {
    const allowed = ['color', 'confidence', 'clay'];
    if (!allowed.includes(mode)) return;
    this.shadingMode = mode;
    this._applyShading();
  }

  setWireframe(enabled) {
    this.wireframe = Boolean(enabled);
    this._applyWireframe();
  }

  setConfidenceThreshold(threshold) {
    const clamped = Math.min(Math.max(Number(threshold) || 0, 0), 0.95);
    this.confidenceThreshold = clamped;
    this._applyThreshold();
    this._emitStats();
  }

  resetCamera() {
    if (this.currentBbox.isEmpty()) {
      this.camera.position.set(2.4, 1.7, 2.8);
      this.controls.target.set(0, 0, 0);
      this.controls.update();
      return;
    }

    const size = new THREE.Vector3();
    const center = new THREE.Vector3();
    this.currentBbox.getSize(size);
    this.currentBbox.getCenter(center);

    const sphere = new THREE.Sphere();
    this.currentBbox.getBoundingSphere(sphere);
    const radius = Math.max(sphere.radius, 0.05);

    const fovRad = THREE.MathUtils.degToRad(this.camera.fov);
    const aspect = Math.max(this.camera.aspect || 1.33, 0.4);
    const fitHeightDist = radius / Math.sin(fovRad / 2);
    const fitWidthDist = radius / (Math.sin(fovRad / 2) * aspect);
    const dist = Math.max(fitHeightDist, fitWidthDist) * 1.12;

    const dir = new THREE.Vector3(0.85, 0.56, 1.0).normalize();
    this.camera.near = Math.max(radius / 500, 0.0005);
    this.camera.far = Math.max(radius * 200, 500);
    this.camera.position.copy(center).addScaledVector(dir, dist);
    this.camera.updateProjectionMatrix();

    this.controls.target.copy(center);
    this.controls.minDistance = radius * 0.12;
    this.controls.maxDistance = radius * 24;
    this.controls.update();

    this.hasFramedOnce = true;
  }

  getStats() {
    return { ...this.stats };
  }

  dispose() {
    this.disposed = true;
    this.loadToken++;
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    if (this._resizeObserver) {
      this._resizeObserver.disconnect();
      this._resizeObserver = null;
    }
    this._disposeCurrentModel();
    if (this.gridHelper) {
      this.gridHelper.geometry.dispose();
      const mats = Array.isArray(this.gridHelper.material)
        ? this.gridHelper.material
        : [this.gridHelper.material];
      mats.forEach((m) => m.dispose());
    }
    this.controls.dispose();
    this.renderer.dispose();
    if (this.renderer.domElement.parentNode) {
      this.renderer.domElement.parentNode.removeChild(this.renderer.domElement);
    }
  }
}
