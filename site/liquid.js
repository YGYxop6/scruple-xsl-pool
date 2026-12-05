/* ============================================================================
   liquid.js — motion for the glass skin. No framework, no inline script
   (the site's CSP only allows same-origin files).
   - nav pill that springs to the active item
   - pointer-tracked highlight on glass panels
   - numbers tick when they change
   - charts draw on first paint
   - sections reveal once
   Every behaviour is skipped when the visitor asks for reduced motion.
   ========================================================================== */
(function () {
  "use strict";

  var reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var coarse = window.matchMedia("(hover: none)").matches;

  /* ---------------- nav pill ---------------- */
  function initNavPill() {
    var nav = document.querySelector(".top nav");
    if (!nav) return;
    var links = Array.prototype.filter.call(nav.querySelectorAll("a"), function (a) {
      return (a.getAttribute("data-i18n") || "").indexOf("nav.") === 0;
    });
    if (!links.length) return;

    var pill = document.createElement("span");
    pill.className = "nav-pill";
    nav.insertBefore(pill, nav.firstChild);
    if (reduce) pill.style.transition = "none";

    function move(link, instant) {
      if (!link || !link.offsetWidth) { pill.style.opacity = "0"; return; }
      pill.style.opacity = "1";
      var w = link.offsetWidth, h = link.offsetHeight;
      if (instant) pill.style.transition = "none";
      pill.style.width = w + "px";
      pill.style.height = h + "px";
      pill.style.transform = "translate(" + link.offsetLeft + "px," + link.offsetTop + "px)";
      if (instant) { void pill.offsetWidth; pill.style.transition = ""; }
    }

    function active() {
      return nav.querySelector("a.on") || links[0];
    }

    move(active(), true);
    // the pill follows the pointer across the nav, then springs back to the
    // page you are actually on — the little bit of physics iOS menus have
    Array.prototype.forEach.call(links, function (a) {
      a.addEventListener("mouseenter", function () { if (!reduce) move(a); });
    });
    nav.addEventListener("mouseleave", function () { move(active()); });
    window.addEventListener("resize", function () { move(active(), true); });
    // the i18n pass rewrites labels, which changes widths
    setTimeout(function () { move(active(), true); }, 400);
  }

  /* ---------------- pointer highlight ---------------- */
  function initPointer() {
    if (reduce || coarse) return;
    var raf = 0, pending = null;
    document.addEventListener("pointermove", function (e) {
      var el = e.target.closest ? e.target.closest(".tile, .card, .aside, .calc-card") : null;
      if (!el) return;
      pending = { el: el, x: e.clientX, y: e.clientY };
      if (raf) return;
      raf = requestAnimationFrame(function () {
        raf = 0;
        if (!pending) return;
        var r = pending.el.getBoundingClientRect();
        pending.el.style.setProperty("--mx", (pending.x - r.left) + "px");
        pending.el.style.setProperty("--my", (pending.y - r.top) + "px");
        pending = null;
      });
    }, { passive: true });
  }

  /* ---------------- numbers tick ---------------- */
  function tick(el) {
    if (reduce || !el) return;
    el.classList.remove("tick");
    void el.offsetWidth;
    el.classList.add("tick");
  }

  function initTicks() {
    var targets = document.querySelectorAll(".tile .v, .srow .sv, .co .v, .price");
    Array.prototype.forEach.call(targets, function (el) {
      var last = el.textContent;
      var mo = new MutationObserver(function () {
        var now = el.textContent;
        if (now !== last) { last = now; tick(el); }
      });
      mo.observe(el, { childList: true, characterData: true, subtree: true });
    });
  }

  /* ---------------- charts draw ---------------- */
  function drawPath(path) {
    if (reduce || !path || !path.getTotalLength) return;
    var len;
    try { len = path.getTotalLength(); } catch (e) { return; }
    if (!len) return;
    // stretched SVGs (preserveAspectRatio=none) can report a length shorter than
    // the painted path; a generous dash length leaves no gap at the far end
    len = Math.max(len, 4000);
    path.style.strokeDasharray = len;
    path.style.strokeDashoffset = len;
    path.style.animation = "draw 1.5s cubic-bezier(.16,1,.3,1) .15s both";
  }

  function initCharts() {
    // inline charts are already in the DOM; the price chart is built later
    Array.prototype.forEach.call(document.querySelectorAll(".chart .line"), drawPath);
    var box = document.querySelector("#chart, .chartbox svg");
    if (box && !reduce) {
      var mo = new MutationObserver(function () {
        var p = box.querySelector('path[stroke]:not([stroke="none"])');
        if (p) { mo.disconnect(); drawPath(p); }
      });
      mo.observe(box, { childList: true, subtree: true });
    }
  }

  /* ---------------- reveal on scroll ---------------- */
  function initReveal() {
    var els = document.querySelectorAll(".card, .tile, .term, .aside, .calc-card");
    if (reduce || !("IntersectionObserver" in window)) return;
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (en.isIntersecting) { en.target.classList.add("in"); io.unobserve(en.target); }
      });
    }, { rootMargin: "0px 0px -8% 0px", threshold: .06 });
    Array.prototype.forEach.call(els, function (el, i) {
      el.classList.add("rv");
      el.style.transitionDelay = Math.min(i * 28, 240) + "ms";
      io.observe(el);
    });
  }

  function boot() {
    initNavPill();
    initPointer();
    initTicks();
    initCharts();
    initReveal();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
