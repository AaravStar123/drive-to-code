// JavaScript, theme.js: applies the saved or system light/dark theme before first paint.
// Loaded as a blocking <head> script because the page CSP forbids inline scripts.
"use strict";
(function () {
  var saved = null;
  try { saved = localStorage.getItem("drive-recorder.theme"); } catch (e) { /* storage blocked */ }
  var light = saved ? saved === "light" : !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches);
  document.documentElement.dataset.theme = light ? "light" : "dark";
})();
