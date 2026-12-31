/* Basic analytics opt-in. This is not an advertising CMP or a TCF implementation. */
(() => {
  "use strict";
  const configNode = document.getElementById("analytics-config");
  const dialog = document.getElementById("analytics-preferences");
  if (!configNode || !dialog) return;
  let config;
  try { config = JSON.parse(configNode.textContent); } catch (_) { return; }
  const id = String(config.measurementId || "");
  const enabled = config.enabled === true && /^G-[A-Z0-9]{6,20}$/.test(id);
  const key = "nabd-analytics-consent-v1";
  const maxAge = 180 * 24 * 60 * 60 * 1000;
  let decision = "unknown";
  let started = false;
  let tag = null;
  const status = dialog.querySelector("[data-analytics-status]");
  const accept = dialog.querySelector("[data-analytics-accept]");
  const reject = dialog.querySelector("[data-analytics-reject]");
  const close = dialog.querySelector("[data-analytics-close]");
  const arabic = config.language === "ar";

  function savedDecision() {
    try {
      const saved = JSON.parse(localStorage.getItem(key) || "null");
      if (saved && saved.measurementId === id && Number.isFinite(saved.at)
          && Date.now() - saved.at >= 0 && Date.now() - saved.at < maxAge
          && ["granted", "denied"].includes(saved.choice)) return saved.choice;
    } catch (_) { /* Storage unavailable: require a fresh explicit choice. */ }
    return "unknown";
  }

  function updateStatus() {
    if (accept) accept.disabled = !enabled;
    if (!status) return;
    status.textContent = !enabled
      ? (arabic ? "تحليلات Google غير مفعلة على هذا الموقع حاليًا." : "Google Analytics is currently disabled on this site.")
      : decision === "granted"
        ? (arabic ? "الحالة الحالية: سمحت بتحليلات الزيارات." : "Current choice: visit analytics allowed.")
        : (arabic ? "الحالة الحالية: لا يتم تحميل Google Analytics." : "Current choice: Google Analytics is not loaded.");
  }

  function closeDialog() {
    if (typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
  }

  function openDialog(modal) {
    updateStatus();
    if (dialog.open) closeDialog();
    if (modal && typeof dialog.showModal === "function") dialog.showModal();
    else if (typeof dialog.show === "function") dialog.show();
    else dialog.setAttribute("open", "");
  }

  function clearAnalyticsCookies() {
    const names = document.cookie.split(";").map(part => part.trim().split("=")[0])
      .filter(name => /^(?:_ga(?:_|$)|_gid$|_gat(?:_|$))/.test(name));
    const parts = location.hostname.split(".");
    const domains = [""];
    for (let index = 0; index < parts.length - 1; index += 1) {
      domains.push(parts.slice(index).join("."));
      domains.push("." + parts.slice(index).join("."));
    }
    names.forEach(name => domains.forEach(domain => {
      document.cookie = name + "=; Max-Age=0; Path=/; SameSite=Lax"
        + (domain ? "; Domain=" + domain : "");
    }));
  }

  function startAnalytics() {
    if (!enabled || decision !== "granted" || started) return;
    started = true;
    window["ga-disable-" + id] = false;
    // No dataLayer, Google script, config event or tracking storage exists before opt-in.
    window.dataLayer = window.dataLayer || [];
    window.gtag = function () { window.dataLayer.push(arguments); };
    window.gtag("js", new Date());
    window.gtag("config", id, {
      allow_google_signals: false,
      allow_ad_personalization_signals: false,
      cookie_flags: "SameSite=Lax;Secure"
    });
    tag = document.createElement("script");
    tag.async = true;
    tag.id = "nabd-google-analytics";
    tag.src = "https://www.googletagmanager.com/gtag/js?id=" + encodeURIComponent(id);
    document.head.appendChild(tag);
  }

  function stopAnalytics() {
    window["ga-disable-" + id] = true;
    const wasStarted = started;
    if (tag) tag.remove();
    clearAnalyticsCookies();
    if (wasStarted) {
      // Reload tears down any listeners already installed by Google's loaded script.
      // The saved refusal prevents it from loading on the next document.
      window.gtag = function () {};
      location.reload();
    }
  }

  function choose(choice) {
    decision = choice;
    try { localStorage.setItem(key, JSON.stringify({choice, at: Date.now(), measurementId: id})); }
    catch (_) { /* A choice still applies to this document if persistence is unavailable. */ }
    updateStatus();
    closeDialog();
    if (choice === "granted") startAnalytics();
    else stopAnalytics();
  }

  document.querySelectorAll("[data-analytics-open]").forEach(button => {
    button.addEventListener("click", () => openDialog(true));
  });
  if (accept) accept.addEventListener("click", () => { if (enabled) choose("granted"); });
  if (reject) reject.addEventListener("click", () => choose("denied"));
  if (close) close.addEventListener("click", closeDialog);
  window.addEventListener("storage", event => {
    if (event.key !== key) return;
    decision = savedDecision();
    updateStatus();
    if (decision === "granted") startAnalytics();
    else stopAnalytics();
  });
  decision = savedDecision();
  updateStatus();
  if (enabled && decision === "granted") startAnalytics();
  else {
    stopAnalytics();
    // Non-modal on a first visit: reading stays available without making a choice.
    if (enabled && decision === "unknown") openDialog(false);
  }
})();
