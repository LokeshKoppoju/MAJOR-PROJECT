import * as THREE from './vendor/three/three.module.js';
import {OrbitControls} from './vendor/three/OrbitControls.js';

let renderer, scene, camera, controls, host, meshes = [], generation = 0, observer;
let selectedMesh = null;
const colors = {
  FREE: 0x0fa4af,
  HELD: 0x964734,
  BOOKED: 0xafdde5,
  OCCUPIED: 0x003135,
  UNAVAILABLE: 0x879b9d,
};
const clamp = (value, min, max) => Math.min(max, Math.max(min, value));

function dispose() {
  if (scene) scene.traverse(object => {
    object.geometry?.dispose();
    if (object.material) {
      for (const material of [].concat(object.material)) {
        material.map?.dispose();
        material.dispose();
      }
    }
  });
  controls?.dispose();
  renderer?.dispose();
  observer?.disconnect();
  host?.replaceChildren();
  meshes = [];
  selectedMesh = null;
}

function label(text, x, y, z, scale = 2.8) {
  const canvas = document.createElement('canvas');
  canvas.width = 320;
  canvas.height = 72;
  const context = canvas.getContext('2d');
  context.fillStyle = '#ffffff';
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.fillStyle = '#193d32';
  context.font = 'bold 28px sans-serif';
  context.textAlign = 'center';
  context.fillText(String(text).slice(0, 24), 160, 48);
  const texture = new THREE.CanvasTexture(canvas);
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({map: texture, transparent: true}));
  sprite.position.set(x, y, z);
  sprite.scale.set(scale, scale * 0.25, 1);
  scene.add(sprite);
  return sprite;
}

function box(width, height, depth, color, x, y, z) {
  const mesh = new THREE.Mesh(
    new THREE.BoxGeometry(width, height, depth),
    new THREE.MeshStandardMaterial({color, roughness: 0.82}),
  );
  mesh.position.set(x, y, z);
  scene.add(mesh);
  return mesh;
}

function slotGrid(slots) {
  const zoneNames = [...new Set(slots.map(slot => String(slot.zone || 'A')))].sort();
  const zones = new Map();
  for (const zoneName of zoneNames) {
    const rows = slots.filter(slot => String(slot.zone || 'A') === zoneName);
    const measuredWidths = rows.map(slot => Number(slot.dimensions?.width_m)).filter(Number.isFinite);
    const measuredLengths = rows.map(slot => Number(slot.dimensions?.length_m)).filter(Number.isFinite);
    const bayWidth = clamp(measuredWidths.length ? Math.max(...measuredWidths) : 2.7, 2.3, 4.5);
    const bayLength = clamp(measuredLengths.length ? Math.max(...measuredLengths) : 4.8, 4.0, 7.0);
    const stepX = bayWidth * 1.2 + 1.0;
    const stepZ = bayLength * 1.2 + 1.2;
    const columns = Math.max(1, Math.ceil(Math.sqrt(rows.length * 1.45)));
    const positions = rows.map((slot, index) => ({
      slot,
      column: Number.isInteger(slot.position?.column) && slot.position.column > 0
        ? slot.position.column - 1 : index % columns,
      row: Number.isInteger(slot.position?.row) && slot.position.row > 0
        ? slot.position.row - 1 : Math.floor(index / columns),
      width: clamp(Number(slot.dimensions?.width_m) || bayWidth, 2.3, 4.5) * 1.15,
      length: clamp(Number(slot.dimensions?.length_m) || bayLength, 4.0, 7.0) * 1.15,
    }));
    const maxColumn = Math.max(0, ...positions.map(position => position.column));
    const maxRow = Math.max(0, ...positions.map(position => position.row));
    zones.set(zoneName, {
      positions,
      width: (maxColumn + 1) * stepX + 2.5,
      depth: (maxRow + 1) * stepZ + 2.5,
      stepX,
      stepZ,
    });
  }

  let zoneOffset = 0;
  const placed = [];
  for (const [zoneName, layout] of zones) {
    for (const item of layout.positions) {
      placed.push({
        ...item,
        zone: zoneName,
        x: zoneOffset + item.column * layout.stepX,
        z: item.row * layout.stepZ,
      });
    }
    zoneOffset += layout.width + 5;
  }
  return {placed, width: Math.max(12, zoneOffset - 5), depth: Math.max(12, ...[...zones.values()].map(z => z.depth))};
}

function fitCamera(width, depth) {
  const span = Math.max(width, depth, 12);
  const centerX = width / 2;
  const centerZ = depth / 2;
  camera.position.set(centerX + span * 0.24, Math.max(16, span * 0.82), centerZ + span * 0.9);
  camera.near = 0.1;
  camera.far = Math.max(1000, span * 8);
  camera.updateProjectionMatrix();
  controls.target.set(centerX, 0, centerZ);
  controls.minDistance = 7;
  controls.maxDistance = Math.max(80, span * 3.5);
  controls.maxPolarAngle = Math.PI / 2 - 0.05;
  controls.update();
}

window.parkflowDraw3D = (data, floor, zone, onSelect, onHover) => {
  host = document.getElementById('parking3D');
  if (!host) return;
  dispose();
  const id = ++generation;
  const slots = (Array.isArray(data?.slots) ? data.slots : []).filter(slot =>
    slot.floor === floor && (!zone || slot.zone === zone));
  if (!slots.length) {
    host.hidden = true;
    return;
  }
  host.hidden = false;

  try {
    const width = host.clientWidth || 700;
    const height = host.clientHeight || 420;
    renderer = new THREE.WebGLRenderer({antialias: true, alpha: false});
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
    renderer.setSize(width, height);
    renderer.domElement.tabIndex = 0;
    renderer.domElement.setAttribute('role', 'img');
    renderer.domElement.setAttribute('aria-label', `Interactive schematic parking layout, floor ${floor}${zone ? `, zone ${zone}` : ''}. Use the accessible slot list below for keyboard navigation.`);
    renderer.domElement.style.display = 'block';
    renderer.domElement.style.width = '100%';
    renderer.domElement.style.height = '100%';
    host.append(renderer.domElement);

    scene = new THREE.Scene();
    scene.background = new THREE.Color('#e6f4f6');
    camera = new THREE.PerspectiveCamera(45, width / height, 0.1, 2000);
    scene.add(new THREE.HemisphereLight(0xffffff, 0x48664b, 2));
    const light = new THREE.DirectionalLight(0xffffff, 2);
    light.position.set(10, 30, 10);
    scene.add(light);

    const layout = slotGrid(slots);
    const {placed} = layout;
    const maxWidth = Math.max(layout.width, ...placed.map(item => item.x + item.width + 3));
    const maxDepth = Math.max(layout.depth, ...placed.map(item => item.z + item.length + 3));
    box(maxWidth + 8, 0.3, maxDepth + 8, 0xc0d6d8, maxWidth / 2 - 2, -0.22, maxDepth / 2 - 2);

    let activeZone = null;
    for (const item of placed) {
      if (activeZone !== item.zone) {
        activeZone = item.zone;
        const first = placed.find(row => row.zone === item.zone);
        label(`ZONE ${item.zone}`, first.x + 2, 1.8, -3.0, 4.2);
      }
      const mesh = box(item.width, 0.18, item.length,
        colors[item.slot.state] ?? colors.UNAVAILABLE,
        item.x + item.width / 2, 0.12, item.z + item.length / 2);
      mesh.userData.slot = item.slot;
      mesh.userData.baseColor = colors[item.slot.state] ?? colors.UNAVAILABLE;
      meshes.push(mesh);
      label(item.slot.slot_code, item.x + item.width / 2, 0.68, item.z + item.length / 2, 2.8);
      if ((item.slot.features || []).includes('EV')) {
        const chargerAvailable = item.slot.charger?.status === 'AVAILABLE';
        box(0.35, 1.05, 0.35, chargerAvailable ? 0x197b70 : 0x84918d,
          item.x + item.width - 0.35, 0.75, item.z + 0.55);
        label(chargerAvailable ? 'EV READY' : 'EV STATUS',
          item.x + item.width - 0.35, 1.65, item.z + 0.55, 2.2);
      }
    }

    camera.aspect = width / height;
    controls = new OrbitControls(camera, renderer.domElement);
    fitCamera(maxWidth + 8, maxDepth + 8);

    const draw = () => {
      if (id === generation && renderer && scene && camera) renderer.render(scene, camera);
    };
    controls.addEventListener('change', draw);
    let pointerDown = null;
    let hoveredCode = null;
    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    const hitAt = event => {
      const rect = renderer.domElement.getBoundingClientRect();
      pointer.set((event.clientX - rect.left) / rect.width * 2 - 1,
        -((event.clientY - rect.top) / rect.height) * 2 + 1);
      raycaster.setFromCamera(pointer, camera);
      return raycaster.intersectObjects(meshes, false)[0]?.object || null;
    };

    renderer.domElement.addEventListener('pointerdown', event => {
      pointerDown = [event.clientX, event.clientY];
    });
    renderer.domElement.addEventListener('pointerup', event => {
      if (!pointerDown || Math.hypot(event.clientX - pointerDown[0], event.clientY - pointerDown[1]) > 5) return;
      const hit = hitAt(event);
      if (!hit) return;
      if (selectedMesh) selectedMesh.material.emissive.setHex(0);
      selectedMesh = hit;
      selectedMesh.material.emissive.setHex(0x204939);
      onSelect?.(hit.userData.slot);
      draw();
    });
    renderer.domElement.addEventListener('pointermove', event => {
      if (event.buttons) return;
      const hit = hitAt(event);
      const code = hit?.userData?.slot?.slot_code || null;
      renderer.domElement.style.cursor = hit ? 'pointer' : 'grab';
      if (code !== hoveredCode) {
        hoveredCode = code;
        if (hit) onHover?.(hit.userData.slot);
      }
    });
    renderer.domElement.addEventListener('keydown', event => {
      if (!['ArrowRight', 'ArrowDown', 'ArrowLeft', 'ArrowUp', 'Enter', ' '].includes(event.key)) return;
      event.preventDefault();
      const current = Math.max(0, meshes.indexOf(selectedMesh));
      const next = event.key === 'ArrowLeft' || event.key === 'ArrowUp'
        ? (current - 1 + meshes.length) % meshes.length
        : (current + 1) % meshes.length;
      if (selectedMesh) selectedMesh.material.emissive.setHex(0);
      selectedMesh = meshes[next];
      selectedMesh.material.emissive.setHex(0x204939);
      onSelect?.(selectedMesh.userData.slot);
      draw();
    });

    observer = new ResizeObserver(() => {
      if (id !== generation || !host.clientWidth) return;
      renderer.setSize(host.clientWidth, host.clientHeight || 420);
      camera.aspect = host.clientWidth / (host.clientHeight || 420);
      camera.updateProjectionMatrix();
      draw();
    });
    observer.observe(host);
    draw();
  } catch (error) {
    console.warn('Parking 3D renderer unavailable:', error.message);
    dispose();
    host.hidden = true;
    const info = document.getElementById('layoutInfo');
    if (info) info.textContent = '3D is unavailable on this device. Use the floor layout and accessible space list below.';
  }
};

window.parkflowDispose3D = () => {
  generation++;
  dispose();
};
