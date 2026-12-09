/* =====================================================================
   Constants
   ===================================================================== */
export const CATEGORIES = ["Transport", "Date", "Clothes", "Education", "Medicine", "Home", "Others", "Supplies", "Health", "Gift"];
export const CAT_COLORS = {
  Transport: "var(--chart-transport)", Date: "var(--chart-date)", Clothes: "var(--chart-clothes)", Shopping: "var(--chart-shopping)",
  Education: "var(--chart-education)", Medicine: "var(--chart-medicine)", Home: "var(--chart-home)", Others: "var(--chart-others)",
  Supplies: "var(--chart-supplies)", Health: "var(--chart-health)", Gift: "var(--chart-gift)"
};
export const SRC = {
  spending: { label: "Spending records", color: "var(--chart-spending)" }
};
export const SRC_NOTE = {
  spending: "Trends use your categorized Spending records."
};
export const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const nf = new Intl.NumberFormat("en-IN");
export const money = (n) => "Rs " + nf.format(n);
export const signed = (n) => (n > 0 ? "+" : n < 0 ? "\u2212" : "") + nf.format(Math.abs(n));
export const sumBy = (arr, fn) => arr.reduce((s, x) => s + fn(x), 0);

/* =====================================================================
   DOM helpers
   ===================================================================== */
export const $ = (id) => document.getElementById(id);

function appendKids(e, kids) {
  for (const k of kids) {
    if (k === null || k === undefined || k === false) continue;
    if (Array.isArray(k)) appendKids(e, k);
    else e.append(k.nodeType ? k : document.createTextNode(String(k)));
  }
}
export function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  if (props) {
    for (const k in props) {
      const v = props[k];
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") e.className = v;
      else if (k === "text") e.textContent = v;
      else if (k === "style") e.style.cssText = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else if (k === "value" || k === "checked" || k === "disabled" || k === "selected") e[k] = v;
      else e.setAttribute(k, v === true ? "" : v);
    }
  }
  appendKids(e, kids);
  return e;
}

const SVGNS = "http://www.w3.org/2000/svg";
export function svg(tag, attrs, ...kids) {
  const e = document.createElementNS(SVGNS, tag);
  for (const k in (attrs || {})) e.setAttribute(k, attrs[k]);
  for (const k of kids) {
    if (k === null || k === undefined) continue;
    e.append(k.nodeType ? k : document.createTextNode(String(k)));
  }
  return e;
}

const ICONS = {
  dashboard: "M3 3h7v7H3z M14 3h7v7h-7z M14 14h7v7h-7z M3 14h7v7H3z",
  person: "M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2 M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z",
  incoming: "M12 5v14 M19 12l-7 7-7-7",
  spending: "M12 19V5 M5 12l7-7 7 7",
  budgets: "M3 7h18v12H3z M3 7l2-3h14l2 3 M16 13h2",
  prediction: "M3 17l6-6 4 4 8-8 M15 7h6v6",
  reports: "M4 20V10 M10 20V4 M16 20v-8 M22 20H2",
  savings: "M3 8h18v12H3z M3 8l2-4h14l2 4 M3 12h18 M16 15h2",
  loans: "M12 3v18 M17 7c0-1.7-2-2.5-5-2.5S7 5.3 7 7s1.8 2.4 5 3 5 1.4 5 3.2-2 3.3-5 3.3-5-1.3-5-3",
  backup: "M12 3v12 M7 10l5 5 5-5 M4 21h16",
  settings: "M4 6h10 M18 6h2 M4 12h4 M12 12h8 M4 18h12 M16 18h4 M14 4v4 M10 10v4 M16 16v4",
  history: "M12 7v5l3 2 M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z",
  microphone: "M12 1a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z M19 10v1a7 7 0 0 1-14 0v-1 M12 18v5 M8 23h8",
  sun: "M12 17a5 5 0 1 0 0-10 5 5 0 0 0 0 10z M12 1v2 M12 21v2 M4.2 4.2l1.4 1.4 M18.4 18.4l1.4 1.4 M1 12h2 M21 12h2 M4.2 19.8l1.4-1.4 M18.4 5.6l1.4-1.4",
  moon: "M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"
};
export function icon(name) {
  return svg("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" },
    svg("path", { d: ICONS[name] }));
}

/* =====================================================================
   Dates & parsing
   ===================================================================== */
function pad(n) { return String(n).padStart(2, "0"); }
export function dateStr(d) { return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
export function todayStr() { return dateStr(new Date()); }
export function addDays(d, n) { return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n); }
export function fmtDate(iso) {
  const p = String(iso).slice(0, 10).split("-");
  if (p.length !== 3) return String(iso);
  return parseInt(p[2], 10) + " " + MONTHS[parseInt(p[1], 10) - 1] + " " + p[0];
}
export function fmtDateTime(ts) {
  const d = fmtDate(ts);
  const t = String(ts).slice(11, 16);
  return t ? d + " \u00B7 " + t : d;
}
export function shortDate(iso) {
  const p = iso.split("-");
  return MONTHS[parseInt(p[1], 10) - 1] + " " + parseInt(p[2], 10);
}
export function monthLabel(iso) {
  const p = iso.split("-");
  return MONTHS[parseInt(p[1], 10) - 1] + " '" + p[0].slice(2);
}
export function daysBetween(a, b) {
  const pa = a.split("-").map(Number), pb = b.split("-").map(Number);
  return Math.round((Date.UTC(pb[0], pb[1] - 1, pb[2]) - Date.UTC(pa[0], pa[1] - 1, pa[2])) / 86400000);
}
export function parseAmount(s) {
  const t = String(s).replace(/[,\s]/g, "");
  if (!/^\d+$/.test(t)) return null;
  const n = parseInt(t, 10);
  return n > 0 && n <= 999999999 ? n : null;
}

/* =====================================================================
   UI building blocks
   ===================================================================== */
export function toast(msg, type) {
  const t = h("div", { class: "toast" + (type ? " " + type : ""), role: "status", text: msg });
  $("toasts").append(t);
  setTimeout(() => { t.classList.add("out"); setTimeout(() => t.remove(), 260); }, type === "err" ? 5000 : 3000);
}

export function openModal(opts) {
  const err = h("p", { class: "form-error", role: "alert" });
  const cancel = h("button", { type: "button", class: "btn", text: opts.cancelText || "Cancel" });
  const ok = h("button", { type: "submit", class: "btn " + (opts.danger ? "danger-solid" : "primary"), text: opts.confirmText || "Save" });
  const form = h("form", null,
    h("div", { class: "modal-head" }, h("h3", { text: opts.title })),
    h("div", { class: "modal-body" }, opts.body, err),
    h("div", { class: "modal-foot" }, opts.hideCancel ? null : cancel, ok));
  const dlg = h("dialog", { class: "modal " + (opts.className || "") }, form);
  const close = () => { if (dlg.open) dlg.close(); };
  dlg.addEventListener("close", () => dlg.remove());
  cancel.addEventListener("click", close);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    err.textContent = "";
    ok.disabled = true;
    try {
      const r = opts.onConfirm ? await opts.onConfirm() : true;
      if (r === false) { ok.disabled = false; return; }
      close();
    } catch (ex) {
      err.textContent = ex.message || "Something went wrong";
      ok.disabled = false;
    }
  });
  document.body.append(dlg);
  dlg.showModal();
  const first = dlg.querySelector("input, select");
  if (first) first.focus();
  return dlg;
}

export function confirmDialog(title, message, confirmText, onConfirm) {
  return openModal({ title: title, body: h("p", { class: "modal-text", text: message }), confirmText: confirmText, danger: true, onConfirm: onConfirm });
}

export function field(label, input, hint) {
  return h("label", { class: "field" },
    h("span", { class: "field-label", text: label }), input,
    hint ? h("span", { class: "field-hint", text: hint }) : null);
}

export function card(head, ...kids) {
  const c = h("section", { class: "card" });
  if (head && head.title) {
    c.append(h("div", { class: "card-head" },
      h("div", null, h("h2", { text: head.title }), head.sub ? h("p", { class: "sub", text: head.sub }) : null),
      head.right || null));
  }
  appendKids(c, kids);
  return c;
}

export function stat(label, value, sub, tone) {
  return h("div", { class: "card stat" },
    h("div", { class: "stat-label", text: label }),
    h("div", { class: "stat-value num" + (tone ? " " + tone : ""), text: value }),
    sub ? h("div", { class: "stat-sub", text: sub }) : null);
}

export function segmented(options, value, onChange) {
  let cur = value;
  const wrap = h("div", { class: "seg", role: "radiogroup" });
  const btns = options.map((o) => h("button", {
    type: "button", class: "seg-btn" + (o.value === cur ? " on" : ""), role: "radio",
    "aria-checked": String(o.value === cur), text: o.label, onclick: () => set(o.value)
  }));
  function set(v) {
    cur = v;
    options.forEach((o, i) => {
      btns[i].classList.toggle("on", o.value === v);
      btns[i].setAttribute("aria-checked", String(o.value === v));
    });
    if (onChange) onChange(v);
  }
  wrap.append(...btns);
  wrap.value = () => cur;
  wrap.set = set;
  return wrap;
}

export function table(heads, rows) {
  return h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
    h("thead", null, h("tr", null, heads.map((x) => {
      const label = Array.isArray(x) ? x[0] : x;
      const cls = Array.isArray(x) ? x[1] : "";
      return h("th", { class: cls, text: label });
    }))),
    h("tbody", null, rows)));
}

export function emptyBox(title, text, action) {
  return h("div", { class: "empty" }, h("strong", { text: title }), text ? h("div", { text: text }) : null, action || null);
}
export function loadingNode() { return h("div", { class: "loading" }, h("span", { class: "spinner" }), "Loading\u2026"); }
export function errorCard(msg, retry) {
  return card(null, emptyBox("Something went wrong", msg, retry ? h("button", { class: "btn", type: "button", style: "margin-top:14px", text: "Try again", onclick: retry }) : null));
}
export function badge(text, tone) { return h("span", { class: "badge" + (tone ? " " + tone : ""), text: text }); }
export function dotEl(color) { return h("span", { class: "dot", style: "background:" + color }); }
export function catChip(c) { return h("span", { class: "cat" }, dotEl(CAT_COLORS[c] || "var(--chart-neutral)"), c); }
export function iconBtn(label, cls, onclick) { return h("button", { type: "button", class: "btn sm " + (cls || ""), text: label, onclick: onclick }); }

/* Who owes whom. Negative entries = you paid. Positive entries = they paid. */
export function owes(p, net) {
  if (net < 0) return { head: p + " owes you " + money(-net), tone: "pos", note: "You have paid " + money(-net) + " more than " + p + " has paid for you." };
  if (net > 0) return { head: "You owe " + p + " " + money(net), tone: "neg", note: p + " has paid " + money(net) + " more for you than you have paid for " + p + "." };
  return { head: "All settled with " + p, tone: "muted", note: "Nothing is owed in either direction." };
}

export function budgetTone(pct) { return pct >= 100 ? "danger" : pct >= 80 ? "warn" : "ok"; }
export function budgetWarning(b) {
  if (b.remaining < 0) return { tone: "danger", text: "Over budget by " + money(-b.remaining) + "." };
  if (b.percent >= 100) return { tone: "danger", text: "This budget is fully used." };
  if (b.percent >= 80) return { tone: "warn", text: "Close to the limit. Only " + money(b.remaining) + " left." };
  if (b.percent >= 50) return { tone: "info", text: "More than half of this budget is used." };
  return null;
}
export function statusTone(s) { return s === "active" ? "pos" : s === "upcoming" ? "info" : ""; }
export function cap(s) { return s.charAt(0).toUpperCase() + s.slice(1); }
export function progress(pct) {
  const w = Math.min(Math.max(pct, 0), 100);
  return h("div", { class: "progress", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(w) },
    h("div", { class: "progress-fill " + budgetTone(pct), style: "width:" + w + "%" }));
}

export function budgetCard(b, onEdit, onDelete) {
  const w = budgetWarning(b);
  const today = todayStr();
  let when = "";
  if (b.status === "active") { const d = daysBetween(today, b.end_date); when = d === 0 ? "Ends today" : d + " day" + (d === 1 ? "" : "s") + " left"; }
  else if (b.status === "upcoming") { const d = daysBetween(today, b.start_date); when = "Starts in " + d + " day" + (d === 1 ? "" : "s"); }
  else when = "Ended " + fmtDate(b.end_date);
  const c = h("section", { class: "card" },
    h("div", { class: "bd-top" },
      h("div", null, h("div", { class: "bd-name", text: b.name }), h("div", { class: "bd-dates", text: fmtDate(b.start_date) + " \u2013 " + fmtDate(b.end_date) + " \u00B7 " + when })),
      badge(cap(b.status), statusTone(b.status))),
    progress(b.percent),
    h("div", { class: "bd-nums" },
      h("div", null, h("span", { text: "Limit" }), h("strong", { class: "num", text: money(b.limit) })),
      h("div", null, h("span", { text: "Spent" }), h("strong", { class: "num", text: money(b.spent) })),
      h("div", null, h("span", { text: b.remaining >= 0 ? "Remaining" : "Over by" }), h("strong", { class: "num " + (b.remaining < 0 ? "neg" : ""), text: money(Math.abs(b.remaining)) }))),
    w ? h("div", { class: "alert " + w.tone, text: w.text }) : null,
    h("div", { class: "bd-foot" },
      h("strong", { class: "num", text: b.percent + "% used" }),
      h("div", { class: "actions" },
        onEdit ? iconBtn("Edit", "", () => onEdit(b)) : null,
        onDelete ? iconBtn("Delete", "danger", () => onDelete(b)) : null)));
  return c;
}

export function activeBudgetsSoonest(budgets) {
  return budgets.filter((b) => b.status === "active")
    .sort((a, b) => a.end_date.localeCompare(b.end_date) || a.id - b.id);
}

export function parseSigned(s) {
  const t = String(s).trim().replace(/[,\s]/g, "").replace(/−/g, "-");
  if (!/^[+-]?\d+$/.test(t)) return null;
  const n = parseInt(t, 10);
  return n !== 0 && Math.abs(n) <= 999999999 ? n : null;
}
