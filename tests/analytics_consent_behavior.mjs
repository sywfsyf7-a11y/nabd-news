import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync(new URL("../static/js/privacy-preferences.js", import.meta.url), "utf8");
const storageKey = "nabd-analytics-consent-v1";
const measurementId = "G-8Y07BZZ16N";

function browser({choice, enabled = true, storageBlocked = false, at = Date.now(), savedId = measurementId} = {}) {
  const elements = {};
  const element = () => ({
    handlers: {}, disabled: false, open: false,
    addEventListener(type, callback) { this.handlers[type] = callback; },
    click() { this.handlers.click?.(); },
    show() { this.open = true; }, showModal() { this.open = true; }, close() { this.open = false; },
    setAttribute(name) { this[name] = true; }, removeAttribute(name) { delete this[name]; },
  });
  const dialog = element();
  for (const selector of ["[data-analytics-status]", "[data-analytics-accept]", "[data-analytics-reject]", "[data-analytics-close]"]) elements[selector] = element();
  const opener = element();
  dialog.querySelector = selector => elements[selector];
  const stored = new Map();
  if (choice) stored.set(storageKey, JSON.stringify({choice, at, measurementId: savedId}));
  const writes = [];
  const appended = [];
  const cookieWrites = [];
  const document = {
    getElementById(id) {
      return id === "analytics-config" ? {textContent: JSON.stringify({enabled, measurementId, language: "en"})}
        : id === "analytics-preferences" ? dialog : null;
    },
    querySelectorAll(selector) { return selector === "[data-analytics-open]" ? [opener] : []; },
    createElement() { return {remove() { this.removed = true; }}; },
    head: {appendChild(tag) { appended.push(tag); }},
    get cookie() { return "_ga=old-client-id; _ga_8Y07BZZ16N=old-session; session=essential"; },
    set cookie(value) { cookieWrites.push(value); },
  };
  const localStorage = {
    getItem(key) { if (storageBlocked) throw Error("blocked"); return stored.get(key) || null; },
    setItem(key, value) { if (storageBlocked) throw Error("blocked"); stored.set(key, value); writes.push([key, value]); },
  };
  const location = {hostname: "news.example.test", reloads: 0, reload() { this.reloads += 1; }};
  const window = {handlers: {}, addEventListener(type, handler) { this.handlers[type] = handler; }};
  vm.runInNewContext(source, {document, localStorage, location, window, Date, JSON, Number, encodeURIComponent});
  return {elements, opener, dialog, stored, writes, appended, cookieWrites, window, location};
}

const fresh = browser();
assert.equal(fresh.appended.length, 0, "No tracking network request before a decision");
assert.equal(fresh.window.dataLayer, undefined, "Do not initialize Google's tracking queue before consent");
assert.equal(fresh.writes.length, 0, "Do not pre-save implied consent");
assert.equal(fresh.dialog.open, true, "Offer a non-modal opt-in on first visit");
fresh.elements["[data-analytics-close]"].click();
assert.equal(fresh.appended.length, 0, "Closing is not consent");
fresh.opener.click();
assert.equal(fresh.dialog.open, true, "Footer reopens privacy controls");
fresh.elements["[data-analytics-accept]"].click();
assert.equal(fresh.appended.length, 1);
assert.match(fresh.appended[0].src, /^https:\/\/www\.googletagmanager\.com\/gtag\/js\?id=G-/);
assert.equal(fresh.window.dataLayer.length, 2);
assert.equal(fresh.window.dataLayer[1][2].allow_google_signals, false);
assert.equal(JSON.parse(fresh.stored.get(storageKey)).choice, "granted");
fresh.elements["[data-analytics-accept]"].click();
assert.equal(fresh.appended.length, 1, "Repeated consent must not double-load the tag");
fresh.elements["[data-analytics-reject]"].click();
assert.equal(fresh.window["ga-disable-" + measurementId], true);
assert.equal(fresh.location.reloads, 1, "Withdrawal tears down already loaded tracking listeners");
assert.equal(JSON.parse(fresh.stored.get(storageKey)).choice, "denied");
assert(fresh.cookieWrites.some(cookie => cookie.startsWith("_ga=")));
assert(fresh.cookieWrites.some(cookie => cookie.startsWith("_ga_8Y07BZZ16N=")));
assert(!fresh.cookieWrites.some(cookie => cookie.startsWith("session=")), "Keep essential session cookies");

const refused = browser({choice: "denied"});
assert.equal(refused.appended.length, 0);
assert.equal(refused.window.dataLayer, undefined);
assert.equal(refused.dialog.open, false, "Respect a saved refusal without repeated prompting");
assert.equal(browser({choice: "granted"}).appended.length, 1, "Honor a current explicit saved permission");
assert.equal(browser({choice: "granted", at: Date.now() - 181 * 86400000}).appended.length, 0, "Expired permission is not consent");
assert.equal(browser({choice: "granted", savedId: "G-DIFFERENT1"}).appended.length, 0, "Do not silently transfer consent to a changed property");
const disabled = browser({choice: "granted", enabled: false});
assert.equal(disabled.appended.length, 0);
disabled.elements["[data-analytics-accept]"].click();
assert.equal(disabled.appended.length, 0);

const blocked = browser({storageBlocked: true});
assert.equal(blocked.appended.length, 0);
blocked.elements["[data-analytics-accept]"].click();
assert.equal(blocked.appended.length, 1, "An explicit choice still works for this document when storage is blocked");
const otherTab = browser({choice: "granted"});
otherTab.stored.set(storageKey, JSON.stringify({choice: "denied", at: Date.now(), measurementId}));
otherTab.window.handlers.storage({key: storageKey});
assert.equal(otherTab.location.reloads, 1, "A refusal in another tab stops existing analytics");
console.log("Analytics consent behavior: passed");
