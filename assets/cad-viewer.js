// Interactive CAD viewer for the BiPathCPG actuator.
// The GLB (assets/actuator.glb) is generated from the SolidWorks STEP file.
// Each part node carries extras: { label, group, explode } where `explode` is
// the axial offset in mm (along the node's parent Z axis) at full explosion.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

const wrap = document.getElementById('cad');
const canvas = wrap.querySelector('canvas');
const statusEl = wrap.querySelector('.cad-status');
const tipEl = wrap.querySelector('.cad-tip');
const slider = document.getElementById('cad-explode');
const btnExplode = document.getElementById('cad-toggle');
const btnReset = document.getElementById('cad-reset');
const chkSpin = document.getElementById('cad-spin');

const MODEL_URL = wrap.dataset.model;
const VIEW_DIR = new THREE.Vector3(-0.3, 0.32, 1).normalize(); // front, slightly above, motor on the left
const FILL = 0.94;            // fraction of the viewport the model should fill

let renderer;
try {
  renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
} catch (e) {
  fail('Your browser could not start WebGL, so the 3D model cannot be shown.');
  throw e;
}
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));

const scene = new THREE.Scene();
const pmrem = new THREE.PMREMGenerator(renderer);
scene.environment = pmrem.fromScene(new RoomEnvironment(renderer), 0.04).texture;

const camera = new THREE.PerspectiveCamera(32, 1, 1, 5000);
const keyLight = new THREE.DirectionalLight(0xffffff, 1.1);
keyLight.position.set(1.5, 2, 3);
camera.add(keyLight);               // light follows the view
scene.add(camera);
scene.add(new THREE.AmbientLight(0xffffff, 0.15));

const controls = new OrbitControls(camera, canvas);
controls.enableDamping = true;
controls.dampingFactor = 0.08;
controls.autoRotateSpeed = 1.2;

const pivot = new THREE.Group(); // turns the actuator upright on portrait screens
scene.add(pivot);
let portrait = null;
let model = null;            // gltf scene root
const parts = [];            // { mesh, base: Vector3, explode }
let explodeT = 0;            // current explode amount 0..1
let tween = null;            // active animation
let visible = false, loading = false;

// ---------------------------------------------------------------- sizing
function resize() {
  const w = wrap.clientWidth, h = wrap.clientHeight;
  if (!w || !h) return;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
  if (model && updateOrientation()) { setDepthRange(); resetView(); }
}

// Axis horizontal on wide viewports (like Fig. 5), vertical on tall ones
// (motor at the bottom, output on top). Returns true if it changed.
function updateOrientation() {
  const p = camera.aspect < 0.85;
  if (p === portrait) return false;
  portrait = p;
  pivot.rotation.z = p ? Math.PI / 2 : 0;
  pivot.updateMatrixWorld(true);
  return true;
}
new ResizeObserver(resize).observe(wrap);
resize();

// ---------------------------------------------------------------- explode
function setExplode(t) {
  explodeT = t;
  for (const p of parts) p.mesh.position.z = p.base.z + p.explode * t;
  slider.value = Math.round(t * 100);
  btnExplode.textContent = t > 0.5 ? 'Assemble' : 'Explode';
  btnExplode.setAttribute('aria-pressed', String(t > 0.5));
}

// Camera target + distance that fit the model (at explode amount t) when
// viewed from direction `dir`: project the box corners and iterate.
function fitFor(t, dir = VIEW_DIR) {
  const prev = explodeT;
  setExplode(t);
  model.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(model, true);
  setExplode(prev);
  model.updateMatrixWorld(true);
  const center = box.getCenter(new THREE.Vector3());
  const corners = [];
  for (const x of [box.min.x, box.max.x]) for (const y of [box.min.y, box.max.y]) for (const z of [box.min.z, box.max.z]) corners.push(new THREE.Vector3(x, y, z));
  const cam = camera.clone();
  let dist = box.getSize(new THREE.Vector3()).length();
  for (let i = 0; i < 5; i++) {
    cam.position.copy(center).addScaledVector(dir, dist);
    cam.lookAt(center);
    cam.updateMatrixWorld();
    let m = 0;
    for (const c of corners) {
      const p = c.clone().project(cam);
      m = Math.max(m, Math.abs(p.x), Math.abs(p.y));
    }
    dist *= m / FILL;
  }
  return { center, dist };
}

const ease = (x) => (x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);

function animateTo(target, ms = 1100) {
  const viewDir = camera.position.clone().sub(controls.target).normalize();
  const fromT = explodeT;
  const fromDist = camera.position.distanceTo(controls.target);
  const fromTarget = controls.target.clone();
  const fit = fitFor(target, viewDir);   // frame the end state from the current angle
  const toDist = fit.dist;
  const start = performance.now();
  tween = (now) => {
    const k = Math.min((now - start) / ms, 1), e = ease(k);
    setExplode(fromT + (target - fromT) * e);
    controls.target.lerpVectors(fromTarget, fit.center, e);
    const dir = camera.position.clone().sub(controls.target).normalize();
    camera.position.copy(controls.target).addScaledVector(dir, fromDist + (toDist - fromDist) * e);
    if (k >= 1) tween = null;
  };
}

function resetView() {
  tween = null;
  const fit = fitFor(explodeT);
  controls.target.copy(fit.center);
  camera.position.copy(fit.center).addScaledVector(VIEW_DIR, fit.dist);
  controls.update();
}

function setDepthRange() {
  const a = fitFor(0).dist, b = fitFor(1).dist;
  camera.near = a / 100; camera.far = b * 12;
  camera.updateProjectionMatrix();
  controls.minDistance = a * 0.15;
  controls.maxDistance = b * 3;
}

// ---------------------------------------------------------------- hover labels
const raycaster = new THREE.Raycaster();
const pointer = new THREE.Vector2();
let hovered = null, downAt = null;

function pick(ev) {
  const r = canvas.getBoundingClientRect();
  pointer.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  raycaster.setFromCamera(pointer, camera);
  const hit = raycaster.intersectObjects(parts.map((p) => p.mesh), false)[0];
  return hit ? hit.object : null;
}
function highlight(mesh, ev) {
  if (hovered && hovered !== mesh) hovered.material.emissive.setHex(0x000000);
  hovered = mesh;
  if (!mesh) { tipEl.hidden = true; return; }
  mesh.material.emissive.setHex(0x2a2a2a);
  const r = wrap.getBoundingClientRect();
  tipEl.textContent = mesh.userData.label;
  tipEl.hidden = false;
  tipEl.style.left = `${ev.clientX - r.left}px`;
  tipEl.style.top = `${ev.clientY - r.top}px`;
}
canvas.addEventListener('pointermove', (ev) => {
  if (!model || ev.pointerType === 'touch' || ev.buttons) return;
  highlight(pick(ev), ev);
});
canvas.addEventListener('pointerleave', () => highlight(null));
canvas.addEventListener('pointerdown', (ev) => { downAt = [ev.clientX, ev.clientY]; });
canvas.addEventListener('pointerup', (ev) => {   // tap to identify a part on touch screens
  if (!model || ev.pointerType !== 'touch' || !downAt) return;
  if (Math.hypot(ev.clientX - downAt[0], ev.clientY - downAt[1]) < 6) highlight(pick(ev), ev);
});

// ---------------------------------------------------------------- UI
slider.addEventListener('input', () => { tween = null; setExplode(slider.value / 100); });
btnExplode.addEventListener('click', () => animateTo(explodeT > 0.5 ? 0 : 1));
btnReset.addEventListener('click', resetView);
chkSpin.addEventListener('change', () => { controls.autoRotate = chkSpin.checked; });
controls.addEventListener('start', () => { tween = null; });

function fail(msg) {
  statusEl.hidden = false;
  statusEl.classList.add('error');
  statusEl.textContent = msg;
  for (const el of [slider, btnExplode, btnReset, chkSpin]) el.disabled = true;
}

// ---------------------------------------------------------------- loading
function load() {
  if (loading) return;
  loading = true;
  new GLTFLoader().load(
    MODEL_URL,
    (gltf) => {
      model = gltf.scene;
      const edgesFor = new Map();              // geometry -> shared edge geometry
      const edgeMat = new THREE.LineBasicMaterial({ color: 0x1d1d1f, transparent: true, opacity: 0.28 });
      const meshes = [];
      model.traverse((o) => { if (o.isMesh) meshes.push(o); });
      for (const o of meshes) {
        if (!edgesFor.has(o.geometry)) {
          o.geometry.computeVertexNormals();
          edgesFor.set(o.geometry, new THREE.EdgesGeometry(o.geometry, 40));
        }
        o.material = o.material.clone();       // per-part highlight
        o.material.envMapIntensity = 0.75;
        o.material.polygonOffset = true;       // keep edge lines on top
        o.material.polygonOffsetFactor = 1;
        o.material.polygonOffsetUnits = 1;
        const lines = new THREE.LineSegments(edgesFor.get(o.geometry), edgeMat);
        lines.raycast = () => {};              // lines never steal hover
        o.add(lines);
        parts.push({ mesh: o, base: o.position.clone(), explode: o.userData.explode || 0 });
      }
      pivot.add(model);
      updateOrientation();
      statusEl.hidden = true;
      for (const el of [slider, btnExplode, btnReset, chkSpin]) el.disabled = false;
      setExplode(0);
      setDepthRange();
      resetView();
    },
    (xhr) => {
      if (xhr.total) statusEl.textContent = `Loading 3D model… ${Math.round((xhr.loaded / xhr.total) * 100)}%`;
    },
    () => fail('The 3D model could not be loaded.'),
  );
}

// Load and render only while the viewer is on screen.
new IntersectionObserver((entries) => {
  visible = entries[0].isIntersecting;
  if (visible) load();
}, { rootMargin: '300px' }).observe(wrap);

renderer.setAnimationLoop((now) => {
  if (!visible || !model) return;
  if (tween) tween(now);
  controls.update();
  renderer.render(scene, camera);
});
