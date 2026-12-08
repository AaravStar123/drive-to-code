/* Shared centimeter geometry for canvas, WebGL, hover targets and start dragging. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.FieldGeometry = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";
  function viewport(width, height, field) {
    const scale = Math.min((width - 28) / field.w, (height - 28) / field.h);
    return { ox: (width - field.w * scale) / 2, oy: (height - field.h * scale) / 2, scale, w: field.w, h: field.h, width, height };
  }
  function clamp(point, field) {
    return { x: Math.round(Math.max(0, Math.min(field.w, point.x)) * 10) / 10,
      y: Math.round(Math.max(0, Math.min(field.h, point.y)) * 10) / 10 };
  }
  function project(frame, point) { return { x: frame.ox + point.x * frame.scale, y: frame.oy + (frame.h - point.y) * frame.scale }; }
  function unproject(frame, point) { return clamp({ x: (point.x - frame.ox) / frame.scale, y: frame.h - (point.y - frame.oy) / frame.scale }, frame); }
  function areaCenter(area, offset = [0, 0]) {
    const r = (area.rotation || 0) * Math.PI / 180, x = area.width / 2 + offset[0], y = area.length / 2 + offset[1];
    return { x: area.x + Math.cos(r) * x + Math.sin(r) * y, y: area.y - Math.sin(r) * x + Math.cos(r) * y };
  }
  function contains(area, point) {
    const r = (area.rotation || 0) * Math.PI / 180, dx = point.x - area.x, dy = point.y - area.y;
    const x = Math.cos(r) * dx - Math.sin(r) * dy, y = Math.sin(r) * dx + Math.cos(r) * dy;
    return x >= 0 && x <= area.width && y >= 0 && y <= area.length;
  }
  return { viewport, clamp, project, unproject, areaCenter, contains };
});
