import * as THREE from "./vendor/three/three.module.js";
import { OrbitControls } from "./vendor/three/OrbitControls.js";
import { GLTFLoader } from "./vendor/three/GLTFLoader.js";
import { DRACOLoader } from "./vendor/three/DRACOLoader.js";

// Mission data uses clockwise field-area angles, but model.rotation is already
// a glTF/Three.js Y-axis angle. Negating both turns +/-90° models backwards.
export function placeMissionModel(object, area) {
  const model = area.model, offset = model.offset || [0, 0, 0];
  object.scale.multiplyScalar(model.scale ?? 1);
  object.rotation.y = THREE.MathUtils.degToRad(model.rotation || 0);
  object.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(object), center = box.getCenter(new THREE.Vector3());
  // Center and ground the oriented asset first. Offsets are centimeters in the
  // area's frame, not the model's frame; rotate them with the area exactly once.
  object.position.x += area.width / 2 + offset[0] - center.x;
  object.position.y -= box.min.y;
  object.position.z += -area.length / 2 - offset[1] - center.z;
  const root = new THREE.Group(); root.add(object);
  root.position.set(area.x, offset[2] || 0, -area.y);
  root.rotation.y = -THREE.MathUtils.degToRad(area.rotation || 0);
  root.updateMatrixWorld(true);
  return root;
}

// Centimeters, Y-up in WebGL: app (x, y) becomes Three.js (x, height, -y).
export function createFieldScene({ container, getState, mode: initialMode, onHover, onInteract, onProgress }) {
  const G = window.FieldGeometry, wrap = container.parentElement;
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: "high-performance" });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1;
  renderer.shadowMap.enabled = true; renderer.shadowMap.type = THREE.PCFSoftShadowMap; renderer.shadowMap.autoUpdate = false;
  renderer.domElement.tabIndex = 0; renderer.domElement.setAttribute("aria-label", "Interactive FLL mat. Drag to orbit, scroll to zoom.");
  container.append(renderer.domElement);
  const scene = new THREE.Scene();
  scene.add(new THREE.HemisphereLight(0xffffff, 0x8b95a5, 2));
  const light = new THREE.DirectionalLight(0xfff7ea, 2.6);
  light.position.set(80, 260, 80); light.castShadow = true;
  light.shadow.mapSize.set(1024, 1024); Object.assign(light.shadow.camera, { left: -180, right: 180, top: 160, bottom: -160, near: 1, far: 650 });
  light.shadow.normalBias = 0.06; light.shadow.bias = -0.0001;
  scene.add(light, light.target);
  const fill = new THREE.DirectionalLight(0xd5e6ff, 1); fill.position.set(-150, 90, -200); scene.add(fill);
  const perspective = new THREE.PerspectiveCamera(42, 1, 0.5, 2500);
  const orthographic = new THREE.OrthographicCamera(-150, 150, 100, -100, 0.1, 1600);
  let mode = initialMode, camera, controls, editing = false, disposed = false, animation;
  let mat = null, areaRef = null, generation = 0, theme = "", dirty = true, pathKey = "", hoverKey = null;
  let board = new THREE.Group(), models = new THREE.Group(), paths = new THREE.Group(), zones = new THREE.Group();
  let walls = new THREE.Group(), grid = new THREE.Group(), modelEntries = [], zoneLines = new Map();
  let frameWidth = 0, frameHeight = 0, loadedCount = 0, totalModels = 0, modelErrors = 0;
  scene.add(board, models, paths, zones);
  const draco = new DRACOLoader().setDecoderPath("/static/vendor/three/draco/").setWorkerLimit(2);
  const loader = new GLTFLoader().setDRACOLoader(draco);
  const textureLoader = new THREE.TextureLoader();
  const raycaster = new THREE.Raycaster(), mouse = new THREE.Vector2(), plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
  const hit = new THREE.Vector3(), point = new THREE.Vector3();

  function disposeObject(root) {
    const geometries = new Set(), materials = new Set(), textures = new Set();
    root.traverse(node => {
      if (node.geometry) geometries.add(node.geometry);
      for (const material of (Array.isArray(node.material) ? node.material : [node.material])) {
        if (!material) continue; materials.add(material);
        for (const value of Object.values(material)) if (value?.isTexture) textures.add(value);
      }
    });
    for (const value of geometries) value.dispose();
    for (const value of materials) value.dispose();
    for (const value of textures) value.dispose();
    root.clear();
  }
  function clearGroup(group) { disposeObject(group); }
  function mesh(geometry, material, parent, x = 0, y = 0, z = 0) {
    const result = new THREE.Mesh(geometry, material); result.position.set(x, y, z); parent.add(result); return result;
  }
  function makeRobot() {
    const root = new THREE.Group();
    const yellow = new THREE.MeshStandardMaterial({ color: 0xffcc1a, roughness: 0.5 });
    const dark = new THREE.MeshStandardMaterial({ color: 0x18212f, roughness: 0.8 });
    const white = new THREE.MeshStandardMaterial({ color: 0xf0f2f6, roughness: 0.5 });
    mesh(new THREE.BoxGeometry(12, 6, 13), yellow, root, 0, 6, 0);
    mesh(new THREE.BoxGeometry(8, 3, 10), white, root, 0, 10.5, 0);
    for (const x of [-7, 7]) { const wheel = mesh(new THREE.CylinderGeometry(3.5, 3.5, 2, 20), dark, root, x, 3.5, 2); wheel.rotation.z = Math.PI / 2; }
    for (const z of [-9, 9]) mesh(new THREE.BoxGeometry(12, 2, 2), dark, root, 0, 3, z);
    const arrow = mesh(new THREE.ConeGeometry(2.3, 5, 3), yellow, root, 0, 2, -12); arrow.rotation.x = -Math.PI / 2;
    root.traverse(node => { if (node.isMesh) node.castShadow = true; });
    return root;
  }
  const robot = makeRobot(); scene.add(robot);
  const startFootprint = new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints([
    new THREE.Vector3(-8, 0.3, -10), new THREE.Vector3(8, 0.3, -10), new THREE.Vector3(8, 0.3, 10), new THREE.Vector3(-8, 0.3, 10),
  ]), new THREE.LineBasicMaterial({ color: 0xe2a000, depthTest: false }));
  startFootprint.renderOrder = 4; scene.add(startFootprint);

  function resize() {
    const width = wrap.clientWidth, height = wrap.clientHeight;
    if (!width || !height || (width === frameWidth && height === frameHeight)) return;
    frameWidth = width; frameHeight = height; renderer.setSize(width, height, false);
    perspective.aspect = width / height; perspective.updateProjectionMatrix();
    if (mat) {
      const f = G.viewport(width, height, { w: mat.width, h: mat.height });
      orthographic.left = -width / f.scale / 2; orthographic.right = width / f.scale / 2;
      orthographic.top = height / f.scale / 2; orthographic.bottom = -height / f.scale / 2; orthographic.updateProjectionMatrix();
    }
    dirty = true;
  }
  function fit() {
    if (!mat) return;
    const target = new THREE.Vector3(mat.width / 2, 0, -mat.height / 2);
    if (mode === "2d") { camera.position.set(target.x, 350, target.z); camera.up.set(0, 0, -1); camera.zoom = 1; }
    else {
      camera.up.set(0, 1, 0);
      const vertical = THREE.MathUtils.degToRad(perspective.fov) / 2;
      const distance = Math.max(mat.width / (2 * Math.tan(vertical) * perspective.aspect), (mat.height * 0.72 + 40) / (2 * Math.tan(vertical))) * 1.22;
      camera.position.copy(target).add(new THREE.Vector3(0, distance * 0.76, distance * 0.65));
    }
    camera.lookAt(target); camera.updateProjectionMatrix(); controls.target.copy(target); controls.update(); dirty = true;
  }
  function setMode(next) {
    mode = next; controls?.dispose(); camera = mode === "2d" ? orthographic : perspective;
    camera.up.set(0, mode === "2d" ? 0 : 1, mode === "2d" ? -1 : 0);
    controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true; controls.dampingFactor = 0.12; controls.enableRotate = mode === "3d";
    controls.screenSpacePanning = mode === "2d"; controls.minPolarAngle = mode === "2d" ? 0 : 0.02; controls.maxPolarAngle = mode === "2d" ? Math.PI : Math.PI * 0.48;
    controls.minDistance = 35; controls.maxDistance = 900; controls.minZoom = 0.5; controls.maxZoom = 8;
    controls.enabled = !editing;
    controls.addEventListener("change", () => { dirty = true; });
    controls.addEventListener("start", onInteract);
    fit();
  }
  function addLine(parent, points, color, opacity = 1, loop = false) {
    if (points.length < 2) return;
    const material = new THREE.LineBasicMaterial({ color, transparent: opacity < 1, opacity, depthTest: false });
    const geometry = new THREE.BufferGeometry().setFromPoints(points);
    const line = loop ? new THREE.LineLoop(geometry, material) : new THREE.Line(geometry, material);
    line.renderOrder = 5; parent.add(line); return line;
  }
  function areaZone(area) {
    const r = -(area.rotation || 0) * Math.PI / 180;
    const points = [[0, 0], [area.width, 0], [area.width, area.length], [0, area.length]].map(([x, y]) =>
      new THREE.Vector3(area.x + Math.cos(r) * x - Math.sin(r) * y, 0.5, -(area.y + Math.sin(r) * x + Math.cos(r) * y)));
    const line = addLine(zones, points, 0xffb000, 1, true); if (line) { line.visible = false; zoneLines.set(area.key, line); }
  }
  function loadMat(snapshot) {
    const token = ++generation; mat = snapshot.mat; areaRef = snapshot.areas;
    for (const group of [board, models, zones]) clearGroup(group);
    modelEntries = []; zoneLines.clear(); walls = new THREE.Group(); grid = new THREE.Group(); board.add(walls, grid);
    loadedCount = 0; modelErrors = 0; totalModels = snapshot.areas.filter(area => area.model).length;
    pathKey = "";
    const w = mat.width, h = mat.height;
    const baseMaterial = new THREE.MeshStandardMaterial({ color: 0x414954, roughness: 0.9 });
    mesh(new THREE.BoxGeometry(w + 4, 2, h + 4), baseMaterial, board, w / 2, -1.05, -h / 2).receiveShadow = true;
    const surfaceMaterial = new THREE.MeshBasicMaterial({ color: mat.image ? 0xffffff : 0xdce5d8, toneMapped: false });
    const surface = mesh(new THREE.PlaneGeometry(w, h), surfaceMaterial, board, w / 2, 0.03, -h / 2); surface.rotation.x = -Math.PI / 2;
    if (mat.image) textureLoader.load(mat.image, texture => {
      if (token !== generation || disposed) { texture.dispose(); return; }
      texture.colorSpace = THREE.SRGBColorSpace; texture.anisotropy = Math.min(8, renderer.capabilities.getMaxAnisotropy());
      surfaceMaterial.map = texture; surfaceMaterial.needsUpdate = true; dirty = true;
    }, undefined, () => { if (token === generation) onProgress("Mat photo unavailable; mission models remain available."); });
    const shadow = mesh(new THREE.PlaneGeometry(w, h), new THREE.ShadowMaterial({ opacity: 0.25 }), board, w / 2, 0.05, -h / 2);
    shadow.rotation.x = -Math.PI / 2; shadow.receiveShadow = true;
    const wallMaterial = new THREE.MeshStandardMaterial({ color: 0x303844, roughness: 0.7 });
    for (const z of [1.5, -h - 1.5]) mesh(new THREE.BoxGeometry(w + 5, 7.7, 2.5), wallMaterial, walls, w / 2, 3.8, z).castShadow = true;
    for (const x of [-1.5, w + 1.5]) mesh(new THREE.BoxGeometry(2.5, 7.7, h + 5), wallMaterial, walls, x, 3.8, -h / 2).castShadow = true;
    for (let x = 0; x <= w; x += 10) addLine(grid, [new THREE.Vector3(x, 0.08, 0), new THREE.Vector3(x, 0.08, -h)], 0x254056, 0.22);
    for (let y = 0; y <= h; y += 10) addLine(grid, [new THREE.Vector3(0, 0.08, -y), new THREE.Vector3(w, 0.08, -y)], 0x254056, 0.22);
    for (const area of snapshot.areas) areaZone(area);
    light.target.position.set(w / 2, 0, -h / 2); light.position.set(w * 0.25, 260, 100);
    const downloads = new Map();
    function progress() {
      if (token !== generation) return;
      onProgress(totalModels ? `3D models ${loadedCount}/${totalModels}${modelErrors ? ` · ${modelErrors} unavailable` : ""}` : snapshot.areas.length ? "Photo reference · mission locations" : "Practice field");
    }
    progress();
    for (const area of snapshot.areas.filter(item => item.model)) {
      const model = area.model;
      if (!downloads.has(model.path)) downloads.set(model.path, loader.loadAsync(model.path));
      downloads.get(model.path).then(gltf => {
        if (token !== generation || disposed) return;
        const object = gltf.scene.clone(true);
        object.traverse(node => {
          if (!node.isMesh) return;
          node.castShadow = true; node.receiveShadow = true;
          node.material = Array.isArray(node.material) ? node.material.map(m => m.clone()) : node.material.clone();
        });
        const root = placeMissionModel(object, area);
        models.add(root); root.updateMatrixWorld(true);
        const worldBox = new THREE.Box3().setFromObject(root);
        modelEntries.push({ area, root, box: worldBox });
        loadedCount++; dirty = true; renderer.shadowMap.needsUpdate = true; progress();
      }).catch(error => { if (token === generation) { modelErrors++; progress(); console.warn(`Mission model ${area.label}: ${error.message}`); } });
    }
    // Once an obsolete load settles, release its otherwise unattached geometry.
    Promise.allSettled([...downloads.values()]).then(results => {
      if (token === generation && !disposed) return;
      for (const result of results) if (result.status === "fulfilled") disposeObject(result.value.scene);
    });
    frameWidth = 0; resize(); fit(); renderer.shadowMap.needsUpdate = true; dirty = true;
  }
  function updatePaths(snapshot) {
    const last = snapshot.trail.at(-1);
    const key = [snapshot.routeVersion, snapshot.showRoute, snapshot.traceIndex, snapshot.preview, snapshot.trail.length, last?.[0], last?.[1]].join(":");
    if (key === pathKey) return; pathKey = key; clearGroup(paths);
    if (snapshot.showRoute) for (const move of snapshot.route) {
      if (!move.start_xy || !move.end_xy) continue;
      const a = new THREE.Vector3(move.start_xy[0], 0.35, -move.start_xy[1]), b = new THREE.Vector3(move.end_xy[0], 0.35, -move.end_xy[1]);
      const color = move.type.startsWith("arc") ? 0xb96500 : move.type.startsWith("pivot") ? 0x8458d6 : 0x008dac;
      let points = [a, b];
      if (move.type.startsWith("arc")) {
        const chord = a.distanceTo(b) / 2, dir = move.type.startsWith("arc_rev") ? -1 : 1, angle = move.start_heading * Math.PI / 180;
        const control = a.clone().add(new THREE.Vector3(dir * chord * Math.sin(angle), 0, -dir * chord * Math.cos(angle)));
        points = new THREE.QuadraticBezierCurve3(a, control, b).getPoints(20);
      }
      addLine(paths, points, color);
    }
    if (snapshot.preview) addLine(paths, snapshot.trace.slice(0, snapshot.traceIndex + 1).map(p => new THREE.Vector3(p[1], 0.5, -p[2])), 0x8752d8);
    else addLine(paths, snapshot.trail.map(p => new THREE.Vector3(p[0], 0.4, -p[1])), 0xb88200, 0.8);
    dirty = true;
  }
  function setRay(p) {
    mouse.set(p.x / Math.max(frameWidth, 1) * 2 - 1, -p.y / Math.max(frameHeight, 1) * 2 + 1);
    raycaster.setFromCamera(mouse, camera);
  }
  function unproject(p) { setRay(p); return raycaster.ray.intersectPlane(plane, hit) ? { x: hit.x, y: -hit.z } : null; }
  function project(p, height = 0) {
    point.set(p.x, height, -p.y).project(camera);
    return { x: (point.x + 1) / 2 * frameWidth, y: (1 - point.y) / 2 * frameHeight, behind: point.z < -1 || point.z > 1 };
  }
  function highlight(key) {
    if (key === hoverKey) return; hoverKey = key;
    for (const [id, line] of zoneLines) line.visible = id === key;
    for (const entry of modelEntries) entry.root.traverse(node => {
      if (!node.isMesh) return;
      for (const material of (Array.isArray(node.material) ? node.material : [node.material])) material.emissive?.setHex(entry.area.key === key ? 0x493200 : 0x000000);
    });
    dirty = true;
  }
  let lastPick = 0;
  renderer.domElement.addEventListener("pointermove", event => {
    if (event.buttons || editing || performance.now() - lastPick < 65) return;
    lastPick = performance.now(); const rect = renderer.domElement.getBoundingClientRect();
    setRay({ x: event.clientX - rect.left, y: event.clientY - rect.top });
    let nearest = Infinity, selected = null;
    if (getState().models) for (const entry of modelEntries) {
      if (raycaster.ray.intersectBox(entry.box, hit)) {
        const distance = raycaster.ray.origin.distanceToSquared(hit);
        if (distance < nearest) { nearest = distance; selected = entry.area; }
      }
    }
    if (!selected && raycaster.ray.intersectPlane(plane, hit)) selected = (areaRef || []).find(area => G.contains(area, { x: hit.x, y: -hit.z }));
    onHover(selected);
  });
  renderer.domElement.addEventListener("pointerleave", () => onHover(null));
  renderer.domElement.addEventListener("pointerdown", () => { renderer.domElement.focus({ preventScroll: true }); });
  renderer.domElement.addEventListener("webglcontextlost", event => { event.preventDefault(); onProgress("3D context interrupted. Reload to restore the field."); });
  const observer = new ResizeObserver(resize); observer.observe(wrap);
  setMode(mode);
  let previousState = "";
  function animate() {
    if (disposed) return;
    animation = requestAnimationFrame(animate);
    if (document.hidden) return;
    const snapshot = getState();
    if (snapshot.mat !== mat || snapshot.areas !== areaRef) loadMat(snapshot);
    resize(); controls.update();
    if (snapshot.theme !== theme) { theme = snapshot.theme; scene.background = new THREE.Color(theme === "light" ? 0xe3eaf0 : 0x111a27); dirty = true; }
    const pose = snapshot.pose, size = snapshot.robotSize;
    const visualKey = [pose.x, pose.y, pose.heading, snapshot.start.x, snapshot.start.y, size.width_cm, size.length_cm, size.height_cm, snapshot.models, snapshot.walls, snapshot.grid, snapshot.editing].join(":");
    if (visualKey !== previousState) {
      previousState = visualKey; robot.position.set(pose.x, 0.2, -pose.y); robot.rotation.y = -THREE.MathUtils.degToRad(pose.heading || 0);
      robot.scale.set(size.width_cm / 16, size.height_cm / 12, size.length_cm / 20);
      startFootprint.position.set(snapshot.start.x, 0, -snapshot.start.y); startFootprint.scale.set(size.width_cm / 16, 1, size.length_cm / 20);
      walls.visible = snapshot.walls; grid.visible = snapshot.grid; models.visible = snapshot.models;
      dirty = true; renderer.shadowMap.needsUpdate = true;
    }
    updatePaths(snapshot);
    if (dirty) { renderer.render(scene, camera); dirty = false; }
  }
  animate();
  return { project, unproject, setMode, fit, highlight,
    setEditing(value) { editing = value; controls.enabled = !value; },
    modelHeight(key) { return modelEntries.find(item => item.area.key === key)?.box.max.y || 0; },
    stats() { return { mode, loaded: loadedCount, total: totalModels, failed: modelErrors, triangles: renderer.info.render.triangles, size: getState().robotSize }; },
    dispose() { disposed = true; generation++; cancelAnimationFrame(animation); observer.disconnect(); controls.dispose(); draco.dispose(); disposeObject(scene); renderer.dispose(); renderer.domElement.remove(); },
  };
}
