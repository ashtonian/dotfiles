// The report's behaviour. render.py puts this file into the report, after the sections' HTML.
//
// The list beside the text marks the section the reader is in and becomes a drawer on a narrow screen. A page that
// is being served asks now and then whether the report was corrected, and offers a reload when it was.
(function () {
  "use strict";
  const R = JSON.parse(document.getElementById("report-data").textContent);
  const served = location.protocol !== "file:";
  const $ = id => document.getElementById(id);
  const header = document.querySelector("header.top");
  const links = [...document.querySelectorAll("nav.side a")];
  const sections = links.map(a => $(a.getAttribute("href").slice(1)));

  function syncTop() { document.documentElement.style.setProperty("--top", Math.round(header.getBoundingClientRect().height) + "px"); }

  // ---- where the reader is -----------------------------------------------------------------------
  // The current section is the last one whose heading has reached the header.
  function spy() {
    const line = header.getBoundingClientRect().height + 24;
    let cur = 0;
    sections.forEach((el, n) => { if (el.getBoundingClientRect().top <= line) cur = n; });
    links.forEach((a, n) => {
      a.classList.toggle("cur", n === cur);
      if (n === cur) a.setAttribute("aria-current", "true"); else a.removeAttribute("aria-current");
    });
  }

  // ---- the list as a drawer ----------------------------------------------------------------------
  function closeNav() { document.body.classList.remove("navopen"); $("navbtn").setAttribute("aria-expanded", "false"); }
  $("navbtn").addEventListener("click", () => {
    const on = document.body.classList.toggle("navopen"); $("navbtn").setAttribute("aria-expanded", String(on));
  });
  $("scrim").addEventListener("click", closeNav);
  links.forEach(a => a.addEventListener("click", closeNav));
  document.addEventListener("keydown", ev => { if (ev.key === "Escape") closeNav(); });

  // ---- a report corrected while it is open -------------------------------------------------------
  async function checkBuild() {
    if (!served) return;
    try {
      const reply = await fetch("api/build", { cache: "no-store" }); if (!reply.ok) return;
      const stale = (await reply.text()).trim() !== R.build;
      if ($("stale").classList.contains("on") !== stale) { $("stale").classList.toggle("on", stale); syncTop(); spy(); }
    } catch (e) { /* the server has stopped: the page stays as it is */ }
  }
  $("reload").addEventListener("click", () => location.reload());

  let waiting = false;
  window.addEventListener("scroll", () => {
    if (waiting) return;
    waiting = true; requestAnimationFrame(() => { waiting = false; spy(); });
  }, { passive: true });
  window.addEventListener("resize", () => { syncTop(); spy(); });
  if (window.ResizeObserver) new ResizeObserver(() => { syncTop(); spy(); }).observe(header);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) checkBuild(); });
  setInterval(checkBuild, 180000);
  syncTop(); spy();
})();
