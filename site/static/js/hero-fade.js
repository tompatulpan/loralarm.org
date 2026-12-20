// Hero fade: the hero block on the home page is sticky ("overlay") – it stands
// still while the rest of the page glides up over it. This script also lets
// the hero fade out and lag slightly behind (parallax) during the first
// scroll pixels, so the content below quickly gets the space.
// Progressive: without a hero element, or on small screens (where the hero is not
// sticky, see layout.css), nothing is done. With prefers-reduced-motion only
// the site header's height is set; no fading or parallax.
(function () {
  "use strict";
  var hero = document.querySelector("header.hero");
  if (!hero || !window.matchMedia) return;

  // Must match the sticky-hero media query in layout.css
  var sticky = window.matchMedia("(min-width: 861px) and (min-height: 640px)");
  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  var siteHeader = document.querySelector("header.site-header");

  var FADE_DISTANCE = 420; // px scrolled before the hero is fully faded
  var LAG_FACTOR = 0.3;    // how much the hero lags behind (0 = no parallax)
  var LAG_MAX = 96;        // cap on the parallax displacement in px

  function reset() {
    hero.style.opacity = "";
    hero.style.transform = "";
    hero.style.visibility = "";
  }

  var ticking = false;
  function update() {
    ticking = false;
    if (siteHeader) {
      document.documentElement.style.setProperty("--header-h", siteHeader.offsetHeight + "px");
    }
    if (!sticky.matches || reduced.matches) { reset(); return; }
    var y = Math.max(window.scrollY, 0);
    var t = Math.min(y / FADE_DISTANCE, 1);
    hero.style.opacity = String(1 - t);
    // Hidden when fully faded, so it does not catch clicks behind the sections
    hero.style.visibility = t >= 1 ? "hidden" : "";
    var lag = Math.min(y * LAG_FACTOR, LAG_MAX);
    hero.style.transform = lag > 0 ? "translateY(" + lag.toFixed(1) + "px)" : "";
  }
  function schedule() {
    if (!ticking) {
      ticking = true;
      requestAnimationFrame(update);
    }
  }
  window.addEventListener("scroll", schedule, { passive: true });
  window.addEventListener("resize", schedule);
  if (sticky.addEventListener) {
    sticky.addEventListener("change", schedule);
    reduced.addEventListener("change", schedule);
  }
  update();
})();
