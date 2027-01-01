// The report's behaviour. render.py puts this file into the report, after the sections' HTML.
//
// The list beside the text marks the section the reader is in and becomes a drawer on a narrow screen. A board's
// cards are regrouped and filtered in place. A page that is being served asks now and then whether the report was
// corrected, and offers a reload when it was.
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

  // ---- boards -----------------------------------------------------------------------------------
  document.querySelectorAll(".board").forEach(board => {
    const order = JSON.parse(board.dataset.fields);
    const cols = board.querySelector(".cols"), count = board.querySelector(".bcount");
    const cards = [...board.querySelectorAll(".bcard")].sort((a, b) => a.dataset.n - b.dataset.n);
    const value = (card, field) => card.getAttribute("data-f-" + field) || "";

    function filter() {
      const wanted = [...board.querySelectorAll(".bfilter")].map(s => [s.dataset.field, s.value]).filter(pair => pair[1]);
      const q = board.querySelector(".bsearch").value.trim().toLowerCase();
      let shown = 0;
      cards.forEach(card => {
        const ok = wanted.every(pair => value(card, pair[0]) === pair[1]) && (!q || card.textContent.toLowerCase().includes(q));
        card.classList.toggle("hidden", !ok);
        if (ok) shown++;
      });
      board.querySelectorAll(".col").forEach(col => {
        const n = col.querySelectorAll(".bcard:not(.hidden)").length;
        col.querySelector(".n").textContent = n; col.classList.toggle("empty", n === 0);
      });
      count.textContent = shown === cards.length ? cards.length + " cards" : shown + " of " + cards.length + " cards";
    }

    // The groups are the field's values in its own order, then any others, then the cards that have none.
    function regroup(field) {
      const found = new Map();
      cards.forEach(card => { const v = value(card, field); if (!found.has(v)) found.set(v, []); found.get(v).push(card); });
      const listed = order[field].filter(v => found.has(v));
      const others = [...found.keys()].filter(v => v && !order[field].includes(v)).sort();
      cols.textContent = "";
      listed.concat(others, found.has("") ? [""] : []).forEach(v => {
        const col = document.createElement("section"); col.className = "col"; col.dataset.value = v;
        const head = document.createElement("h3"), n = document.createElement("span"); n.className = "n";
        head.append(v || "None", " ", n);
        const inside = document.createElement("div"); inside.className = "cards";
        found.get(v).forEach(card => inside.append(card));
        col.append(head, inside); cols.append(col);
      });
      board.dataset.group = field;
      // The field the cards are grouped by heads each group: its chip on every card would only repeat it.
      board.querySelectorAll(".chips .mark").forEach(chip => chip.classList.toggle("hidden", chip.dataset.chip === field));
      filter();
    }

    board.querySelector(".bgroup").addEventListener("change", ev => regroup(ev.target.value));
    board.querySelectorAll(".bfilter").forEach(s => s.addEventListener("change", filter));
    board.querySelector(".bsearch").addEventListener("input", filter);
    regroup(board.dataset.group);
  });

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
