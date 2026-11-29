/* ForestGuard Gazette — deck controller
   Plain script (no modules) so index.html works when opened straight from disk. */
(function () {
  "use strict";

  var W = 1600, H = 900, HALF = W / 2;
  var FLIP_MS = 1150;
  var SEAM = 2;
  var EASE = "cubic-bezier(.55,.06,.22,1)";

  var stage = document.getElementById("stage");
  var pages = Array.prototype.slice.call(stage.querySelectorAll(".page"));
  var prevBtn = document.getElementById("prev");
  var nextBtn = document.getElementById("next");
  var labelSection = document.getElementById("pageSection");
  var labelCount = document.getElementById("pageCount");

  var reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var current = 0;
  var running = null; // { animations: [], finish: fn }

  /* ---------- fit the 1600×900 canvas to the window ---------- */

  function fit() {
    var full = document.body.classList.contains("is-fullscreen");
    var gutter = full ? 0 : (window.innerWidth < 700 ? 16 : 40);
    var pagerH = full ? 0 : 64;
    var availW = window.innerWidth - gutter * 2;
    var availH = window.innerHeight - pagerH - gutter;
    var s = Math.min(availW / W, availH / H);
    stage.style.position = "absolute";
    stage.style.left = "50%";
    stage.style.top = full ? "50%" : (gutter / 2 + (window.innerHeight - pagerH - gutter / 2) / 2) + "px";
    stage.style.transform = "translate(-50%, -50%) scale(" + s + ")";
  }

  /* ---------- helpers ---------- */

  function el(cls, styles) {
    var d = document.createElement("div");
    d.className = cls;
    if (styles) for (var k in styles) d.style[k] = styles[k];
    return d;
  }

  // A half-width window onto a copy of `page`, showing its left or right half.
  function halfOf(page, side) {
    var wrap = el("turn__half turn__half--" + side);
    var copy = page.cloneNode(true);
    copy.removeAttribute("aria-label");
    copy.setAttribute("aria-hidden", "true");
    copy.classList.add("is-current");
    wrap.appendChild(copy);
    return wrap;
  }

  function shade(gradient) {
    return el("turn__shade", { background: gradient });
  }

  function updateChrome() {
    var p = pages[current];
    labelSection.textContent = p.getAttribute("data-section") || "";
    labelCount.textContent = (current + 1) + " / " + pages.length;
    prevBtn.disabled = current === 0;
    nextBtn.disabled = current === pages.length - 1;
    pages.forEach(function (pg, i) { pg.setAttribute("aria-hidden", i === current ? "false" : "true"); });
    try { history.replaceState(null, "", "#" + (current + 1)); } catch (e) { /* file:// in some browsers */ }
  }

  function show(index) {
    pages.forEach(function (pg, i) { pg.classList.toggle("is-current", i === index); });
  }

  // Pages with an entrance (news collage, client logos) play it once they are fully
  // on screen, and reset when left so they play again on the next visit.
  function play(index) {
    pages.forEach(function (pg, i) {
      pg.classList.toggle("is-played", i === index);
      // stop any film on a page we have left
      if (i !== index) pg.querySelectorAll("video").forEach(function (v) { v.pause(); });
    });
    // start the film from the top when its page opens; if the browser blocks sound, play muted
    pages[index].querySelectorAll("video").forEach(function (v) {
      try { v.currentTime = 0; } catch (e) {}
      var p = v.play();
      if (p && p.catch) p.catch(function () { v.muted = true; v.play().catch(function () {}); });
    });
  }

  /* ---------- the page turn, hinged on the centre fold ---------- */

  function turnTo(target) {
    if (target < 0 || target >= pages.length || target === current) return;
    if (running) running.finish();

    var from = pages[current];
    var to = pages[target];
    var forward = target > current;
    current = target;

    if (reduceMotion || !stage.animate) {
      show(target);
      play(target);
      if (to.animate) to.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 220, easing: "ease-out" });
      updateChrome();
      return;
    }

    // forward: the right half of the old page lifts and folds over to the left.
    // backward: the left half of the old page folds over to the right.
    var stillSide = forward ? "left" : "right";
    var leafSide = forward ? "right" : "left";
    var stillLeft = forward ? 0 : HALF;
    var leafLeft = forward ? HALF : 0;
    var revealLeft = forward ? HALF : 0;
    var angle = forward ? -180 : 180;
    var toSpine = forward ? "to right" : "to left"; // gradient direction pointing away from the fold

    var layer = el("turn");

    // half of the old page that stays put until the leaf lands on it
    var still = halfOf(from, stillSide);
    // run it SEAM px past the fold, under the leaf: two edges that only meet there
    // let the page underneath show through as a hairline
    still.style.left = (forward ? stillLeft : stillLeft - SEAM) + "px";
    still.style.width = (HALF + SEAM) + "px";
    if (!forward) still.firstChild.style.left = (SEAM - HALF) + "px";
    var trimmed = forward ? "inset(0 " + SEAM + "px 0 0)" : "inset(0 0 0 " + SEAM + "px)";
    var stillShade = shade("linear-gradient(" + (forward ? "to left" : "to right") + ", rgba(20,18,14,.45), rgba(20,18,14,.08) 60%, transparent)");
    still.appendChild(stillShade);

    // shadow cast by the lifted leaf onto the newly revealed half
    var revealShade = shade("linear-gradient(" + toSpine + ", rgba(20,18,14,.55), rgba(20,18,14,.18) 35%, transparent 75%)");
    revealShade.style.left = revealLeft + "px";
    revealShade.style.right = "auto";
    revealShade.style.width = HALF + "px";

    // the turning leaf: old half on the front, new page's opposite half on the back
    var leaf = el("turn__leaf");
    leaf.style.left = leafLeft + "px";
    leaf.style.transformOrigin = (forward ? "0%" : "100%") + " 50%";

    var front = el("turn__face turn__face--front");
    front.appendChild(halfOf(from, leafSide));
    var frontShade = shade("linear-gradient(" + toSpine + ", rgba(20,18,14,.05), rgba(20,18,14,.5))");
    front.appendChild(frontShade);

    var back = el("turn__face turn__face--back");
    back.appendChild(halfOf(to, stillSide));
    var backShade = shade("linear-gradient(" + (forward ? "to left" : "to right") + ", rgba(20,18,14,.06), rgba(20,18,14,.45))");
    back.appendChild(backShade);

    // gloss that sweeps across the leaf as it passes vertical
    var gloss = shade("linear-gradient(" + toSpine + ", transparent 30%, rgba(255,255,255,.28) 55%, transparent 80%)");
    front.appendChild(gloss);

    leaf.appendChild(front);
    leaf.appendChild(back);
    layer.appendChild(still);
    layer.appendChild(revealShade);
    layer.appendChild(leaf);

    // new page sits underneath; old page is now represented by the copies
    show(target);
    stage.appendChild(layer);

    var opts = { duration: FLIP_MS, easing: EASE, fill: "forwards" };
    var anims = [
      // drop the overlap once the leaf is past vertical and no longer covers it
      still.animate([
        { clipPath: "inset(0 0 0 0)" },
        { clipPath: "inset(0 0 0 0)", offset: 0.5 },
        { clipPath: trimmed, offset: 0.5 },
        { clipPath: trimmed }
      ], opts),
      leaf.animate([
        // pure rotation about the fold: any translateZ here slides the leaf off the
        // spine mid-turn and opens a gap that shows the old page underneath
        { transform: "rotateY(0deg)" },
        { transform: "rotateY(" + angle + "deg)" }
      ], opts),
      frontShade.animate([{ opacity: 0 }, { opacity: 1, offset: 0.5 }, { opacity: 1 }], opts),
      gloss.animate([{ opacity: 0 }, { opacity: 1, offset: 0.35 }, { opacity: 0, offset: 0.5 }, { opacity: 0 }], opts),
      backShade.animate([{ opacity: 1 }, { opacity: 1, offset: 0.5 }, { opacity: 0 }], opts),
      // both cast shadows are darkest at the fold, so they must be gone when the leaf
      // stands vertical (or the fold flashes dark as it is uncovered) and at the two
      // ends, where the leaf lies flat on top of them and they can bleed through
      revealShade.animate([{ opacity: 0 }, { opacity: 1, offset: 0.15 }, { opacity: 0, offset: 0.5 }, { opacity: 0 }], opts),
      stillShade.animate([{ opacity: 0 }, { opacity: 0, offset: 0.5 }, { opacity: 1, offset: 0.8 }, { opacity: 0 }], opts)
    ];

    var done = false;
    function finish() {
      if (done) return;
      done = true;
      anims.forEach(function (a) { try { a.cancel(); } catch (e) {} });
      layer.remove();
      running = null;
      play(target);
    }
    running = { finish: finish };
    anims[1].onfinish = finish;

    updateChrome();
  }

  /* ---------- full screen (F) ---------- */

  function toggleFullscreen() {
    var d = document, el = d.documentElement;
    var isFull = d.fullscreenElement || d.webkitFullscreenElement;
    try {
      if (isFull) (d.exitFullscreen || d.webkitExitFullscreen).call(d);
      else (el.requestFullscreen || el.webkitRequestFullscreen).call(el);
    } catch (err) { /* browser refused; nothing to do */ }
  }

  // in full screen the pager hides and the page fills the screen; refit on every change
  function onFullscreenChange() {
    var isFull = !!(document.fullscreenElement || document.webkitFullscreenElement);
    document.body.classList.toggle("is-fullscreen", isFull);
    fit();
  }
  document.addEventListener("fullscreenchange", onFullscreenChange);
  document.addEventListener("webkitfullscreenchange", onFullscreenChange);

  /* ---------- input ---------- */

  prevBtn.addEventListener("click", function () { turnTo(current - 1); });
  nextBtn.addEventListener("click", function () { turnTo(current + 1); });

  document.addEventListener("keydown", function (e) {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.target && e.target.closest && e.target.closest("video")) return; // let the player have its keys
    switch (e.key) {
      case "ArrowRight": case "PageDown": case " ": case "Enter":
        e.preventDefault(); turnTo(current + 1); break;
      case "ArrowLeft": case "PageUp": case "Backspace":
        e.preventDefault(); turnTo(current - 1); break;
      case "Home": e.preventDefault(); turnTo(0); break;
      case "End": e.preventDefault(); turnTo(pages.length - 1); break;
      case "f": case "F": e.preventDefault(); toggleFullscreen(); break;
    }
  });

  // click the left or right half of the paper, like turning a real page
  stage.addEventListener("click", function (e) {
    if (window.getSelection && String(window.getSelection())) return;
    if (e.target.closest("video, a, button")) return; // clicks on the player are not page turns
    var r = stage.getBoundingClientRect();
    turnTo(e.clientX < r.left + r.width / 2 ? current - 1 : current + 1);
  });

  var touchX = null;
  stage.addEventListener("touchstart", function (e) { touchX = e.touches[0].clientX; }, { passive: true });
  stage.addEventListener("touchend", function (e) {
    if (touchX === null) return;
    var dx = e.changedTouches[0].clientX - touchX;
    if (Math.abs(dx) > 40) turnTo(dx < 0 ? current + 1 : current - 1);
    touchX = null;
  });

  window.addEventListener("resize", fit);

  /* ---------- demo video: show a placeholder until assets/demo.mp4 exists ---------- */

  stage.querySelectorAll(".demo-video__frame video").forEach(function (v) {
    function missing() { v.parentNode.classList.add("is-missing"); }
    v.addEventListener("error", missing);
    if (v.error) missing();
  });

  /* ---------- boot ---------- */

  var start = parseInt((location.hash || "").replace("#", ""), 10);
  if (start >= 1 && start <= pages.length) current = start - 1;
  show(current);
  play(current);
  fit();
  updateChrome();
})();
