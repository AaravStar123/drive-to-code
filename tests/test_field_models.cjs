"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const missions = require("../app/web/mats/mission-data.json");
const mats = require("../app/web/field-mats.js");

const modules = Promise.all([
  import("../app/web/vendor/three/three.module.js"),
  import("../app/web/field-3d.js"),
]);
function near(actual, expected) {
  assert.ok(Math.abs(actual - expected) < 1e-9, `${actual} != ${expected}`);
}

test("mission model yaw respects the asset calibration independently of the field angle", async () => {
  const [THREE, { placeMissionModel }] = await modules;
  // Reference orientations from the source model calibration, in world Y-up.
  // An asymmetric marker detects reversed facing even when the bounds are equal.
  for (const [field, key, yaw] of [
    ["fll2026founders", "M01-2", 30],
    ["fll2026founders", "M04-1", -135],
    ["fll2026founders", "M05-0", -90],
    ["fll2026founders", "M06-0", 45],
    ["fll2026founders", "M07-0", 45],
    ["fll2026founders", "M10-1", -120],
    ["fll2025", "M01-0", -90],
    ["fll2025", "M06-0", -135],
    ["fll2025", "M10-0", 90],
    ["fll2025", "M13-0", 45],
  ]) {
    const area = missions[field].areas.find(item => item.key === key);
    const object = new THREE.Mesh(new THREE.BoxGeometry(2, 4, 6));
    placeMissionModel(object, area);
    const center = object.localToWorld(new THREE.Vector3());
    const front = object.localToWorld(new THREE.Vector3(1, 0, 0)).sub(center).normalize();
    near(front.x, Math.cos(yaw * Math.PI / 180));
    near(front.z, -Math.sin(yaw * Math.PI / 180));
  }
});

test("model offsets rotate with the area once, while scaling and grounding preserve the anchor", async () => {
  const [THREE, { placeMissionModel }] = await modules;
  const object = new THREE.Group();
  const body = new THREE.Mesh(new THREE.BoxGeometry(2, 4, 6));
  body.position.set(7, 3, -9); object.add(body);
  const root = placeMissionModel(object, {
    x: 40, y: 50, width: 10, length: 20, rotation: 90,
    model: { scale: 2, rotation: 90, offset: [3, -4, 1.3] },
  });
  const box = new THREE.Box3().setFromObject(root), center = box.getCenter(new THREE.Vector3());
  near(center.x, 46); near(center.z, -42); near(box.min.y, 1.3);
  const size = box.getSize(new THREE.Vector3());
  near(size.x, 4); near(size.y, 8); near(size.z, 12);
});

test("BIOGLOW Founders is the fresh/fallback map and saved map choices still load", () => {
  assert.equal(mats.CATALOG[0].id, "fll2026founders");
  for (const initial of [null, {}, { mat: "removed-map" }]) {
    assert.equal(mats.preferences(initial).mat, "fll2026founders");
  }
  for (const mat of mats.CATALOG) {
    const storage = { getItem: () => JSON.stringify({ mat: mat.id, grid: true }) };
    assert.deepEqual(mats.readPreferences(storage), { mat: mat.id, grid: true });
  }
});
