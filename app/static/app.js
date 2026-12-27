/* OpenJobJo front end. No build step: plain DOM, one state object.
 *
 * Flow: upload CV (/api/cv/parse) → one email written from it (/api/ai/email)
 * with a live anti-slop checker (/api/email/lint) → choose companies, connect
 * Gmail and send (/api/campaigns/start) with an undo window and a live
 * delivery log over SSE (/api/campaigns/{id}/stream).
 *
 * The start screen offers a second path: paste one job post (/api/job/read), get
 * an email written for it, and copy it. That path has no step 3. Elements marked
 * .many-only and .job-only follow <body data-path>.
 *
 * Every piece of user or server text is inserted with textContent, never
 * innerHTML: company names and CV text are untrusted.
 */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const DRAFT_KEYS = { many: "openjobjo.draft.v2", job: "openjobjo.draft.job.v2" };
  const PATH_NAMES = { many: "Email many companies", job: "Write for one specific job" };
  const WORD_RE = /[A-Za-z0-9][A-Za-z0-9'+#.\-/]*/g;
  const PLACEHOLDER = "{company}";
  const MAX_CV_BYTES = 5 * 1024 * 1024;
  const TONE_NAMES = { concise: "concise", warm: "warm", formal: "formal" };

  // What belongs to one email. Each path keeps its own.
  const blankEmail = () => ({
    tone: "concise", subject: "", body: "", facts: [], source: "", lint: null, previous: null, note: "",
  });
  const emails = { many: blankEmail(), job: blankEmail() };

  const state = {
    step: 0,
    path: "",
    readingCv: false,
    readingJob: false,
    cvChanged: false,   // CV details edited since the job email was written
    job: null,          // what the server read from the post
    jobText: "",        // the text that `job` was read from
    match: null,
    config: { company_count: 0, undo_seconds: 10, send_delay: { min: 8, max: 15 }, word_limit: 170, oauth: {} },
    companies: [],
    custom: [],
    selected: new Set(),
    cvFile: null,
    parsed: null,
    goal: "internship",
    tone: "concise",
    subject: "",
    body: "",
    facts: [],
    source: "",
    lint: null,
    marks: [],
    previous: null,
    writing: false,
    mode: "sandbox",
    oauth: { enabled: false, configured: false, connected: false, email: "" },
    run: null,
  };

  // ── Small helpers ─────────────────────────────────────────────────────────

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value == null || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key === "dataset") Object.assign(node.dataset, value);
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : value);
    }
    for (const child of children.flat()) {
      if (child == null || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function icon(name, cls = "icon") {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", cls);
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", `#i-${name}`);
    svg.append(use);
    return svg;
  }

  function plural(n, one, many) {
    return `${n} ${n === 1 ? one : many || one + "s"}`;
  }

  function countWords(text) {
    return (text.match(WORD_RE) || []).length;
  }

  function formatBytes(n) {
    if (!n && n !== 0) return "";
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
    return `${(n / 1024 / 1024).toFixed(1)} MB`;
  }

  function attachmentName() {
    const parts = ((state.parsed && state.parsed.full_name) || "").match(/[A-Za-z0-9]+/g);
    if (!parts) return state.cvFile ? state.cvFile.name : "CV.pdf";
    return parts.slice(0, 4).join("_").slice(0, 48) + "_CV.pdf";
  }

  function announce(text) {
    const node = $("#announcer");
    node.textContent = "";
    window.setTimeout(() => { node.textContent = text; }, 30);
  }

  function showAlert(node, message, kind = "") {
    node.className = "alert" + (kind ? ` is-${kind}` : "");
    node.replaceChildren(
      icon(kind === "info" ? "info" : kind === "ok" ? "pass" : "warn"),
      el("p", { text: message }),
    );
    node.hidden = false;
  }

  function hideAlert(node) {
    node.hidden = true;
    node.replaceChildren();
  }

  function setBusy(button, busy, label) {
    button.disabled = busy;
    button.classList.toggle("is-busy", busy);
    if (busy) {
      button.dataset.label = button.dataset.label || button.innerHTML;
      button.replaceChildren(el("span", { class: "spinner", "aria-hidden": "true" }), label || "Working…");
    } else if (button.dataset.label) {
      button.innerHTML = button.dataset.label; // our own markup, saved above
      delete button.dataset.label;
    }
  }

  function errorText(data, status) {
    const detail = data && data.detail;
    if (typeof detail === "string" && detail) return detail;
    if (Array.isArray(detail) && detail.length) {
      return detail.map((d) => d.msg || "").filter(Boolean).join(" ") || "That request was not valid.";
    }
    if (status === 429) return "Too many requests. Wait a minute and try again.";
    if (status >= 500) return "The server had a problem. Try again in a moment.";
    return "Something went wrong. Try again.";
  }

  async function api(path, options = {}) {
    let res;
    try {
      res = await fetch(path, { credentials: "same-origin", ...options });
    } catch (err) {
      if (err.name === "AbortError") throw err;
      const e = new Error("Can't reach OpenJobJo. Check your connection and try again.");
      e.status = 0;
      throw e;
    }
    let data = null;
    try { data = await res.json(); } catch { data = null; }
    if (!res.ok) {
      const e = new Error(errorText(data, res.status));
      e.status = res.status;
      throw e;
    }
    return data;
  }

  const postJSON = (path, body, extra = {}) => api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    ...extra,
  });

  // ── Consent ───────────────────────────────────────────────────────────────
  // No CV data leaves the browser until the box is ticked. A file chosen before
  // that waits here and is read as soon as the visitor agrees. The answer is
  // kept for this tab only, so it survives the trip to Google's sign-in page.

  const CONSENT_KEY = "ojj-consent";
  let afterConsent = null;

  function hasConsent() {
    return $("#cvConsent").checked;
  }

  function requireConsent(message, next) {
    if (hasConsent()) return true;
    afterConsent = next;
    goStep(1, { focus: false });
    showAlert($("#s1Error"), message, "info");
    $("#cvConsent").focus();
    return false;
  }

  function wireConsent() {
    const box = $("#cvConsent");
    try { box.checked = sessionStorage.getItem(CONSENT_KEY) === "1"; } catch { box.checked = false; }
    box.addEventListener("change", () => {
      try {
        if (box.checked) sessionStorage.setItem(CONSENT_KEY, "1");
        else sessionStorage.removeItem(CONSENT_KEY);
      } catch { /* private mode: ask again next time */ }
      const next = afterConsent;
      afterConsent = null;
      if (!box.checked) return;
      if (next) { hideAlert($("#s1Error")); next(); }
    });

    const gmail = $("#gmailConsent");
    gmail.checked = false; // some browsers restore ticked boxes on reload
    gmail.addEventListener("change", () => { $("#connectBtn").disabled = !gmail.checked; });
  }

  // ── Steps ─────────────────────────────────────────────────────────────────

  const forJob = () => state.path === "job";

  function canReach(step) {
    if (step === 0) return true;
    if (step === 1) return Boolean(state.path);
    if (step === 2) return Boolean(state.parsed) && (!forJob() || Boolean(state.job));
    if (step === 3) return !forJob() && Boolean(state.body) && !hasBlocking() && !state.writing;
    return false;
  }

  function hasBlocking() {
    return Boolean(state.lint && state.lint.issues.some((i) => i.severity === "block"));
  }

  function goStep(step, { focus = true } = {}) {
    if (!canReach(step)) return;
    if (state.run && state.run.active && step !== 3) return;
    state.step = step;
    for (const section of $$(".step-view")) {
      section.hidden = Number(section.dataset.step) !== step;
    }
    $("#progress").hidden = step === 0;
    renderStepper();
    if (step === 1) { for (const ta of $$("#detailsForm textarea")) fitTextarea(ta); }
    if (step === 2) { autoresize(); renderPreview(); }
    if (step === 3) { prefillSend(); renderCompanies(); renderSendSummary(); }
    window.scrollTo(0, 0);
    if (focus) $(`#s${step}Title`).focus({ preventScroll: true });
  }

  function renderStepper() {
    const items = $$("#stepper li");
    items.forEach((li, index) => {
      const n = index + 1;
      const btn = $("button", li);
      const current = n === state.step;
      const done = n < state.step && canReach(n);
      btn.toggleAttribute("aria-current", current);
      if (current) btn.setAttribute("aria-current", "step");
      btn.classList.toggle("is-done", done);
      li.classList.toggle("is-past", n < state.step);
      btn.disabled = current || !canReach(n) || Boolean(state.run && state.run.active);
    });
    $("#pathName").textContent = PATH_NAMES[state.path] || "";
    $("#changePath").disabled = state.writing || state.readingJob || state.readingCv || Boolean(state.run && state.run.active);
  }

  // Switching keeps the CV, and puts each path's own email back.
  function choosePath(path, { go = true } = {}) {
    if (state.path !== path) {
      if (state.path) {
        if (state.body) saveDraft();
        const email = emails[state.path];
        for (const key of Object.keys(email)) email[key] = state[key];
        email.note = $("#noteInput").value;
      }
      if (lintAbort) lintAbort.abort();
      window.clearTimeout(lintTimer);
      state.path = path;
      document.body.dataset.path = path;
      showEmail(emails[path]);
      hideAlert($("#s1Error"));
      hideAlert($("#s2Error"));
      if (path === "job") setView("edit");
      offerDraft();
      renderCvNext();
    }
    if (go) goStep(1);
  }

  function showEmail(email) {
    Object.assign(state, email);
    setToneRadio(state.tone);
    $("#noteInput").value = email.note || "";
    $("#subjectInput").value = state.subject;
    $("#bodyInput").value = state.body;
    $("#restoreBox").hidden = true;
    syncMarksFromLint();
    renderEmail();
  }

  // ── Step 1 · CV ───────────────────────────────────────────────────────────

  function setFileState(kind, text) {
    const sub = $("#fileSub");
    sub.className = "file-sub" + (kind ? ` is-${kind}` : "");
    sub.replaceChildren();
    if (kind === "ok") sub.append(icon("pass"));
    if (kind === "bad") sub.append(icon("warn"));
    if (kind === "busy") sub.append(el("span", { class: "spinner", "aria-hidden": "true" }));
    sub.append(text);
  }

  async function acceptFile(file) {
    hideAlert($("#s1Error"));
    if (!file || state.readingJob || state.writing) return;
    const isPdf = file.type === "application/pdf" || /\.pdf$/i.test(file.name);
    if (!isPdf) {
      showAlert($("#s1Error"), "That isn't a PDF. Export your CV as a PDF and try again.");
      return;
    }
    if (file.size > MAX_CV_BYTES) {
      showAlert($("#s1Error"), `That file is ${formatBytes(file.size)}. The limit is 5 MB; export it again with smaller images.`);
      return;
    }
    if (!requireConsent(`Tick the box above and we'll read ${file.name}.`, () => acceptFile(file))) return;
    state.cvFile = file;
    $("#drop").hidden = true;
    $("#fileBox").hidden = false;
    $("#fileName").textContent = file.name;
    setFileState("busy", `${formatBytes(file.size)} · Reading your CV…`);
    $("#parsedBox").hidden = true;
    state.readingCv = true;
    renderCvNext();
    renderStepper();
    $("#replaceBtn").disabled = true;

    const form = new FormData();
    form.append("cv_file", file, file.name);
    form.append("consent", hasConsent() ? "true" : "false");
    try {
      const data = await api("/api/cv/parse", { method: "POST", body: form });
      // Re-attaching the same person's CV (e.g. after resuming a saved draft)
      // keeps the email; a different CV starts a new one.
      const written = state.body || emails.many.body || emails.job.body;
      const samePerson = Boolean(written && state.parsed && data.parsed &&
        state.parsed.full_name && state.parsed.full_name === data.parsed.full_name);
      if (!samePerson) {
        state.parsed = data.parsed;
        state.goal = data.goal || "internship";
        for (const path of Object.keys(emails)) emails[path] = { ...blankEmail(), tone: emails[path].tone };
        // The closest skills were picked from the old CV, so the job is read again.
        state.job = null;
        state.match = null;
        showEmail({ ...blankEmail(), tone: state.tone, note: $("#noteInput").value });
      } else if (forJob() || !state.body) {
        // For a job, a new file usually means an improved CV: use what it says.
        state.parsed = data.parsed;
        state.cvChanged = true;
      }
      fillDetails();
      $("#parsedBox").hidden = false;
      setFileState("ok", `${formatBytes(file.size)} · Read`);
      $("#resumeBox").hidden = true;
      announce(forJob() ? "CV read. Now paste the job post." : "CV read. Check the details, then write your email.");
    } catch (err) {
      state.cvFile = null;
      setFileState("bad", "Couldn't read this file");
      showAlert($("#s1Error"), err.message);
    } finally {
      $("#replaceBtn").disabled = false;
      state.readingCv = false;
      renderCvNext();
      renderStepper();
    }
  }

  function renderCvNext() {
    const ready = state.parsed && !state.readingCv && !state.readingJob;
    $("#toStep2").disabled = !ready || (forJob() && !$("#jobText").value.trim());
  }

  async function useSample() {
    if (state.writing || state.readingJob || state.readingCv) return;
    if (!state.path) choosePath("many", { go: false });
    goStep(1, { focus: false });
    hideAlert($("#s1Error"));
    try {
      const res = await fetch("/api/sandbox/sample-cv");
      if (!res.ok) throw new Error();
      const blob = await res.blob();
      await acceptFile(new File([blob], "Cristiano_Ronaldo_sample_CV.pdf", { type: "application/pdf" }));
    } catch {
      showAlert($("#s1Error"), "The sample CV didn't load. Refresh the page and try again.");
    }
  }

  function fillDetails() {
    const p = state.parsed || {};
    for (const input of $$("#detailsForm [data-field]")) {
      const value = p[input.dataset.field];
      const kind = input.dataset.kind;
      if (kind === "first") input.value = (value && value[0]) || "";
      else if (kind === "comma") input.value = (value || []).join(", ");
      else if (kind === "lines") input.value = (value || []).join("\n");
      else input.value = value || "";
    }
    renderParsedSummary();
    for (const ta of $$("#detailsForm textarea")) fitTextarea(ta);
  }

  function fitTextarea(ta) {
    ta.style.height = "auto";
    ta.style.height = `${ta.scrollHeight + 2}px`;
  }

  function readDetail(input) {
    const p = state.parsed;
    if (!p) return;
    const field = input.dataset.field;
    const kind = input.dataset.kind;
    const raw = input.value;
    if (kind === "first") {
      const rest = (p.target_roles || []).slice(1);
      p.target_roles = raw.trim() ? [raw.trim(), ...rest] : rest;
    } else if (kind === "comma") {
      p.skills = raw.split(/[,\n]/).map((s) => s.trim()).filter(Boolean);
    } else if (kind === "lines") {
      p[field] = raw.split("\n").map((s) => s.trim()).filter(Boolean);
    } else {
      p[field] = raw.trim();
    }
    state.cvChanged = true;
    renderParsedSummary();
    saveDraft();
  }

  function renderParsedSummary() {
    const p = state.parsed || {};
    $("#sumName").textContent = p.full_name || "Name not found";
    const bits = [];
    const level = { student: "Student", graduate: "Graduate", experienced: "Experienced" }[p.level];
    if (level) bits.push(level);
    bits.push(plural((p.skills || []).length, "skill"));
    bits.push(plural((p.projects || []).length, "project"));
    if ((p.experience || []).length) bits.push(plural(p.experience.length, "work entry", "work entries"));
    if (!p.email) bits.push("no email found");
    $("#sumFacts").textContent = bits.join(" · ");
    if (!p.full_name || !(p.skills || []).length) $("#detailsBox").open = true;
  }

  // ── The pasted job ────────────────────────────────────────────────────────

  /** Reads the post unless it was already read. False means stay on step 1. */
  async function ensureJob() {
    const text = $("#jobText").value.trim();
    hideAlert($("#jobError"));
    if (state.job && text === state.jobText) return true;
    if (!requireConsent("Tick the box above and we'll read the job.", continueFromCv)) return false;
    state.readingJob = true;
    setBusy($("#toStep2"), true, "Reading the job…");
    $("#jobText").readOnly = true;
    renderStepper();
    try {
      const data = await postJSON("/api/job/read", { parsed: state.parsed, job_text: text, consent: hasConsent() });
      showEmail({ ...blankEmail(), tone: state.tone, note: $("#noteInput").value });
      state.job = data.job;
      state.match = data.match;
      state.jobText = text;
      state.cvChanged = false;
      renderJob();
      return true;
    } catch (err) {
      showAlert($("#jobError"), err.message);
      return false;
    } finally {
      state.readingJob = false;
      setBusy($("#toStep2"), false);
      $("#jobText").readOnly = false;
      renderCvNext();
      renderStepper();
    }
  }

  async function continueFromCv() {
    if (forJob() && !(await ensureJob())) return;
    $("#goalSel").value = state.goal;
    setToneRadio(state.tone);
    goStep(2);
    if (!state.body) writeEmail();
    else if (forJob() && state.cvChanged) writeEmail({ keepPrevious: true, reason: "Rewritten with your updated CV details." });
    else { renderEmail(); scheduleLint(0); }
  }

  function startNewJob() {
    if (state.writing) return;
    state.job = null;
    state.match = null;
    state.jobText = "";
    $("#jobText").value = "";
    showEmail({ ...blankEmail(), tone: state.tone });
    try { localStorage.removeItem(DRAFT_KEYS.job); } catch { /* ignore */ }
    renderJob();
    renderCvNext();
    goStep(1, { focus: false });
    $("#jobText").focus();
  }

  function renderJob() {
    const job = state.job || {};
    $("#jobCompany").value = job.company || "";
    $("#jobTitle").value = job.title || "";
    $("#jobNamesHint").hidden = true;
    renderMatch();
  }

  const MATCH_STATUS = {
    in_cv: { cls: "is-pass", icon: "pass", text: (e) => (e ? `In your CV: ${e}` : "In your CV") },
    close: { cls: "is-warn", icon: "warn", text: (e) => `Not in your CV. Closest: ${e}` },
    missing: { cls: "is-missing", icon: "skip", text: () => "Not in your CV" },
  };

  function renderMatch() {
    const match = state.match;
    const items = (match && match.items) || [];
    $("#matchPanel").hidden = !items.length;
    if (!items.length) return;
    const { in_cv: found, close, missing } = match.counts;
    const scored = match.score != null;
    $("#matchScore").hidden = !scored;
    $("#matchScore").textContent = scored ? `${match.score}% match` : "";
    $("#matchCounts").textContent = [
      `${found} in your CV`, close ? `${close} close` : "", missing ? `${missing} missing` : "",
    ].filter(Boolean).join(" · ");
    $("#matchNote").hidden = !scored || match.score >= 40;
    $("#matchTip").hidden = !(close + missing);
    $("#matchList").replaceChildren(...items.map((item) => {
      const status = MATCH_STATUS[item.status];
      return el("li", {}, el("div", { class: `check ${status.cls}` }, icon(status.icon),
        el("span", {},
          el("span", { class: "lbl", text: item.name }),
          item.must_have ? null : el("span", { class: "opt", text: " (a plus)" }),
          el("span", { class: "sub", text: status.text(item.evidence), title: item.evidence || null }))));
    }));
  }

  function onJobNameInput() {
    if (!state.job) return;
    state.job.company = $("#jobCompany").value.trim();
    state.job.title = $("#jobTitle").value.trim();
    $("#jobNamesHint").hidden = false;
    scheduleLint();
    saveDraftSoon();
  }

  async function copyFrom(input, button, what) {
    let copied = false;
    try {
      await navigator.clipboard.writeText(input.value);
      copied = true;
    } catch {
      input.focus();
      input.select();
      try { copied = document.execCommand("copy"); } catch { copied = false; }
    }
    if (!copied) {
      $("#copyNote").textContent = `Your browser blocked copying. The ${what} is selected: press Ctrl+C to copy it.`;
      return;
    }
    const label = button.dataset.copy || (button.dataset.copy = button.innerHTML);
    button.style.minWidth = `${button.offsetWidth}px`;
    button.replaceChildren(icon("check"), "Copied");
    announce(`The ${what} is copied.`);
    window.clearTimeout(button.copyTimer);
    button.copyTimer = window.setTimeout(() => {
      button.innerHTML = label; // our own markup, saved above
      button.style.minWidth = "";
    }, 1800);
  }

  // ── Step 2 · Email ────────────────────────────────────────────────────────

  async function writeEmail({ keepPrevious = false, reason = "" } = {}) {
    if (!state.parsed || state.writing) return;
    if (!requireConsent("Tick the box above and we'll write your email.", () => { goStep(2); writeEmail({ keepPrevious, reason }); })) return;
    if (keepPrevious && state.body) {
      state.previous = { subject: state.subject, body: state.body, tone: state.tone, facts: state.facts, source: state.source, lint: state.lint };
    }
    state.writing = true;
    renderWriting();
    hideAlert($("#s2Error"));
    try {
      const data = await postJSON("/api/ai/email", {
        parsed: state.parsed,
        tone: state.tone,
        goal: state.goal,
        note: $("#noteInput").value.trim(),
        job: forJob() ? state.job : null,
        consent: hasConsent(),
      });
      if (forJob()) {
        state.match = data.match || state.match;
        state.cvChanged = false;
        renderJob();
      }
      state.subject = data.subject || "";
      state.body = data.body || "";
      state.facts = data.facts || [];
      state.source = data.source || "";
      state.lint = data.lint || null;
      syncMarksFromLint();
      $("#subjectInput").value = state.subject;
      $("#bodyInput").value = state.body;
      if (keepPrevious && state.previous) {
        $("#restoreText").textContent = reason || `Rewritten in a ${TONE_NAMES[state.tone]} tone.`;
        $("#restoreBox").hidden = false;
      } else {
        $("#restoreBox").hidden = true;
      }
      saveDraft();
      announce("Email written. " + verdictText().label);
    } catch (err) {
      if (keepPrevious && state.previous) {
        state.tone = state.previous.tone;
        setToneRadio(state.tone);
        state.previous = null;
      }
      showAlert($("#s2Error"), err.message);
    } finally {
      state.writing = false;
      renderWriting();
      renderEmail();
    }
  }

  function renderWriting() {
    const writing = state.writing;
    $("#composer").classList.toggle("is-writing", writing);
    for (const input of $$("#toneSeg input")) input.disabled = writing;
    $("#goalSel").disabled = writing;
    const btn = $("#rewriteBtn");
    btn.disabled = writing;
    btn.replaceChildren(writing ? el("span", { class: "spinner", "aria-hidden": "true" }) : icon("refresh"), writing ? "Writing…" : "Rewrite");
    if (writing && !state.body) {
      $("#caretHint").replaceChildren(el("span", { text: forJob() ? "Writing your email for this job…" : "Writing one email from your CV…" }));
    }
    renderNextState();
    renderStepper();
  }

  function setToneRadio(tone) {
    for (const input of $$("#toneSeg input")) input.checked = input.value === tone;
  }

  function restorePrevious() {
    const prev = state.previous;
    if (!prev) return;
    state.previous = { subject: state.subject, body: state.body, tone: state.tone, facts: state.facts, source: state.source, lint: state.lint };
    Object.assign(state, { subject: prev.subject, body: prev.body, tone: prev.tone, facts: prev.facts, source: prev.source, lint: prev.lint });
    setToneRadio(state.tone);
    $("#subjectInput").value = state.subject;
    $("#bodyInput").value = state.body;
    syncMarksFromLint();
    $("#restoreText").textContent = "Previous version restored.";
    $("#restoreBtn").textContent = "Switch back to the rewrite";
    renderEmail();
    scheduleLint(0);
    saveDraft();
  }

  // Marks: flagged spans from the checker, kept aligned while the user types.
  function syncMarksFromLint() {
    const issues = (state.lint && state.lint.issues) || [];
    state.marks = issues
      .map((issue, idx) => ({ ...issue, idx }))
      .filter((issue) => issue.start >= 0 && issue.end > issue.start && issue.excerpt);
  }

  function realignMarks() {
    const text = state.body;
    const subject = state.subject;
    state.marks = state.marks.filter((mark) => {
      const source = mark.field === "subject" ? subject : text;
      if (source.slice(mark.start, mark.end) === mark.excerpt) return true;
      let best = -1;
      let from = 0;
      while (true) {
        const found = source.indexOf(mark.excerpt, from);
        if (found === -1) break;
        if (best === -1 || Math.abs(found - mark.start) < Math.abs(best - mark.start)) best = found;
        from = found + 1;
      }
      if (best === -1) return false;
      mark.start = best;
      mark.end = best + mark.excerpt.length;
      return true;
    });
  }

  function severityClass(sev) {
    return sev === "block" ? "bad" : "warn";
  }

  function renderHighlights() {
    const text = state.body;
    const ranges = [];
    for (const mark of state.marks) {
      if (mark.field !== "body") continue;
      ranges.push({ s: mark.start, e: mark.end, cls: `m-${mark.severity}`, rank: mark.severity === "warn" ? 2 : 1, idx: mark.idx });
    }
    let at = text.indexOf(PLACEHOLDER);
    while (at !== -1) {
      ranges.push({ s: at, e: at + PLACEHOLDER.length, cls: "m-company", rank: 3 });
      at = text.indexOf(PLACEHOLDER, at + PLACEHOLDER.length);
    }
    ranges.sort((a, b) => a.s - b.s || a.rank - b.rank);
    const frag = document.createDocumentFragment();
    let cursor = 0;
    for (const r of ranges) {
      if (r.s < cursor) continue;
      if (r.s > cursor) frag.append(text.slice(cursor, r.s));
      const mark = el("mark", { class: r.cls }, text.slice(r.s, r.e));
      if (r.idx != null) mark.dataset.idx = String(r.idx);
      frag.append(mark);
      cursor = r.e;
    }
    frag.append(text.slice(cursor) + "\n");
    $("#hl").replaceChildren(frag);
    highlightCaret();
  }

  function autoresize() {
    const ta = $("#bodyInput");
    ta.style.height = "auto";
    ta.style.height = `${Math.max(ta.scrollHeight, 300)}px`;
  }

  function currentIssueAt(pos) {
    return state.marks.find((m) => m.field === "body" && pos >= m.start && pos <= m.end && m.end > m.start);
  }

  function highlightCaret() {
    const ta = $("#bodyInput");
    const hint = $("#caretHint");
    const active = document.activeElement === ta ? currentIssueAt(ta.selectionStart) : null;
    for (const node of $$("#hl mark.is-active")) node.classList.remove("is-active");
    if (active) {
      const node = $(`#hl mark[data-idx="${active.idx}"]`);
      if (node) node.classList.add("is-active");
      hint.className = `caret-hint is-${severityClass(active.severity)}`;
      hint.replaceChildren(icon(active.severity === "warn" ? "warn" : "fail"), el("span", { text: active.message }));
      return;
    }
    hint.className = "caret-hint";
    if (state.writing && !state.body) return;
    if (forJob()) {
      hint.replaceChildren(el("span", { text: "Click a highlighted phrase to see why." }));
      return;
    }
    hint.replaceChildren(
      el("span", {}, "Click a highlighted phrase to see why. ",
        el("code", { class: "token", text: PLACEHOLDER }), " becomes each company's name."),
    );
  }

  function renderMeter() {
    const limit = (state.lint && state.lint.word_limit) || state.config.word_limit || 170;
    const words = countWords(state.body);
    const meter = $("#meter");
    const pct = Math.min(words / limit, 1) * 100;
    $("i", meter).style.width = `${pct}%`;
    meter.classList.toggle("is-bad", words > limit);
    meter.classList.toggle("is-warn", words <= limit && words < 45);
    meter.setAttribute("aria-valuemax", String(limit));
    meter.setAttribute("aria-valuenow", String(words));
    const over = words - limit;
    $("#wordCount").textContent = over > 0 ? `${words} / ${limit} words · ${over} over` : `${words} / ${limit} words`;
  }

  function verdictText() {
    const lint = state.lint;
    if (!lint) return { cls: "", label: "Not checked yet" };
    const blocks = lint.issues.filter((i) => i.severity === "block").length;
    const errors = lint.issues.filter((i) => i.severity === "error").length;
    const warns = lint.issues.filter((i) => i.severity === "warn").length;
    if (blocks) return { cls: "is-bad", label: `${blocks} must fix` };
    if (errors) return { cls: "is-warn", label: `${errors} to fix` };
    if (warns) return { cls: "is-warn", label: plural(warns, "suggestion") };
    return { cls: "is-ok", label: "Ready to send" };
  }

  function renderChecks() {
    const lint = state.lint;
    const verdict = verdictText();
    const badge = $("#verdict");
    badge.className = `verdict ${verdict.cls}`;
    badge.textContent = verdict.label;
    const list = $("#checksList");
    list.replaceChildren();
    if (!lint) {
      $("#scoreLine").textContent = "";
      return;
    }
    const count = (sev) => lint.issues.filter((i) => i.severity === sev).length;
    const parts = [];
    if (count("block")) parts.push(`${count("block")} must fix`);
    if (count("error")) parts.push(`${count("error")} to fix`);
    if (count("warn")) parts.push(plural(count("warn"), "suggestion"));
    $("#scoreLine").textContent = parts.length ? parts.join(" · ") : `Score ${lint.score} / 100`;
    for (const check of lint.checks) {
      const issues = lint.issues
        .map((issue, idx) => ({ ...issue, idx }))
        .filter((issue) => issue.group === check.group);
      // Red is reserved for what blocks sending; fixes and suggestions are amber.
      const status = check.status === "pass" ? "pass"
        : issues.some((i) => i.severity === "block") ? "fail"
        : issues.some((i) => i.severity === "error") ? "error" : "warn";
      const iconName = status === "pass" ? "pass" : status === "warn" ? "warn" : "fail";
      const label = check.group === "length" ? `Length: ${check.label}` : check.label;
      const li = el("li", {},
        el("div", { class: `check is-${status}` }, icon(iconName), el("span", { class: "lbl", text: label })));
      if (issues.length && status !== "pass") {
        const box = el("div", { class: "issues" });
        for (const issue of issues) {
          const jumpable = issue.start >= 0 && issue.excerpt;
          const sev = issue.severity === "block" ? "MUST FIX" : issue.severity === "error" ? "FIX" : "CONSIDER";
          const showExcerpt = Boolean(issue.excerpt) && !issue.message.includes(issue.excerpt);
          const content = [
            el("span", { class: `sev is-${severityClass(issue.severity)}`, text: sev }),
            showExcerpt ? el("q", { text: issue.excerpt }) : null,
            showExcerpt ? " " : null,
            issue.message,
          ];
          box.append(jumpable
            ? el("button", { class: "issue", type: "button", onclick: () => jumpTo(issue), title: "Show it in the email" }, ...content)
            : el("div", { class: "issue" }, ...content));
        }
        li.append(box);
      }
      list.append(li);
    }
  }

  function jumpTo(issue) {
    const mark = state.marks.find((m) => m.idx === issue.idx) || issue;
    if (mark.field === "subject") {
      const input = $("#subjectInput");
      input.focus();
      input.setSelectionRange(mark.start, mark.end);
      return;
    }
    setView("edit");
    const ta = $("#bodyInput");
    ta.focus({ preventScroll: true });
    ta.setSelectionRange(mark.start, mark.end);
    const node = $(`#hl mark[data-idx="${mark.idx}"]`);
    if (node) node.scrollIntoView({ block: "center", behavior: "smooth" });
    highlightCaret();
  }

  function renderFacts() {
    const list = $("#factsList");
    list.replaceChildren();
    const facts = state.facts || [];
    $("#factsPanel").hidden = !facts.length;
    const skills = facts.filter((f) => f.kind === "skill");
    const rest = facts.filter((f) => f.kind !== "skill");
    const row = (what, src) => el("li", {},
      el("span", { class: "what", text: what }),
      el("span", { class: "src" }, icon("file"), src));
    if (skills.length) {
      list.append(row(skills.map((f) => f.text).join(", "), skills[0].evidence || "Skills section of your CV"));
    }
    for (const fact of rest) list.append(row(fact.text, fact.evidence || "Your CV"));
  }

  function renderNextState() {
    const btn = $("#toStep3");
    const hint = $("#nextHint");
    const blocking = state.lint ? state.lint.issues.filter((i) => i.severity === "block") : [];
    btn.disabled = !state.body || state.writing || blocking.length > 0;
    $("#copyBody").disabled = $("#copySubject").disabled = btn.disabled;
    $("#newJobBtn").disabled = state.writing;
    $("#copyNote").textContent = !blocking.length ? "Attach your CV before you send it."
      : blocking.length === 1 && blocking[0].excerpt ? `Remove \u201c${blocking[0].excerpt}\u201d before you copy it.`
      : `Fix ${plural(blocking.length, "problem")} marked MUST FIX before you copy it.`;
    if (!blocking.length) hint.textContent = "";
    else if (blocking.length === 1 && blocking[0].excerpt) hint.textContent = `Remove \u201c${blocking[0].excerpt}\u201d to continue`;
    else hint.textContent = `Fix ${plural(blocking.length, "blocking problem")} to continue`;
  }

  function renderEmail() {
    $("#fallbackNote").hidden = state.source !== "fallback";
    autoresize();
    renderHighlights();
    renderMeter();
    renderChecks();
    renderFacts();
    renderMatch();
    renderNextState();
    renderPreview();
    renderStepper();
  }

  // Live checking: debounced, the previous request aborted.
  let lintTimer = 0;
  let lintAbort = null;
  function scheduleLint(delay = 320) {
    window.clearTimeout(lintTimer);
    lintTimer = window.setTimeout(runLint, delay);
  }

  async function runLint() {
    if (lintAbort) lintAbort.abort();
    lintAbort = new AbortController();
    const { subject, body, path } = state;
    try {
      const data = await postJSON("/api/email/lint", { subject, body, parsed: state.parsed, job: forJob() ? state.job : null }, { signal: lintAbort.signal });
      if (path !== state.path || subject !== state.subject || body !== state.body) return; // stale
      state.lint = data;
      syncMarksFromLint();
      hideAlert($("#s2Error"));
      renderHighlights();
      renderChecks();
      renderNextState();
      renderStepper();
    } catch (err) {
      if (err.name === "AbortError") return;
      if (err.status === 429) {
        scheduleLint(8000);
        return;
      }
      showAlert($("#s2Error"), `Checks paused: ${err.message}`, "warn");
    }
  }

  function onBodyInput() {
    state.body = $("#bodyInput").value;
    realignMarks();
    autoresize();
    renderHighlights();
    renderMeter();
    scheduleLint();
    saveDraftSoon();
  }

  function onSubjectInput() {
    state.subject = $("#subjectInput").value;
    realignMarks();
    scheduleLint();
    saveDraftSoon();
  }

  // Preview: the email exactly as one company receives it.
  function previewCompanies() {
    const chosen = allCompanies().filter((c) => state.selected.has(c.id));
    return chosen.length ? chosen : allCompanies().slice(0, 25);
  }

  function renderPreview() {
    if ($("#previewPane").hidden) return;
    const select = $("#pvCompany");
    const list = previewCompanies();
    const keep = select.value;
    select.replaceChildren(...list.map((c) => el("option", { value: String(c.id), text: `${c.name} · ${c.email}` })));
    if (list.some((c) => String(c.id) === keep)) select.value = keep;
    const company = list.find((c) => String(c.id) === select.value) || list[0] || { name: "Example Company", email: "careers@example.com" };
    const name = (state.parsed && state.parsed.full_name) || "You";
    const from = state.oauth.connected ? state.oauth.email : (state.parsed && state.parsed.email) || "your Gmail address";
    $("#pvFrom").textContent = `${name} <${from}>`;
    $("#pvSubject").textContent = state.subject.split(PLACEHOLDER).join(company.name);
    const body = $("#pvBody");
    body.replaceChildren();
    const parts = state.body.split(PLACEHOLDER);
    parts.forEach((part, i) => {
      body.append(part);
      if (i < parts.length - 1) body.append(el("span", { class: "co", text: company.name }));
    });
    $("#pvAttach").textContent = attachmentName();
    $("#pvAttachSize").textContent = state.cvFile ? formatBytes(state.cvFile.size) : "";
  }

  function setView(view) {
    for (const input of $$('input[name="view"]')) input.checked = input.value === view;
    $("#editPane").hidden = view !== "edit";
    $("#previewPane").hidden = view !== "preview";
    if (view === "preview") renderPreview();
    else autoresize();
  }

  // ── Draft persistence ─────────────────────────────────────────────────────

  let saveTimer = 0;
  function saveDraftSoon() {
    window.clearTimeout(saveTimer);
    saveTimer = window.setTimeout(saveDraft, 500);
  }

  function saveDraft() {
    if (!state.parsed || !state.path || (forJob() && !state.body)) return;
    try {
      localStorage.setItem(DRAFT_KEYS[state.path], JSON.stringify({
        ...(forJob() ? { job: state.job, jobText: state.jobText, match: state.match } : {}),
        v: 2, savedAt: Date.now(),
        parsed: state.parsed, goal: state.goal, tone: state.tone,
        subject: state.subject, body: state.body, facts: state.facts, source: state.source,
      }));
    } catch { /* storage full or disabled: the draft simply isn't kept */ }
  }

  function loadDraft() {
    try {
      const draft = JSON.parse(localStorage.getItem(DRAFT_KEYS[state.path]) || "null");
      if (draft && draft.v === 2 && draft.parsed && draft.body && (!forJob() || draft.job)) return draft;
    } catch { /* ignore */ }
    return null;
  }

  function relativeTime(ms) {
    const minutes = Math.round((Date.now() - ms) / 60000);
    if (minutes < 1) return "just now";
    if (minutes < 60) return `${plural(minutes, "minute")} ago`;
    const hours = Math.round(minutes / 60);
    if (hours < 24) return `${plural(hours, "hour")} ago`;
    return `${plural(Math.round(hours / 24), "day")} ago`;
  }

  // The saved draft on offer for the current path, if there is one.
  let offered = null;

  function offerDraft() {
    const draft = state.body ? null : loadDraft();
    offered = draft;
    $("#resumeBox").hidden = !draft;
    if (!draft) return null;
    if (forJob()) {
      const what = [draft.job.title, draft.job.company].filter(Boolean).join(" at ") || "a job";
      $("#resumeText").textContent = `You have a saved email for ${what} from ${relativeTime(draft.savedAt)}.`;
      return draft;
    }
    const who = draft.parsed.full_name ? ` for ${draft.parsed.full_name}` : "";
    $("#resumeText").textContent = `You have a saved email${who} from ${relativeTime(draft.savedAt)}. Your CV file isn't saved, so you'll attach it again before sending.`;
    return draft;
  }

  function resumeDraft(draft, step = 2) {
    Object.assign(state, {
      parsed: draft.parsed, goal: draft.goal || "internship", tone: draft.tone || "concise",
      subject: draft.subject || "", body: draft.body || "", facts: draft.facts || [], source: draft.source || "",
      lint: null, previous: null,
    });
    if (forJob()) {
      Object.assign(state, { job: draft.job, jobText: draft.jobText || "", match: draft.match || null, cvChanged: false });
      $("#jobText").value = state.jobText;
      renderJob();
    }
    fillDetails();
    $("#parsedBox").hidden = false;
    $("#resumeBox").hidden = true;
    renderCvNext();
    setToneRadio(state.tone);
    $("#goalSel").value = state.goal;
    $("#subjectInput").value = state.subject;
    $("#bodyInput").value = state.body;
    state.marks = [];
    goStep(2, { focus: step === 2 });
    renderEmail();
    runLint().then(() => { if (step === 3 && canReach(3)) goStep(3); });
  }

  // ── Step 3 · Companies + delivery ─────────────────────────────────────────

  function allCompanies() {
    return state.companies.concat(state.custom);
  }

  function filteredCompanies() {
    const q = $("#coSearch").value.trim().toLowerCase();
    const city = $("#coCity").value;
    return allCompanies().filter((c) => {
      if (city && (c.city || "") !== city) return false;
      if (!q) return true;
      return `${c.name} ${c.city || ""} ${c.email}`.toLowerCase().includes(q);
    });
  }

  function renderCompanies() {
    const list = $("#coList");
    const rows = filteredCompanies();
    list.replaceChildren();
    if (!rows.length) {
      list.append(el("div", { class: "co-empty", text: allCompanies().length ? "No company matches that search." : "No companies loaded yet." }));
    }
    for (const c of rows) {
      const id = `co-${c.id}`;
      list.append(el("label", { class: "co-row", for: id },
        el("input", {
          type: "checkbox", id, checked: state.selected.has(c.id),
          onchange: (e) => { toggleCompany(c.id, e.target.checked); },
        }),
        el("span", { style: "min-width:0" },
          el("span", { class: "nm", style: "display:block" }, c.name, c.custom ? el("span", { class: "tag", text: "Your list" }) : null),
          el("span", { class: "em", style: "display:block", text: c.email })),
        el("span", { class: "city", text: c.city || "" }),
      ));
    }
    renderCompanyCount();
  }

  function toggleCompany(id, on) {
    if (on) state.selected.add(id); else state.selected.delete(id);
    renderCompanyCount();
    renderSendSummary();
  }

  function renderCompanyCount() {
    const visible = filteredCompanies();
    const n = state.selected.size;
    $("#coCount").textContent = `${n} of ${allCompanies().length} selected`;
    const allVisibleSelected = visible.length && visible.every((c) => state.selected.has(c.id));
    $("#coAll").textContent = $("#coSearch").value || $("#coCity").value
      ? `Select these ${visible.length}` : `Select all ${visible.length}`;
    $("#coAll").disabled = !visible.length || Boolean(allVisibleSelected);
    $("#coNone").disabled = !n;
  }

  function populateCities() {
    const select = $("#coCity");
    const keep = select.value;
    const cities = [...new Set(allCompanies().map((c) => c.city).filter(Boolean))].sort();
    select.replaceChildren(el("option", { value: "", text: "All cities" }), ...cities.map((c) => el("option", { value: c, text: c })));
    if (cities.includes(keep)) select.value = keep;
    select.hidden = cities.length < 2;
  }

  async function uploadCompanies(file) {
    const msg = $("#coUploadMsg");
    msg.className = "";
    msg.textContent = "Reading the file…";
    const form = new FormData();
    form.append("file", file, file.name);
    try {
      const data = await api("/api/companies/upload", { method: "POST", body: form });
      const known = new Set(state.companies.map((c) => c.email.toLowerCase()));
      for (const c of state.custom) state.selected.delete(c.id);
      state.custom = (data.companies || [])
        .filter((c) => !known.has(String(c.email).toLowerCase()))
        .map((c) => ({ ...c, custom: true }));
      for (const c of state.custom) state.selected.add(c.id);
      const s = data.stats || {};
      const skipped = (s.invalid || 0) + (s.duplicates || 0) + (s.skipped_suppressed || 0);
      msg.textContent = `Added ${plural(state.custom.length, "company", "companies")} and selected them.` +
        (skipped ? ` Skipped ${skipped} (${[s.invalid ? `${s.invalid} invalid` : "", s.duplicates ? `${s.duplicates} duplicate` : "", s.skipped_suppressed ? `${s.skipped_suppressed} opted out` : ""].filter(Boolean).join(", ")}).` : "");
      populateCities();
      renderCompanies();
      renderSendSummary();
    } catch (err) {
      msg.style.color = "var(--bad)";
      msg.textContent = err.message;
    }
  }

  function prefillSend() {
    const name = $("#senderName");
    if (!name.value && state.parsed) name.value = state.parsed.full_name || "";
    const pw = $("#pwEmail");
    if (!pw.value && state.parsed && /@gmail\.com$/i.test(state.parsed.email || "")) pw.value = state.parsed.email;
  }

  function oauthReady() {
    return Boolean(state.oauth.enabled && state.oauth.configured);
  }

  // App Passwords are off unless the server turns them on.
  function appPasswordAllowed() {
    return Boolean(state.config.smtp_app_password_enabled);
  }

  function canSendLive() {
    return oauthReady() || appPasswordAllowed();
  }

  function renderMode() {
    const liveInput = $('input[name="mode"][value="live"]');
    liveInput.disabled = !canSendLive();
    if (liveInput.disabled && liveInput.checked) $('input[name="mode"][value="sandbox"]').checked = true;
    state.mode = ($('input[name="mode"]:checked') || {}).value || "sandbox";
    const live = state.mode === "live";
    $("#liveExtra").hidden = !live;
    const ready = oauthReady();
    $("#oauthArea").hidden = !ready;
    $("#oauthOn").hidden = !state.oauth.connected;
    $("#oauthOff").hidden = state.oauth.connected;
    $("#oauthEmail").textContent = state.oauth.email || "";
    const pwBox = $("#appPwBox");
    pwBox.hidden = !appPasswordAllowed();
    if (!ready) {
      pwBox.open = true;
      $("#appPwSummary").textContent = "Gmail App Password";
    } else {
      $("#appPwSummary").textContent = "Use an App Password instead";
    }
    renderGmailPill();
    renderSendSummary();
  }

  function renderGmailPill() {
    const pill = $("#gmailPill");
    const on = state.oauth.connected;
    pill.classList.toggle("is-on", on);
    $("#gmailPillText").textContent = on ? state.oauth.email : "Gmail not connected";
    pill.title = on ? `Sending as ${state.oauth.email}` : "Connect Gmail in step 3";
  }

  function usingAppPassword() {
    return state.mode === "live" && appPasswordAllowed() && (!oauthReady() || ($("#appPwBox").open && $("#pwPass").value.trim()));
  }

  function liveSenderReady() {
    if (usingAppPassword()) {
      return /.+@.+\..+/.test($("#pwEmail").value.trim()) && $("#pwPass").value.replace(/\s/g, "").length >= 16;
    }
    return state.oauth.connected;
  }

  function renderSendSummary() {
    const n = state.selected.size;
    const live = state.mode === "live";
    $("#sumRecipients").textContent = n ? plural(n, "company", "companies") : "None yet";
    $("#sumAttach").textContent = attachmentName();
    const { min, max } = state.config.send_delay || { min: 8, max: 15 };
    $("#sumPaceRow").hidden = !live;
    if (live) {
      const minutes = Math.max(1, Math.round((n * (min + max) / 2) / 60));
      $("#sumPace").textContent = `${min}–${max} s apart${n > 1 ? `, about ${plural(minutes, "minute")}` : ""}`;
    }
    const btn = $("#sendBtn");
    let label;
    let disabled = false;
    if (!n) { label = "Choose at least one company"; disabled = true; }
    else if (live && !liveSenderReady()) {
      label = usingAppPassword() ? "Enter your Gmail and App Password" : "Connect Gmail to send";
      disabled = true;
    } else if (live && !state.cvFile) { label = "Attach your CV in step 1"; disabled = true; }
    else label = live ? `Send to ${plural(n, "company", "companies")}` : `Run the demo for ${plural(n, "company", "companies")}`;
    if (!btn.classList.contains("is-busy")) {
      btn.textContent = label;
      btn.disabled = disabled;
    }
    const undo = state.config.undo_seconds || 0;
    $("#sendHint").textContent = undo ? `You get ${undo} seconds to undo before anything is sent.` : "";
    $("#s3Lede").textContent = undo
      ? `Pick who gets your email. Nothing leaves until the ${undo}-second undo window closes.`
      : "Pick who gets your email.";
  }

  // ── Gmail OAuth ───────────────────────────────────────────────────────────

  async function refreshOAuth() {
    try {
      state.oauth = await api("/api/oauth/google/status");
    } catch { /* keep the last known state */ }
    renderMode();
    renderPreview();
  }

  function connectGmail() {
    if (!$("#gmailConsent").checked) return;
    const url = "/api/oauth/google/login?popup=1&consent=1";
    const popup = window.open(url, "openjobjo-oauth", "width=520,height=660");
    if (!popup) {
      saveDraft();
      window.location.href = "/api/oauth/google/login?popup=0&consent=1";
    }
  }

  window.addEventListener("message", (event) => {
    if (event.origin !== window.location.origin) return;
    const data = event.data || {};
    if (data.type === "openjobjo:oauth-success") {
      refreshOAuth().then(() => announce(`Gmail connected as ${state.oauth.email}.`));
      hideAlert($("#s3Error"));
    } else if (data.type === "openjobjo:oauth-error") {
      showAlert($("#s3Error"), data.message || "Gmail wasn't connected. Try again.");
    }
  });

  async function disconnectGmail() {
    try {
      await api("/api/oauth/google/disconnect", { method: "POST" });
      $("#gmailConsent").checked = false; // connecting again needs a new yes
      $("#connectBtn").disabled = true;
    } catch (err) {
      showAlert($("#s3Error"), err.message);
    }
    await refreshOAuth();
  }

  // ── Sending ───────────────────────────────────────────────────────────────

  async function startSend() {
    hideAlert($("#s3Error"));
    const btn = $("#sendBtn");
    const live = state.mode === "live";
    const chosen = allCompanies().filter((c) => state.selected.has(c.id));
    if (!chosen.length) return;
    const form = new FormData();
    form.append("subject", state.subject);
    form.append("body", state.body);
    form.append("sender_name", $("#senderName").value.trim());
    form.append("mode", state.mode);
    form.append("company_ids", chosen.filter((c) => c.id > 0).map((c) => c.id).join(","));
    const custom = chosen.filter((c) => c.id < 0).map((c) => ({ name: c.name, email: c.email, city: c.city || "", tech_stack: c.tech_stack || [] }));
    if (custom.length) form.append("custom_companies", JSON.stringify(custom));
    form.append("send_copy", $("#sendCopy").checked ? "true" : "false");
    if (live && usingAppPassword()) {
      form.append("sender_email", $("#pwEmail").value.trim());
      form.append("app_password", $("#pwPass").value);
    } else if (!live) {
      form.append("sender_email", (state.parsed && state.parsed.email) || "");
    }
    if (state.cvFile) form.append("cv_file", state.cvFile, state.cvFile.name);

    setBusy(btn, true, live ? "Checking your Gmail…" : "Starting…");
    try {
      const data = await api("/api/campaigns/start", { method: "POST", body: form });
      $("#pwPass").value = "";
      beginRun(data, chosen);
    } catch (err) {
      showAlert($("#s3Error"), err.status === 401 ? "Connect your Gmail account first, then send." : err.message);
    } finally {
      setBusy(btn, false);
      renderSendSummary();
    }
  }

  function logRow(key, name, email, extra = {}) {
    const row = el("div", { class: "log-row is-pending", dataset: { key } },
      el("span", { class: "mark" }, el("span", { class: "pending" })),
      el("div", { class: "who" },
        el("div", { class: "nm", text: name }),
        email ? el("div", { class: "em", text: email }) : null),
      el("span", { class: "st", text: extra.status || "Waiting" }),
    );
    if (extra.copy) row.classList.add("is-copy");
    return row;
  }

  function setRow(row, status, { time = "", error = "", detail = "" } = {}) {
    row.className = "log-row is-resolved";
    const mark = $(".mark", row);
    const st = $(".st", row);
    const who = $(".who", row);
    for (const extra of $$(".err, .why", who)) extra.remove();
    const map = {
      sent: ["is-sent", "pass", "Sent"],
      failed: ["is-failed", "fail", "Failed"],
      suppressed: ["is-skipped", "skip", "Opted out"],
      skipped: ["is-skipped", "skip", "Skipped"],
      cancelled: ["is-skipped", "skip", "Not sent"],
    };
    const [cls, iconName, label] = map[status] || map.skipped;
    row.classList.add(cls);
    if (row.dataset.key === "copy") row.classList.add("is-copy");
    mark.replaceChildren(icon(iconName));
    st.textContent = time ? `${label} · ${time}` : label;
    if (error && status === "failed") who.append(el("div", { class: "err", text: error }));
    else if (error || detail) who.append(el("div", { class: "why", text: error || detail }));
  }

  function setActive(row, text) {
    if (!row) return;
    row.className = "log-row is-active";
    if (row.dataset.key === "copy") row.classList.add("is-copy");
    $(".mark", row).replaceChildren(el("span", { class: "spinner", style: "width:12px;height:12px;border-width:1.5px" }));
    $(".st", row).textContent = text;
  }

  function beginRun(data, chosen) {
    const live = data.mode === "live";
    const run = {
      id: data.job_id,
      live,
      total: data.total,
      sent: 0, failed: 0, skipped: 0,
      done: 0,
      rows: new Map(),
      order: [],
      active: true,
      status: "queued",
      copy: $("#sendCopy").checked,
      sender: data.sender,
      nextAt: 0,
      ticker: 0,
      source: null,
    };
    state.run = run;
    $("#setupView").hidden = true;
    $("#s3Head").hidden = true;
    $("#runView").hidden = false;
    $("#outbox").hidden = true;
    renderStepper();

    const log = $("#log");
    log.replaceChildren();
    if (run.copy) {
      const row = logRow("copy", "Your copy", data.sender, {});
      run.rows.set("copy", row);
      log.append(row);
    }
    for (const c of chosen) {
      const key = c.email.toLowerCase();
      if (run.rows.has(key)) continue;
      const row = logRow(key, c.name, c.email);
      run.rows.set(key, row);
      run.order.push(key);
      log.append(row);
    }

    const who = plural(data.total, "company", "companies") + (run.copy ? " + your copy" : "");
    $("#runTitle").textContent = live ? `Sending to ${who}` : `Demo run: ${who}`;
    $("#runSub").textContent = live
      ? `From ${data.sender}, with ${data.attachment} attached.${run.copy ? " Your copy goes first." : ""}`
      : `Simulated. Nothing leaves OpenJobJo. ${data.attachment} is attached to each email.`;
    $("#runActions").replaceChildren();
    renderTally();

    const undoSeconds = Number(data.undo_seconds) || 0;
    if (undoSeconds > 0) {
      const box = $("#undoBox");
      box.hidden = false;
      const fill = $("#undoFill");
      fill.style.animation = "none";
      void fill.offsetWidth;
      fill.style.animation = "";
      fill.style.animationDuration = `${undoSeconds}s`;
      run.undoEnds = Date.now() + undoSeconds * 1000;
      const tick = () => {
        const left = Math.max(0, Math.ceil((run.undoEnds - Date.now()) / 1000));
        $("#undoBig").textContent = left > 0 ? `Sending starts in ${left} s` : "Starting…";
        if (left <= 0) {
          window.clearInterval(run.undoTimer);
          setActive(run.rows.get("copy") || nextPendingRow(run), "Sending…");
        }
      };
      tick();
      run.undoTimer = window.setInterval(tick, 250);
      $("#undoBtn").disabled = false;
      $("#undoBtn").focus({ preventScroll: true });
    } else {
      $("#undoBox").hidden = true;
    }
    $("#runTitle").scrollIntoView({ block: "start", behavior: "smooth" });
    announce(undoSeconds ? `Sending starts in ${undoSeconds} seconds. Press Undo to cancel.` : "Sending started.");
    openStream(run);
  }

  function renderTally() {
    const run = state.run;
    if (!run) return;
    const parts = [
      el("span", {}, el("b", { text: `${run.done} / ${run.total}` }), " companies"),
      el("span", {}, el("b", { text: String(run.sent) }), " sent"),
    ];
    if (run.skipped) parts.push(el("span", {}, el("b", { text: String(run.skipped) }), " skipped"));
    if (run.failed) parts.push(el("span", {}, el("b", { text: String(run.failed) }), " failed"));
    if (run.copy) parts.push(el("span", {}, "Your copy ", el("b", { text: run.copyState || "waiting" })));
    if (run.t0 && run.active) parts.push(el("span", {}, el("b", { text: elapsed(run, Date.now()) }), " elapsed"));
    $("#tally").replaceChildren(...parts);
    $("#runProgress").style.width = `${run.total ? (run.done / run.total) * 100 : 0}%`;
  }

  function nextPendingRow(run) {
    for (const key of run.order) {
      const row = run.rows.get(key);
      if (row && (row.classList.contains("is-pending") || row.classList.contains("is-active"))) return row;
    }
    return null;
  }

  function startCountdown(run, seconds) {
    window.clearInterval(run.ticker);
    const row = nextPendingRow(run);
    if (!row || !(seconds > 0)) { if (row) setActive(row, "Sending…"); return; }
    run.nextAt = Date.now() + seconds * 1000;
    const tick = () => {
      const left = Math.max(0, Math.ceil((run.nextAt - Date.now()) / 1000));
      setActive(row, left > 0 ? `Next in ${left} s` : "Sending…");
      if (left <= 0) window.clearInterval(run.ticker);
    };
    tick();
    run.ticker = window.setInterval(tick, 500);
  }

  function elapsed(run, now) {
    const secs = Math.max(0, Math.round((now - run.t0) / 1000));
    return `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
  }

  function leaveUndo(run) {
    if (!run.t0) {
      run.t0 = Date.now();
      run.clock = window.setInterval(renderTally, 1000);
    }
    if ($("#undoBox").hidden) return;
    window.clearInterval(run.undoTimer);
    $("#undoBox").hidden = true;
    $("#runActions").replaceChildren(
      el("button", { class: "btn btn-danger", type: "button", id: "stopBtn", onclick: stopRun }, icon("stop"), "Stop sending"),
    );
  }

  function openStream(run) {
    const source = new EventSource(`/api/campaigns/${encodeURIComponent(run.id)}/stream`);
    run.source = source;

    source.addEventListener("init", (e) => {
      const job = JSON.parse(e.data || "{}");
      if (job.status && job.status !== "queued") leaveUndo(run);
      for (const entry of job.logs || []) applyProgress(run, { ...entry, current: entry.index }, true);
      if (job.status === "running" && !run.copy) startCountdown(run, 0);
    });
    source.addEventListener("copy", (e) => {
      const d = JSON.parse(e.data || "{}");
      leaveUndo(run);
      const row = run.rows.get("copy");
      if (row) {
        setRow(row, d.status === "sent" ? "sent" : "failed", {
          error: d.error,
          detail: d.example_company ? `Addressed to ${d.example_company}, as the first company will see it` : "",
          time: elapsed(run, Date.now()),
        });
      }
      run.copyState = d.status === "sent" ? "sent" : "failed";
      renderTally();
      startCountdown(run, 0);
    });
    source.addEventListener("progress", (e) => {
      leaveUndo(run);
      applyProgress(run, JSON.parse(e.data || "{}"), false);
    });
    source.addEventListener("finished", (e) => {
      finishRun(run, JSON.parse(e.data || "{}"));
    });
    source.onerror = () => {
      // EventSource reconnects by itself; if the job is over, fetch the result.
      if (!run.active) return;
      window.setTimeout(async () => {
        if (!run.active || source.readyState === EventSource.OPEN) return;
        try {
          const job = await api(`/api/campaigns/${encodeURIComponent(run.id)}`);
          if (["completed", "cancelled", "failed"].includes(job.status)) {
            for (const entry of job.logs || []) applyProgress(run, { ...entry, current: entry.index }, true);
            finishRun(run, job);
          }
        } catch { /* keep waiting for the reconnect */ }
      }, 2500);
    };
  }

  function applyProgress(run, d, quiet) {
    const key = String(d.email || "").toLowerCase();
    const row = run.rows.get(key);
    if (!row || !row.classList.contains("is-pending") && !row.classList.contains("is-active")) return;
    // Resolve rows top-down whatever order the server used.
    const firstOpen = nextPendingRow(run);
    if (firstOpen && firstOpen !== row) firstOpen.before(row);
    setRow(row, d.status, { time: quiet || !run.t0 ? (d.time || "") : elapsed(run, Date.now()), error: d.error });
    if (d.status === "sent") run.sent += 1;
    else if (d.status === "failed") run.failed += 1;
    else run.skipped += 1;
    run.done = Math.max(run.done + 1, Number(d.current) || 0);
    if (typeof d.sent === "number") { run.sent = d.sent; run.failed = d.failed; run.skipped = d.skipped; }
    renderTally();
    if (!quiet) {
      if (run.done < run.total) startCountdown(run, Number(d.next_in) || 0);
      if (d.status === "failed") announce(`${d.company}: failed. ${d.error || ""}`);
    }
  }

  async function undoRun() {
    const run = state.run;
    if (!run) return;
    $("#undoBtn").disabled = true;
    try {
      await api(`/api/campaigns/${encodeURIComponent(run.id)}/cancel`, { method: "POST" });
    } catch (err) {
      $("#undoBig").textContent = "Too late to undo: sending has started.";
      return;
    }
    closeRun(run);
    $("#runView").hidden = true;
    $("#s3Head").hidden = false;
    $("#setupView").hidden = false;
    showAlert($("#s3Error"), "Cancelled. Nothing was sent.", "ok");
    renderStepper();
    announce("Cancelled. Nothing was sent.");
    $("#sendBtn").focus({ preventScroll: true });
  }

  async function stopRun() {
    const run = state.run;
    if (!run) return;
    const btn = $("#stopBtn");
    if (btn) setBusy(btn, true, "Stopping…");
    try {
      await api(`/api/campaigns/${encodeURIComponent(run.id)}/cancel`, { method: "POST" });
    } catch { /* it may have just finished */ }
  }

  function closeRun(run) {
    run.active = false;
    if (run.t0 && !run.tEnd) run.tEnd = Date.now();
    window.clearInterval(run.ticker);
    window.clearInterval(run.undoTimer);
    window.clearInterval(run.clock);
    if (run.source) run.source.close();
  }

  function finishRun(run, d) {
    if (!run.active) return;
    closeRun(run);
    $("#undoBox").hidden = true;
    if (typeof d.sent === "number") { run.sent = d.sent; run.failed = d.failed || 0; run.skipped = d.skipped || 0; }
    // Rows the server never reached: opted out before the run, or stopped.
    const status = d.status || "completed";
    for (const key of run.order) {
      const row = run.rows.get(key);
      if (row && (row.classList.contains("is-pending") || row.classList.contains("is-active"))) {
        setRow(row, "cancelled", { detail: status === "cancelled" ? "Stopped before this one" : "Not contacted: this address opted out" });
      }
    }
    const copyRow = run.rows.get("copy");
    if (copyRow && (copyRow.classList.contains("is-pending") || copyRow.classList.contains("is-active"))) {
      setRow(copyRow, "cancelled", { detail: "No copy was sent" });
    }
    run.done = run.sent + run.failed + run.skipped;
    renderTally();

    const title = $("#runTitle");
    if (status === "cancelled") {
      title.textContent = run.sent ? `Stopped after ${plural(run.sent, "email")}` : "Stopped. Nothing was sent";
    } else if (status === "failed") {
      title.textContent = "Sending stopped";
    } else {
      const copy = run.copyState === "sent" ? ", plus your copy" : "";
      title.textContent = run.live
        ? `Done. Sent to ${plural(run.sent, "company", "companies")}${copy}`
        : `Demo done. ${plural(run.sent, "company", "companies")}${copy}`;
    }
    const sub = [];
    if (run.t0) {
      const secs = Math.max(1, Math.round(((run.tEnd || Date.now()) - run.t0) / 1000));
      sub.push(secs < 60 ? `Took ${secs} s` : `Took ${Math.floor(secs / 60)} min ${secs % 60} s`);
    }
    if (run.skipped) sub.push(`${run.skipped} skipped (opted out, or you emailed them in the last few weeks)`);
    if (run.failed) sub.push(`${run.failed} failed`);
    if (d.error && status === "failed") sub.push(d.error);
    if (sub.length < 2) sub.push(run.live ? "Replies will arrive in your Gmail inbox." : "Open the outbox below to read each email.");
    $("#runSub").textContent = sub.join(" · ");

    $("#runActions").replaceChildren(
      el("button", { class: "btn btn-secondary", type: "button", onclick: () => { resetRun(); goStep(2); } }, "Edit the email"),
      el("button", { class: "btn btn-primary", type: "button", onclick: resetRun }, "Send to more companies"),
    );
    renderStepper();
    announce(title.textContent);
    if (!run.live) loadOutbox(run.id);
  }

  function resetRun() {
    if (state.run) {
      // Don't offer the same companies again by default.
      for (const [key, row] of state.run.rows) {
        if (row.classList.contains("is-sent")) {
          const c = allCompanies().find((x) => x.email.toLowerCase() === key);
          if (c && state.run.live) state.selected.delete(c.id);
        }
      }
      closeRun(state.run);
    }
    state.run = null;
    $("#runView").hidden = true;
    $("#s3Head").hidden = false;
    $("#setupView").hidden = false;
    hideAlert($("#s3Error"));
    renderCompanies();
    renderSendSummary();
    renderStepper();
  }

  async function loadOutbox(jobId) {
    try {
      const data = await api(`/api/sandbox/outbox?job_id=${encodeURIComponent(jobId)}`);
      const items = data.items || [];
      const list = $("#outboxList");
      list.replaceChildren();
      for (const item of items) {
        const details = el("details", { class: "outbox-item" },
          el("summary", {},
            el("span", { style: "min-width:0" },
              el("span", { class: "nm", style: "display:block", text: item.subject }),
              el("span", { class: "em", style: "display:block;font-size:12.5px;color:var(--ink-3)", text: `To ${item.company_name} · ${item.recipient_email}` })),
            el("span", { class: "meta num" },
              item.mime_valid
                ? el("span", { style: "color:var(--ok)", text: "Ready to send", title: "Valid MIME message with the CV attached" })
                : el("span", { style: "color:var(--bad)", text: "Would not send", title: item.error_message || "The message structure is invalid" }),
              icon("chev"))),
          el("div", { class: "mail" },
            el("dl", { class: "mail-head" },
              el("dt", { text: "From" }), el("dd", { text: item.sender_email }),
              el("dt", { text: "To" }), el("dd", { text: item.recipient_email }),
              el("dt", { text: "Subject" }), el("dd", { class: "subj", text: item.subject })),
            el("div", { class: "mail-body", text: item.body }),
            el("div", { class: "attach" }, icon("clip"), el("b", { text: item.cv_filename }), el("span", { class: "num", text: formatBytes(item.cv_size_bytes) }))),
        );
        list.append(details);
      }
      $("#outbox").hidden = !items.length;
    } catch { /* the outbox is a convenience; the log already shows the result */ }
  }

  // ── Theme ─────────────────────────────────────────────────────────────────
  // The <head> script already applied the theme before paint; this keeps the
  // toggle's label in sync and saves the user's choice for their next visit.

  const THEME_KEY = "ojj-theme";

  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = theme === "dark" ? "#161a21" : "#ffffff";
    const btn = $("#themeToggle");
    if (btn) {
      const label = theme === "dark" ? "Switch to light theme" : "Switch to dark theme";
      btn.setAttribute("aria-label", label);
      btn.title = label;
    }
  }

  // The new theme opens as a circle from the toggle until it covers the page.
  // Browsers without view transitions, and visitors who ask for less motion,
  // get the plain switch.
  let themeReveal = null;

  function revealTheme(theme) {
    const root = document.documentElement;
    if (!document.startViewTransition || matchMedia("(prefers-reduced-motion: reduce)").matches) {
      applyTheme(theme);
      return;
    }

    const box = $("#themeToggle").getBoundingClientRect();
    const x = box.left + box.width / 2;
    const y = box.top + box.height / 2;
    const radius = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));

    // Colour transitions are off meanwhile, or the new theme would still be
    // fading in inside the circle.
    root.classList.add("theme-reveal");
    const reveal = document.startViewTransition(() => applyTheme(theme));
    themeReveal = reveal;
    reveal.ready.then(() => {
      root.animate(
        { clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`] },
        { duration: 700, easing: "cubic-bezier(0.45, 0, 0.2, 1)", pseudoElement: "::view-transition-new(root)" },
      );
    }).catch(() => { /* skipped (hidden tab or a second click); the theme still changed */ });
    reveal.finished.finally(() => {
      if (themeReveal === reveal) root.classList.remove("theme-reveal");
    });
  }

  function wireTheme() {
    applyTheme(document.documentElement.dataset.theme === "dark" ? "dark" : "light");
    $("#themeToggle").addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      revealTheme(next);
      try { localStorage.setItem(THEME_KEY, next); } catch { /* private mode */ }
    });
  }

  // ── Wiring ────────────────────────────────────────────────────────────────

  function wire() {
    wireTheme();
    wireConsent();

    // Stepper + back buttons
    for (const btn of $$("[data-goto]")) {
      btn.addEventListener("click", () => goStep(Number(btn.dataset.goto)));
    }

    // Start screen
    for (const btn of $$("[data-path]", $("#step0"))) {
      btn.addEventListener("click", () => choosePath(btn.dataset.path));
    }
    $("#changePath").addEventListener("click", () => goStep(0));

    // Step 1
    const drop = $("#drop");
    $("#cvInput").addEventListener("change", (e) => { acceptFile(e.target.files[0]); e.target.value = ""; });
    ["dragenter", "dragover"].forEach((type) => drop.addEventListener(type, (e) => { e.preventDefault(); drop.classList.add("is-over"); }));
    ["dragleave", "drop"].forEach((type) => drop.addEventListener(type, () => drop.classList.remove("is-over")));
    drop.addEventListener("drop", (e) => { e.preventDefault(); acceptFile(e.dataTransfer.files[0]); });
    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("drop", (e) => e.preventDefault());
    $("#replaceBtn").addEventListener("click", () => $("#cvInput").click());
    $("#sampleBtn").addEventListener("click", useSample);
    $("#topSample").addEventListener("click", useSample);
    for (const input of $$("#detailsForm [data-field]")) {
      input.addEventListener("input", () => {
        readDetail(input);
        if (input.tagName === "TEXTAREA") fitTextarea(input);
      });
    }
    $("#detailsBox").addEventListener("toggle", () => { for (const ta of $$("#detailsForm textarea")) fitTextarea(ta); });
    $("#toStep2").addEventListener("click", continueFromCv);
    $("#jobText").addEventListener("input", () => { hideAlert($("#jobError")); renderCvNext(); });

    // Step 2
    for (const input of $$("#toneSeg input")) {
      input.addEventListener("change", () => {
        state.tone = input.value;
        writeEmail({ keepPrevious: true });
      });
    }
    $("#goalSel").addEventListener("change", (e) => {
      state.goal = e.target.value;
      writeEmail({ keepPrevious: true, reason: `Rewritten for ${e.target.value === "junior" ? "a junior role" : "an internship"}.` });
    });
    $("#rewriteBtn").addEventListener("click", () => writeEmail({ keepPrevious: true, reason: "Rewritten." }));
    $("#restoreBtn").addEventListener("click", restorePrevious);
    $("#bodyInput").addEventListener("input", onBodyInput);
    $("#subjectInput").addEventListener("input", onSubjectInput);
    for (const type of ["keyup", "click", "focus", "blur", "select"]) {
      $("#bodyInput").addEventListener(type, highlightCaret);
    }
    document.addEventListener("selectionchange", () => {
      if (document.activeElement === $("#bodyInput")) highlightCaret();
    });
    for (const input of $$('input[name="view"]')) input.addEventListener("change", () => setView(input.value));
    $("#pvCompany").addEventListener("change", renderPreview);
    $("#toStep3").addEventListener("click", () => goStep(3));
    for (const id of ["#jobCompany", "#jobTitle"]) $(id).addEventListener("input", onJobNameInput);
    $("#copyBody").addEventListener("click", () => copyFrom($("#bodyInput"), $("#copyBody"), "email"));
    $("#copySubject").addEventListener("click", () => copyFrom($("#subjectInput"), $("#copySubject"), "subject"));
    $("#newJobBtn").addEventListener("click", startNewJob);
    $("#addSkill").addEventListener("click", () => {
      goStep(1, { focus: false });
      $("#detailsBox").open = true;
      $("#pfSkills").focus();
    });
    window.addEventListener("resize", () => { if (state.step === 2) autoresize(); });

    // Step 3
    $("#coSearch").addEventListener("input", renderCompanies);
    $("#coCity").addEventListener("change", renderCompanies);
    $("#coAll").addEventListener("click", () => {
      for (const c of filteredCompanies()) state.selected.add(c.id);
      renderCompanies();
      renderSendSummary();
    });
    $("#coNone").addEventListener("click", () => {
      state.selected.clear();
      renderCompanies();
      renderSendSummary();
    });
    $("#coUpload").addEventListener("change", (e) => { if (e.target.files[0]) uploadCompanies(e.target.files[0]); e.target.value = ""; });
    for (const input of $$('input[name="mode"]')) input.addEventListener("change", renderMode);
    $("#appPwBox").addEventListener("toggle", renderSendSummary);
    for (const id of ["#pwEmail", "#pwPass"]) $(id).addEventListener("input", renderSendSummary);
    $("#connectBtn").addEventListener("click", connectGmail);
    $("#disconnectBtn").addEventListener("click", disconnectGmail);
    $("#sendBtn").addEventListener("click", startSend);
    $("#undoBtn").addEventListener("click", undoRun);
    $("#senderName").addEventListener("input", renderPreview);

    $("#gmailPill").addEventListener("click", () => {
      if (canReach(3)) {
        goStep(3);
        const live = $('input[name="mode"][value="live"]');
        if (live.disabled) return;
        live.checked = true;
        renderMode();
        live.focus();
      } else {
        announce(state.oauth.connected ? `Sending as ${state.oauth.email}.` : "Connect Gmail in step 3, after you review your email.");
        $("#gmailPillText").textContent = state.oauth.connected ? state.oauth.email : "Connect it in step 3";
        window.setTimeout(renderGmailPill, 2200);
      }
    });
  }

  async function init() {
    wire();
    renderStepper();
    renderMeter();
    highlightCaret();

    const params = new URLSearchParams(window.location.search);
    const oauthReturn = params.get("oauth_email") || params.get("oauth_error");
    if (oauthReturn) window.history.replaceState(null, "", window.location.pathname);

    const [config, companies] = await Promise.allSettled([api("/api/config"), api("/api/companies")]);
    if (config.status === "fulfilled") {
      state.config = { ...state.config, ...config.value };
      state.oauth = config.value.oauth || state.oauth;
      $("#liveDesc").textContent = !canSendLive()
        ? "Not set up on this server. The demo run shows exactly what each company would get."
        : `Real emails from your own Gmail, one company every ${state.config.send_delay.min}–${state.config.send_delay.max} seconds.`;
    }
    if (companies.status === "fulfilled") {
      state.companies = companies.value.companies || [];
      const sample = state.companies.length > 0 && state.companies.every((c) => /\.example$/i.test(c.email || ""));
      $("#coHint").textContent = sample
        ? `${plural(state.companies.length, "sample company", "sample companies")} with fictional .example addresses, for trying the demo. Each gets its own copy, with its name filled in.`
        : `${plural(state.companies.length, "Jordanian tech company", "Jordanian tech companies")} with a public hiring address. Each gets its own copy, with its name filled in.`;
      populateCities();
    } else {
      $("#coHint").textContent = "The company list didn't load. Refresh the page to try again.";
    }
    renderMode();
    renderCompanies();

    $("#resumeBtn").addEventListener("click", () => {
      const draft = offered;
      if (draft && requireConsent("Tick the box above to continue your draft.", () => resumeDraft(draft))) resumeDraft(draft);
    });
    $("#discardBtn").addEventListener("click", () => {
      try { localStorage.removeItem(DRAFT_KEYS[state.path]); } catch { /* ignore */ }
      offered = null;
      $("#resumeBox").hidden = true;
    });

    if (oauthReturn) {
      // Only the many-companies path signs in, so go straight back to it.
      if (!state.path) choosePath("many");
      const draft = offered;
      if (draft && requireConsent("Tick the box above to continue your draft.", () => resumeDraft(draft, 3))) resumeDraft(draft, 3);
      if (params.get("oauth_error")) {
        showAlert($("#s3Error"), params.get("oauth_error"));
      } else if (draft) {
        $('input[name="mode"][value="live"]').checked = true;
        renderMode();
      }
    }
  }

  init();
})();
