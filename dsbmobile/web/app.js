"use strict";

/* Web UI for the DSBmobile API: today's plans and the archive by date.
   No build step, no dependencies. All requests use relative URLs so the
   app also works behind a reverse proxy under a sub-path. */

const TZ = "Europe/Berlin";
const view = document.getElementById("view");
const statusEl = document.getElementById("status");
const toastEl = document.getElementById("toast");

const fmt = {
  dayLong: new Intl.DateTimeFormat("de-DE", { weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }),
  month: new Intl.DateTimeFormat("de-DE", { month: "long", year: "numeric", timeZone: "UTC" }),
  time: new Intl.DateTimeFormat("de-DE", { hour: "2-digit", minute: "2-digit", timeZone: TZ }),
  stamp: new Intl.DateTimeFormat("de-DE", { weekday: "short", day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit", timeZone: TZ }),
  isoDay: new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit", timeZone: TZ }),
};

/* ------------------------------------------------------------- helpers */
function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

async function api(path, options = {}) {
  const r = await fetch(path, { headers: { Accept: "application/json" }, ...options });
  if (!r.ok) {
    let detail = "";
    try { detail = (await r.json()).detail; } catch (_) { /* not JSON */ }
    const err = new Error(typeof detail === "string" && detail ? detail : `HTTP ${r.status}`);
    err.status = r.status;
    throw err;
  }
  return r.json();
}

const parseDay = (iso) => new Date(iso + "T00:00:00Z");      // "2026-12-02" as a calendar date
const todayIso = () => fmt.isoDay.format(new Date());
const capital = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const pages = (n) => (n === 1 ? "1 Seite" : `${n} Seiten`);

function stamp(iso) {
  return iso ? fmt.stamp.format(new Date(iso)).replace(",", "") + " Uhr" : "ohne Datum";
}

let toastTimer;
function toast(text) {
  toastEl.textContent = text;
  toastEl.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toastEl.hidden = true; }, 4000);
}

function show(...nodes) {
  view.replaceChildren(...nodes);
}

function emptyState(title, ...paragraphs) {
  return h("section", { class: "empty" }, h("h1", null, title), paragraphs.map((p) => (p instanceof Node ? p : h("p", null, p))));
}

function errorState(err, what) {
  if (err.status === 401) {
    return emptyState(
      "Anmeldung nötig",
      "Auf diesem Server ist kein festes DSBmobile-Konto eingerichtet. Lade die Seite neu und melde dich mit Benutzername und Passwort von DSBmobile an.",
    );
  }
  if (err.status === 502) {
    return emptyState(`${what} konnte nicht geladen werden`, "DSBmobile antwortet gerade nicht wie erwartet. Versuch es in ein paar Minuten noch einmal.", h("p", null, err.message));
  }
  return emptyState(`${what} konnte nicht geladen werden`, err.message);
}

/* --------------------------------------------------------- plan pieces */
function pageFigure(page, url, single) {
  if (page.kind === "image") {
    return h("figure", { class: "sheet" },
      h("a", { href: url, target: "_blank", rel: "noopener", title: "In voller Größe öffnen" },
        h("img", { src: url, alt: page.title ? `${page.title}, Seite ${page.index + 1}` : `Seite ${page.index + 1}`, loading: "lazy", decoding: "async" })),
      single ? null : h("figcaption", null, `Seite ${page.index + 1}`));
  }
  const label = page.kind === "pdf" ? "PDF öffnen" : page.kind === "html" ? "Originalseite öffnen" : "Datei öffnen";
  return h("figure", { class: "sheet" }, h("a", { class: "file-link", href: url, target: "_blank", rel: "noopener" }, `${label} (Seite ${page.index + 1})`));
}

function pageGrid(list, urlOf) {
  const shown = list.filter((p) => p.kind !== "html");
  if (!shown.length) return null;
  return h("div", { class: shown.length > 1 ? "pages two" : "pages" }, shown.map((p) => pageFigure(p, urlOf(p), shown.length === 1)));
}

function untisTable(days) {
  if (!days.length) return h("p", { class: "loading" }, "Keine Einträge.");
  return days.map((day) => {
    const headers = day.headers.length ? day.headers : Object.keys(day.rows[0] || {}).filter((k) => k !== "_group");
    const body = [];
    let group = null;
    for (const row of day.rows) {
      if (row._group && row._group !== group) {
        group = row._group;
        body.push(h("tr", { class: "group" }, h("td", { colspan: headers.length }, group)));
      }
      body.push(h("tr", null, headers.map((k) => h("td", { class: /text|bemerk|info/i.test(k) ? "wrap" : null }, row[k] || ""))));
    }
    return h("section", { class: "untis-day" },
      h("h3", null, day.title),
      day.info.length ? h("div", { class: "untis-info" }, day.info.map((cells) => h("p", null, cells.filter(Boolean).join(": ")))) : null,
      day.rows.length
        ? h("div", { class: "table-wrap" }, h("table", null,
            h("thead", null, h("tr", null, headers.map((k) => h("th", { scope: "col" }, k)))),
            h("tbody", null, body)))
        : h("p", { class: "loading" }, "Keine Vertretungen für diesen Tag."));
  });
}

function tableSlot(url) {
  const slot = h("div", null, h("p", { class: "loading" }, "Tabelle wird geladen…"));
  api(url)
    .then((t) => slot.replaceChildren(...untisTable(t.days).flat()))
    .catch((e) => slot.replaceChildren(h("p", { class: "error-text" }, `Tabelle nicht lesbar: ${e.message}`)));
  return slot;
}

/* ------------------------------------------------------------ current */
async function renderNow() {
  setTab("now");
  show(h("p", { class: "loading" }, "Pläne werden geladen…"));
  let plans, news;
  try {
    [plans, news] = await Promise.all([api("plans"), api("news").catch(() => [])]);
  } catch (e) {
    show(errorState(e, "Die Pläne"));
    return;
  }
  const head = h("header", { class: "day-head" },
    h("h1", null, capital(fmt.dayLong.format(parseDay(todayIso())))),
    h("p", null, plans.length ? `${plans.length === 1 ? "1 Plan" : `${plans.length} Pläne`} auf DSBmobile` : "Gerade ist auf DSBmobile kein Plan hochgeladen."));

  const newsBlock = news.length
    ? h("section", { class: "news", "aria-label": "Nachrichten" }, news.map((n) =>
        h("article", { class: "note" },
          h("h2", null, n.title || "Nachricht"),
          n.date ? h("span", { class: "when" }, stamp(n.date)) : null,
          n.text ? h("p", null, n.text) : null)))
    : null;

  const planBlocks = plans.map((plan) =>
    h("section", { class: "plan" },
      h("div", { class: "plan-head" },
        h("h2", null, plan.title || "Plan"),
        h("span", { class: "when" }, `Hochgeladen ${stamp(plan.updated)}`)),
      plan.table_url ? tableSlot(plan.table_url) : null,
      pageGrid(plan.pages, (p) => p.proxy_url)));

  show(head, newsBlock, ...planBlocks);
}

/* ------------------------------------------------------------ archive */
const archiveState = { dates: null, month: null };

async function loadDates(force) {
  if (!archiveState.dates || force) archiveState.dates = await api("archive/dates");
  return archiveState.dates;
}

function monthOf(iso) { return iso.slice(0, 7); }
function shiftMonth(month, delta) {
  const [y, m] = month.split("-").map(Number);
  const d = new Date(Date.UTC(y, m - 1 + delta, 1));
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}

function calendar(dates, month, selected) {
  const counts = new Map(dates.map((d) => [d.date, d.snapshots]));
  const months = dates.map((d) => monthOf(d.date));
  const first = months[0] || month;
  const last = months[months.length - 1] || month;
  const [y, m] = month.split("-").map(Number);
  const start = new Date(Date.UTC(y, m - 1, 1));
  const lead = (start.getUTCDay() + 6) % 7;                // Monday first
  const length = new Date(Date.UTC(y, m, 0)).getUTCDate();
  const today = todayIso();

  const cells = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"].map((d) => h("span", { class: "dow", "aria-hidden": "true" }, d));
  for (let i = 0; i < lead; i++) cells.push(h("span"));
  for (let day = 1; day <= length; day++) {
    const iso = `${month}-${String(day).padStart(2, "0")}`;
    const n = counts.get(iso);
    const cls = ["cal-day", n ? "has" : "", iso === today ? "today" : ""].join(" ").trim();
    const label = `${fmt.dayLong.format(parseDay(iso))}${n ? `, ${n === 1 ? "1 Fassung" : `${n} Fassungen`}` : ", nichts archiviert"}`;
    cells.push(n
      ? h("a", { class: cls, href: `#/archiv/${iso}`, "aria-label": label, "aria-current": iso === selected ? "date" : null }, day)
      : h("span", { class: cls, title: "Nichts archiviert" }, day));
  }

  const nav = (delta, label, disabled) => h("button", {
    class: "icon-btn", type: "button", "aria-label": label, disabled,
    onclick: () => { archiveState.month = shiftMonth(month, delta); renderCalendar(); },
  }, delta < 0 ? "‹" : "›");

  return h("div", { class: "cal" },
    h("div", { class: "cal-head" },
      nav(-1, "Vorheriger Monat", month <= first),
      h("strong", { "aria-live": "polite" }, capital(fmt.month.format(start))),
      nav(1, "Nächster Monat", month >= last)),
    h("div", { class: "cal-grid" }, cells));
}

let renderCalendar = () => {};

function versionCard(snap, open) {
  const time = snap.updated ? fmt.time.format(new Date(snap.updated)) : "–";
  const covers = (snap.covers || []).map((d) => fmt.dayLong.format(parseDay(d)).split(",")[0] + " " + d.slice(8, 10) + "." + d.slice(5, 7) + ".");
  const details = h("details", { class: "version", open },
    h("summary", null,
      h("span", { class: "time" }, time),
      h("span", { class: "title" }, snap.title || "Plan"),
      h("span", { class: "meta" }, [pages(snap.pages.length), covers.length ? `für ${covers.join(" und ")}` : null].filter(Boolean).join(", "))),
  );
  let filled = false;
  const fill = () => {
    if (filled) return;
    filled = true;
    details.append(h("div", { class: "version-body" },
      snap.table_url ? tableSlot(snap.table_url) : null,
      pageGrid(snap.pages, (p) => p.archive_url)));
  };
  if (open) fill();
  details.addEventListener("toggle", () => { if (details.open) fill(); });
  return details;
}

function groupByPlan(snaps) {
  const groups = new Map();
  for (const s of snaps) {
    const k = `${s.section}/${s.key}`;
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(s);
  }
  return [...groups.values()]
    .map((list) => list.sort((a, b) => (b.updated || "").localeCompare(a.updated || "")))
    .sort((a, b) => (a[0].title || "").localeCompare(b[0].title || "", "de"));
}

async function runArchive(button) {
  button.disabled = true;
  button.textContent = "Wird geprüft…";
  try {
    const res = await api("archive/run", { method: "POST" });
    const n = res.added.length;
    toast(n ? `${n === 1 ? "1 neue Fassung" : `${n} neue Fassungen`} archiviert` : "Nichts Neues auf DSBmobile");
    archiveState.dates = null;
    const target = n ? res.added[res.added.length - 1].date : currentArchiveDate();
    if (n && location.hash !== `#/archiv/${target}`) location.hash = `#/archiv/${target}`;
    else await renderArchive(target);
  } catch (e) {
    toast(`Prüfen fehlgeschlagen: ${e.message}`);
    button.disabled = false;
    button.textContent = "Jetzt prüfen";
  }
}

function currentArchiveDate() {
  const m = location.hash.match(/^#\/archiv\/(\d{4}-\d{2}-\d{2})$/);
  return m ? m[1] : null;
}

function railActions(status) {
  const box = h("div", { class: "rail-actions" });
  if (status.collecting) {
    const mins = Math.round((status.interval_seconds || 0) / 60);
    box.append(h("p", null, mins >= 1 ? `Prüft DSBmobile alle ${mins === 1 ? "Minute" : `${mins} Minuten`} auf neue Pläne.` : "Prüft DSBmobile regelmäßig auf neue Pläne."));
    if (status.keep_days) box.append(h("p", null, `Behält die letzten ${status.keep_days} Tage.`));
    if (status.last_error) box.append(h("p", { class: "error-text" }, `Letzte Prüfung fehlgeschlagen: ${status.last_error}`));
    const btn = h("button", { class: "btn", type: "button", onclick: () => runArchive(btn) }, "Jetzt prüfen");
    box.append(btn);
  } else {
    box.append(h("p", null, "Es wird nichts Neues archiviert, weil DSB_USERNAME und DSB_PASSWORD fehlen."));
  }
  return box;
}

async function renderArchive(requested) {
  setTab("archive");
  if (!view.querySelector(".archive")) show(h("p", { class: "loading" }, "Archiv wird geladen…"));
  let status, dates;
  try {
    status = await api("archive/status");
    updateFooter(status);
    if (!status.enabled) {
      show(emptyState("Das Archiv ist aus",
        h("p", null, "Setze ", h("code", null, "DSB_ARCHIVE_DIR"), " auf einen Ordner (im Docker-Image ist das ", h("code", null, "/data"), ") und trage mit ", h("code", null, "DSB_USERNAME"), " und ", h("code", null, "DSB_PASSWORD"), " das Konto ein, das archiviert werden soll.")));
      return;
    }
    dates = await loadDates();
  } catch (e) {
    show(errorState(e, "Das Archiv"));
    return;
  }

  if (!dates.length) {
    const btn = status.collecting ? h("button", { class: "btn", type: "button", onclick: () => runArchive(btn) }, "Jetzt prüfen") : null;
    show(emptyState("Noch nichts archiviert",
      status.collecting
        ? "Sobald DSBmobile einen Plan zeigt, wird er hier abgelegt, sortiert nach dem Tag, an dem er hochgeladen wurde."
        : "Trage DSB_USERNAME und DSB_PASSWORD ein, damit Pläne archiviert werden.",
      btn));
    return;
  }

  const known = new Set(dates.map((d) => d.date));
  const selected = requested && known.has(requested) ? requested : dates[dates.length - 1].date;
  if (!archiveState.month || requested) archiveState.month = monthOf(selected);

  const rail = h("aside", { class: "rail", "aria-label": "Kalender" });
  renderCalendar = () => rail.replaceChildren(calendar(dates, archiveState.month, selected), railActions(status));
  renderCalendar();

  const main = h("div", null, h("p", { class: "loading" }, "Wird geladen…"));
  show(h("div", { class: "archive" }, rail, main));

  let day;
  try {
    day = await api(`archive/${selected}`);
  } catch (e) {
    main.replaceChildren(errorState(e, "Dieser Tag"));
    return;
  }
  const groups = groupByPlan(day.snapshots);
  const versions = day.snapshots.length;
  main.replaceChildren(
    h("header", { class: "day-head" },
      h("h1", null, capital(fmt.dayLong.format(parseDay(selected)))),
      h("p", null, `${groups.length === 1 ? "1 Plan" : `${groups.length} Pläne`} hochgeladen, ${versions === 1 ? "1 Fassung" : `${versions} Fassungen`} archiviert`)),
    ...groups.map((list) => h("section", { class: "plan-group" },
      h("h2", null, list[0].title || "Plan"),
      versionCard(list[0], true),
      list.length > 1 ? h("p", { class: "older" }, list.length === 2 ? "Frühere Fassung vom selben Tag" : `${list.length - 1} frühere Fassungen vom selben Tag`) : null,
      list.slice(1).map((s) => versionCard(s, false)))));
}

/* ------------------------------------------------------------- setup */
let setupState = null;

async function getSetup(force) {
  if (!setupState || force) {
    try {
      setupState = await api("setup");
    } catch (e) {
      setupState = { configured: true };          // older server without /setup
    }
  }
  return setupState;
}

function field(id, label, input, hint) {
  return h("div", { class: "field" },
    h("label", { for: id }, label),
    input,
    hint ? h("p", { class: "hint", id: `${id}-hint` }, hint) : null);
}

function renderSetup(state) {
  setTab(null);
  document.title = "Einrichten – Vertretungsplan";

  const user = h("input", {
    id: "setup-user", name: "username", autocomplete: "username", autocapitalize: "off",
    spellcheck: "false", required: true, "aria-describedby": "setup-user-hint",
  });
  const pass = h("input", {
    id: "setup-pass", name: "password", type: "password", autocomplete: "current-password", required: true,
  });
  const toggle = h("button", {
    class: "link-btn", type: "button", "aria-controls": "setup-pass", "aria-pressed": "false",
    onclick: () => {
      const showing = pass.type === "text";
      pass.type = showing ? "password" : "text";
      toggle.setAttribute("aria-pressed", String(!showing));
      toggle.textContent = showing ? "Anzeigen" : "Verbergen";
    },
  }, "Anzeigen");
  const error = h("p", { class: "form-error", role: "alert" });
  const submit = h("button", { class: "btn primary", type: "submit" }, "Verbinden und speichern");

  const fail = (text, focus) => {
    error.textContent = text;
    if (focus) focus.focus();
  };

  const form = h("form", {
    class: "setup-form", novalidate: true,
    onsubmit: async (ev) => {
      ev.preventDefault();
      error.textContent = "";
      const username = user.value.trim();
      const password = pass.value;
      if (!username) return fail("Gib deinen Benutzernamen ein.", user);
      if (!password) return fail("Gib dein Passwort ein.", pass);

      submit.disabled = true;
      submit.textContent = "Wird geprüft…";
      try {
        const res = await api("setup", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ username, password }),
        });
        setupState = null;
        renderSetupDone(res, state);
      } catch (e) {
        submit.disabled = false;
        submit.textContent = "Verbinden und speichern";
        if (e.status === 400) fail("DSBmobile kennt diesen Benutzernamen oder dieses Passwort nicht. Prüf beides und versuch es noch einmal.", pass);
        else if (e.status === 409) { setupState = null; route(); }
        else if (e.status === 502) fail("DSBmobile ist gerade nicht erreichbar. Versuch es in ein paar Minuten noch einmal.");
        else if (e.status === 500) fail(`Der Server konnte die Zugangsdaten nicht speichern (${e.message}).`);
        else fail(`Das hat nicht geklappt: ${e.message}`);
      }
    },
  },
    field("setup-user", "Benutzername", user, "Meist eine Nummer, zum Beispiel aus dem Elternbrief deiner Schule."),
    h("div", { class: "field" },
      h("label", { for: "setup-pass" }, "Passwort"),
      h("div", { class: "pass-row" }, pass, toggle)),
    error,
    submit);

  show(h("section", { class: "setup" },
    h("h1", null, "Mit DSBmobile verbinden"),
    h("p", { class: "lead" }, "Gib die Zugangsdaten ein, die deine Schule dir für DSBmobile gegeben hat. Danach zeigt diese Seite eure Vertretungspläne" + (state.archive ? " und legt jede neue Fassung im Archiv ab." : ".")),
    form,
    h("p", { class: "fine" },
      "Die Zugangsdaten werden auf diesem Server in ", h("code", null, state.env_file || ".env"),
      " gespeichert. Nutze nur deinen eigenen Zugang und mach diesen Server nicht öffentlich erreichbar.")));
  user.focus();
}

function renderSetupDone(res, state) {
  const mins = Math.round((state.interval_seconds || 0) / 60);
  show(h("section", { class: "setup done" },
    h("h1", null, "Verbunden"),
    h("p", { class: "lead" }, "DSBmobile hat deine Zugangsdaten angenommen. Sie sind in ", h("code", null, res.env_file), " gespeichert, auch für den nächsten Start."),
    res.archiving
      ? h("p", null, mins >= 1
          ? `Das Archiv holt jetzt die aktuellen Pläne und prüft danach alle ${mins === 1 ? "Minute" : `${mins} Minuten`} auf neue Fassungen.`
          : "Das Archiv holt jetzt die aktuellen Pläne.")
      : null,
    h("p", null, h("a", { class: "btn primary", href: "#/" }, "Pläne ansehen"))));
  view.querySelector("a.btn").focus();
  api("archive/status").then(updateFooter).catch(() => {});
}

/* ------------------------------------------------------------- shell */
function setTab(tab) {
  for (const a of document.querySelectorAll(".tabs a")) {
    if (a.dataset.tab === tab) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  document.title = tab === "archive" ? "Archiv – Vertretungsplan" : "Vertretungsplan";
}

function updateFooter(status) {
  if (!status || !status.enabled) { statusEl.textContent = ""; return; }
  const n = status.snapshots;
  const parts = [`${n === 1 ? "1 Fassung" : `${n} Fassungen`} im Archiv`];
  if (status.last_run) parts.push(`zuletzt geprüft um ${fmt.time.format(new Date(status.last_run))} Uhr`);
  statusEl.textContent = parts.join(", ");
}

async function route() {
  const state = await getSetup();
  if (!state.configured) {
    renderSetup(state);
    return;
  }
  const hash = location.hash || "#/";
  if (hash.startsWith("#/archiv")) {
    renderArchive(currentArchiveDate());
  } else {
    renderNow();
  }
}

window.addEventListener("hashchange", () => { route(); view.focus({ preventScroll: true }); });
api("archive/status").then(updateFooter).catch(() => {});
route();
