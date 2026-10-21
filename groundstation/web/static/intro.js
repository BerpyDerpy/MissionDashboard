/*
  Startup animation driver.

  Cosmetic only, and it never holds data back: the dashboard renders underneath
  from the first frame. The intro leaves when both the animation has played and
  the first telemetry frame has been painted, or after MAX_MS regardless, so a
  dead ground station still ends up on the dashboard with its own warnings.

  dashboard.js calls ArkaIntro.ready() on its first render and
  ArkaIntro.status(text) while it cannot reach the server.
*/

(function () {
  const root = document.documentElement;
  const intro = document.getElementById("intro");
  const noop = { ready: function () {}, status: function () {} };

  if (!intro || !root.classList.contains("intro")) {
    if (intro) intro.remove();
    window.ArkaIntro = noop;
    return;
  }

  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const MIN_MS = reduced ? 900 : 2900;
  const MAX_MS = 7000;
  const started = performance.now();
  const logo = document.getElementById("introLogo");
  const status = document.getElementById("introStatus");
  let dataReady = false;
  let finished = false;

  // The SVG is inlined so its parts can be animated. If it cannot be fetched
  // the flat logo fades in instead.
  fetch("/static/assets/arka-logo-parts.svg")
    .then(function (response) {
      if (!response.ok) throw new Error(response.status);
      return response.text();
    })
    .then(function (svg) { logo.innerHTML = svg; })
    .catch(function () {
      logo.innerHTML = '<img src="/static/assets/arka-mark.png" alt="">';
    });

  function maybeFinish() {
    if (dataReady && performance.now() - started >= MIN_MS) finish();
  }

  function finish() {
    if (finished) return;
    finished = true;
    document.removeEventListener("keydown", finish);

    // Fly the logo into its place in the header.
    const target = document.querySelector(".brand-mark");
    if (!reduced && target && logo.firstElementChild) {
      const from = logo.getBoundingClientRect();
      const to = target.getBoundingClientRect();
      const scale = (to.height * 0.95) / from.height;
      const dx = (to.left + to.width / 2) - (from.left + from.width / 2);
      const dy = (to.top + to.height / 2) - (from.top + from.height / 2);
      logo.style.transform = "translate(" + dx + "px, " + dy + "px) scale(" + scale + ")";
    }

    intro.classList.add("leaving");
    root.classList.add("reveal");

    setTimeout(function () {
      root.classList.remove("intro", "reveal");
      intro.remove();
      // Charts drew while hidden; redraw once they are on screen.
      window.dispatchEvent(new Event("resize"));
    }, reduced ? 450 : 1000);
  }

  setTimeout(maybeFinish, MIN_MS);
  setTimeout(finish, MAX_MS);
  intro.addEventListener("click", finish);
  document.addEventListener("keydown", finish);

  window.ArkaIntro = {
    ready: function () {
      if (dataReady) return;
      dataReady = true;
      status.textContent = "Ground station connected";
      status.parentNode.classList.add("ok");
      maybeFinish();
    },
    status: function (text) {
      if (!dataReady) status.textContent = text;
    }
  };
})();
