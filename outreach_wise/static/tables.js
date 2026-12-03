/* Every table in the app (class "table" with a <thead>), in one place. Loaded once by base.html,
   after page scripts. Server side: tables.py; markup helpers: templates/_tables.html; styles:
   the "data tables" sections of style.css.

   - Sorting: any header becomes a sort button and the rows are sorted in the page. Paginated
     tables render their headers with _tables.html th() instead, as links that sort on the server
     (all pages, works without JS); this script only animates those. Opt out per table with
     data-sort="off", per header with data-nosort. Tables drawn by another script use
     data-sort="event" and get a "tablesort" event to sort their own data.
     Cells can give a sortable value in data-sort (an ISO date, a number).
   - Row details: clicking a row (or its ⤢ button) opens a side panel listing every column of
     that row, hidden columns included, with copy buttons and ↑/↓ to step through rows.
     data-row-click="select" keeps row clicks for selecting (details via the button only);
     data-details="off" turns it off; data-row-title names the panel ("Lead").
   - Column picker: see column_picker() in _tables.html.
   - Motion: rows rise in on load and after a sort, columns fade in when shown, the picker and
     the panel ease in and out. All of it respects prefers-reduced-motion (style.css). */
(() => {
  "use strict";

  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const tables = () => [...document.querySelectorAll("table.table")].filter((t) => t.tHead && t.tBodies[0]);

  /* ================================================================ helpers */

  const headerCells = (table) => [...(table.tHead.rows[0]?.cells || [])];
  const isSelectCell = (cell) => !!cell?.querySelector(':scope > input[type="checkbox"]');
  const isOpenCell = (cell) => cell?.classList.contains("row-open");
  const label = (th) => (th.querySelector(".th-sort")?.textContent || th.textContent).trim();

  // Replays the rows' rise-in (style.css: .table.entering).
  function enter(table) {
    if (!table || reduced.matches) return;
    table.classList.remove("entering");
    void table.offsetWidth;
    table.classList.add("entering");
    clearTimeout(table._enterTimer);
    table._enterTimer = setTimeout(() => table.classList.remove("entering"), 700);
  }

  const ARROW = '<svg class="sort-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 3.5v9M4.5 9 8 12.5 11.5 9"/></svg>';
  const EXPAND = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7"/></svg>';
  const COPY = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="8.5" y="8.5" width="11" height="11" rx="1.8"/><path d="M15.5 8.5V6a1.5 1.5 0 0 0-1.5-1.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h2.5"/></svg>';

  /* ================================================================ sorting */

  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
  const blank = (v) => v == null || ["", "—", "-"].includes(String(v).trim());
  // Blanks last in either direction; numbers ("3810", "1,200", "12.5%") by value; text naturally.
  function compare(a, b, desc) {
    if (blank(a) || blank(b)) return blank(a) - blank(b);
    const num = (v) => Number(String(v).replace(/[,%\s]/g, ""));
    const na = num(a), nb = num(b);
    const r = !Number.isNaN(na) && !Number.isNaN(nb) ? na - nb : collator.compare(String(a), String(b));
    return desc ? -r : r;
  }

  // Turn plain headers into sort buttons (server-sorted headers already have their links).
  function makeSortable(table) {
    if (table.dataset.sort === "off" || table._sortable) return;
    table._sortable = true;
    for (const th of headerCells(table)) {
      if (th.querySelector(".th-sort") || th.hasAttribute("data-nosort") || isSelectCell(th) || isOpenCell(th)) continue;
      if (!th.textContent.trim() || th.colSpan > 1) continue;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "th-sort";
      button.append(...th.childNodes);
      button.insertAdjacentHTML("beforeend", ARROW);
      th.append(button);
    }
  }

  function setSorted(table, th, desc) {
    table.querySelectorAll("thead th[aria-sort]").forEach((h) => h !== th && h.removeAttribute("aria-sort"));
    th.setAttribute("aria-sort", desc ? "descending" : "ascending");
  }

  function sortInPage(table, th, desc) {
    const index = headerCells(table).indexOf(th);
    const body = table.tBodies[0];
    const value = (tr) => {
      const cell = tr.cells[index];
      return cell ? (cell.dataset.sort ?? cell.textContent.trim()) : "";
    };
    const rows = [...body.rows];
    if (rows.some((tr) => tr.cells.length === 1)) return; // an empty-state row, nothing to sort
    body.append(...rows.sort((a, b) => compare(value(a), value(b), desc)));
  }

  document.addEventListener("click", (e) => {
    const button = e.target.closest("button.th-sort");
    if (button) {
      const th = button.closest("th");
      const table = th.closest("table");
      const desc = th.getAttribute("aria-sort") === "ascending"; // first click ascending, then flip
      setSorted(table, th, desc);
      if (table.dataset.sort === "event") {
        const col = button.dataset.sortCol || th.dataset.sortKey || th.dataset.col || label(th);
        table.dispatchEvent(new CustomEvent("tablesort", { detail: { col, desc, compare } }));
      } else {
        sortInPage(table, th, desc);
      }
      enter(table);
      return;
    }
    // Server-sorted header link: turn the arrow now (so it animates) and show a loading shimmer
    // until the next page arrives.
    const link = e.target.closest("a[data-sort-link]");
    if (link && !e.metaKey && !e.ctrlKey && !e.shiftKey && e.button === 0) {
      const th = link.closest("th");
      const table = link.closest("table");
      setSorted(table, th, new URL(link.href).searchParams.get("dir") === "desc");
      table.classList.add("loading");
    }
  });
  addEventListener("pageshow", () => document.querySelectorAll("table.loading").forEach((t) => t.classList.remove("loading")));

  /* ================================================================ row details */

  const detailsOn = (table) => table.dataset.details !== "off" && headerCells(table).length >= 3;
  const bodyRows = (table) => [...table.tBodies[0].rows].filter((tr) => tr.cells.length > 1 && !tr.hidden);

  // A narrow last column with an "open" button in every row; rows drawn later get one too.
  function addOpenColumn(table) {
    if (!detailsOn(table) || table._details) return;
    table._details = true;
    const th = document.createElement("th");
    th.className = "row-open";
    th.setAttribute("aria-label", "Details");
    table.tHead.rows[0].append(th);
    const addButtons = () => {
      for (const tr of table.tBodies[0].rows) {
        if (tr.cells.length <= 1 || isOpenCell(tr.lastElementChild)) continue;
        const td = document.createElement("td");
        td.className = "row-open";
        const b = document.createElement("button");
        b.type = "button";
        b.className = "row-open-btn";
        b.setAttribute("aria-label", "Show all details");
        b.title = "Show all details";
        b.innerHTML = EXPAND;
        // Listen on the button itself so a row's own click handler (select) doesn't also run.
        b.addEventListener("click", (e) => { e.stopPropagation(); panel.open(table, tr); });
        td.append(b);
        tr.append(td);
      }
    };
    addButtons();
    new MutationObserver(addButtons).observe(table.tBodies[0], { childList: true });
  }

  // Clicking a row's plain area opens it; links, buttons and inputs keep their own behavior;
  // the checkbox cell toggles its checkbox (a bigger target than the box itself).
  document.addEventListener("click", (e) => {
    const td = e.target.closest("table.table > tbody > tr > td");
    if (!td || e.defaultPrevented) return;
    const tr = td.parentElement;
    const table = tr.closest("table");
    if (!table._details || table.dataset.rowClick === "select" || tr.cells.length <= 1) return;
    const control = e.target.closest("a, button, input, select, textarea, label, summary, details, form");
    if (control && td.contains(control)) return; // only controls inside the cell (the table may sit in a form)
    if (getSelection().toString()) return; // selecting text, not opening
    if (isSelectCell(td)) { td.querySelector("input").click(); return; }
    panel.open(table, tr);
  });

  const panel = (() => {
    let dialog, table, row;
    function build() {
      dialog = document.createElement("dialog");
      dialog.className = "row-panel";
      dialog.setAttribute("aria-labelledby", "row-panel-title");
      dialog.innerHTML = `
        <div class="row-panel-head">
          <div class="row-panel-heading"><span class="row-panel-kind"></span><h2 id="row-panel-title"></h2></div>
          <div class="row-panel-nav">
            <span class="muted small" data-rp="pos"></span>
            <button type="button" class="btn sm ghost" data-rp="prev" aria-label="Previous row" title="Previous (↑)">↑</button>
            <button type="button" class="btn sm ghost" data-rp="next" aria-label="Next row" title="Next (↓)">↓</button>
            <button type="button" class="btn sm ghost" data-rp="close" aria-label="Close" title="Close (Esc)">✕</button>
          </div>
        </div>
        <dl class="row-panel-body"></dl>
        <div class="row-panel-foot"></div>`;
      document.body.append(dialog);
      dialog.querySelector("[data-rp=close]").addEventListener("click", close);
      dialog.querySelector("[data-rp=prev]").addEventListener("click", () => step(-1));
      dialog.querySelector("[data-rp=next]").addEventListener("click", () => step(1));
      dialog.addEventListener("cancel", (e) => { e.preventDefault(); close(); });
      dialog.addEventListener("click", (e) => { if (e.target === dialog) close(); }); // the backdrop
      dialog.addEventListener("keydown", (e) => {
        if (e.target.closest("input, textarea, select")) return;
        if (e.key === "ArrowDown" || e.key === "j") { e.preventDefault(); step(1); }
        if (e.key === "ArrowUp" || e.key === "k") { e.preventDefault(); step(-1); }
      });
      dialog.querySelector(".row-panel-body").addEventListener("click", async (e) => {
        const b = e.target.closest("[data-copy]");
        if (!b) return;
        try {
          await navigator.clipboard.writeText(b.closest(".row-field").querySelector("dd").innerText.trim());
          b.classList.add("copied");
          b.setAttribute("aria-label", "Copied");
          setTimeout(() => { b.classList.remove("copied"); b.setAttribute("aria-label", "Copy value"); }, 1200);
        } catch { /* clipboard blocked: nothing to do */ }
      });
    }

    function render() {
      const headers = headerCells(table);
      const cells = [...row.cells];
      const fields = [];
      let title = "";
      headers.forEach((th, i) => {
        const cell = cells[i];
        if (!cell || isSelectCell(th) || isOpenCell(th) || isSelectCell(cell)) return;
        const name = label(th);
        const clone = document.createElement("dd");
        clone.append(...[...cell.childNodes].map((n) => n.cloneNode(true)));
        clone.querySelectorAll("[id]").forEach((n) => n.removeAttribute("id"));
        clone.querySelectorAll("details").forEach((d) => (d.open = true));
        clone.querySelectorAll("form, input, button").forEach((n) => n.remove());
        const empty = !clone.textContent.trim() && !clone.querySelector("img, svg");
        if (!title && !empty && name) title = cell.textContent.trim();
        const hidden = getComputedStyle(cell).display === "none";
        if (!name && empty) return;
        fields.push({ name: name || "—", clone, empty, hidden });
      });
      dialog.querySelector(".row-panel-kind").textContent = table.dataset.rowTitle || "Details";
      dialog.querySelector("#row-panel-title").textContent = title || "Row";
      const body = dialog.querySelector(".row-panel-body");
      body.replaceChildren(...fields.map(({ name, clone, empty, hidden }) => {
        const wrap = document.createElement("div");
        wrap.className = "row-field" + (hidden ? " is-hidden" : "");
        const dt = document.createElement("dt");
        dt.textContent = name;
        if (hidden) dt.insertAdjacentHTML("beforeend", ' <span class="row-field-tag">not in table</span>');
        if (empty) clone.innerHTML = '<span class="muted">—</span>';
        wrap.append(dt, clone);
        if (!empty) wrap.insertAdjacentHTML("beforeend", `<button type="button" class="row-copy" data-copy aria-label="Copy value" title="Copy">${COPY}</button>`);
        return wrap;
      }));
      body.scrollTop = 0;
      // The row's main link (its first one) as the panel's action, e.g. the lead's page.
      const foot = dialog.querySelector(".row-panel-foot");
      const link = [...row.querySelectorAll("a[href]")].find((a) => !a.closest(".badge"));
      foot.replaceChildren();
      if (link) {
        const a = document.createElement("a");
        a.className = "btn primary";
        a.href = link.href;
        const kind = table.dataset.rowTitle;
        a.textContent = kind ? `Open ${kind.toLowerCase()}` : `Open ${(link.textContent.trim() || "page").slice(0, 40)}`;
        foot.append(a);
      }
      const rows = bodyRows(table);
      const i = rows.indexOf(row);
      dialog.querySelector("[data-rp=pos]").textContent = `${i + 1} of ${rows.length}`;
      dialog.querySelector("[data-rp=prev]").disabled = i <= 0;
      dialog.querySelector("[data-rp=next]").disabled = i >= rows.length - 1;
      document.querySelectorAll("tr.is-open").forEach((r) => r.classList.remove("is-open"));
      row.classList.add("is-open");
    }

    function open(t, r) {
      if (!dialog) build();
      table = t; row = r;
      render();
      dialog.classList.remove("closing");
      if (!dialog.open) dialog.showModal();
      dialog.querySelector("[data-rp=close]").focus({ preventScroll: true });
    }
    function step(delta) {
      const rows = bodyRows(table);
      const next = rows[rows.indexOf(row) + delta];
      if (!next) return;
      row = next;
      row.scrollIntoView({ block: "nearest" });
      render();
      // The new row's values slide in from the direction we moved.
      const body = dialog.querySelector(".row-panel-body");
      if (reduced.matches) return;
      body.classList.remove("swap-down", "swap-up");
      void body.offsetWidth;
      body.classList.add(delta > 0 ? "swap-down" : "swap-up");
      clearTimeout(body._swapTimer);
      body._swapTimer = setTimeout(() => body.classList.remove("swap-down", "swap-up"), 260);
    }
    function close() {
      if (!dialog?.open) return;
      const done = () => {
        dialog.close();
        dialog.classList.remove("closing");
        row?.classList.remove("is-open");
        row?.querySelector(".row-open-btn")?.focus({ preventScroll: true });
      };
      if (reduced.matches) return done();
      dialog.classList.add("closing");
      setTimeout(done, 180);
    }
    return { open };
  })();

  /* ================================================================ column picker */

  const pickers = [...document.querySelectorAll("[data-colpick]")].map(setupPicker);

  function setupPicker(picker) {
    picker.classList.add("js-colpick");
    const form = document.getElementById(picker.dataset.form);
    const table = picker.dataset.table;
    const scope = picker.dataset.scope || "leads";
    const q = (name) => picker.querySelector(`[data-cp=${name}]`);
    const style = document.querySelector(`style[data-cp-style="${picker.dataset.form.slice(3)}"]`);
    const boxes = () => [...picker.querySelectorAll('input[name="col"]')];
    const fieldBoxes = () => [...picker.querySelectorAll('.popover-list input[name="col"]')];
    const box = (col) => boxes().find((b) => b.value === col);
    const summary = picker.querySelector("summary");
    const status = q("status");
    const count = q("count");
    const filter = q("filter");

    // Cells are hidden by a generated stylesheet, so rows drawn later follow it too.
    function render(showing = []) {
      style.textContent = boxes().filter((b) => !b.checked)
        .map((b) => `${table} [data-col="${CSS.escape(b.value)}"]{display:none}`).join("");
      const fields = fieldBoxes();
      count.textContent = `${fields.filter((b) => b.checked).length}/${fields.length}`;
      for (const col of showing) {
        document.querySelectorAll(`${table} [data-col="${CSS.escape(col)}"]`).forEach((cell) => {
          cell.classList.remove("col-in"); void cell.offsetWidth; cell.classList.add("col-in");
        });
      }
    }

    let timer;
    function save(action = "save") {
      clearTimeout(timer);
      status.textContent = "Saving…";
      status.classList.remove("saved");
      timer = setTimeout(async () => {
        const data = new FormData(form);
        data.set("action", action);
        try {
          const response = await fetch(form.getAttribute("action"), {
            method: "POST", body: data, headers: { "X-Requested-With": "fetch" },
          });
          status.textContent = response.ok ? "Saved" : "Couldn't save";
          status.classList.toggle("saved", response.ok);
        } catch {
          status.textContent = "Couldn't save";
        }
      }, action === "reset" ? 0 : 350);
    }

    // A change made here (or in another picker of the same scope on the page).
    function set(changes) {
      const showing = [];
      for (const [col, on] of changes) {
        const b = box(col);
        if (!b) continue;
        if (on && !b.checked) showing.push(col);
        b.checked = on;
      }
      render(showing);
    }
    function resetToDefaults() {
      set(boxes().map((b) => [b.value, b.hasAttribute("data-default")]));
    }
    function changed(list) {
      const changes = list.map((b) => [b.value, b.checked]);
      render(changes.filter(([, on]) => on).map(([col]) => col));
      save();
      pickers.forEach((other) => other !== api && other.scope === scope && other.set(changes));
    }

    picker.addEventListener("change", (e) => { if (e.target.name === "col") changed([e.target]); });
    const visibleFields = () => fieldBoxes().filter((b) => !b.closest("label").hidden);
    q("all")?.addEventListener("click", () => { visibleFields().forEach((b) => (b.checked = true)); changed(visibleFields()); });
    q("none")?.addEventListener("click", () => { visibleFields().forEach((b) => (b.checked = false)); changed(visibleFields()); });
    q("reset").addEventListener("click", (e) => {
      e.preventDefault();
      pickers.forEach((p) => p.scope === scope && p.resetToDefaults());
      save("reset");
    });
    q("save").addEventListener("click", (e) => e.preventDefault());

    filter?.addEventListener("input", () => {
      const needle = filter.value.trim().toLowerCase().replace(/\s+/g, "_");
      let any = false;
      picker.querySelectorAll(".popover-list .col-option").forEach((labelEl) => {
        labelEl.hidden = !!needle && !labelEl.dataset.name.toLowerCase().includes(needle);
        any ||= !labelEl.hidden;
      });
      q("nomatch").hidden = any;
    });
    filter?.addEventListener("keydown", (e) => { if (e.key === "Enter") e.preventDefault(); });

    // Behave like a menu: eases out on Escape, a click outside or the button; opens toward the
    // side with room.
    function close() {
      if (!picker.open || picker.classList.contains("closing")) return;
      if (reduced.matches) { picker.open = false; status.textContent = ""; return; }
      picker.classList.add("closing");
      setTimeout(() => { picker.open = false; picker.classList.remove("closing"); status.textContent = ""; }, 120);
    }
    summary.addEventListener("click", (e) => { if (picker.open) { e.preventDefault(); close(); } });
    document.addEventListener("click", (e) => { if (picker.open && !picker.contains(e.target)) close(); });
    picker.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && picker.open) { e.preventDefault(); e.stopPropagation(); close(); summary.focus(); }
    });
    picker.addEventListener("toggle", () => {
      if (!picker.open) return;
      picker.classList.remove("start");
      if (picker.querySelector(".popover").getBoundingClientRect().left < 8) picker.classList.add("start");
      (filter || boxes()[0])?.focus({ preventScroll: true });
    });

    const api = { scope, set, resetToDefaults };
    return api;
  }

  /* ================================================================ set up every table */

  for (const table of tables()) {
    makeSortable(table);
    addOpenColumn(table);
    if (table.hasAttribute("data-enter")) enter(table);
    // A soft edge on a sticky first column once the table scrolls sideways.
    const wrap = table.closest(".table-wrap");
    wrap?.addEventListener("scroll", () => wrap.classList.toggle("scrolled", wrap.scrollLeft > 0), { passive: true });
  }
})();
