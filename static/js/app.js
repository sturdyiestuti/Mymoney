"use strict";

const appScriptUrl = document.currentScript && document.currentScript.src;
const moduleBaseUrl = appScriptUrl || new URL("/static/js/app.js", location.href).href;
const moduleUrl = (name) => new URL(name, moduleBaseUrl).href;

Promise.all([
  import(moduleUrl("api.js")),
  import(moduleUrl("shared.js")),
  import(moduleUrl("state.js")),
  import(moduleUrl("statement-import.js"))
]).then(([apiModule, sharedModule, stateModule, statementModule]) => {
  const { API } = apiModule;
  const {
    CATEGORIES, CAT_COLORS, SRC, SRC_NOTE, MONTHS, money, signed, sumBy,
    $, h, svg, icon, dateStr, todayStr, addDays, fmtDate, fmtDateTime, shortDate,
    monthLabel, daysBetween, parseAmount, parseSigned, toast, openModal,
    confirmDialog, field, card, stat, segmented, table, emptyBox, loadingNode,
    errorCard, badge, dotEl, catChip, iconBtn, owes, budgetTone, budgetWarning,
    statusTone, cap, progress, budgetCard, activeBudgetsSoonest
  } = sharedModule;
  const { state } = stateModule;
  const MODULAR_WORKSPACE = document.body.classList.contains("workspace-app");
  const { registerStatementImporter } = statementModule;
/* =====================================================================
   Router, navigation, theme
   ===================================================================== */
const PAGES = {};
  let authenticated = false;
let demoSession = false;
if (MODULAR_WORKSPACE) registerStatementImporter(PAGES, API, sharedModule);
const NAV = [
  ["dashboard", "Dashboard", "dashboard"], ["people", "People", "person"],
  ["incoming", "Received", "incoming"], ["spending", "Spending", "spending"],
  ["savings", "Savings", "savings"], ["loans", "Loans", "loans"],
  ["budgets", "Budgets", "budgets"], ["prediction", "Prediction", "prediction"],
  ["reports", "Reports", "reports"], ["history", "Ledger", "history"],
  ["journal", "Mood & Journal", "history"]
];
if (MODULAR_WORKSPACE) NAV.push(["statement-import", "PDF Statement Import", "backup"]);
const NAV_MORE = [
  ["assistant", "Tell MyMoney", "microphone"],
  ["backup", "Backup & Restore", "backup"], ["settings", "Settings", "settings"]
];

function buildNav() {
  const mk = (it) => h("a", { href: "#/" + it[0], "data-id": it[0] }, icon(it[2]), it[1]);
  const personLinks = state.registeredPeople.map((p) => h("a", {
    href: "#/person/" + encodeURIComponent(p.name),
    "data-id": "person:" + p.name.toLowerCase()
  }, icon("person"), p.name));
  $("nav").replaceChildren(...NAV.map(mk), ...personLinks);
  $("foot-nav").replaceChildren(...NAV_MORE.map(mk));
}
function markNav(id) {
  document.querySelectorAll("#sidebar a[data-id]").forEach((a) => {
    const on = a.dataset.id === id;
    a.classList.toggle("active", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
}

function parseRoute() {
  const parts = location.hash.replace(/^#\/?/, "").split("/");
  const id = parts[0] || "dashboard";
  if (id === "person" && parts.length > 1) {
    try {
      return { id: "person", person: decodeURIComponent(parts.slice(1).join("/")) };
    } catch (e) {
      return { id: "people", person: null };
    }
  }
  if (["sp", "np", "pp"].includes(id)) return { id: "person", person: id.toUpperCase() };
  return { id: PAGES[id] ? id : "dashboard", mode: parts[1] || "" };
}
let renderToken = 0;
async function show() {
  if (!authenticated) return;
  const r = parseRoute();
  const id = r.id;
  const page = PAGES[id];
  const tok = ++renderToken;
  const view = $("view");
  document.body.classList.remove("nav-open");
  markNav(id === "spending" ? "dashboard" : id === "person" ? "person:" + r.person.toLowerCase() : id);
  const title = id === "person" ? r.person : page.title;
  document.title = title + " · MyMoney";
  const head = h("div", { class: "page-head" }, h("h1", { text: title }), page.sub ? h("p", { class: "sub", text: page.sub }) : null);
  const content = h("div", { class: "page" });
  view.replaceChildren(head, loadingNode());
  try {
    await page.render(content, r.person);
  } catch (e) {
    if (tok !== renderToken) return;
    view.replaceChildren(head, errorCard(e.message, show));
    return;
  }
  if (tok !== renderToken) return;
  view.replaceChildren(head, content);
  if (r.mode === "add") {
    const f = content.querySelector("form input, form select");
    if (f) { f.scrollIntoView({ block: "center" }); f.focus(); }
  }
  void maybeShowDailyCheckin();
}

function themePref() { try { return localStorage.getItem("mm-theme") || "system"; } catch (e) { return "system"; } }
function applyTheme(t) {
  const r = document.documentElement;
  if (t === "light" || t === "dark") r.setAttribute("data-theme", t); else r.removeAttribute("data-theme");
  try { if (t === "system") localStorage.removeItem("mm-theme"); else localStorage.setItem("mm-theme", t); } catch (e) {}
  updateThemeBtn();
}
function isDark() {
  const t = document.documentElement.getAttribute("data-theme");
  if (t) return t === "dark";
  return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
}
function updateThemeBtn() {
  const b = $("theme-toggle");
  b.replaceChildren(icon(isDark() ? "sun" : "moon"), isDark() ? "Switch to light" : "Switch to dark");
}

function renderLogin(configured, message) {
  if (MODULAR_WORKSPACE) {
    window.location.assign("/login");
    return;
  }
  authenticated = false;
  document.body.classList.remove("nav-open");
  document.body.classList.add("auth-required");
  state.registeredPeople = [];
  $("nav").replaceChildren();
  $("foot-nav").replaceChildren();

  const password = h("input", {
    type: "password",
    required: true,
    maxlength: "1024",
    autocomplete: "current-password"
  });
  const error = h("p", { class: "form-error", role: "alert", text: message || "" });
  const submit = h("button", { class: "btn primary", type: "submit", text: "Sign in" });
  const form = h("form", { class: "login-form" },
    field("Owner password", password),
    error,
    submit);

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    error.textContent = "";
    submit.disabled = true;
    try {
      const session = await API.post("/api/auth/login", { password: password.value });
      API.setCsrfToken(session.csrf_token);
      password.value = "";
      await startApp();
    } catch (ex) {
      error.textContent = ex.message;
      submit.disabled = false;
    }
  });

  const panel = configured
    ? card({ title: "Sign in to MyMoney", sub: "Enter the owner password to access your finances." }, form)
    : card({ title: "MyMoney is not configured" },
      h("p", { class: "alert warn", text: "Set MYMONEY_OWNER_PASSWORD_HASH and MYMONEY_SESSION_SECRET in the server environment before signing in." }));
  $("view").replaceChildren(h("div", { class: "page" }, panel));
  if (configured) password.focus();
}

/* =====================================================================
   Dashboard
   ===================================================================== */
function statLink(label, value, sub, href) {
  return h("a", { class: "card stat stat-link", href: href },
    h("div", { class: "stat-label", text: label }),
    h("div", { class: "stat-value num", text: value }),
    sub ? h("div", { class: "stat-sub", text: sub }) : null);
}

function budgetDonut(budget) {
  const radius = 68;
  const circumference = 2 * Math.PI * radius;
  const percent = Number.isFinite(budget.percent) ? Math.max(0, Math.round(budget.percent)) : 0;
  const progress = Math.min(percent, 100);
  const offset = circumference * (1 - progress / 100);
  const progressCircle = svg("circle", {
    cx: "90", cy: "90", r: String(radius), class: "budget-donut-progress",
    "stroke-width": "13", "stroke-dasharray": circumference.toFixed(2),
    "stroke-dashoffset": circumference.toFixed(2)
  });
  const chart = svg("svg", {
    viewBox: "0 0 180 180", class: "budget-donut", role: "img",
    "aria-label": percent + "% of " + budget.name + " budget used"
  },
  svg("circle", { cx: "90", cy: "90", r: String(radius), class: "budget-donut-track", "stroke-width": "13" }),
  progressCircle,
  svg("text", { x: "90", y: "83", class: "budget-donut-percent" }, percent + "%"),
  svg("text", { x: "90", y: "105", class: "budget-donut-caption" }, "USED"));
  requestAnimationFrame(() => {
    progressCircle.style.strokeDashoffset = String(offset);
  });
  return chart;
}

function dashboardSpendingPayload(category, amountText, dateValue, descriptionText) {
  const amount = parseAmount(amountText);
  if (!amount) throw new Error("Enter a whole amount above 0, like 200.");
  if (!dateValue) throw new Error("Choose a date.");
  if (!CATEGORIES.includes(category)) throw new Error("Choose a spending category.");
  return {
    amount: amount,
    date: dateValue,
    category: category,
    description: String(descriptionText || "").trim()
  };
}

function chooseLedger() {
  let dlg = null;
  const links = state.registeredPeople.map((p) => h("a", {
    class: "feature",
    href: "#/person/" + encodeURIComponent(p.name),
    onclick: () => dlg.close()
  }, h("span", { class: "fi" }, icon("person")), p.name + " history"));
  dlg = openModal({ title: "View ledger history", body: h("div", { style: "display:flex;flex-direction:column;gap:10px" }, links), confirmText: "Close", hideCancel: true });
}

function openDashboardSpending(category, refreshDashboard) {
  const amount = h("input", { type: "text", inputmode: "numeric", required: true, placeholder: "e.g. 200", autocomplete: "off" });
  const date = h("input", { type: "date", required: true, value: todayStr() });
  const description = h("input", { type: "text", maxlength: "200", placeholder: "What was this for? (optional)", autocomplete: "off" });
  const form = h("div", { class: "spending-entry-form" },
    h("div", { class: "bd-top" },
      h("div", null, h("span", { class: "eyebrow", text: "Category" }), h("div", { class: "bd-name", text: category })),
      h("button", {
        type: "button", class: "btn sm", text: "Change",
        onclick: () => {
          dlg.close();
          openDashboardCategoryPicker(refreshDashboard);
        }
      })),
    field("Amount (Rs) · required", amount),
    field("Date · required", date),
    field("Description · optional", description));
  const dlg = openModal({
    title: "Add Spending",
    body: form,
    confirmText: "Save Spending",
    onConfirm: async () => {
      await API.post("/api/spending", dashboardSpendingPayload(
        category, amount.value, date.value, description.value));
      toast("Spending saved");
      try {
        await refreshDashboard();
      } catch (ex) {
        toast("Saved, but dashboard refresh failed: " + ex.message, "err");
      }
    }
  });
  dlg.classList.add("dashboard-spending-modal");
}

function openDashboardCategoryPicker(refreshDashboard) {
  const options = h("div", { class: "category-options" },
    ...CATEGORIES.map((category) => h("button", {
      type: "button",
      class: "feature category-option",
      text: category,
      onclick: () => {
        dlg.close();
        openDashboardSpending(category, refreshDashboard);
      }
    })));
  const dlg = openModal({
    title: "Choose a spending category",
    body: options,
    confirmText: "Close",
    hideCancel: true,
    onConfirm: () => true
  });
  dlg.classList.add("dashboard-spending-modal");
}

function voiceRequestId() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = Math.random() * 16 | 0;
    return (c === "x" ? r : (r & 3 | 8)).toString(16);
  });
}

function openVoiceReview(proposal, refreshDashboard, transcript) {
  const transactions = proposal.transactions.map((item) => ({
    ...item,
    kind: item.kind === "unclear" ? "" : item.kind,
    amount: String(item.amount || ""),
    date: item.date || "",
    category: item.category || "",
    person: item.person || "",
    description: item.description || "",
    needs_clarification: Boolean(item.needs_clarification),
    clarification: item.clarification || ""
  }));
  const questions = [...(proposal.clarifications || [])];
  const content = h("div", { class: "voice-review" });
  const voiceRequestIdValue = voiceRequestId();
  let reviewDialog;

  function parsedAmount(tx) {
    return tx.kind === "people"
      ? parseSigned(tx.amount)
      : parseAmount(tx.amount);
  }

  function validationMessage(tx) {
    if (!["spending", "people", "incoming"].includes(tx.kind)) return "Choose whether this is Spending, a People payment, or Received.";
    if (parsedAmount(tx) === null) return tx.kind === "people"
      ? "Enter a non-zero signed People amount."
      : "Enter a whole amount above 0.";
    if (!tx.date || !/^\d{4}-\d{2}-\d{2}$/.test(tx.date)
      || Number.isNaN(Date.parse(tx.date)) || dateStr(new Date(tx.date + "T00:00:00")) !== tx.date) return "Choose a valid date.";
    if (tx.kind === "spending" && !CATEGORIES.includes(tx.category)) return "Choose a spending category.";
    if (tx.kind === "people" && !state.registeredPeople.some((p) => p.name.toLowerCase() === tx.person.trim().toLowerCase())) return "Choose an active registered person.";
    if (tx.description.length > 200) return "Keep descriptions to 200 characters or fewer.";
    return "";
  }

  function updateImpact(impact, notice) {
    const pending = transactions.filter((tx) => validationMessage(tx) || tx.needs_clarification);
    const amount = transactions.reduce((sum, tx) => {
      const n = parsedAmount(tx);
      if (tx.kind === "spending" && n) return sum + n;
      if (tx.kind === "people" && n < 0) return sum + Math.abs(n);
      return sum;
    }, 0);
    impact.replaceChildren(
      h("span", { text: pending.length
        ? "Known personal Spending impact · resolve the remaining items"
        : "Personal Spending that will affect your budget" }),
      h("strong", { class: "num", text: money(amount) }));
    notice.hidden = pending.length === 0;
    if (pending.length) notice.textContent = pending.length + " item" + (pending.length === 1 ? " needs" : "s need") + " clarification before saving.";
  }

  function render() {
    const impact = h("div", { class: "voice-impact" });
    const notice = h("p", { class: "alert warn", hidden: true });
    const questionsBox = h("div", { class: "voice-questions" });
    questionsBox.replaceChildren(...questions.map((question, index) => h("div", { class: "voice-question" },
      h("span", { text: question }),
      h("button", { type: "button", class: "btn sm", text: "Resolved", onclick: () => { questions.splice(index, 1); render(); } }))));

    const transcriptBox = h("details", { class: "voice-transcript-review" },
      h("summary", { text: "Review original transcript" }),
      h("p", { class: "voice-note", text: transcript }));
    const groups = [
      ["spending", "Spending"],
      ["people", "People"],
      ["incoming", "Received"],
      ["", "Needs clarification"]
    ];
    const groupNodes = groups.map(([kind, title]) => {
      const matches = transactions.map((tx, index) => ({ tx, index }))
        .filter(({ tx }) => kind === "" ? !["spending", "people", "incoming"].includes(tx.kind) : tx.kind === kind);
      if (!matches.length) return null;
      const cards = matches.map(({ tx, index }) => {
        const type = h("select", { "aria-label": "Transaction type" },
          h("option", { value: "", text: "Choose type" }),
          h("option", { value: "spending", text: "Spending" }),
          h("option", { value: "people", text: "People payment" }),
          h("option", { value: "incoming", text: "Received" }));
        type.value = tx.kind;
        type.addEventListener("change", () => { tx.kind = type.value; render(); });
        const amount = h("input", { type: "text", inputmode: "numeric", value: tx.amount, placeholder: tx.kind === "people" ? "-300 or +300" : "Amount" });
        amount.addEventListener("input", () => { tx.amount = amount.value; updateImpact(impact, notice); });
        const date = h("input", { type: "date", value: tx.date });
        date.addEventListener("input", () => { tx.date = date.value; updateImpact(impact, notice); });
        const description = h("input", { type: "text", maxlength: "200", value: tx.description, placeholder: "Optional description" });
        description.addEventListener("input", () => { tx.description = description.value; updateImpact(impact, notice); });
        const fields = [
          field("Type", type),
          field(tx.kind === "people" ? "Signed amount" : "Amount", amount),
          field("Date", date)
        ];
        if (tx.kind === "spending") {
          const category = h("select", { "aria-label": "Spending category" },
            h("option", { value: "", text: "Choose category" }),
            ...CATEGORIES.map((item) => h("option", { value: item, text: item })));
          category.value = tx.category;
          category.addEventListener("change", () => { tx.category = category.value; updateImpact(impact, notice); });
          fields.push(field("Category", category));
        }
        if (tx.kind === "people") {
          const personListId = "voice-people-" + index;
          const personList = h("datalist", { id: personListId },
            ...state.registeredPeople.map((person) => h("option", { value: person.name })));
          const person = h("input", { type: "text", list: personListId, value: tx.person, placeholder: "Select a registered person" });
          person.addEventListener("input", () => { tx.person = person.value; updateImpact(impact, notice); });
          fields.push(field("Person", person), personList);
        }
        fields.push(field("Description · optional", description));
        const warning = validationMessage(tx);
        const cardBody = h("article", { class: "voice-review-item" },
          h("div", { class: "voice-item-top" },
            h("strong", { text: title }),
            iconBtn("Remove", "danger", () => { transactions.splice(index, 1); render(); })),
          warning || tx.needs_clarification ? h("div", { class: "voice-warning" },
            h("span", { text: tx.clarification || warning || "Review this interpretation before saving." }),
            tx.needs_clarification ? h("button", {
              type: "button", class: "btn sm", text: "Mark resolved",
              onclick: () => { tx.needs_clarification = false; tx.clarification = ""; render(); }
            }) : null) : null,
          h("div", { class: "voice-review-fields" }, ...fields));
        return cardBody;
      });
      return h("section", { class: "voice-review-group" },
        h("h4", { text: title }),
        ...cards);
    }).filter(Boolean);

    content.replaceChildren(
      h("p", { class: "voice-review-intro", text: "Review and correct every item. Nothing is saved until you choose Confirm and Save." }),
      impact,
      notice,
      questionsBox,
      transcriptBox,
      ...groupNodes,
      transactions.length ? null : h("p", { class: "voice-review-empty", text: "No transaction proposals remain. Close this review and update the transcript." }),
      h("button", { type: "button", class: "btn", text: "Edit transcript", onclick: () => { reviewDialog.close(); $("voice-transcript").focus(); } }));
    updateImpact(impact, notice);
  }
  render();
  reviewDialog = openModal({
    title: "Review voice transactions",
    body: content,
    confirmText: "Confirm and Save",
    onConfirm: async () => {
      if (!transactions.length) throw new Error("Add at least one transaction before saving.");
      if (questions.length) throw new Error("Resolve or dismiss the clarification questions before saving.");
      const payload = transactions.map((tx) => {
        const message = validationMessage(tx);
        if (message) throw new Error(tx.clarification || message);
        if (tx.needs_clarification) throw new Error(tx.clarification || "Resolve this transaction's clarification before saving.");
        return {
          kind: tx.kind,
          amount: parsedAmount(tx),
          date: tx.date,
          category: tx.kind === "spending" ? tx.category : null,
          person: tx.kind === "people" ? tx.person.trim() : null,
          description: tx.description.trim()
        };
      });
      const result = await API.post("/api/voice/confirm", {
        request_id: voiceRequestIdValue,
        transactions: payload
      });
      toast(result.replayed ? "These reviewed transactions were already saved" : "Voice transactions saved");
      try {
        await refreshDashboard();
      } catch (ex) {
        toast("Saved, but dashboard refresh failed: " + ex.message, "err");
      }
    }
  });
  reviewDialog.classList.add("voice-review-modal");
}

function setupVoiceEntry(cardEl, refreshDashboard) {
  const status = h("p", { class: "voice-status", role: "status", text: "Checking voice and AI availability…" });
  const transcript = h("textarea", {
    id: "voice-transcript",
    class: "voice-transcript",
    maxlength: "6000",
    placeholder: "Speak naturally, or type what you spent, received, or paid to someone."
  });
  const mic = h("button", { type: "button", class: "btn voice-mic" },
    h("span", { class: "voice-orb" }, icon("microphone")),
    "Start speaking");
  const parse = h("button", { type: "button", class: "btn primary", text: "Review transactions", disabled: true });
  let recognition = null;
  let listening = false;
  let aiEnabled = false;
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;

  function updateControls() {
    parse.disabled = !aiEnabled || !transcript.value.trim() || listening;
  }
  function setStatus(message, type) {
    status.className = "voice-status" + (type ? " " + type : "");
    status.textContent = message;
  }
  function setListening(value) {
    listening = value;
    cardEl.classList.toggle("is-listening", value);
    mic.replaceChildren(
      h("span", { class: "voice-orb" }, icon("microphone")),
      value ? "Stop recording" : "Start speaking");
    mic.classList.toggle("primary", value);
    updateControls();
  }

  if (SpeechRecognition) {
    recognition = new SpeechRecognition();
    recognition.lang = "en-US";
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;
    recognition.onstart = () => {
      setListening(true);
      setStatus("Listening in English… tap Stop recording when you’re finished.", "listening");
    };
    recognition.onresult = (event) => {
      const segments = [];
      for (let i = 0; i < event.results.length; i++) {
        segments.push(event.results[i][0].transcript);
      }
      transcript.value = segments.join(" ").trim();
      updateControls();
    };
    recognition.onerror = (event) => {
      const messages = {
        "not-allowed": "Microphone permission was denied. Allow microphone access in browser settings.",
        "service-not-allowed": "The browser speech service is unavailable or blocked.",
        "audio-capture": "No microphone was found. Connect a microphone or type the transcript.",
        "no-speech": "No speech was detected. Try again or type the transcript.",
        "network": "Browser speech recognition needs a network connection.",
        "aborted": "Recording was stopped."
      };
      setStatus(messages[event.error] || "Speech recognition failed. Type the transcript or try again.", "error");
    };
    recognition.onend = () => {
      setListening(false);
      if (transcript.value.trim()) setStatus("Recording finished. Review the transcript, then request a transaction review.");
    };
    mic.addEventListener("click", () => {
      if (listening) {
        recognition.stop();
        return;
      }
      if (!window.isSecureContext) {
        setStatus("Microphone access requires HTTPS or localhost.", "error");
        return;
      }
      transcript.value = "";
      updateControls();
      try {
        recognition.start();
      } catch (ex) {
        setListening(false);
        setStatus("Could not start speech recognition. Check microphone access and try again.", "error");
      }
    });
  } else {
    mic.disabled = true;
    mic.title = "SpeechRecognition is not available in this browser.";
    setStatus("Speech recognition is unavailable in this browser. You can type a transcript instead.", "error");
  }
  transcript.addEventListener("input", updateControls);
  parse.addEventListener("click", async () => {
    if (!transcript.value.trim()) return;
    parse.disabled = true;
    setStatus("Understanding your transcript…", "listening");
    try {
      const proposal = await API.post("/api/voice/parse", { transcript: transcript.value.trim() });
      setStatus("Review the proposed transactions below before saving.");
      openVoiceReview(proposal, refreshDashboard, transcript.value.trim());
    } catch (ex) {
      setStatus(ex.message, "error");
    } finally {
      updateControls();
    }
  });
  cardEl.append(transcript, h("div", { class: "voice-controls" }, mic, parse, status),
    h("p", { class: "voice-note", text: "English speech recognition may use your browser’s speech service. Requesting a review sends this transcript and active People names to OpenAI gpt-4o-mini; usage-based charges may apply. AI parsing stays disabled until configured. Nothing is saved before confirmation." }));
  API.get("/api/voice/status").then((result) => {
    aiEnabled = result.enabled;
    if (!aiEnabled) setStatus(result.message || "AI parsing is not configured on the backend.", "error");
    else setStatus("AI transaction review is ready. Speech is never saved automatically.");
    updateControls();
  }).catch((ex) => setStatus(ex.message, "error"));
}

const MOOD_CHOICES = [
  ["Amazing", "✨"], ["Happy", "😊"], ["Peaceful", "🌿"], ["Neutral", "😐"],
  ["Sad", "😔"], ["Angry", "😠"], ["Confused", "😕"], ["Moody", "🌦️"],
  ["Sensitive", "🫧"], ["Frustrated", "😣"], ["Tired", "😴"],
  ["Overwhelmed", "🫠"], ["Anxious", "😟"], ["Excited", "🤩"],
  ["Lonely", "🌙"], ["Emotional", "💗"]
];
let initialMoodCheckinPromise = null;
let initialMoodCheckinDate = null;
function moodTrendChart(entries) {
  const completed = entries.filter((entry) => !entry.skipped && entry.primary_mood)
    .slice(0, 14).reverse();
  if (!completed.length) return emptyBox("Your mood history will appear here", "Complete a daily check-in to begin.");
  const moodNames = MOOD_CHOICES.map(([name]) => name)
    .filter((name) => completed.some((entry) => entry.primary_mood === name));
  const W = 640, L = 142, R = 16, T = 18, rowH = 25, H = T + moodNames.length * rowH + 30;
  const iw = W - L - R, points = completed.length;
  const xAt = (i) => points === 1 ? L + iw / 2 : L + iw * i / (points - 1);
  const root = svg("svg", {
    viewBox: "0 0 " + W + " " + H,
    class: "chart-svg mood-trend-chart", role: "img",
    "aria-label": "Categorical timeline of daily primary moods"
  });
  moodNames.forEach((name, row) => {
    const y = T + row * rowH + rowH / 2;
    root.append(svg("line", { x1: L, x2: W - R, y1: y, y2: y, class: "ch-grid" }));
    root.append(svg("text", { x: 2, y: y + 4, class: "ch-axis" },
      MOOD_CHOICES.find(([label]) => label === name)[1] + " " + name));
  });
  completed.forEach((entry, i) => {
    const row = moodNames.indexOf(entry.primary_mood);
    const x = xAt(i), y = T + row * rowH + rowH / 2;
    const color = "var(--chart-mood)";
    const point = svg("circle", {
      cx: x.toFixed(1), cy: y.toFixed(1), r: "5",
      fill: color, stroke: "var(--surface)", "stroke-width": "2",
      "aria-label": fmtDate(entry.entry_date) + ": " + entry.primary_mood
    });
    point.append(svg("title", {}, fmtDate(entry.entry_date) + " · " + entry.primary_mood));
    root.append(point);
    if (i % Math.max(1, Math.ceil(points / 7)) === 0 || i === points - 1) {
      root.append(svg("text", { x, y: H - 5, "text-anchor": "middle", class: "ch-axis" },
        fmtDate(entry.entry_date).replace(/\s+\d{4}$/, "")));
    }
  });
  return root;
}

function moodChoiceGroup(name, selected, multiple) {
  const inputs = new Map();
  const options = MOOD_CHOICES.map(([label, emoji]) => {
    const input = h("input", {
      type: multiple ? "checkbox" : "radio",
      name: name,
      value: label,
      checked: multiple ? selected.includes(label) : selected === label
    });
    inputs.set(label, input);
    return h("label", { class: "mood-choice" }, input,
      h("span", null, h("span", { "aria-hidden": "true", text: emoji }), label));
  });
  return {
    node: h("div", { class: "mood-choice-grid" }, options),
    values: () => multiple
      ? [...inputs].filter(([, input]) => input.checked).map(([label]) => label)
      : [...inputs].find(([, input]) => input.checked)?.[0] || ""
  };
}

function openMoodEditor(entryDate, entry, options) {
  const opts = options || {};
  const primary = moodChoiceGroup("primary-mood", entry?.primary_mood || "", false);
  const feelings = moodChoiceGroup("additional-feelings", entry?.feelings || [], true);
  const journal = h("textarea", {
    maxlength: "12000",
    placeholder: "Write freely about your day. Your original words are kept as written."
  });
  journal.value = entry?.journal_text || "";
  const status = h("p", { class: "sub", text: fmtDate(entryDate) + " · Your journal stays separate from your finances." });
  const skip = opts.allowSkip
    ? h("button", {
        type: "button", class: "btn mood-skip", text: "Skip for now",
        onclick: async () => {
          skip.disabled = true;
          try {
            const result = await API.post("/api/journal/" + entryDate + "/skip", {});
            dlg.close();
            toast("You can finish today's check-in later from Mood & Journal.");
            if (opts.onSaved) await opts.onSaved(result);
          } catch (ex) {
            toast(ex.message, "err");
            skip.disabled = false;
          }
        }
      })
    : null;
  let dlg;
  dlg = openModal({
    className: "mood-modal",
    title: entry ? "Edit daily journal" : "Today's check-in",
    confirmText: entry ? "Save changes" : "Save today's entry",
    hideCancel: !!opts.allowSkip,
    body: h("div", { class: "mood-editor" },
      status,
      h("div", null, h("strong", { text: "Choose one primary mood" }), primary.node),
      h("div", null, h("strong", { text: "Additional feelings · optional" }), feelings.node),
      field("Your day · optional", journal, "Only themes explicitly present in your writing are highlighted; your text is never rewritten."),
      skip),
    onConfirm: async () => {
      const selectedMood = primary.values();
      if (!selectedMood) throw new Error("Choose one primary mood to save this entry.");
      const result = await API.put("/api/journal/" + entryDate, {
        primary_mood: selectedMood,
        feelings: feelings.values(),
        journal_text: journal.value
      });
      toast("Journal entry saved");
      if (opts.onSaved) await opts.onSaved(result);
    }
  });
  return dlg;
}

async function maybeShowDailyCheckin() {
  const date = todayStr();
  if (initialMoodCheckinDate === date && initialMoodCheckinPromise) return initialMoodCheckinPromise;
  initialMoodCheckinDate = date;
  initialMoodCheckinPromise = API.get("/api/journal").then((data) => {
    if (data.today.date === date && data.today.show_checkin) {
      openMoodEditor(data.today.date, null, {
        allowSkip: true,
        onSaved: async () => {
          if (state.refreshDashboardMood) await state.refreshDashboardMood();
        }
      });
    }
  }).catch((ex) => toast("Daily check-in could not be loaded: " + ex.message, "err"));
  return initialMoodCheckinPromise;
}

PAGES.dashboard = {
  title: "Dashboard", sub: "",
  async render(root) {
    root.classList.add("dashboard-layout");
    const budgetDetail = h("div");
    const budgetPicker = h("select", { "aria-label": "Choose active budget" });
    const budgetCardEl = card({
      title: "Active budget",
      sub: "Your spending progress and remaining amount.",
      right: budgetPicker
    }, budgetDetail);
    budgetCardEl.classList.add("dashboard-budget-card");
    const moodStatus = h("p", { class: "sub" });
    const moodAction = h("button", { type: "button", class: "btn primary" });
    const moodCardEl = card({
      title: "Mood & journal",
      sub: "A quick check-in and space to reflect.",
      right: h("a", { class: "btn sm", href: "#/journal", text: "Open journal" })
    }, h("div", { class: "mood-state" }, moodStatus, moodAction));
    moodCardEl.classList.add("dashboard-mood-card", "mood-card");
    const assistantLink = h("a", {
      class: "dashboard-assistant-cta",
      href: "#/assistant",
      "aria-label": "Open the Tell MyMoney assistant"
    },
      h("span", { class: "dashboard-assistant-icon" }, icon("microphone")),
      h("span", { class: "dashboard-assistant-copy" },
        h("span", { class: "dashboard-assistant-eyebrow", text: "Your money assistant" }),
        h("strong", { text: "Tell MyMoney" }),
        h("span", { text: "Review transactions and explore your money insights in one place." })),
      h("span", { class: "dashboard-assistant-action", text: "Open assistant" }));
    let activeBudgets = [];
    let selectedBudgetId = null;
    let journalData = null;

    function updateMood() {
      const current = journalData.today.entry;
      if (current && !current.skipped) {
        const mood = MOOD_CHOICES.find(([name]) => name === current.primary_mood);
        moodStatus.textContent = "Today: " + (mood ? mood[1] + " " : "") + current.primary_mood;
        moodAction.textContent = "Edit today's entry";
        moodAction.onclick = () => openMoodEditor(journalData.today.date, current, { onSaved: refreshMood });
      } else if (journalData.today.skipped) {
        moodStatus.textContent = "Today's check-in is waiting whenever you're ready.";
        moodAction.textContent = "Complete today's check-in";
        moodAction.onclick = () => openMoodEditor(journalData.today.date, null, { allowSkip: true, onSaved: refreshMood });
      } else {
        moodStatus.textContent = "Take a small moment to check in with yourself.";
        moodAction.textContent = "Check in today";
        moodAction.onclick = () => openMoodEditor(journalData.today.date, null, { allowSkip: true, onSaved: refreshMood });
      }
    }

    async function refreshMood() {
      journalData = await API.get("/api/journal");
      updateMood();
    }
    state.refreshDashboardMood = refreshMood;

    budgetPicker.addEventListener("change", () => {
      selectedBudgetId = Number(budgetPicker.value);
      drawBudget();
    });

    function drawBudget() {
      const selected = activeBudgets.find((b) => b.id === selectedBudgetId);
      if (!activeBudgets.length) {
        const empty = emptyBox(
          "No active budget",
          "Create a budget that includes today to see your progress here.",
          h("a", { class: "btn sm", href: "#/budgets", text: "Create a budget", style: "display:inline-flex;margin-top:10px" })
        );
        empty.classList.add("dashboard-budget-empty");
        budgetDetail.replaceChildren(empty);
        budgetPicker.replaceChildren();
        budgetPicker.hidden = true;
        return;
      }
      budgetPicker.hidden = activeBudgets.length < 2;
      if (activeBudgets.length > 1) {
        budgetPicker.replaceChildren(...activeBudgets.map((b) =>
          h("option", { value: String(b.id), text: b.name + " · ends " + fmtDate(b.end_date) })));
        budgetPicker.value = String(selectedBudgetId);
      }
      const daysLeft = daysBetween(todayStr(), selected.end_date);
      const when = daysLeft === 0 ? "Ends today" : daysLeft + " day" + (daysLeft === 1 ? "" : "s") + " remaining";
      budgetDetail.replaceChildren(
        h("div", { class: "bd-top" },
          h("div", null,
            h("div", { class: "bd-name", text: selected.name }),
            h("div", { class: "bd-dates", text: fmtDate(selected.start_date) + " – " + fmtDate(selected.end_date) + " · " + when })),
          badge("Active", "pos")),
        h("div", { class: "budget-progress-layout" },
          budgetDonut(selected),
          h("div", { class: "budget-progress-details" },
            h("div", { class: "budget-progress-values" },
              h("div", { class: "budget-progress-value" },
                h("span", { text: "Total budget" }),
                h("strong", { class: "num", text: money(selected.limit) })),
              h("div", { class: "budget-progress-value" },
                h("span", { text: "Amount spent" }),
                h("strong", { class: "num", text: money(selected.spent) })),
              h("div", { class: "budget-progress-value" },
                h("span", { text: selected.remaining >= 0 ? "Remaining" : "Over by" }),
                h("strong", { class: "num " + (selected.remaining < 0 ? "neg" : ""), text: money(Math.abs(selected.remaining)) }))),
            h("div", { class: "budget-legend", "aria-label": "Budget progress legend" },
              h("span", { class: "budget-legend-item" },
                h("span", { class: "budget-legend-dot", "aria-hidden": "true" }), "Spent"),
              h("span", { class: "budget-legend-item" },
                h("span", { class: "budget-legend-dot remaining", "aria-hidden": "true" }), "Remaining")))));
    }

    async function refreshDashboard() {
      const [peopleData, budgetData, currentJournalData] = await Promise.all([
        API.get("/api/people"), API.get("/api/budgets"), API.get("/api/journal")
      ]);
      journalData = currentJournalData;
      state.registeredPeople = peopleData.people;
      buildNav();
      markNav("dashboard");
      activeBudgets = activeBudgetsSoonest(budgetData.budgets);
      if (!activeBudgets.some((b) => b.id === selectedBudgetId)) {
        selectedBudgetId = activeBudgets.length ? activeBudgets[0].id : null;
      }
      drawBudget();
      updateMood();
    }

    const overview = h("div", { class: "dashboard-overview-grid" }, budgetCardEl, moodCardEl);
    root.append(
      overview,
      assistantLink);
    await refreshDashboard();
  }
};

PAGES.assistant = {
  title: "Tell MyMoney",
  sub: "Review transactions and explore focused views of your finances.",
  async render(root) {
    root.classList.add("assistant-portal");
    const voiceCardEl = card();
    voiceCardEl.classList.add("voice-card");
    voiceCardEl.append(h("div", { class: "card-head" },
      h("div", { class: "voice-heading" },
        h("span", { class: "voice-mark" }, icon("microphone")),
        h("div", null,
          h("h2", { text: "Review a transaction" }),
          h("p", { class: "sub", text: "Speak naturally or type a transcript. Nothing is saved before you confirm." })))));
    const insightLinks = h("div", { class: "assistant-tool-grid" },
      h("a", { class: "assistant-tool-link", href: "#/budgets" },
        h("span", { class: "assistant-tool-icon" }, icon("budgets")),
        h("span", { class: "assistant-tool-copy" },
          h("strong", { text: "Budget" }),
          h("span", { text: "Manage limits and remaining amounts" }))),
      h("a", { class: "assistant-tool-link", href: "#/prediction" },
        h("span", { class: "assistant-tool-icon" }, icon("prediction")),
        h("span", { class: "assistant-tool-copy" },
          h("strong", { text: "Predictions" }),
          h("span", { text: "Review budget forecasts and suggestions" }))),
      h("a", { class: "assistant-tool-link", href: "#/spending" },
        h("span", { class: "assistant-tool-icon" }, icon("spending")),
        h("span", { class: "assistant-tool-copy" },
          h("strong", { text: "Spending" }),
          h("span", { text: "Explore and manage spending records" }))),
      h("a", { class: "assistant-tool-link", href: "#/reports" },
        h("span", { class: "assistant-tool-icon" }, icon("reports")),
        h("span", { class: "assistant-tool-copy" },
          h("strong", { text: "Reports" }),
          h("span", { text: "View summaries and charts" }))));
    const insightSection = h("section", { class: "assistant-insights" },
      h("div", null,
        h("h2", { text: "Explore your money" }),
        h("p", { class: "sub", text: "Open a focused view for budgets, predictions, spending, or reports." })),
      insightLinks);

    async function refreshAssistantPeople() {
      const peopleData = await API.get("/api/people");
      state.registeredPeople = peopleData.people;
      buildNav();
      markNav("assistant");
    }

    root.append(voiceCardEl, insightSection);
    await refreshAssistantPeople();
    if (MODULAR_WORKSPACE) {
      voiceCardEl.append(h("p", {
        class: "alert notice",
        text: "Voice transaction parsing is not available in the modular backend yet. No transcript is sent or saved."
      }));
    } else {
      setupVoiceEntry(voiceCardEl, refreshAssistantPeople);
    }
  }
};

PAGES.journal = {
  title: "Mood & Journal",
  sub: "A private space to note how each day felt, in your own words. Purchase mentions stay here and never create Spending records.",
  async render(root) {
    let data;
    const todayCard = h("div");
    const history = h("div", { class: "page" });
    const insights = h("div", { class: "mood-insights" });
    const graph = h("div");

    async function refresh() {
      data = await API.get("/api/journal");
      const current = data.today.entry;
      const currentMood = current && !current.skipped
        ? MOOD_CHOICES.find(([name]) => name === current.primary_mood)
        : null;
      todayCard.replaceChildren(
        card({
          title: "Today's check-in",
          sub: current?.skipped
            ? "You chose to skip earlier; complete it whenever it suits you."
            : currentMood
              ? "You can update today's mood and journal at any time."
              : "A small pause, whenever you feel ready."
        },
        currentMood
          ? h("p", { class: "mood-current", text: currentMood[1] + " " + current.primary_mood })
          : null,
        h("button", {
          type: "button", class: "btn primary",
          text: currentMood ? "Edit today's entry" : "Complete today's check-in",
          onclick: () => openMoodEditor(data.today.date, currentMood ? current : null, {
            allowSkip: !currentMood, onSaved: refresh
          })
        }))
      );
      graph.replaceChildren(moodTrendChart(data.entries),
        h("p", { class: "mood-chart-note", text: "Categorical daily moods only—no ranking, diagnosis, or assumed cause." }));
      const insightNodes = [];
      if (data.recurring_moods.length) {
        insightNodes.push(h("h3", { class: "section-title", text: "Moods appearing on multiple days" }));
        insightNodes.push(...data.recurring_moods.map((item) =>
          h("div", { class: "mood-theme" },
            h("strong", { text: item.emoji + " " + item.name }),
            h("span", { class: "sub", text: item.days + " days" }))));
      }
      if (data.recurring_themes.length) {
        insightNodes.push(h("h3", { class: "section-title", text: "Topics mentioned on multiple days" }));
        insightNodes.push(...data.recurring_themes.map((item) =>
          h("div", { class: "mood-theme" },
            h("strong", { text: item.theme }),
            h("span", { class: "sub", text: item.days + " journal days" }))));
      } else {
        insightNodes.push(h("p", { class: "sub", text: "Repeated topics will appear here when explicitly mentioned on multiple days." }));
      }
      if (data.reflections.length) {
        insightNodes.push(h("div", { class: "mood-reflections" },
          h("h3", { class: "section-title", text: "Gentle reflections" }),
          ...data.reflections.map((text) => h("p", { class: "sub", text }))));
      }
      insights.replaceChildren(...insightNodes);

      const entries = data.entries;
      if (!entries.length) {
        history.replaceChildren(emptyBox("No daily entries yet", "Your saved check-ins and journal notes will appear here."));
      } else {
        history.replaceChildren(...entries.map((entry) => {
          if (entry.skipped) {
            return card({ title: fmtDate(entry.entry_date), right: badge("Skipped", "warn") },
              h("p", { class: "sub", text: "You can complete this day's check-in from the dashboard." }));
          }
          const mood = MOOD_CHOICES.find(([name]) => name === entry.primary_mood);
          const themeEvidence = entry.themes.length
            ? h("div", { class: "mood-evidence" },
                h("strong", { text: "Explicit topics noted" }),
                ...entry.themes.map((theme) => h("details", null,
                  h("summary", { text: theme.theme }),
                  ...theme.evidence.map((evidence) => h("blockquote", { text: evidence.text })))))
            : null;
          return card({ title: fmtDate(entry.entry_date), right: iconBtn("Edit", "", () =>
            openMoodEditor(entry.entry_date, entry, { onSaved: refresh })) },
            h("article", { class: "mood-entry" },
              h("div", { class: "mood-entry-head" },
                h("strong", { class: "mood-current", text: (mood ? mood[1] + " " : "") + entry.primary_mood }),
                entry.feelings.length
                  ? h("span", { class: "sub", text: "Also: " + entry.feelings.join(", ") })
                  : null),
              h("p", { class: "mood-entry-text", text: entry.journal_text || "No journal text for this day." }),
              themeEvidence));
        }));
      }
    }

    root.append(
      todayCard,
      h("div", { class: "cols-2" },
        card({ title: "Mood over time", sub: "Recent primary moods" }, graph),
        card({ title: "Themes you have mentioned", sub: "Repeated topics from your own words, with no causal assumptions." }, insights)),
      card({ title: "Daily history", sub: "Your original journal wording is preserved." }, history));
    await refresh();
  }
};

/* =====================================================================
   People ledgers
   ===================================================================== */
PAGES.people = {
  title: "People",
  sub: "Archive people without deleting their independent transaction histories.",
  async render(root) {
    const name = h("input", { type: "text", maxlength: "40", placeholder: "e.g. Alex", autocomplete: "off" });
    const error = h("p", { class: "form-error", role: "alert" });
    const activeList = h("div", { class: "bd-grid" });
    const archivedList = h("div", { class: "bd-grid" });
    const form = h("form", { novalidate: "" },
      h("div", { class: "form-row" }, field("Person name", name), h("button", { class: "btn primary", type: "submit", text: "Add person" })),
      error);
    function personCard(p, archived) {
      const link = h("a", {
        class: "btn sm",
        href: "#/person/" + encodeURIComponent(p.name),
        text: "View ledger"
      });
      const action = iconBtn(archived ? "Restore" : "Archive", archived ? "" : "danger", () => {
        const actionName = archived ? "restore" : "archive";
        const update = async () => {
          const route = MODULAR_WORKSPACE
            ? "/api/people/" + p.id + "/" + actionName
            : "/api/people/" + encodeURIComponent(p.name) + "/" + actionName;
          const result = await API.post(route, {});
          draw(result);
          toast(archived ? "Person restored" : "Person archived");
        };
        if (archived) {
          update().catch((e) => toast(e.message, "err"));
        } else {
          confirmDialog(
            "Archive " + p.name + "?",
            "Their transactions and balance will be preserved. You can restore them later.",
            "Archive",
            update);
        }
      });
      return h("section", { class: "card" },
        h("div", { class: "bd-top" },
          h("div", null,
            h("div", { class: "bd-name", text: p.name }),
            h("div", { class: "bd-dates", text: signed(p.net) + " · " + p.entries + " transaction" + (p.entries === 1 ? "" : "s") })),
          badge(archived ? "Archived" : "Active", archived ? "" : "pos")),
        h("div", { class: "bd-foot" }, link, action));
    }
    function draw(data) {
      state.registeredPeople = data.people;
      buildNav();
      markNav("people");
      activeList.replaceChildren(...(data.people.length
        ? data.people.map((p) => personCard(p, false))
        : [emptyBox("No active people")]));
      archivedList.replaceChildren(...(data.archived_people.length
        ? data.archived_people.map((p) => personCard(p, true))
        : [emptyBox("No archived people")]));
    }
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      error.textContent = "";
      const value = name.value.trim();
      if (!value) { error.textContent = "Enter a person name."; return; }
      try {
        const data = await API.post("/api/people", { name: value });
        draw(data);
        name.value = "";
        toast("Person added");
      } catch (ex) {
        error.textContent = ex.message;
      }
    });
    const data = await API.get("/api/people");
    root.append(card({ title: "Add a person" },
      h("p", { class: "sub", text: "Positive amounts mean the other person paid. Negative amounts mean you paid and are recorded once as Others spending." }),
      form), card({ title: "Active people" }, activeList), card({ title: "Archived people" }, archivedList));
    draw(data);
  }
};

PAGES.history = {
  title: "Ledger History",
  sub: "View People transaction histories. Negative entries are also linked to personal Spending.",
  async render(root) {
    const active = h("div", { class: "features" });
    const archived = h("div", { class: "features" });
    const data = await API.get("/api/people");
    const link = (person, isArchived) => h("a", {
      class: "feature",
      href: "#/person/" + encodeURIComponent(person.name)
    },
    h("span", { class: "fi" }, icon("person")),
    person.name + (isArchived ? " · archived" : "") + " · " + signed(person.net));
    active.replaceChildren(...(data.people.length
      ? data.people.map((person) => link(person, false))
      : [emptyBox("No active people")]));
    archived.replaceChildren(...(data.archived_people.length
      ? data.archived_people.map((person) => link(person, true))
      : [emptyBox("No archived people")]));
    root.append(card({ title: "Active ledgers" }, active),
      card({ title: "Archived ledgers" }, archived));
  }
};

PAGES.person = {
  title: "Person",
  async render(root, personName) {
      const person = state.registeredPeople.find((entry) =>
        entry.name.toLowerCase() === String(personName || "").toLowerCase());
      if (!person) throw new Error("Choose a person from the People list.");
      const p = person.name;
      const personId = person.id;
      const ledgerUrl = MODULAR_WORKSPACE
        ? "/api/people/" + personId + "/entries"
        : "/api/" + encodeURIComponent(p);
      const netCard = card();
      const histBody = h("div");
      const amt = h("input", { type: "text", placeholder: "+300 (they paid) or -300 (I paid)", autocomplete: "off", "aria-label": "Amount" });
      const description = h("input", { type: "text", maxlength: "200", placeholder: "Optional description", autocomplete: "off" });
      const err = h("p", { class: "form-error", role: "alert" });
      const form = h("form", { novalidate: "", class: "ledger-form" },
        h("div", { class: "form-row" }, field("Amount · positive: they paid, negative: I paid", amt), field("Description · optional", description), h("button", { class: "btn primary", type: "submit", text: "Add" })), err);
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        err.textContent = "";
        const n = parseSigned(amt.value);
        if (n === null) { err.textContent = "Enter a number like +300 or -300."; return; }
        try {
          draw(await API.post(ledgerUrl, { amount: n, description: description.value }));
          amt.value = ""; description.value = ""; amt.focus();
          toast("Added");
        } catch (ex) { err.textContent = ex.message; }
      });

      function editEntry(t) {
        const a = h("input", { type: "text", autocomplete: "off", value: (t.amount > 0 ? "+" : "") + t.amount });
        const d = h("input", { type: "text", maxlength: "200", value: t.description || "", autocomplete: "off" });
        openModal({ title: "Edit entry", body: h("div", { class: "spending-entry-form" }, field("Amount · positive: they paid, negative: I paid", a), field("Description · optional", d)), confirmText: "Save changes", onConfirm: async () => {
          const n = parseSigned(a.value);
          if (n === null) throw new Error("Enter a number like +300 or -300.");
          draw(await API.put(ledgerUrl + "/" + t.id, { amount: n, description: d.value }));
          toast("Entry updated");
        } });
      }
      function deleteEntry(t) {
        confirmDialog("Delete this entry?", signed(t.amount) + " · " + fmtDateTime(t.created_at), "Delete", async () => {
          draw(await API.del(ledgerUrl + "/" + t.id));
          toast("Entry deleted");
        });
      }

      function draw(d) {
        netCard.replaceChildren(
          h("div", { class: "eyebrow", text: "Net balance · positive: they paid, negative: I paid" }),
          h("div", { class: "hero num", text: signed(d.net) }));
        if (!d.entries.length) histBody.replaceChildren(emptyBox("No transactions yet"));
        else histBody.replaceChildren(table(["Date", ["Amount", "r"], "Description", ["", "r"]], d.entries.map((t) =>
          h("tr", null,
            h("td", { class: "date", text: fmtDateTime(t.created_at) }),
            h("td", { class: "r num", text: signed(t.amount) }),
            h("td", { class: "desc", text: t.description || "—" }),
            h("td", null, h("div", { class: "actions" }, iconBtn("Edit", "", () => editEntry(t)), iconBtn("Delete", "danger", () => deleteEntry(t))))))));
      }

      root.append(netCard, card({ title: "Add transaction" }, form), card({ title: "History" }, histBody));
      draw(await API.get(ledgerUrl));
  }
};

/* =====================================================================
   Received
   ===================================================================== */
PAGES.incoming = {
  title: "Received", sub: "Money received as gifts or support. Not counted in budgets, reports or charts.",
  async render(root) {
    const stats = h("div", { class: "stats" });
    const body = h("div");
    const amt = h("input", { type: "text", inputmode: "numeric", placeholder: "Amount, e.g. 500", autocomplete: "off" });
    const date = h("input", { type: "date", value: todayStr() });
    const description = h("input", { type: "text", maxlength: "200", placeholder: "Optional description", autocomplete: "off" });
    const err = h("p", { class: "form-error", role: "alert" });

    const form = h("form", { novalidate: "" },
      h("div", { class: "form-row" }, field("Amount (Rs)", amt), field("Date", date), field("Description · optional", description), h("button", { class: "btn primary", type: "submit", text: "Add received money" })), err);
    form.addEventListener("submit", async (e) => {
      e.preventDefault(); err.textContent = "";
      const a = parseAmount(amt.value);
      if (!a) { err.textContent = "Enter a whole amount above 0, like 500."; return; }
      if (!date.value) { err.textContent = "Choose a date."; return; }
      try {
        draw(await API.post(MODULAR_WORKSPACE ? "/api/received" : "/api/incoming", { amount: a, date: date.value, description: description.value }));
        amt.value = ""; description.value = ""; amt.focus(); toast("Received entry added");
      } catch (ex) { err.textContent = ex.message; }
    });

    function edit(t) {
      const a = h("input", { type: "text", inputmode: "numeric", autocomplete: "off", value: String(t.amount) });
      const d = h("input", { type: "date", value: t.date });
      const description = h("input", { type: "text", maxlength: "200", value: t.description || "", autocomplete: "off" });
      openModal({ title: "Edit received entry", body: h("div", { class: "spending-entry-form" }, field("Amount (Rs)", a), field("Date", d), field("Description · optional", description)), confirmText: "Save changes", onConfirm: async () => {
        const n = parseAmount(a.value);
        if (!n) throw new Error("Enter a whole amount above 0.");
        if (!d.value) throw new Error("Choose a date.");
        draw(await API.put((MODULAR_WORKSPACE ? "/api/received/" : "/api/incoming/") + t.id, { amount: n, date: d.value, description: description.value }));
        toast("Received entry updated");
      } });
    }
    function del(t) {
      confirmDialog("Delete this entry?", "+" + money(t.amount) + " on " + fmtDate(t.date), "Delete", async () => {
        draw(await API.del((MODULAR_WORKSPACE ? "/api/received/" : "/api/incoming/") + t.id));
        toast("Entry deleted");
      });
    }
    function draw(d) {
      const monthSum = sumBy(d.entries.filter((e) => e.date.startsWith(todayStr().slice(0, 7))), (e) => e.amount);
      stats.replaceChildren(
        stat("Total received", money(d.total), "All time", "pos"),
        stat("This month", money(monthSum), "Received in " + MONTHS[new Date().getMonth()]),
        stat("Entries", String(d.entries.length), "Gift records"));
      if (!d.entries.length) body.replaceChildren(emptyBox("No received entries yet", "Add the first one above."));
      else body.replaceChildren(table(["Date", ["Amount", "r"], "Description", ["", "r"]], d.entries.map((t) =>
        h("tr", null, h("td", { class: "date", text: fmtDate(t.date) }), h("td", { class: "r num pos", text: "+" + nf.format(t.amount) }),
          h("td", { class: "desc", text: t.description || "—" }),
          h("td", null, h("div", { class: "actions" }, iconBtn("Edit", "", () => edit(t)), iconBtn("Delete", "danger", () => del(t))))))));
    }
    root.append(stats, card({ title: "Add received money" }, form), card({ title: "Received history", sub: "Newest first." }, body));
    draw(await API.get(MODULAR_WORKSPACE ? "/api/received" : "/api/incoming"));
  }
};

/* =====================================================================
   Spending
   ===================================================================== */
const spState = { q: "", cat: "", from: "", to: "", limit: 100 };

function spendingFields(init) {
  const amount = h("input", { type: "text", inputmode: "numeric", placeholder: "e.g. 200", autocomplete: "off", value: init ? String(init.amount) : "" });
  const date = h("input", { type: "date", value: init ? init.date : todayStr() });
  const cat = h("select", null, CATEGORIES.map((c) => h("option", { value: c, text: c })));
  cat.value = init ? init.category : CATEGORIES[0];
  const desc = h("input", { type: "text", maxlength: "200", placeholder: "What was this for? (optional)", autocomplete: "off", value: init ? init.description : "" });
  return {
    amount: amount, date: date, cat: cat, desc: desc,
    read() {
      const a = parseAmount(amount.value);
      if (!a) throw new Error("Enter a whole amount above 0, like 200.");
      if (!date.value) throw new Error("Choose a date.");
      return { amount: a, date: date.value, category: cat.value, description: desc.value.trim() };
    }
  };
}

PAGES.spending = {
  title: "Spending", sub: "Record, search and review everything you spend.",
  async render(root) {
    const stats = h("div", { class: "stats" });
    const body = h("div");
    const addF = spendingFields(null);
    const err = h("p", { class: "form-error", role: "alert" });
    let tk = 0;

    const form = h("form", { novalidate: "" },
      h("div", { class: "form-row" },
        field("Amount (Rs)", addF.amount), field("Date", addF.date), field("Category", addF.cat),
        h("div", { class: "field span2" }, h("span", { class: "field-label", text: "Description" }), addF.desc),
        h("button", { class: "btn primary", type: "submit", text: "Add spending" })), err);
    form.addEventListener("submit", async (e) => {
      e.preventDefault(); err.textContent = "";
      try {
        const data = addF.read();
        await API.post("/api/spending", data);
        addF.amount.value = ""; addF.desc.value = ""; addF.amount.focus();
        toast("Spending added");
        await refresh();
      } catch (ex) { err.textContent = ex.message; }
    });

    // Filters. Text search and category run on the server. The date range runs here, on the returned records.
    const search = h("input", { type: "search", placeholder: "Search description, amount, date or category", autocomplete: "off", value: spState.q, "aria-label": "Search spending" });
    const catSel = h("select", { "aria-label": "Filter by category" }, h("option", { value: "", text: "All categories" }), CATEGORIES.map((c) => h("option", { value: c, text: c })));
    catSel.value = spState.cat;
    const from = h("input", { type: "date", value: spState.from });
    const to = h("input", { type: "date", value: spState.to });
    let timer = null;
    search.addEventListener("input", () => { spState.q = search.value.trim(); spState.limit = 100; clearTimeout(timer); timer = setTimeout(safeRefresh, 250); });
    catSel.addEventListener("change", () => { spState.cat = catSel.value; spState.limit = 100; safeRefresh(); });
    from.addEventListener("change", () => { spState.from = from.value; spState.limit = 100; safeRefresh(); });
    to.addEventListener("change", () => { spState.to = to.value; spState.limit = 100; safeRefresh(); });
    const clear = h("button", { type: "button", class: "btn", text: "Clear filters", onclick: () => {
      spState.q = ""; spState.cat = ""; spState.from = ""; spState.to = ""; spState.limit = 100;
      search.value = ""; catSel.value = ""; from.value = ""; to.value = ""; safeRefresh();
    } });
    const filters = card(null, h("div", { class: "form-row" },
      h("div", { class: "field span2" }, h("span", { class: "field-label", text: "Search" }), search),
      field("Category", catSel), field("From date", from), field("To date", to), clear));

    function edit(t) {
      const f = spendingFields(t);
      const grid = h("div", { style: "display:flex;flex-direction:column;gap:14px" },
        field("Amount (Rs)", f.amount), field("Date", f.date), field("Category", f.cat), field("Description", f.desc));
      openModal({ title: "Edit spending", body: grid, confirmText: "Save changes", onConfirm: async () => {
        const data = f.read();
        await API.put("/api/spending/" + t.id, data);
        toast("Spending updated");
        await refresh();
      } });
    }
    function del(t) {
      confirmDialog("Delete this record?", money(t.amount) + " \u00B7 " + t.category + " \u00B7 " + fmtDate(t.date) + (t.description ? "\n" + t.description : ""), "Delete", async () => {
        await API.del("/api/spending/" + t.id);
        toast("Record deleted");
        await refresh();
      });
    }

    function draw(d) {
      let list = d.entries;
      if (spState.from) list = list.filter((e) => e.date >= spState.from);
      if (spState.to) list = list.filter((e) => e.date <= spState.to);
      const filtered = !!(spState.q || spState.cat || spState.from || spState.to);
      const shown = sumBy(list, (e) => e.amount);
      stats.replaceChildren(
        stat("Total spending", money(d.total), "All records, no filters"),
        stat(filtered ? "Matching total" : "Records total", money(shown), filtered ? "Records matching your filters" : "Showing every record"),
        stat("Records shown", String(list.length), filtered ? "Filters applied" : "All records"));
      if (!list.length) {
        body.replaceChildren(emptyBox(filtered ? "No records match your filters" : "No spending records yet", filtered ? "Try a different search or clear the filters." : "Add your first record above."));
        return;
      }
      const visible = list.slice(0, spState.limit);
      body.replaceChildren(
        table(["Date", "Category", "Description", ["Amount", "r"], ["", "r"]], visible.map((t) =>
          h("tr", null,
            h("td", { class: "date", text: fmtDate(t.date) }),
            h("td", null, catChip(t.category), t.source_entry_id ? badge("People payment", "info") : null),
            h("td", { class: "desc", text: t.description || "\u2014" }),
            h("td", { class: "r num", text: money(t.amount) }),
            h("td", null, t.source_entry_id
              ? h("span", { class: "sub", text: "Manage in Ledger History" })
              : h("div", { class: "actions" }, iconBtn("Edit", "", () => edit(t)), iconBtn("Delete", "danger", () => del(t))))))),
        list.length > visible.length ? h("div", { class: "more-row" }, h("button", { type: "button", class: "btn", text: "Show more (" + (list.length - visible.length) + " left)", onclick: () => { spState.limit += 100; draw(d); } })) : null);
    }

    async function refresh() {
      const my = ++tk;
      const params = new URLSearchParams(
        MODULAR_WORKSPACE
          ? { query: spState.q, category: spState.cat }
          : { q: spState.q, category: spState.cat });
      const d = await API.get("/api/spending?" + params.toString());
      if (my === tk) draw(d);
    }
    async function safeRefresh() { try { await refresh(); } catch (e) { toast(e.message, "err"); } }

    root.append(h("a", { href: "#/dashboard", text: "\u2190 Dashboard" }), stats, card({ title: "Add spending" }, form), filters, card({ title: "Spending history", sub: "Newest first." }, body));
    await refresh();
  }
};

/* =====================================================================
   Savings
   ===================================================================== */
PAGES.savings = {
  title: "Savings",
  sub: "Track money set aside and transfer it into an active budget when needed.",
  async render(root) {
    const balance = h("div");
    const depositAmount = h("input", { type: "text", inputmode: "numeric", placeholder: "e.g. 2000", autocomplete: "off" });
    const depositDate = h("input", { type: "date", value: todayStr() });
    const depositDescription = h("input", { type: "text", maxlength: "200", placeholder: "Optional description", autocomplete: "off" });
    const depositError = h("p", { class: "form-error", role: "alert" });
    const history = h("div");
    const transferAmount = h("input", { type: "text", inputmode: "numeric", placeholder: "e.g. 2000", autocomplete: "off" });
    const transferDate = h("input", { type: "date", value: todayStr() });
    const transferDescription = h("input", { type: "text", maxlength: "200", placeholder: "Optional description", autocomplete: "off" });
    const budgetSelect = h("select", { "aria-label": "Active budget" });
    const transferError = h("p", { class: "form-error", role: "alert" });
    const transferHelp = h("p", { class: "form-hint" });
    const transferButton = h("button", { class: "btn primary", type: "submit", text: "Transfer to budget" });
    const depositForm = h("form", { novalidate: "" },
      h("div", { class: "form-row" },
        field("Amount (Rs)", depositAmount),
        field("Date", depositDate),
        h("div", { class: "field span2" }, h("span", { class: "field-label", text: "Description · optional" }), depositDescription),
        h("button", { class: "btn primary", type: "submit", text: "Add to Savings" })),
      depositError);
    const transferForm = h("form", { novalidate: "" },
      h("div", { class: "form-row" },
        field("Transfer amount (Rs)", transferAmount),
        field("Active budget", budgetSelect),
        field("Date", transferDate),
        h("div", { class: "field span2" }, h("span", { class: "field-label", text: "Description · optional" }), transferDescription),
        transferButton),
      transferHelp,
      transferError);
    let data;
    let budgets;

    depositForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      depositError.textContent = "";
      const amount = parseAmount(depositAmount.value);
      if (!amount) { depositError.textContent = "Enter a whole amount above 0, like 2000."; return; }
      if (!depositDate.value) { depositError.textContent = "Choose a date."; return; }
      try {
        await API.post("/api/savings", {
          amount, date: depositDate.value, description: depositDescription.value.trim()
        });
        depositAmount.value = "";
        depositDescription.value = "";
        toast("Added to Savings");
        await refresh();
      } catch (error) { depositError.textContent = error.message; }
    });

    transferForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      transferError.textContent = "";
      const amount = parseAmount(transferAmount.value);
      if (!amount) { transferError.textContent = "Enter a whole amount above 0."; return; }
      if (amount > data.balance) { transferError.textContent = "The transfer is greater than your Savings balance."; return; }
      if (!budgetSelect.value) { transferError.textContent = "Choose an active budget."; return; }
      if (!transferDate.value) { transferError.textContent = "Choose a date."; return; }
      try {
        await API.post("/api/savings/transfers", {
          amount, budget_id: Number(budgetSelect.value), date: transferDate.value,
          description: transferDescription.value.trim()
        });
        transferAmount.value = "";
        transferDescription.value = "";
        toast("Transferred to budget");
        await refresh();
      } catch (error) { transferError.textContent = error.message; }
    });

    function editDeposit(entry) {
      const amount = h("input", { type: "text", inputmode: "numeric", value: String(entry.amount) });
      const date = h("input", { type: "date", value: entry.date });
      const description = h("input", { type: "text", maxlength: "200", value: entry.description || "" });
      openModal({
        title: "Edit Savings deposit",
        body: h("div", { class: "spending-entry-form" },
          field("Amount (Rs)", amount), field("Date", date), field("Description · optional", description)),
        confirmText: "Save changes",
        onConfirm: async () => {
          const value = parseAmount(amount.value);
          if (!value) throw new Error("Enter a whole amount above 0.");
          if (!date.value) throw new Error("Choose a date.");
          await API.put("/api/savings/" + entry.id, {
            amount: value, date: date.value, description: description.value.trim()
          });
          toast("Savings deposit updated");
          await refresh();
        }
      });
    }

    function deleteDeposit(entry) {
      confirmDialog(
        "Delete this Savings deposit?",
        money(entry.amount) + " · " + fmtDate(entry.date) + (entry.description ? "\n" + entry.description : ""),
        "Delete deposit",
        async () => {
          await API.del("/api/savings/" + entry.id);
          toast("Savings deposit deleted");
          await refresh();
        });
    }

    function draw() {
      const added = data.entries.filter((entry) => entry.kind === "deposit")
        .reduce((sum, entry) => sum + entry.amount, 0);
      balance.replaceChildren(
        h("div", { class: "stats" },
          stat("Available Savings", money(data.balance), "Available to transfer"),
          stat("Total added", money(added), "Before budget transfers")));

      const active = activeBudgetsSoonest(budgets.budgets);
      budgetSelect.replaceChildren(...active.map((budget) =>
        h("option", { value: String(budget.id), text: budget.name + " · " + fmtDate(budget.start_date) + " – " + fmtDate(budget.end_date) })));
      const hasActiveBudget = active.length > 0;
      transferButton.disabled = !hasActiveBudget;
      budgetSelect.disabled = !hasActiveBudget;
      transferHelp.textContent = hasActiveBudget
        ? "A transfer reduces Savings and increases the selected budget limit. Budget dates and Spending totals stay unchanged."
        : "There is no active budget today. Create a budget that includes today to transfer Savings.";

      if (!data.entries.length) {
        history.replaceChildren(emptyBox("No Savings activity yet", "Add a deposit above to get started."));
        return;
      }
      history.replaceChildren(table(
        ["Date", "Activity", "Description", ["Amount", "r"], ["", "r"]],
        data.entries.map((entry) => {
          const deposit = entry.kind === "deposit";
          return h("tr", null,
            h("td", { class: "date", text: fmtDate(entry.date) }),
            h("td", null, badge(deposit ? "Added to Savings" : "Budget transfer", deposit ? "pos" : "info"),
              !deposit ? h("div", { class: "sub", style: "margin-top:4px", text: entry.budget_name }) : null),
            h("td", { class: "desc", text: entry.description || "—" }),
            h("td", { class: "r num " + (deposit ? "pos" : "muted"), text: (deposit ? "+" : "−") + money(entry.amount) }),
            h("td", null, deposit
              ? h("div", { class: "actions" },
                  iconBtn("Edit", "", () => editDeposit(entry)),
                  iconBtn("Delete", "danger", () => deleteDeposit(entry)))
              : h("span", { class: "sub", text: "Transfer history" })));
        })));
    }

    async function refresh() {
      [data, budgets] = await Promise.all([API.get("/api/savings"), API.get("/api/budgets")]);
      draw();
    }

    root.append(balance,
      card({ title: "Add savings" }, depositForm),
      card({ title: "Transfer to an active budget" }, transferForm),
      card({ title: "Savings history", sub: "Budget transfers are permanent history; deposits can be edited or deleted if unused." }, history));
    await refresh();
  }
};

/* =====================================================================
   Loans
   ===================================================================== */
PAGES.loans = {
  title: "Loans",
  sub: "Track borrowed and lent money independently. Loan activity stays separate from People, Spending, Received, Savings and budgets.",
  async render(root) {
    const groups = {
      borrowed: {
        kind: "borrowed", title: "Borrowed",
        personLabel: "Lender", personPrompt: "Who did you borrow from?",
        amountLabel: "Amount borrowed (Rs)", action: "Record borrowed money",
        repaidLabel: "Total repaid", outstandingLabel: "Still owed",
        itemAmount: "Borrowed", itemRepaid: "Repaid", itemOutstanding: "Outstanding",
        paymentTitle: "Record repayment", paymentAmount: "Amount repaid (Rs)",
        paymentNoun: "repayment", outstandingNoun: "outstanding"
      },
      lent: {
        kind: "lent", title: "Lent",
        personLabel: "Recipient", personPrompt: "Who did you lend money to?",
        amountLabel: "Amount lent (Rs)", action: "Record lent money",
        repaidLabel: "Total returned", outstandingLabel: "Still to be returned",
        itemAmount: "Lent", itemRepaid: "Returned", itemOutstanding: "To receive",
        paymentTitle: "Record returned money", paymentAmount: "Amount returned (Rs)",
        paymentNoun: "return", outstandingNoun: "to receive"
      }
    };
    let data = {};
    for (const group of Object.values(groups)) {
      group.stats = h("div", { class: "stats" });
      group.list = h("div");
      group.person = h("input", { type: "text", maxlength: "100", placeholder: group.personPrompt, autocomplete: "off" });
      group.amount = h("input", { type: "text", inputmode: "numeric", placeholder: "e.g. 10000", autocomplete: "off" });
      group.date = h("input", { type: "date", value: todayStr() });
      group.description = h("input", { type: "text", maxlength: "200", placeholder: "Optional description", autocomplete: "off" });
      group.error = h("p", { class: "form-error", role: "alert" });
      group.form = h("form", { novalidate: "" },
        h("div", { class: "form-row" },
          field(group.personLabel, group.person), field(group.amountLabel, group.amount), field("Date", group.date),
          h("div", { class: "field span2" }, h("span", { class: "field-label", text: "Description · optional" }), group.description),
          h("button", { class: "btn primary", type: "submit", text: group.action })),
        group.error);
      group.form.addEventListener("submit", (event) => addLoan(event, group));
    }

    async function addLoan(event, group) {
      event.preventDefault();
      group.error.textContent = "";
      const value = parseAmount(group.amount.value);
      if (!group.person.value.trim()) { group.error.textContent = "Enter the " + group.personLabel.toLowerCase() + " name."; return; }
      if (!value) { group.error.textContent = "Enter a whole amount above 0."; return; }
      if (!group.date.value) { group.error.textContent = "Choose a date."; return; }
      try {
        await API.post("/api/loans", {
          kind: group.kind, lender: group.person.value.trim(), amount: value,
          date: group.date.value, description: group.description.value.trim()
        });
        group.person.value = "";
        group.amount.value = "";
        group.description.value = "";
        toast(group.title + " record added");
        await refresh();
      } catch (ex) { group.error.textContent = ex.message; }
    }

    function editLoan(loan) {
      const group = groups[loan.kind];
      const editLender = h("input", { type: "text", maxlength: "100", value: loan.lender });
      const editAmount = h("input", { type: "text", inputmode: "numeric", value: String(loan.amount) });
      const editDate = h("input", { type: "date", value: loan.date });
      const editDescription = h("input", { type: "text", maxlength: "200", value: loan.description || "" });
      openModal({
        title: "Edit " + group.title.toLowerCase() + " record",
        body: h("div", { class: "spending-entry-form" },
          field(group.personLabel, editLender), field(group.amountLabel, editAmount),
          field("Date", editDate), field("Description · optional", editDescription)),
        confirmText: "Save changes",
        onConfirm: async () => {
          const value = parseAmount(editAmount.value);
          if (!editLender.value.trim()) throw new Error("Enter the " + group.personLabel.toLowerCase() + " name.");
          if (!value) throw new Error("Enter a whole amount above 0.");
          if (value < loan.repaid) throw new Error("The amount cannot be less than " + (group.kind === "lent" ? "returns" : "repayments") + " already recorded.");
          if (!editDate.value) throw new Error("Choose a date.");
          await API.put("/api/loans/" + loan.id, {
            kind: loan.kind, lender: editLender.value.trim(), amount: value, date: editDate.value,
            description: editDescription.value.trim()
          });
          toast(group.title + " record updated");
          await refresh();
        }
      });
    }

    function recordRepayment(loan) {
      const group = groups[loan.kind];
      const repaymentAmount = h("input", { type: "text", inputmode: "numeric", placeholder: "e.g. 1000", autocomplete: "off" });
      const repaymentDate = h("input", { type: "date", value: todayStr() });
      const repaymentDescription = h("input", { type: "text", maxlength: "200", placeholder: "Optional description", autocomplete: "off" });
      openModal({
        title: group.paymentTitle,
        body: h("div", { class: "spending-entry-form" },
          h("p", { class: "sub", text: loan.lender + " · " + money(loan.outstanding) + " " + group.outstandingNoun }),
          field(group.paymentAmount, repaymentAmount),
          field("Date", repaymentDate),
          field("Description · optional", repaymentDescription)),
        confirmText: "Save " + group.paymentNoun,
        onConfirm: async () => {
          const value = parseAmount(repaymentAmount.value);
          if (!value) throw new Error("Enter a whole " + group.paymentNoun + " above 0.");
          if (value > loan.outstanding) throw new Error("The " + group.paymentNoun + " cannot exceed the amount " + group.outstandingNoun + ".");
          if (!repaymentDate.value) throw new Error("Choose a date.");
          await API.post("/api/loans/" + loan.id + "/repayments", {
            amount: value, date: repaymentDate.value, description: repaymentDescription.value.trim()
          });
          toast(group.title === "Lent" ? "Return recorded" : "Repayment recorded");
          await refresh();
        }
      });
    }

    function deleteLoan(loan) {
      const group = groups[loan.kind];
      confirmDialog(
        "Delete this " + group.title.toLowerCase() + " record?",
        loan.lender + " · " + money(loan.outstanding) + " " + group.outstandingNoun,
        "Delete record",
        async () => {
          await API.del("/api/loans/" + loan.id);
          toast(group.title + " record deleted");
          await refresh();
        });
    }

    function deleteRepayment(loan, repayment) {
      const group = groups[loan.kind];
      confirmDialog(
        "Remove this " + group.paymentNoun + "?",
        money(repayment.amount) + " · " + fmtDate(repayment.date) + " · " + loan.lender,
        "Remove " + group.paymentNoun,
        async () => {
          await API.del("/api/loans/repayments/" + repayment.id);
          toast(group.title === "Lent" ? "Return removed" : "Repayment removed");
          await refresh();
        });
    }

    function drawGroup(group) {
      const summary = data[group.kind];
      const total = group.kind === "borrowed" ? summary.total_borrowed : summary.total_lent;
      const repaid = group.kind === "borrowed" ? summary.total_repaid : summary.total_returned;
      const outstandingStat = stat(
        group.outstandingLabel,
        money(summary.outstanding),
        group.kind === "borrowed" ? "Amount still owed" : "Amount still to receive"
      );
      outstandingStat.classList.add("loan-outstanding-stat");
      group.stats.replaceChildren(
        stat(group.kind === "borrowed" ? "Total borrowed" : "Total lent", money(total), "All recorded records"),
        stat(group.repaidLabel, money(repaid), "Recorded " + (group.kind === "borrowed" ? "repayments" : "returns")),
        outstandingStat);
      if (!summary.loans.length) {
        const empty = emptyBox(
          "No " + group.title.toLowerCase() + " records",
          "Record money " + (group.kind === "borrowed" ? "you borrowed." : "you lent."),
          h("button", {
            type: "button",
            class: "btn sm",
            text: "Add " + group.title.toLowerCase() + " loan",
            onclick: () => group.person.focus()
          })
        );
        empty.classList.add("loan-empty");
        group.list.replaceChildren(empty);
        return;
      }
      group.list.replaceChildren(h("div", { class: "bd-grid" }, summary.loans.map((loan) => {
        const repaymentRows = loan.repayments.map((repayment) =>
          h("tr", null,
            h("td", { class: "date", text: fmtDate(repayment.date) }),
            h("td", { class: "desc", text: repayment.description || "—" }),
            h("td", { class: "r num", text: money(repayment.amount) }),
            h("td", null,
              h("div", { class: "actions" },
                iconBtn("Remove", "danger", () => deleteRepayment(loan, repayment))))));
        const payments = loan.repayments.length
          ? h("div", { class: "loan-repayments" },
              h("h3", { class: "section-title", text: group.title === "Lent" ? "Return history" : "Repayment history" }),
              table(["Date", "Description", ["Amount", "r"], ["", "r"]], repaymentRows))
          : null;
        const actions = [
          loan.outstanding > 0 ? iconBtn(group.kind === "borrowed" ? "Repay" : "Record return", "primary", () => recordRepayment(loan)) : null,
          iconBtn("Edit", "", () => editLoan(loan)),
          loan.repaid === 0 ? iconBtn("Delete", "danger", () => deleteLoan(loan)) : null
        ].filter(Boolean);
        return h("section", { class: "card loan-card" },
          h("div", { class: "bd-top" },
            h("div", null,
              h("div", { class: "bd-name", text: loan.lender }),
              h("div", { class: "bd-dates", text: fmtDate(loan.date) + (loan.description ? " · " + loan.description : "") })),
            badge(loan.outstanding > 0 ? (group.kind === "borrowed" ? "Owed" : "To receive") : (group.kind === "borrowed" ? "Repaid" : "Returned"), loan.outstanding > 0 ? "warn" : "pos")),
          h("div", { class: "bd-nums" },
            h("div", null, h("span", { text: group.itemAmount }), h("strong", { class: "num", text: money(loan.amount) })),
            h("div", null, h("span", { text: group.itemRepaid }), h("strong", { class: "num", text: money(loan.repaid) })),
            h("div", null, h("span", { text: group.itemOutstanding }), h("strong", { class: "num", text: money(loan.outstanding) }))),
          h("div", { class: "bd-foot" },
            h("span", { class: "sub", text: loan.outstanding > 0 ? (group.kind === "borrowed" ? "Remaining liability" : "Awaiting return") : (group.kind === "borrowed" ? "Fully repaid" : "Fully returned") }),
            h("div", { class: "actions" }, actions)),
          payments);
      })));
    }

    async function refresh() {
      data = await API.get("/api/loans");
      Object.values(groups).forEach(drawGroup);
    }

    for (const group of Object.values(groups)) {
      root.append(
        h("section", { class: "loans-subsection loans-" + group.kind },
          h("h2", { class: "section-title", text: group.title }),
          card({ title: group.action }, group.form),
          group.stats,
          card({ title: group.title + " records", sub: group.kind === "borrowed"
            ? "Repayments reduce what you owe and do not change personal financial totals."
            : "Returns reduce what is owed to you and do not change personal financial totals." }, group.list)));
    }
    await refresh();
  }
};

/* =====================================================================
   Budgets
   ===================================================================== */
const bdState = { filter: "all" };
PAGES.budgets = {
  title: "Budget", sub: "Set spending limits for a period and watch your progress.",
  async render(root) {
    const name = h("input", { type: "text", maxlength: "60", placeholder: "e.g. November", autocomplete: "off" });
    const limit = h("input", { type: "text", inputmode: "numeric", placeholder: "e.g. 5000", autocomplete: "off" });
    const start = h("input", { type: "date", value: todayStr() });
    const end = h("input", { type: "date", value: dateStr(addDays(new Date(), 30)) });
    const err = h("p", { class: "form-error", role: "alert" });
    const listBox = h("div");
    let data = null;

    const form = h("form", { novalidate: "" },
      h("div", { class: "form-row" }, field("Budget name", name), field("Spending limit (Rs)", limit), field("Start date", start), field("End date", end),
        h("button", { class: "btn primary", type: "submit", text: "Create budget" })),
      err,
      h("div", { class: "alert notice", text: "Spent counts personal Spending dated within this budget period, including negative People payments linked to personal Spending. Received money is not counted." }));
    form.addEventListener("submit", async (e) => {
      e.preventDefault(); err.textContent = "";
      const n = name.value.trim();
      const l = parseAmount(limit.value);
      if (!n) { err.textContent = "Enter a budget name."; return; }
      if (!l) { err.textContent = "Enter a whole limit above 0, like 5000."; return; }
      if (!start.value || !end.value) { err.textContent = "Choose both dates."; return; }
      if (end.value < start.value) { err.textContent = "The end date must be on or after the start date."; return; }
      try {
        data = await API.post("/api/budgets", { name: n, limit: l, start_date: start.value, end_date: end.value });
        name.value = ""; limit.value = ""; draw(); toast("Budget created");
      } catch (ex) { err.textContent = ex.message; }
    });

    function del(b) {
      confirmDialog("Delete budget \u201C" + b.name + "\u201D?", "Only the budget is removed. Your transactions are not touched.", "Delete budget", async () => {
        data = await API.del("/api/budgets/" + b.id);
        draw(); toast("Budget deleted");
      });
    }
    function edit(b) {
      const editName = h("input", { type: "text", maxlength: "60", value: b.name, autocomplete: "off" });
      const editLimit = h("input", { type: "text", inputmode: "numeric", value: String(b.limit), autocomplete: "off" });
      const editStart = h("input", { type: "date", value: b.start_date });
      const editEnd = h("input", { type: "date", value: b.end_date });
      openModal({
        title: "Edit budget",
        body: h("div", { class: "spending-entry-form" },
          field("Budget name", editName),
          field("Spending limit (Rs)", editLimit),
          field("Start date", editStart),
          field("End date", editEnd)),
        confirmText: "Save budget",
        onConfirm: async () => {
          const n = editName.value.trim();
          const l = parseAmount(editLimit.value);
          if (!n) throw new Error("Enter a budget name.");
          if (!l) throw new Error("Enter a whole limit above 0, like 5000.");
          if (!editStart.value || !editEnd.value) throw new Error("Choose both dates.");
          if (editEnd.value < editStart.value) throw new Error("The end date must be on or after the start date.");
          data = await API.put("/api/budgets/" + b.id, {
            name: n, limit: l, start_date: editStart.value, end_date: editEnd.value
          });
          draw();
          toast("Budget updated");
        }
      });
    }
    const filter = segmented([{ value: "all", label: "All" }, { value: "active", label: "Active" }, { value: "upcoming", label: "Upcoming" }, { value: "ended", label: "Ended" }], bdState.filter, (v) => { bdState.filter = v; draw(); });

    function draw() {
      const list = data.budgets.filter((b) => bdState.filter === "all" || b.status === bdState.filter);
      if (!data.budgets.length) listBox.replaceChildren(card(null, emptyBox("No budgets yet", "Create your first budget above.")));
      else if (!list.length) listBox.replaceChildren(card(null, emptyBox("No " + bdState.filter + " budgets")));
      else listBox.replaceChildren(h("div", { class: "bd-grid" }, list.map((b) => budgetCard(b, edit, del))));
    }

    root.append(card({ title: "New budget" }, form),
      h("div", { style: "display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap" }, h("h2", { style: "font-size:1rem;font-weight:650", text: "Your budgets" }), filter),
      listBox);
    data = await API.get("/api/budgets");
    draw();
  }
};

/* =====================================================================
   Prediction
   ===================================================================== */
let pdBudgetId = null;
function riskTone(s) { return s === "Safe" ? "pos" : s === "Warning" ? "warn" : "neg"; }

function checkCard(title, c, roomLabel, expectedLabel, emptyText) {
  const head = h("div", { class: "card-head" }, h("h2", { text: title }), c.status ? badge(c.status, riskTone(c.status)) : null);
  const cd = h("section", { class: "card" }, head);
  if (!c.status) { cd.append(h("p", { class: "sub", text: emptyText })); return cd; }
  const pct = c.room > 0 ? Math.round(c.expected * 100 / c.room) : (c.expected > 0 ? 999 : 0);
  cd.append(
    h("div", { class: "bd-nums", style: "grid-template-columns:1fr 1fr" },
      h("div", null, h("span", { text: roomLabel }), h("strong", { class: "num", text: money(c.room) })),
      h("div", null, h("span", { text: expectedLabel }), h("strong", { class: "num", text: money(c.expected) }))),
    progress(Math.min(pct, 100)),
    h("p", { class: "sub", text: "Expected spending is " + (pct >= 999 ? "more than" : pct + "% of") + " what is available." }));
  return cd;
}

function predictionNodes(p) {
  const out = [];
  if (!p.enough_data) {
    out.push(card(null, emptyBox("Not enough data yet", "Add personal Spending records, then come back.")));
    return out;
  }
  const b = p.budget;
  const head = card(null,
    h("div", { class: "bd-top" },
      h("div", null, h("div", { class: "bd-name", text: b.name }), h("div", { class: "bd-dates", text: fmtDate(b.start_date) + " \u2013 " + fmtDate(b.end_date) })),
      p.overall ? badge(p.overall, riskTone(p.overall)) : badge("Ended")),
    h("p", { style: "margin-top:12px;font-size:1.05rem;font-weight:600", text: p.summary }));
  if (p.state !== "ended") {
    head.append(h("p", { class: "sub", style: "margin-top:8px", text: "Confidence: " + p.confidence + " (based on " + p.history_days + " days of data)" + (p.confidence === "Low" ? ". Less than 2 weeks of history, so treat this with care." : ".") }));
  }
  out.push(head);
  if (p.state === "ended") return out;

  out.push(h("div", { class: "stats" },
    stat("Personal Spending per week", money(p.weekly_spending), "Recent average")));
  out.push(h("p", { class: "sub", text: "Next 7 days: about " + money(p.next_week) + " \u00B7 " + p.days_left + " day" + (p.days_left === 1 ? "" : "s") + " left in this budget." }));
  out.push(checkCard("Personal Spending budget check", p.limit_check, "Limit left", "Expected more spending", "Not enough personal Spending data yet."));
  if (p.suggestions.length) {
    out.push(card({ title: "Suggestions", sub: "Categories come from your Spending records." }, h("ul", { class: "bullets" }, p.suggestions.map((s) => h("li", { text: s })))));
  } else {
    out.push(card({ title: "Suggestions" }, h("p", { class: "sub", text: "You are on track, so there is nothing to change right now." })));
  }
  out.push(h("p", { class: "sub", text: "Predictions use personal Spending records only." }));
  return out;
}

PAGES.prediction = {
  title: "Prediction", sub: "Will personal Spending stay within the budget limit?",
  async render(root) {
    const data = await API.get("/api/budgets");
    if (!data.budgets.length) {
      root.append(card(null, emptyBox("Create a budget first", "Predictions are made per budget.", h("a", { href: "#/budgets", text: "Go to Budgets", style: "display:inline-block;margin-top:10px" }))));
      return;
    }
    const ids = data.budgets.map((b) => String(b.id));
    if (pdBudgetId === null || !ids.includes(String(pdBudgetId))) pdBudgetId = data.budgets[0].id;
    const sel = h("select", { "aria-label": "Choose a budget" }, data.budgets.map((b) => h("option", { value: String(b.id), text: b.name + " (" + b.start_date + " to " + b.end_date + ")" })));
    sel.value = String(pdBudgetId);
    const out = h("div", { class: "page" });
    let my = 0;
    async function load(id) {
      const t = ++my;
      out.replaceChildren(loadingNode());
      try {
        const p = await API.get("/api/predictions/" + id);
        if (t === my) out.replaceChildren(...predictionNodes(p));
      } catch (e) { if (t === my) out.replaceChildren(errorCard(e.message, () => load(id))); }
    }
    sel.addEventListener("change", () => { pdBudgetId = sel.value; load(pdBudgetId); });
    root.append(card({ title: "Choose a budget" }, sel), out);
    await load(pdBudgetId);
  }
};

/* =====================================================================
   Reports
   ===================================================================== */
const rp = { section: "summary", period: "week", offset: 0 };
const chState = { range: "30d", source: "spending", start: dateStr(addDays(new Date(), -29)), end: todayStr() };

PAGES.reports = {
  title: "Reports", sub: "Weekly and monthly summaries, comparisons and charts.",
  async render(root) {
    const body = h("div", { class: "page" });
    let my = 0;
    async function load() {
      const t = ++my;
      try {
        const node = h("div", { class: "page" });
        if (rp.section === "summary") await drawSummary(node); else await drawCharts(node);
        if (t === my) body.replaceChildren(node);
      } catch (e) { if (t === my) body.replaceChildren(errorCard(e.message, load)); }
    }
    const seg = segmented([{ value: "summary", label: "Summary" }, { value: "charts", label: "Charts" }], rp.section, (v) => { rp.section = v; load(); });
    root.append(h("div", null, seg), body);
    await load();
  }
};

function periodLabel() {
  const wk = rp.period === "week";
  if (rp.offset === 0) return wk ? "This week" : "This month";
  if (rp.offset === -1) return wk ? "Last week" : "Last month";
  return Math.abs(rp.offset) + (wk ? " weeks ago" : " months ago");
}

async function drawSummary(root) {
  const resultBox = h("div", { class: "page" });
  const label = h("strong", { style: "display:block" });
  const dates = h("span", { class: "sub" });
  const prev = h("button", { class: "btn sm", type: "button", text: "\u2190 Older" });
  const next = h("button", { class: "btn sm", type: "button", text: "Newer \u2192" });
  const periodSeg = segmented([{ value: "week", label: "Weekly" }, { value: "month", label: "Monthly" }], rp.period, (v) => { rp.period = v; rp.offset = 0; load(); });
  prev.addEventListener("click", () => { rp.offset -= 1; load(); });
  next.addEventListener("click", () => { if (rp.offset < 0) { rp.offset += 1; load(); } });
  root.append(card(null,
    h("div", { class: "report-period-controls", style: "display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap" },
      periodSeg,
      h("div", { class: "report-period-nav", style: "display:flex;align-items:center;gap:12px" },
        prev, h("div", { class: "report-period-label", style: "text-align:center;min-width:150px" }, label, dates), next))),
    resultBox);

  let my = 0;
  async function load() {
    const t = ++my;
    label.textContent = periodLabel();
    next.disabled = rp.offset >= 0;
    resultBox.replaceChildren(loadingNode());
    try {
      const [r, spd] = await Promise.all([
        API.get("/api/reports?" + new URLSearchParams({ period: rp.period, offset: rp.offset }).toString()),
        API.get("/api/spending")
      ]);
      if (t !== my) return;
      dates.textContent = fmtDate(r.start) + " \u2013 " + fmtDate(r.end);
      resultBox.replaceChildren(...reportNodes(r, spd.entries.filter((e) => e.date >= r.start && e.date <= r.end)));
    } catch (e) { if (t === my) resultBox.replaceChildren(errorCard(e.message, load)); }
  }
  await load();
}

function reportNodes(r, periodSpending) {
  const out = [];
  const s = r.spending;
  const prevWord = r.period === "week" ? "previous week" : "previous month";

  out.push(card({ title: "Insights" }, h("ul", { class: "bullets" }, r.insights.map((i) => h("li", { text: i })))));

  let biggestSub = "No records";
  if (s.biggest) biggestSub = (s.biggest.description || s.biggest.category) + " \u00B7 " + fmtDate(s.biggest.date);
  out.push(h("div", { class: "stats" },
    stat("Spent", money(s.total), "vs " + money(s.previous_total) + " " + prevWord),
    stat("Records", String(s.count), "Spending records"),
    stat("Average per day", money(s.average_per_day), "Days so far in period"),
    stat("Biggest spend", s.biggest ? money(s.biggest.amount) : "\u2014", biggestSub)));

  // Category breakdown with comparison
  const catCard = card({ title: "Spending breakdown", sub: "Compared with the " + prevWord });
  if (!s.categories.length) catCard.append(emptyBox("No spending records in this period"));
  for (const c of s.categories) {
    let cls = "muted", txt = "No change";
    if (c.previous === 0 && c.amount > 0) { cls = "neg"; txt = "New"; }
    else if (c.diff > 0) { cls = "neg"; txt = "\u25B2 " + money(c.diff); }
    else if (c.diff < 0) { cls = "pos"; txt = "\u25BC " + money(Math.abs(c.diff)); }
    catCard.append(h("div", { class: "cat-line" },
      h("div", { class: "cat-line-top" }, catChip(c.category), h("span", { class: "num", text: money(c.amount) + " \u00B7 " + c.share + "%" })),
      h("div", { class: "share-bar" }, h("div", { style: "width:" + c.share + "%;background:" + (CAT_COLORS[c.category] || "var(--chart-neutral)") })),
      h("div", { class: "sub " + cls, text: txt + " vs " + prevWord })));
  }
  if (s.categories.length) catCard.append(h("p", { class: "sub", style: "margin-top:14px", text: "\u25B2 more than the " + prevWord + ", \u25BC less." }));

  const spCard = card({ title: "Spending records in this period", sub: periodSpending.length + " records" });
  if (!periodSpending.length) spCard.append(emptyBox("No spending records in this period"));
  else spCard.append(table(["Date", "Category", "Description", ["Amount", "r"]], periodSpending.map((t) =>
    h("tr", null, h("td", { class: "date", text: fmtDate(t.date) }), h("td", null, catChip(t.category)), h("td", { class: "desc", text: t.description || "\u2014" }), h("td", { class: "r num", text: money(t.amount) })))));
  out.push(h("div", { class: "cols-2" }, catCard, spCard));

  out.push(h("p", { class: "sub", text: "Reports use personal Spending records only." }));
  return out;
}

/* ---------- Charts ---------- */
function compact(n) {
  n = Math.round(n);
  if (n >= 1000) { const k = n / 1000; return (Number.isInteger(k) ? k : k.toFixed(1)) + "k"; }
  return String(n);
}
function niceMax(v) {
  if (v <= 0) return 4;
  const exp = Math.pow(10, Math.floor(Math.log10(v)));
  const f = v / exp;
  const nf2 = f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10;
  return Math.max(4, nf2 * exp);
}
function withTip(node, text) { node.append(svg("title", {}, text)); return node; }
function addAxes(root, W, H, L, R, T, B, maxV) {
  const ih = H - T - B;
  for (let i = 0; i <= 4; i++) {
    const y = T + ih - ih * i / 4;
    root.append(svg("line", { x1: L, x2: W - R, y1: y, y2: y, class: "ch-grid" }));
    root.append(svg("text", { x: L - 8, y: y + 4, "text-anchor": "end", class: "ch-axis" }, compact(maxV * i / 4)));
  }
}
function addXLabels(root, labels, xAt, y) {
  const step = Math.max(1, Math.ceil(labels.length / 8));
  labels.forEach((t, i) => { if (i % step === 0) root.append(svg("text", { x: xAt(i), y: y, "text-anchor": "middle", class: "ch-axis" }, t)); });
}
function lineChart(points, color, labelFn, tipFn) {
  const W = 640, H = 240, L = 48, R = 16, T = 16, B = 30;
  const iw = W - L - R, ih = H - T - B, n = points.length;
  const maxV = niceMax(Math.max(...points.map((p) => p.amount)));
  const root = svg("svg", { viewBox: "0 0 " + W + " " + H, class: "chart-svg", role: "img" });
  addAxes(root, W, H, L, R, T, B, maxV);
  const xAt = (i) => (n === 1 ? L + iw / 2 : L + iw * i / (n - 1));
  const yAt = (v) => T + ih - ih * v / maxV;
  const pts = points.map((p, i) => xAt(i).toFixed(1) + "," + yAt(p.amount).toFixed(1));
  const base = (T + ih).toFixed(1);
  if (n > 1) {
    root.append(svg("path", { d: "M" + xAt(0).toFixed(1) + "," + base + " L" + pts.join(" L") + " L" + xAt(n - 1).toFixed(1) + "," + base + " Z", fill: color, "fill-opacity": "0.12" }));
    root.append(svg("polyline", { points: pts.join(" "), fill: "none", stroke: color, "stroke-width": "2.5", "stroke-linejoin": "round", "stroke-linecap": "round" }));
  }
  if (n <= 31) points.forEach((p, i) => root.append(withTip(svg("circle", { cx: xAt(i).toFixed(1), cy: yAt(p.amount).toFixed(1), r: "4", fill: color, stroke: "var(--surface)", "stroke-width": "1.5" }), tipFn(p))));
  addXLabels(root, points.map(labelFn), xAt, H - 8);
  return root;
}
function barChart(points, color, labelFn, tipFn) {
  const W = 640, H = 240, L = 48, R = 16, T = 20, B = 30;
  const iw = W - L - R, ih = H - T - B, n = points.length;
  const maxV = niceMax(Math.max(...points.map((p) => p.amount)));
  const root = svg("svg", { viewBox: "0 0 " + W + " " + H, class: "chart-svg", role: "img" });
  addAxes(root, W, H, L, R, T, B, maxV);
  const slot = iw / n, bw = Math.min(slot * 0.6, 48);
  const xAt = (i) => L + slot * i + slot / 2;
  points.forEach((p, i) => {
    const hh = ih * p.amount / maxV;
    if (p.amount > 0) {
      root.append(withTip(svg("rect", { x: (xAt(i) - bw / 2).toFixed(1), y: (T + ih - hh).toFixed(1), width: bw.toFixed(1), height: Math.max(hh, 1).toFixed(1), rx: "4", fill: color }), tipFn(p)));
      if (n <= 8) root.append(svg("text", { x: xAt(i).toFixed(1), y: (T + ih - hh - 6).toFixed(1), "text-anchor": "middle", class: "ch-value" }, compact(p.amount)));
    }
  });
  addXLabels(root, points.map(labelFn), xAt, H - 8);
  return root;
}
function doughnut(cats, total) {
  const R = 70, C = 2 * Math.PI * R;
  const root = svg("svg", { viewBox: "0 0 200 200", class: "chart-svg donut", role: "img" });
  root.append(svg("circle", { cx: 100, cy: 100, r: R, class: "ch-track", "stroke-width": 24 }));
  let used = 0;
  for (const c of cats) {
    const len = C * c.amount / total;
    root.append(withTip(svg("circle", { cx: 100, cy: 100, r: R, fill: "none", stroke: CAT_COLORS[c.category] || "var(--chart-neutral)", "stroke-width": 24, "stroke-dasharray": len.toFixed(2) + " " + (C - len).toFixed(2), "stroke-dashoffset": (-used).toFixed(2), transform: "rotate(-90 100 100)" }), c.category + ": " + money(c.amount) + " (" + c.share + "%)"));
    used += len;
  }
  root.append(svg("text", { x: 100, y: 102, "text-anchor": "middle", class: "ch-center" }, money(total)));
  root.append(svg("text", { x: 100, y: 118, "text-anchor": "middle", class: "ch-center-sub" }, "spent"));
  return root;
}

const RANGES = [["7d", "Last 7 days"], ["30d", "Last 30 days"], ["90d", "Last 90 days"], ["month", "This month"], ["lastmonth", "Last month"], ["year", "This year"], ["all", "All time"], ["custom", "Custom range"]];
function rangeDates() {
  const t = new Date(), y = t.getFullYear(), m = t.getMonth();
  switch (chState.range) {
    case "7d": return { start: dateStr(addDays(t, -6)), end: dateStr(t) };
    case "30d": return { start: dateStr(addDays(t, -29)), end: dateStr(t) };
    case "90d": return { start: dateStr(addDays(t, -89)), end: dateStr(t) };
    case "month": return { start: dateStr(new Date(y, m, 1)), end: dateStr(new Date(y, m + 1, 0)) };
    case "lastmonth": return { start: dateStr(new Date(y, m - 1, 1)), end: dateStr(new Date(y, m, 0)) };
    case "year": return { start: dateStr(new Date(y, 0, 1)), end: dateStr(new Date(y, 11, 31)) };
    case "custom": return { start: chState.start, end: chState.end };
    default: return null;
  }
}

async function drawCharts(root) {
  let data = null;
  const rangeSel = h("select", { "aria-label": "Date range" }, RANGES.map((r) => h("option", { value: r[0], text: r[1] })));
  rangeSel.value = chState.range;
  const startIn = h("input", { type: "date", value: chState.start });
  const endIn = h("input", { type: "date", value: chState.end });
  const custom = h("div", { class: "form-row", style: "margin-top:12px" }, field("From", startIn), field("To", endIn));
  custom.hidden = chState.range !== "custom";
  const datesNote = h("p", { class: "sub", style: "margin-top:10px" });
  const chips = h("div", { class: "chips" });
  const errEl = h("p", { class: "form-error", role: "alert" });
  const catBox = h("div"), weekBox = h("div"), monthBox = h("div"), budBox = h("div");
  const srcNote = h("p", { class: "sub" });
  const weekSub = h("span", { class: "sub" }), monthSub = h("span", { class: "sub" });
  const srcSeg = segmented(Object.keys(SRC).map((k) => ({ value: k, label: k === "spending" ? "Spending records" : k })), chState.source, (v) => { chState.source = v; if (data) drawTrends(); });

  rangeSel.addEventListener("change", () => { chState.range = rangeSel.value; custom.hidden = chState.range !== "custom"; load(); });
  startIn.addEventListener("change", () => { chState.start = startIn.value; if (chState.range === "custom") load(); });
  endIn.addEventListener("change", () => { chState.end = endIn.value; if (chState.range === "custom") load(); });

  function drawCategories() {
    catBox.replaceChildren();
    if (!data.categories.length || data.category_total === 0) { catBox.append(emptyBox("No spending records in this range")); return; }
    catBox.append(h("div", { class: "cols-2", style: "align-items:center" },
      doughnut(data.categories, data.category_total),
      h("ul", { class: "list" }, data.categories.map((c) => h("li", null, catChip(c.category), h("span", { class: "num", text: money(c.amount) + " \u00B7 " + c.share + "%" }))))));
  }
  function drawTrends() {
    const s = data.series[chState.source], info = SRC[chState.source], total = data.totals[chState.source];
    weekSub.textContent = info.label; monthSub.textContent = info.label;
    srcNote.textContent = SRC_NOTE[chState.source];
    weekBox.replaceChildren(); monthBox.replaceChildren();
    if (total === 0 || !s.weekly.length) weekBox.append(emptyBox("No data for " + info.label + " in this range"));
    else weekBox.append(lineChart(s.weekly, info.color, (p) => shortDate(p.start), (p) => "Week of " + shortDate(p.start) + ": " + money(p.amount)), h("p", { class: "sub", text: "Weeks run Sunday to Saturday." }));
    if (total === 0 || !s.monthly.length) monthBox.append(emptyBox("No data for " + info.label + " in this range"));
    else monthBox.append(barChart(s.monthly, info.color, (p) => monthLabel(p.start), (p) => monthLabel(p.start) + ": " + money(p.amount)), h("p", { class: "sub", text: "Months at the edges only count days inside your range." }));
  }
  function drawBudgets() {
    budBox.replaceChildren();
    if (!data.budgets.length) { budBox.append(emptyBox("No budgets in this range", "Create one in the Budgets page.")); return; }
    for (const b of data.budgets) {
      const base = Math.max(b.limit, b.spent);
      const over = b.remaining < 0;
      budBox.append(h("div", { class: "ch-bud" },
        h("div", { class: "bd-top" }, h("div", null, h("div", { class: "bd-name", text: b.name }), h("div", { class: "bd-dates", text: fmtDate(b.start_date) + " \u2013 " + fmtDate(b.end_date) })), badge(cap(b.status), statusTone(b.status))),
        h("div", { class: "stack" },
          h("div", { style: "width:" + (b.spent * 100 / base) + "%;background:" + SRC.spending.color, title: "Personal Spending: " + money(b.spent) })),
        h("div", { class: "split" }, h("span", { class: "num", text: money(b.spent) + " of " + money(b.limit) }), h("strong", { class: over ? "neg" : "", text: b.percent + "% used" + (over ? " \u00B7 over by " + money(-b.remaining) : "") })),
        h("div", { class: "chips", style: "margin-top:8px" },
          h("span", null, dotEl(SRC.spending.color), "Personal Spending " + money(b.spent)))));
    }
    budBox.append(h("p", { class: "sub", style: "margin-top:14px", text: "Budget usage counts personal Spending records inside each budget's dates." }));
  }
  function drawAll() {
    datesNote.textContent = fmtDate(data.start) + " \u2013 " + fmtDate(data.end);
    chips.replaceChildren(h("span", null, dotEl(SRC.spending.color), SRC.spending.label + ": ", h("strong", { class: "num", text: money(data.totals.spending) })));
    drawCategories(); drawTrends(); drawBudgets();
  }
  async function load() {
    errEl.textContent = "";
    const r = rangeDates();
    const params = new URLSearchParams();
    if (r) {
      if (!r.start || !r.end) { errEl.textContent = "Choose both dates."; return; }
      if (r.end < r.start) { errEl.textContent = "The end date must be on or after the start date."; return; }
      params.set("start", r.start); params.set("end", r.end);
    }
    try { data = await API.get("/api/charts?" + params.toString()); } catch (e) { errEl.textContent = e.message; return; }
    drawAll();
  }

  root.append(
    card({ title: "Date range" }, rangeSel, custom, datesNote, chips, errEl),
    card({ title: "Spending by category", sub: "From Spending records" }, catBox),
    card(null, h("div", { style: "display:flex;gap:12px;align-items:center;flex-wrap:wrap" }, h("span", { class: "field-label", text: "Trend source" }), srcSeg), srcNote),
    h("div", { class: "cols-2" },
      card({ title: "Weekly trend", right: weekSub }, weekBox),
      card({ title: "Monthly trend", right: monthSub }, monthBox)),
    card({ title: "Budget usage", sub: "Budgets overlapping this range" }, budBox),
    h("p", { class: "sub", text: "Charts use personal Spending records only." }));
  await load();
}

/* =====================================================================
   Backup & Restore
   ===================================================================== */
function countsText(c) {
  const peopleCount = c.people === undefined ? 3 : c.people;
  const archivedCount = c.archived_people || 0;
  return "People " + peopleCount + (archivedCount ? " (" + archivedCount + " archived)" : "") + ", SP " + c.SP + ", NP " + c.NP + ", PP " + c.PP + ", Received " + c.incoming + ", Spending " + c.spending + ", Budgets " + c.budgets + ", Savings records " + (c.savings_entries || 0) + ", Loans " + (c.loans || 0) + ", repayments " + (c.loan_repayments || 0) + ", Journal entries " + (c.journal_entries || 0);
}
function downloadFile(url) {
  const a = h("a", { href: url, download: "" });
  document.body.append(a); a.click(); a.remove();
}

async function renderModularBackup(root) {
  const fileIn = h("input", {
    type: "file",
    accept: ".json,application/json",
    "aria-label": "Personal backup file"
  });
  const error = h("p", { class: "form-error", role: "alert" });
  const previewBox = h("div");
  let backupPayload = null;
  let preview = null;

  function summarizeCounts(counts) {
    return Object.entries(counts || {})
      .map(([name, count]) => name.replaceAll("_", " ") + ": " + count)
      .join(" · ") || "No records";
  }

  const exportButton = h("button", {
    type: "button",
    class: "btn primary",
    text: "Download personal backup",
    onclick: () => downloadFile("/api/backup/export")
  });
  const previewButton = h("button", {
    type: "button",
    class: "btn primary",
    text: "Check backup file"
  });
  previewButton.addEventListener("click", async () => {
    error.textContent = "";
    previewBox.replaceChildren();
    const file = fileIn.files[0];
    if (!file) { error.textContent = "Choose a backup file first."; return; }
    if (file.size > 5 * 1024 * 1024) {
      error.textContent = "Backup file exceeds the 5 MiB limit.";
      return;
    }
    try {
      backupPayload = JSON.parse(await file.text());
      preview = await API.post("/api/backup/preview", backupPayload);
      previewBox.replaceChildren(
        h("p", { class: "sub", text: "Backup created: " + fmtDateTime(preview.exported_at) }),
        h("p", { class: "sub", text: "Records in file · " + summarizeCounts(preview.records) }),
        h("p", { class: "sub", text: "Already present · " + summarizeCounts(preview.already_present) }),
        h("p", { class: "sub", text: "Will be added · " + summarizeCounts(preview.will_restore) }),
        h("p", { class: "alert notice", text: "Restore is additive. Existing records are not replaced or deleted." }),
        h("button", {
          type: "button",
          class: "btn danger",
          text: "Confirm and restore",
          onclick: () => confirmDialog(
            "Add records from this backup?",
            "This adds the listed missing records to your account. Existing records are not deleted or replaced.",
            preview.confirmation_phrase,
            async () => {
              const result = await API.post(
                "/api/backup/restore",
                backupPayload,
                { "X-Backup-Confirmation": preview.confirmation_phrase });
              toast("Backup restore completed · " + result.total_restored + " records added");
              previewBox.replaceChildren();
              fileIn.value = "";
              backupPayload = null;
              preview = null;
            })
        }));
    } catch (exception) {
      error.textContent = exception instanceof SyntaxError
        ? "That file is not valid JSON."
        : exception.message;
      backupPayload = null;
      preview = null;
    }
  });

  root.append(
    h("div", { class: "cols-2" },
      card({ title: "Create a backup", sub: "Downloads an account-owned JSON backup." }, exportButton),
      card({ title: "Restore from a file", sub: "Review the additive restore preview before confirming." },
        fileIn, h("div", { style: "margin-top:12px" }, previewButton), error)),
    card({ title: "Restore preview" }, previewBox));
}

PAGES.backup = {
  title: "Backup & Restore", sub: "Keep a copy of all your data, or go back to an earlier copy.",
  async render(root) {
    if (MODULAR_WORKSPACE) {
      await renderModularBackup(root);
      return;
    }
    const listBox = h("div");
    const err1 = h("p", { class: "form-error", role: "alert" });
    const err2 = h("p", { class: "form-error", role: "alert" });
    const fileIn = h("input", { type: "file", accept: ".json,application/json", "aria-label": "Backup file" });

    async function loadList() {
      const d = await API.get("/api/backups");
      drawList(d.backups);
    }
    function drawList(list) {
      if (!list.length) { listBox.replaceChildren(emptyBox("No saved backups yet", "Create your first backup above.")); return; }
      listBox.replaceChildren(table(["Backup", "Contents", ["", "r"]], list.map((b) =>
        h("tr", null,
          h("td", null, h("div", { style: "overflow-wrap:anywhere;font-weight:500", text: b.name }), b.valid ? h("div", { class: "sub", text: b.created_at || "" }) : null),
          h("td", { class: "desc" }, b.valid ? countsText(b.counts) : badge("Not a valid backup", "neg")),
          h("td", null, h("div", { class: "actions" },
            iconBtn("Download", "", () => downloadFile("/api/backups/" + encodeURIComponent(b.name) + "/download")),
            b.valid ? iconBtn("Restore", "danger", () => restoreSaved(b)) : null))))));
    }

    const createBtn = h("button", { class: "btn primary", type: "button", text: "Create and download backup" });
    createBtn.addEventListener("click", async () => {
      err1.textContent = ""; createBtn.disabled = true;
      try {
        const d = await API.post("/api/backups");
        drawList(d.backups);
        downloadFile("/api/backups/" + encodeURIComponent(d.created) + "/download");
        toast("Backup saved: " + d.created);
      } catch (e) { err1.textContent = e.message; }
      createBtn.disabled = false;
    });

    function restoreSaved(b) {
      confirmDialog("Restore " + b.name + "?", countsText(b.counts) + "\n\nThis REPLACES all your current data. A safety backup of your current data is saved first.", "Restore", async () => {
        const d = await API.post("/api/backups/" + encodeURIComponent(b.name) + "/restore");
        drawList(d.backups);
        toast("Restored. Previous data saved as " + d.safety_backup);
      });
    }

    const uploadBtn = h("button", { class: "btn primary", type: "button", text: "Check and restore" });
    uploadBtn.addEventListener("click", async () => {
      err2.textContent = "";
      const file = fileIn.files[0];
      if (!file) { err2.textContent = "Choose a backup file first."; return; }
      if (file.size > 20 * 1024 * 1024) { err2.textContent = "That file is too large to be a MyMoney backup."; return; }
      let payload;
      try { payload = JSON.parse(await file.text()); } catch (e) { err2.textContent = "That file is not valid JSON."; return; }
      let info;
      try { info = await API.post("/api/restore/check", payload); } catch (e) { err2.textContent = e.message; return; }
      confirmDialog("Backup file is valid", "Created: " + (info.created_at || "unknown") + "\n" + countsText(info.counts) + "\n\nRestoring REPLACES all your current data. A safety backup of your current data is saved first.", "Restore", async () => {
        const d = await API.post("/api/restore", payload);
        drawList(d.backups);
        fileIn.value = "";
        toast("Restored. Previous data saved as " + d.safety_backup);
      });
    });

    root.append(
      h("div", { class: "cols-2" },
        card({ title: "Create a backup", sub: "Saves a copy in the \u201Cbackups\u201D folder and downloads it too." }, createBtn, err1),
        card({ title: "Restore from a file", sub: "Choose a MyMoney backup (.json). It is checked first, then you confirm." }, fileIn, h("div", { style: "margin-top:12px" }, uploadBtn), err2)),
      card({ title: "Saved backups" }, listBox));
    await loadList();
  }
};

/* =====================================================================
   Settings
   ===================================================================== */
PAGES.settings = {
  title: "Settings", sub: "Appearance and account.",
  async render(root) {
    const themeSeg = segmented([{ value: "light", label: "Light" }, { value: "dark", label: "Dark" }, { value: "system", label: "System" }], themePref(), (v) => { applyTheme(v); toast("Theme set to " + v); });
    const signOut = h("button", { class: "btn", type: "button", text: "Sign out" });
    signOut.addEventListener("click", async () => {
      signOut.disabled = true;
      try {
        await API.post("/api/auth/logout", {});
        API.setCsrfToken("");
        if (MODULAR_WORKSPACE) window.location.assign("/");
        else renderLogin(true, "You have signed out.");
      } catch (e) {
        toast(e.message, "err");
        signOut.disabled = false;
      }
    });
    const resetDemo = h("button", {
      class: "btn",
      type: "button",
      text: "Reset fictional demo data",
      hidden: !demoSession,
      onclick: async () => {
        resetDemo.disabled = true;
        try {
          await API.post("/api/demo/reset", {});
          toast("Demo data reset");
          await show();
        } catch (e) {
          toast(e.message, "err");
        } finally {
          resetDemo.disabled = false;
        }
      }
    });
    root.append(
      card({ title: "Appearance", sub: "Saved in this browser. \u201CSystem\u201D follows your device." }, themeSeg),
      card({
        title: MODULAR_WORKSPACE ? (demoSession ? "Demo workspace" : "Account session") : "Owner session",
        sub: MODULAR_WORKSPACE
          ? (demoSession ? "Fictional data is isolated and expires after 24 hours of inactivity." : "Your account session is private and can be revoked by signing out.")
          : "This single-owner app protects its API with a signed, expiring session."
      }, resetDemo, signOut),
      card({ title: "Your data" },
        h("p", { class: "hero-note", text: MODULAR_WORKSPACE
          ? (demoSession ? "This workspace contains fictional sample records only." : "Your finance records are scoped to your signed-in account.")
          : "All data is stored in mymoney.db next to app.py. Use Backup & Restore to keep copies." }),
        h("a", { href: "#/backup", text: "Open Backup & Restore", style: "display:inline-block;margin-top:10px" })));
  }
};

/* =====================================================================
   Start
   ===================================================================== */
updateThemeBtn();
$("theme-toggle").addEventListener("click", () => applyTheme(isDark() ? "light" : "dark"));
$("menu-btn").addEventListener("click", () => document.body.classList.add("nav-open"));
$("scrim").addEventListener("click", () => document.body.classList.remove("nav-open"));
window.addEventListener("hashchange", () => { show(); window.scrollTo(0, 0); });
if (window.matchMedia) {
  const mq = window.matchMedia("(prefers-color-scheme: dark)");
  if (mq.addEventListener) mq.addEventListener("change", updateThemeBtn);
}
API.setUnauthorizedHandler(() => {
  if (MODULAR_WORKSPACE) window.location.assign(demoSession ? "/" : "/login");
  else renderLogin(true, "Your session expired. Sign in again.");
});
async function startApp() {
  try {
    if (MODULAR_WORKSPACE) {
      const csrf = await API.get("/api/auth/csrf");
      API.setCsrfToken(csrf.csrf_token);
      const user = await API.get("/api/auth/me");
      demoSession = Boolean(user.is_demo);
      const peopleData = await API.get("/api/people");
      state.registeredPeople = peopleData.people;
      authenticated = true;
      document.body.classList.remove("auth-required");
      buildNav();
      await show();
      return;
    }
    const session = await API.get("/api/auth/session");
    if (!session.authenticated) {
      API.setCsrfToken("");
      renderLogin(session.configured, session.configured ? "" : "Owner authentication is not configured on the server.");
      return;
    }
    API.setCsrfToken(session.csrf_token);
    authenticated = true;
    document.body.classList.remove("auth-required");
    state.registeredPeople = (await API.get("/api/people")).people;
    buildNav();
    await show();
  } catch (e) {
    if (MODULAR_WORKSPACE && e.status === 401) {
      window.location.assign("/");
      return;
    }
    $("view").replaceChildren(errorCard(e.message, startApp));
  }
}
startApp();
}).catch((error) => {
  console.error("MyMoney JavaScript modules could not be loaded.", error);
  const view = document.getElementById("view");
  if (view) view.textContent = "MyMoney could not load its JavaScript modules: " + (error.message || "unknown error");
});
