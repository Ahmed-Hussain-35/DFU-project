/* DFU motion layer — clean splash + reveal animations without interfering with React nav/tabs */
(function () {
  "use strict";
  var reduce = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  var $ = function (s) { return document.querySelector(s); };
  var root = $("#root"), splash = $("#fx-splash");

  var t0 = Date.now();
  (function wait() {
    if (!splash) return;
    if ((root && root.children.length && Date.now() - t0 > 700) || Date.now() - t0 > 5000) {
      splash.classList.add("fx-done");
      setTimeout(function () { if (splash.parentNode) splash.remove(); }, 600);
    } else {
      setTimeout(wait, 80);
    }
  })();

  function sync() {
    if (reduce) return;
    document.querySelectorAll(".viewer").forEach(function (v) {
      var busy = /ANALYZING/.test(v.textContent || "");
      v.classList.toggle("fx-scanning", busy);
      var c = v.querySelector(".canvas");
      if (c) c.classList.toggle("fx-scanning", busy);
    });
  }

  var pend = false;
  if (root) {
    new MutationObserver(function () {
      if (pend) return;
      pend = true;
      requestAnimationFrame(function () { pend = false; sync(); });
    }).observe(root, { childList: true, subtree: true, characterData: true });
  }
  sync();
})();
