// The decision report's behaviour. render.py puts this file into the report, after the decisions' HTML.
//
// What it keeps, per decision: the option chosen, a note, whether the reader has answered, and when.
// The recommended option is preselected but is not an answer until the reader clicks an option or confirms.
// Answers are saved in this browser at once and sent to the server that serves the report, which keeps, for each
// decision, the answer given last. Answering and collapsing never move the page under the reader.
(function () {
  "use strict";
  const B = JSON.parse(document.getElementById("brief-data").textContent);
  const SLOT = "decision-brief:" + B.key;
  const served = location.protocol !== "file:";
  const $ = id => document.getElementById(id);
  const D = {};
  B.decisions.forEach((d, n) => { D[d.id] = d; d.n = n; d.keys = Object.keys(d.names); });
  const header = document.querySelector("header.top"), nav = $("nav"), dock = document.querySelector("footer.dock");
  const card = id => document.getElementById(id);
  const cards = () => [...document.querySelectorAll("article.card")];

  function stored(suffix, fallback) {
    try { const v = JSON.parse(localStorage.getItem(SLOT + suffix)); return v === null || typeof v !== "object" ? fallback : v; } catch (e) { return fallback; }
  }
  function store(suffix, value) { try { localStorage.setItem(SLOT + suffix, JSON.stringify(value)); } catch (e) { /* private mode */ } }

  // ---- answers ---------------------------------------------------------------------------------
  let answers = stored("", {});
  const ans = id => answers[id] || {};
  // An answer whose option the brief no longer offers (the brief was corrected) counts as not given.
  const isStale = id => !!ans(id).choice && !D[id].keys.includes(ans(id).choice);
  const choice = id => (ans(id).choice && D[id].keys.includes(ans(id).choice) ? ans(id).choice : D[id].recommended);
  const isAnswered = id => !!ans(id).confirmed && !isStale(id);
  const isChanged = id => choice(id) !== D[id].recommended;
  const named = (id, key) => key + ", " + D[id].names[key];

  let quiet = false;         // true while the caller places the page itself: an answer then collapses where it is
  let lastAnswered = null;   // what "u" undoes: the one answer just given, though the next decision is by then current
  function set(id, patch) {
    const was = isAnswered(id), el = card(id), box = el.getBoundingClientRect();
    // What the reader does now is later than what it replaces, even when that was recorded by a clock that runs ahead
    // of this one: otherwise the server would keep the older answer and hand it back.
    const before = (answers[id] || {}).at || "";
    let at = new Date().toISOString();
    if (before >= at) at = new Date(Date.parse(before) + 1).toISOString();
    const a = Object.assign({}, answers[id] || {}, patch, { at: at });
    if (!a.choice || !D[id].keys.includes(a.choice)) {
      // The option that was chosen is gone from the brief. The recommendation is preselected again, and it is an
      // answer only if this very change confirms it: a note typed here must not answer for the reader.
      a.choice = D[id].recommended; a.confirmed = patch.confirmed === true;
    }
    answers[id] = a;
    persist();
    const seen = !el.classList.contains("hidden") && box.bottom > topH() && box.top < dockTop();
    if (seen) pin = id;
    const answered = patch.confirmed === true && isAnswered(id), undone = patch.confirmed === false && was;
    if (answered || undone) { delete fold[id]; store(":fold", fold); if (auto === id) auto = null; }
    refreshCard(id);
    if (answered && seen && !quiet) {
      // Answering collapses the decision. Its title stays where it was, or comes down to just below the header
      // when it had scrolled away, and the decision after it becomes the current one.
      lastAnswered = id;
      window.scrollBy(0, el.getBoundingClientRect().top - Math.max(box.top, topH() + 12));
      const shown = visibleCards(), next = shown[shown.indexOf(el) + 1];
      pin = next ? next.id : id;
      flash(el);
    }
    refreshCounts(); spy(true);
  }

  function refreshCard(id) {
    const el = card(id), d = D[id], pickedKey = choice(id);
    const done = isAnswered(id), changed = isChanged(id), stale = isStale(id), note = (ans(id).note || "").trim();
    el.querySelectorAll(".opt").forEach(o => {
      const on = o.dataset.option === pickedKey;
      o.classList.toggle("sel", on); o.classList.toggle("mine", on && done); o.querySelector("input").checked = on;
    });
    el.classList.toggle("answered", done && !changed); el.classList.toggle("changed", done && changed);
    const tone = stale ? " st" : done ? (changed ? " ch" : " ok") : "";
    const chip = el.querySelector(".chip");
    chip.className = "chip" + tone;
    chip.textContent = stale ? "Choose again" : done ? (changed ? "Changed" : "Answered") : "To decide";
    el.querySelector(".sum").textContent = (done ? (changed ? "Your answer (not the recommendation): " : "Your answer: ")
      : (changed ? "Selected, not confirmed: " : "Recommended, not confirmed: ")) + named(id, pickedKey) + (note ? " · note: " + note : "");
    const line = el.querySelector(".chosen");
    line.className = "chosen" + (done ? (changed ? " ch" : " ok") : stale ? " ch" : "");
    line.textContent = stale ? "The options changed after you answered. Please choose again."
      : done ? "You chose " + named(id, pickedKey) + (changed ? ". The recommendation was " + d.recommended + "." : " (the recommendation).")
      : "Not answered yet. " + named(id, pickedKey) + (changed ? " is selected" : " is preselected as the recommendation") + ": click an option, or confirm it.";
    const confirm = el.querySelector(".confirm");
    confirm.textContent = done ? "Undo my answer" : "Confirm " + pickedKey;
    confirm.classList.toggle("primary", !done);
    el.querySelector(".confirm-next").classList.toggle("hidden", done);
    const dot = nav.querySelector('a[data-card="' + CSS.escape(id) + '"] .dot');
    if (dot) dot.className = "dot" + tone;
    applyFold(id);
  }
  function refreshCounts() {
    let done = 0;
    B.sections.forEach(s => {
      const mine = B.decisions.filter(d => d.section === s.id), n = mine.filter(d => isAnswered(d.id)).length;
      done += n;
      const ns = nav.querySelector('.ns[data-section="' + CSS.escape(s.id) + '"]');
      if (ns) {
        const count = ns.querySelector(".n"); if (count) count.textContent = n + "/" + mine.length;
        const mini = ns.querySelector(".mini > i"); if (mini) mini.style.width = (100 * n / mine.length) + "%";
        ns.classList.toggle("done", n === mine.length);
      }
      const sec = $("sec-" + s.id);
      sec.querySelector(".count").textContent = n + " of " + mine.length + " answered";
      sec.querySelector(".confirmall").classList.toggle("hidden", n === mine.length);
    });
    const total = B.decisions.length, changed = B.decisions.filter(d => isAnswered(d.id) && isChanged(d.id)).length;
    $("pbar").style.width = (100 * done / total) + "%";
    $("ptext").textContent = done + " of " + total + " answered" + (changed ? ", " + changed + " changed" : "");
    $("endnote").textContent = done === total ? "Every decision is answered. Send them when you are ready."
      : (total - done) + (total - done === 1 ? " decision is" : " decisions are") + " not answered yet. You can send what you have and answer the rest later.";
  }
  function refresh() { B.decisions.forEach(d => refreshCard(d.id)); refreshCounts(); }

  // ---- what is collapsed -------------------------------------------------------------------------
  // An answered decision is collapsed to its title and an undecided one is open. A click on a title overrides
  // that for one decision (fold[id]: 1 open, 0 collapsed) until it is answered again.
  let fold = stored(":fold", {});
  const wantShut = id => (auto === id ? false : id in fold ? fold[id] === 0 : isAnswered(id));
  const isOpen = id => !card(id).classList.contains("shut");
  function applyFold(id) {
    const el = card(id), shut = wantShut(id);
    el.classList.toggle("shut", shut);
    el.querySelector(".tw").setAttribute("aria-expanded", String(!shut));
  }
  function setFold(id, open) {
    if (open === null || open === !isAnswered(id)) delete fold[id]; else fold[id] = open ? 1 : 0;
    store(":fold", fold); applyFold(id);
  }
  // A collapsed decision that a jump opened closes again at the next jump to another one. It is held here and
  // never stored, so a reload shows every decision as its answer and the reader left it.
  let auto = null;
  function openWhileHere(id) { auto = id; applyFold(id); }
  function settleAuto(except) {
    if (!auto || auto === except) return;
    const was = auto; auto = null;
    if (card(was)) applyFold(was);
  }
  function toggleCard(id) {
    const el = card(id), before = el.getBoundingClientRect().top;
    const shut = el.classList.contains("shut");
    if (auto === id) auto = null;
    setFold(id, shut); pin = id;
    // The title stays where it was clicked; one that was stuck under the header comes down to just below it.
    window.scrollBy(0, el.getBoundingClientRect().top - Math.max(before, topH() + 12));
    spy(true);
  }
  function foldAll(open) {
    keepPlace(() => {
      auto = null; fold = {};
      B.decisions.forEach(d => { if (open === isAnswered(d.id)) fold[d.id] = open ? 1 : 0; });
      store(":fold", fold); B.decisions.forEach(d => applyFold(d.id));
    });
  }

  // ---- filter and search ---------------------------------------------------------------------------
  const hay = {};
  function matches(d, mode, q) {
    const el = card(d.id);
    if (mode === "todo" && isAnswered(d.id)) return false;
    if (mode === "done" && !isAnswered(d.id)) return false;
    if (mode === "changed" && !isChanged(d.id)) return false;
    if (mode === "noted" && !(ans(d.id).note || "").trim()) return false;
    if (mode === "high" && el.dataset.blocking !== "high") return false;
    if (mode.startsWith("tag:") && !(" " + el.dataset.tags + " ").includes(" " + mode.slice(4) + " ")) return false;
    if (q) {
      if (!hay[d.id]) hay[d.id] = el.textContent.toLowerCase();
      if (!hay[d.id].includes(q)) return false;
    }
    return true;
  }
  function applyFilter() {
    const mode = $("filter").value, q = $("q").value.trim().toLowerCase();
    let shown = 0;
    B.sections.forEach(s => {
      let n = 0;
      B.decisions.filter(d => d.section === s.id).forEach(d => {
        const ok = matches(d, mode, q);
        card(d.id).classList.toggle("hidden", !ok);
        const link = nav.querySelector('a[data-card="' + CSS.escape(d.id) + '"]'); if (link) link.parentNode.classList.toggle("hidden", !ok);
        if (ok) n++;
      });
      $("sec-" + s.id).classList.toggle("hidden", n === 0);
      const ns = nav.querySelector('.ns[data-section="' + CSS.escape(s.id) + '"]'); if (ns) ns.classList.toggle("empty", n === 0);
      shown += n;
    });
    $("empty").classList.toggle("hidden", shown > 0);
  }

  // ---- where the reader is -----------------------------------------------------------------------
  const cur = { card: null, sec: null };
  const topH = () => header.getBoundingClientRect().height;
  const dockTop = () => dock.getBoundingClientRect().top;
  function syncTop() { document.documentElement.style.setProperty("--top", Math.round(topH()) + "px"); }
  function visibleCards(section) {
    return cards().filter(el => !el.classList.contains("hidden") && (section === undefined || el.dataset.section === section));
  }
  // The current decision is the pinned one for as long as any of it is on screen: the one the reader last jumped
  // to, opened or changed, or the one after the decision they just answered. Otherwise it is the one on the reading
  // line, just below the header.
  let pin = null;
  function locate() {
    if (pin && card(pin) && !card(pin).classList.contains("hidden")) {
      const r = card(pin).getBoundingClientRect();
      if (r.bottom > topH() + 24 && r.top < dockTop() - 40) return { card: pin, sec: D[pin].section };
      pin = null;
    }
    const line = topH() + 34, secs = [...document.querySelectorAll("section.sec:not(.hidden)")];
    let sec = secs.find(el => { const r = el.getBoundingClientRect(); return r.top <= line && r.bottom > line; });
    if (!sec) {
      if (secs.length && secs[secs.length - 1].getBoundingClientRect().bottom <= line) sec = secs[secs.length - 1];
      else return { card: null, sec: null };
    }
    const shown = visibleCards(sec.dataset.section);
    const at = shown.find(el => el.getBoundingClientRect().bottom > line) || shown[shown.length - 1];
    return { card: at ? at.id : null, sec: sec.dataset.section };
  }
  function navReveal(el) {
    if (!el) return;
    const r = el.getBoundingClientRect(), n = nav.getBoundingClientRect();
    if (r.top < n.top + 6) nav.scrollTop -= n.top + 6 - r.top;
    else if (r.bottom > n.bottom - 6) nav.scrollTop += r.bottom - n.bottom + 6;
  }
  function spy(force) {
    const at = locate();
    if (!force && at.card === cur.card && at.sec === cur.sec) return;
    nav.querySelectorAll(".ns").forEach(ns => {
      const on = ns.dataset.section === at.sec;
      ns.classList.toggle("cur", on);
      // Only the section the reader is in lists its decisions, so a long brief's list stays short.
      const list = ns.querySelector("ol"); if (list && !nav.classList.contains("flat")) list.classList.toggle("hidden", !on);
    });
    if (cur.card && card(cur.card)) card(cur.card).classList.remove("here");
    nav.querySelectorAll("ol a.cur").forEach(a => { a.classList.remove("cur"); a.removeAttribute("aria-current"); });
    cur.card = at.card; cur.sec = at.sec;
    let link = null;
    if (cur.card) {
      card(cur.card).classList.add("here");
      link = nav.querySelector('a[data-card="' + CSS.escape(cur.card) + '"]');
      if (link) { link.classList.add("cur"); link.setAttribute("aria-current", "true"); }
      store(":pos", { id: cur.card });
    }
    navReveal(link || nav.querySelector(".ns.cur > a.sec"));
    updateDock();
  }
  function updateDock() {
    const d = cur.card && D[cur.card];
    if (!d) {
      $("dTitle").textContent = "Start with the first decision you have not answered";
      $("dSub").textContent = B.decisions.length + (B.decisions.length === 1 ? " decision" : " decisions");
      $("cnext").textContent = "Start"; $("nextopen").classList.add("hidden"); return;
    }
    const peers = B.decisions.filter(x => x.section === d.section), done = isAnswered(d.id);
    $("dTitle").textContent = d.id + "  " + d.title;
    $("dSub").textContent = (peers.indexOf(d) + 1) + " of " + peers.length + (B.sections.length > 1 ? " in this section" : "") + " · "
      + (done ? "your answer: " : "selected: ") + named(d.id, choice(d.id)) + (done ? "" : " · not answered");
    $("cnext").textContent = done ? "Next to decide" : isOpen(d.id) ? "Confirm and next" : "Open it";
    // On an answered decision the two buttons would say the same thing.
    $("nextopen").classList.toggle("hidden", done);
  }
  function flash(el) { el.classList.add("flash"); setTimeout(() => el.classList.remove("flash"), 900); }
  // Jumps are instant and land the target just below the header. A collapsed decision is opened, and closes
  // again at the next jump elsewhere, unless `stay` says to leave it as it is.
  function goTo(el, mark, stay) {
    if (!el) return;
    if (el.classList.contains("card")) {
      settleAuto(el.id);
      if (el.classList.contains("shut") && !stay) openWhileHere(el.id);
      pin = el.id;
    } else pin = null;
    window.scrollTo(0, Math.max(0, el.getBoundingClientRect().top + window.scrollY - topH() - 12));
    spy(true);
    if (mark && el.classList.contains("card")) flash(el);
  }
  // Run something that changes the page's height above the reader, and keep the same decision under their eyes.
  function keepPlace(change) {
    spy();
    const anchor = cur.card && card(cur.card), before = anchor ? anchor.getBoundingClientRect().top : 0;
    change();
    if (anchor && !anchor.classList.contains("hidden")) window.scrollBy(0, anchor.getBoundingClientRect().top - before);
    else if (anchor) { const first = visibleCards()[0]; if (first) goTo(first, false, true); else window.scrollTo(0, 0); }
    spy(true);
  }
  function step(by) {
    const shown = visibleCards(); if (!shown.length) return;
    const i = cur.card ? shown.findIndex(el => el.id === cur.card) : -1;
    goTo(shown[i < 0 ? 0 : Math.min(shown.length - 1, Math.max(0, i + by))], true);
  }
  function nextToDecide() {
    const shown = visibleCards(), open = shown.filter(el => !isAnswered(el.id));
    if (!open.length) { $("dSub").textContent = "Every decision shown is answered. Review and send when you are ready."; return; }
    const i = cur.card ? shown.findIndex(el => el.id === cur.card) : -1;
    goTo(open.find(el => shown.indexOf(el) > i) || open[0], true);
  }
  function confirmAndNext(id) {
    id = id || cur.card;
    // A collapsed decision is opened first: nothing is answered unread by one key press.
    if (id && !isAnswered(id) && !isOpen(id)) { goTo(card(id), true); return; }
    if (id && !isAnswered(id)) { quiet = true; try { set(id, { confirmed: true, choice: choice(id) }); } finally { quiet = false; } lastAnswered = id; }
    nextToDecide();
  }
  // Answer several decisions at once, each with what `pick` gives for it, without moving the page.
  function answerMany(ids, pick) {
    keepPlace(() => { quiet = true; try { ids.forEach(id => set(id, { confirmed: true, choice: pick(id) })); } finally { quiet = false; } });
  }

  // ---- saving ------------------------------------------------------------------------------------
  let timer = null;
  function persist() { store("", answers); clearTimeout(timer); timer = setTimeout(() => { timer = null; push(); }, 700); }
  // A tab that is closed or put away while a save is still waiting sends it at once, in a way that outlives the page.
  function flush() {
    if (!timer || !served) return;
    clearTimeout(timer); timer = null;
    if (!navigator.sendBeacon || !navigator.sendBeacon("api/answers", new Blob([JSON.stringify(answers)], { type: "application/json" }))) push();
  }
  function status(text, bad) { const el = $("save"); el.textContent = text; el.className = bad ? "bad" : ""; }
  const clock = () => new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  // Take in answers the server holds that are newer than this tab's: another tab or device gave them, or the
  // agent recorded what the reader said in the conversation.
  function adopt(remote) {
    const changed = Object.keys(remote || {}).filter(id => D[id] && (!answers[id] || (remote[id].at || "") > (answers[id].at || "")));
    if (!changed.length) return;
    changed.forEach(id => { answers[id] = remote[id]; });
    store("", answers);
    keepPlace(() => {
      changed.forEach(id => {
        const note = card(id).querySelector("textarea");
        if (document.activeElement !== note) note.value = ans(id).note || "";
        refreshCard(id);
      });
      refreshCounts(); applyFilter();
    });
  }
  async function push() {
    if (!served) { status("Kept in this browser only: this copy was opened from a file", true); return false; }
    try {
      const reply = await fetch("api/answers", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(answers) });
      if (!reply.ok) throw new Error(String(reply.status));
      adopt(await reply.json());
      status("Saved " + clock()); return true;
    } catch (e) { status("Not saved to the server: kept in this browser. Is the report still being served?", true); return false; }
  }
  async function pull() {
    if (!served) { status("Kept in this browser only: this copy was opened from a file", true); return; }
    try {
      const reply = await fetch("api/answers", { cache: "no-store" });
      if (!reply.ok) throw new Error(String(reply.status));
      const remote = await reply.json();
      adopt(remote);
      status("Up to date " + clock());
      // Answers this browser holds that the server does not: given while it was not reachable.
      if (Object.keys(answers).some(id => D[id] && (!remote[id] || (answers[id].at || "") > (remote[id].at || "")))) push();
    } catch (e) { status("Server not reachable: answers are kept in this browser", true); }
  }
  async function checkBuild() {
    if (!served) return;
    try {
      const reply = await fetch("api/build", { cache: "no-store" }); if (!reply.ok) return;
      const stale = (await reply.text()).trim() !== B.build;
      if ($("stale").classList.contains("on") !== stale) { $("stale").classList.toggle("on", stale); syncTop(); spy(true); }
    } catch (e) { /* the next check says */ }
  }

  // ---- review and send ---------------------------------------------------------------------------
  const dialog = $("dlg");
  function answerLines() {
    return B.decisions.filter(d => isAnswered(d.id)).map(d => {
      const note = (ans(d.id).note || "").trim().replace(/\s+/g, " ");
      return d.id + ": " + named(d.id, choice(d.id)) + (note ? "  (" + note + ")" : "");
    });
  }
  function fillReview() {
    const total = B.decisions.length, done = B.decisions.filter(d => isAnswered(d.id));
    const open = B.decisions.filter(d => !isAnswered(d.id));
    $("count").textContent = !open.length ? "All " + total + " are answered."
      : done.length + " of " + total + " answered. The rest stay open: you can send now and answer them later.";
    const list = $("summary"); list.innerHTML = "";
    const group = (title, items, line) => {
      if (!items.length) return;
      const head = document.createElement("li"); head.className = "group"; head.textContent = title + " (" + items.length + ")"; list.appendChild(head);
      items.forEach(d => {
        const li = document.createElement("li"), a = document.createElement("a");
        a.href = "#" + d.id; a.textContent = d.id; li.appendChild(a);
        li.appendChild(document.createTextNode(" " + line(d))); list.appendChild(li);
      });
    };
    const said = d => named(d.id, choice(d.id)) + ((ans(d.id).note || "").trim() ? " · note: " + ans(d.id).note.trim() : "");
    group("Different from the recommendation", done.filter(d => isChanged(d.id)), said);
    group("As recommended", done.filter(d => !isChanged(d.id)), said);
    group("Not answered", open, d => d.title);
    $("rest").classList.toggle("hidden", !open.length);
    $("rest").textContent = "Choose the recommendation for the " + open.length + " I have not answered";
    $("send").disabled = !done.length;
    $("as-text").value = answerLines().join("\n");
    $("as-text").rows = Math.min(12, Math.max(3, done.length + 1));
  }
  function sendFailed(why) {
    const out = $("status"); out.className = "outcome bad";
    out.textContent = why + " Your answers are kept in this browser. They are below as text: copy them into the conversation.";
    $("fallback").open = true; $("send").disabled = false;
  }
  async function send() {
    const out = $("status");
    if (!served) { sendFailed("This copy was opened from a file, so it has nowhere to send."); return; }
    $("send").disabled = true; out.className = "outcome"; out.textContent = "Sending…";
    clearTimeout(timer); timer = null;
    if (!(await push())) { sendFailed("The report is no longer being served, so nothing was sent."); return; }
    try {
      const reply = await fetch("api/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      const body = await reply.json();
      if (!reply.ok) { sendFailed("The answers were refused: " + (body.error || "unknown reason") + "."); return; }
      out.className = "outcome good";
      out.textContent = "Sent: " + body.answered + " answered, " + body.unanswered + " left open. You can close this page, or keep answering and send again.";
      $("send").disabled = false;
    } catch (e) { sendFailed("The report is no longer being served, so nothing was sent."); }
  }

  // ---- wiring ------------------------------------------------------------------------------------
  cards().forEach(el => {
    const id = el.id, head = el.querySelector(".head"), note = el.querySelector("textarea");
    note.value = ans(id).note || "";
    // The whole title row collapses and opens, for a mouse; its button does the same for a keyboard or a screen reader.
    head.addEventListener("click", ev => { if (ev.target.closest("a") || String(window.getSelection()).length) return; toggleCard(id); });
    // A click on an option answers, the one already selected included: a checked radio sends no change event.
    el.addEventListener("click", ev => { if (ev.target.matches('input[type="radio"]')) set(id, { choice: ev.target.value, confirmed: true }); });
    note.addEventListener("input", () => set(id, { note: note.value }));
    el.querySelector(".confirm").addEventListener("click", () => {
      if (isAnswered(id)) { set(id, { confirmed: false }); lastAnswered = null; } else set(id, { confirmed: true, choice: choice(id) });
    });
    el.querySelector(".confirm-next").addEventListener("click", () => confirmAndNext(id));
  });
  document.querySelectorAll(".confirmall").forEach(button => button.addEventListener("click", () => {
    const section = button.closest("section").dataset.section;
    const open = B.decisions.filter(d => d.section === section && !isAnswered(d.id) && !card(d.id).classList.contains("hidden"));
    if (open.length && window.confirm("Answer " + open.length + (open.length === 1 ? " decision" : " decisions") + " here with the option selected in each?")) answerMany(open.map(d => d.id), choice);
  }));
  // A later decision of a section offers the section's background in place. It is filled, the first time it is
  // opened, from the one copy above the section's first decision.
  document.querySelectorAll("details.bg[data-from]").forEach(details => details.addEventListener("toggle", () => {
    const from = document.getElementById(details.dataset.from);
    if (!details.open || details.dataset.filled || !from) return;
    [...from.children].forEach(node => { if (node.tagName !== "SUMMARY") details.appendChild(node.cloneNode(true)); });
    details.dataset.filled = "1";
  }));
  function closeNav() { document.body.classList.remove("navopen"); $("navbtn").setAttribute("aria-expanded", "false"); }
  $("navbtn").addEventListener("click", () => {
    const on = document.body.classList.toggle("navopen"); $("navbtn").setAttribute("aria-expanded", String(on));
    if (on) navReveal(nav.querySelector("ol a.cur") || nav.querySelector(".ns.cur > a.sec"));
  });
  $("scrim").addEventListener("click", closeNav);
  document.addEventListener("click", ev => {
    const a = ev.target.closest && ev.target.closest('a[href^="#"]'); if (!a) return;
    const el = document.getElementById(decodeURIComponent(a.getAttribute("href").slice(1))); if (!el) return;
    ev.preventDefault();
    if (dialog.open) dialog.close();
    const section = el.closest("section.sec");
    if (el.classList.contains("hidden") || (section && section.classList.contains("hidden"))) { $("dSub").textContent = "Hidden by the filter or the search"; return; }
    closeNav(); goTo(el, true);
  });
  $("filter").addEventListener("change", () => keepPlace(applyFilter));
  let searching = null;
  $("q").addEventListener("input", () => { clearTimeout(searching); searching = setTimeout(() => keepPlace(applyFilter), 160); });
  $("expandall").addEventListener("click", () => foldAll(true));
  $("collapseall").addEventListener("click", () => foldAll(false));
  $("prev").addEventListener("click", () => step(-1));
  $("nextc").addEventListener("click", () => step(1));
  $("nextopen").addEventListener("click", nextToDecide);
  $("cnext").addEventListener("click", () => confirmAndNext());
  $("reload").addEventListener("click", () => location.reload());
  document.querySelectorAll(".review").forEach(button => button.addEventListener("click", () => {
    fillReview(); $("status").textContent = ""; $("status").className = "outcome"; dialog.showModal();
  }));
  $("close").addEventListener("click", () => dialog.close());
  $("rest").addEventListener("click", () => { answerMany(B.decisions.filter(d => !isAnswered(d.id)).map(d => d.id), id => D[id].recommended); fillReview(); });
  $("send").addEventListener("click", send);
  $("copy").addEventListener("click", async () => {
    const text = $("as-text"); text.focus(); text.select();
    try { await navigator.clipboard.writeText(text.value); } catch (e) { try { document.execCommand("copy"); } catch (e2) { /* the text stays selected */ } }
  });
  $("keysbtn").addEventListener("click", () => $("keysdlg").showModal());
  $("keysclose").addEventListener("click", () => $("keysdlg").close());
  document.addEventListener("keydown", ev => {
    if (ev.metaKey || ev.ctrlKey || ev.altKey || dialog.open || $("keysdlg").open) return;
    const t = ev.target, typing = t && (t.tagName === "TEXTAREA" || t.tagName === "SELECT" || (t.tagName === "INPUT" && t.type !== "radio") || t.isContentEditable);
    if (ev.key === "Escape") { closeNav(); if (typing) t.blur(); return; }
    if (typing) return;
    if (ev.key === "/") { ev.preventDefault(); $("q").focus(); return; }
    if (ev.key === "?") { $("keysdlg").showModal(); return; }
    if (ev.key === "j") { step(1); return; }
    if (ev.key === "k") { step(-1); return; }
    if (ev.key === "n") { nextToDecide(); return; }
    if (ev.key === "c") { confirmAndNext(); return; }
    if (ev.key === "o" && cur.card) { toggleCard(cur.card); return; }
    if (ev.key === "u") {
      const id = lastAnswered && isAnswered(lastAnswered) ? lastAnswered : cur.card;
      if (id && isAnswered(id)) { set(id, { confirmed: false }); lastAnswered = null; goTo(card(id), true); }
      return;
    }
    if (/^[1-9]$/.test(ev.key) && cur.card && isOpen(cur.card)) {
      const key = D[cur.card].keys[Number(ev.key) - 1];
      if (key) { ev.preventDefault(); set(cur.card, { choice: key, confirmed: true }); }
    }
  });
  let ticking = false;
  window.addEventListener("scroll", () => { if (ticking) return; ticking = true; requestAnimationFrame(() => { ticking = false; spy(); }); }, { passive: true });
  window.addEventListener("resize", () => { syncTop(); spy(true); });
  if (window.ResizeObserver) new ResizeObserver(() => { syncTop(); spy(); }).observe(header);
  document.addEventListener("visibilitychange", () => { if (document.hidden) flush(); else { pull(); checkBuild(); } });
  window.addEventListener("pagehide", flush);
  // What another tab or device answered, or the agent recorded, shows up within a minute on a page that is in view.
  setInterval(() => { if (!document.hidden && !timer) pull(); }, 60000);
  setInterval(checkBuild, 180000);
  try { history.scrollRestoration = "manual"; } catch (e) { /* older browsers restore the scroll themselves */ }

  syncTop(); refresh(); applyFilter();
  // Start at the decision a link names, opened, or else where the reader left off, as they left it. The link is
  // then dropped from the address, so that a reload returns to the reader's place and not to the link again.
  const linked = location.hash ? document.getElementById(decodeURIComponent(location.hash.slice(1))) : null;
  const left = stored(":pos", {});
  const start = linked || (left.id && D[left.id] ? card(left.id) : null);
  if (start && !start.classList.contains("hidden")) goTo(start, !!linked, !linked); else spy(true);
  if (location.hash) { try { history.replaceState(null, "", location.pathname + location.search); } catch (e) { /* a file: page may refuse */ } }
  pull().then(checkBuild);
})();
