/* scholar-search bridge — content script.
 *
 * Implements the nine generic verbs. No channel selectors are hard-coded: the
 * caller passes selectors in the action parameters.
 *
 * Every reply — success, failure or missing element — carries a risk snapshot,
 * and actions with side effects are refused while a captcha or login gate is
 * already visible.
 */

const MAX_HTML_BYTES = 1_000_000;

// Challenge elements, named exactly. A generic `[class*='captcha' i]` matches the reCAPTCHA
// badge that sits on ordinary pages (`grecaptcha-badge`), which reported `captcha_visible` for
// articles that were readable and blocked the read (measured 2026-11-26, T0 1d). The CNKI slider
// keeps its own id; the invisible-anchor iframe is deliberately *not* listed, only the challenge
// dialog that appears when a person is actually being asked.
const CAPTCHA_SELECTORS = [
  "#tcaptcha_transform_dy",
  "#captcha-form",
  "#challenge-form",
  "iframe[src*='challenges.cloudflare.com' i]",
  "iframe[src*='recaptcha/api2/bframe' i]",
];
const LOGIN_SELECTORS = [
  "#Ecp_top_login_realName",
  "#Ecp_top_login_oversea",
  "[id*='login-modal' i]",
  "[class*='login-modal' i]",
];

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function isVisible(element) {
  if (!element) return false;
  try {
    const style = getComputedStyle(element);
    if (style && (style.display === "none" || style.visibility === "hidden")) return false;
    if (typeof element.getBoundingClientRect !== "function") return false;
    const rect = element.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return false;
    const top = typeof rect.top === "number" ? rect.top : 0;
    const bottom = typeof rect.bottom === "number" ? rect.bottom : top + rect.height;
    const viewport = (window && window.innerHeight) || Infinity;
    return bottom > 0 && top < viewport;
  } catch (error) {
    return false;
  }
}

// Existence, not visibility: a control at the bottom of a long page is present while it is
// outside the viewport, and waiting for it to scroll itself into view never terminates
// (2026-12-06: the Web of Science result-ready marker is a pager button at the page foot;
// `visible` made a 6-hit search time out even though the page had rendered).
function isPresent(element) {
  if (!element) return false;
  if (element.isConnected === false) return false;
  return true;
}

function anyVisible(selectors) {
  for (const selector of selectors) {
    try {
      if (typeof document.querySelectorAll === "function") {
        for (const element of document.querySelectorAll(selector)) {
          if (isVisible(element)) return true;
        }
        continue;
      }
    } catch (error) {
      // Fall through to the single-element query below.
    }
    try {
      if (isVisible(document.querySelector(selector))) return true;
    } catch (error) {
      // A selector the page does not support is simply skipped.
    }
  }
  return false;
}

async function waitFor(selector, timeoutMs, state) {
  const deadline = Date.now() + timeoutMs;
  const wantVisible = state === "visible";
  while (Date.now() < deadline) {
    let matched = false;
    try {
      const element = document.querySelector(selector);
      matched = wantVisible ? isVisible(element) : isPresent(element);
    } catch (error) {
      matched = false;
    }
    if (state === "hidden" ? !matched : matched) return true;
    await sleep(100);
  }
  return false;
}

function utf8Length(text, limit) {
  let bytes = 0;
  for (let index = 0; index < text.length; index += 1) {
    const code = text.codePointAt(index) || 0;
    if (code > 0xffff) index += 1;
    bytes += code <= 0x7f ? 1 : code <= 0x7ff ? 2 : code <= 0xffff ? 3 : 4;
    if (bytes > limit) return index + 1;
  }
  return text.length;
}

function riskSnapshot() {
  return {
    captcha_visible: anyVisible(CAPTCHA_SELECTORS),
    auth_required: anyVisible(LOGIN_SELECTORS),
    title: document.title,
    url: window && window.location ? String(window.location.href) : undefined,
    status: (function () {
      try {
        const entry = performance.getEntriesByType("navigation")[0];
        return entry && entry.responseStatus ? entry.responseStatus : undefined;
      } catch (error) {
        return undefined;
      }
    })(),
  };
}

function withRisk(result) {
  return { ...result, data: { ...(result.data || {}), ...riskSnapshot() } };
}

function riskPresent() {
  const snapshot = riskSnapshot();
  return snapshot.captcha_visible || snapshot.auth_required;
}

function hrefOf(element) {
  try {
    return typeof element.getAttribute === "function" ? element.getAttribute("href") : null;
  } catch (error) {
    return null;
  }
}

// CNKI uses <a href="javascript:void(0);"> for paging and sorting. Calling
// click() runs that javascript: URL, which the page CSP blocks. Cancel only the
// default navigation for this one synthetic activation; the site's own click
// handlers still run.
function randomBetween(min, max) {
  return min + Math.random() * (max - min);
}

// A person does not hit the exact centre of a button: aim at a random point inside
// it, with a margin so the coordinate always lands on the element. Aiming at the
// centre every time is a fingerprint in the event coordinates themselves.
function aimPoint(element) {
  try {
    const rect = element.getBoundingClientRect();
    const padX = Math.min(rect.width * 0.2, 10);
    const padY = Math.min(rect.height * 0.2, 6);
    const spanX = Math.max(rect.width - padX * 2, 1);
    const spanY = Math.max(rect.height - padY * 2, 1);
    return {
      x: Math.round(rect.left + padX + Math.random() * spanX),
      y: Math.round(rect.top + padY + Math.random() * spanY),
    };
  } catch (error) {
    return { x: 0, y: 0 };
  }
}

function mouseEvent(type, point) {
  const options = {
    bubbles: true,
    cancelable: true,
    view: window,
    clientX: point ? point.x : 0,
    clientY: point ? point.y : 0,
  };
  return typeof MouseEvent === "function" ? new MouseEvent(type, options) : new Event(type, options);
}

function pointerEvent(type, point) {
  const options = {
    bubbles: true,
    cancelable: true,
    view: window,
    clientX: point ? point.x : 0,
    clientY: point ? point.y : 0,
    pointerId: 1,
    pointerType: "mouse",
    isPrimary: true,
  };
  return typeof PointerEvent === "function"
    ? new PointerEvent(type, options)
    : mouseEvent(type, point);
}

// Press like a person: move onto the target, hover, press, release, then the
// click lands. Synthetic events are never `isTrusted` — the browser reserves that
// for real input — but the sequence, the coordinates and the pauses match what a
// handler would see from a real pointer.
async function waitUntilEnabled(element, selector, timeoutMs) {
  // A search button goes disabled while the site computes, then comes back. That
  // transition is the site's own "finished" signal: waiting for it beats guessing a
  // pause, which breaks on long queries and wastes time on short ones.
  //
  // The element may be replaced after a route change, so it is re-resolved each
  // tick and the original node is the fallback when the selector stops matching.
  const isBusy = (node) =>
    !node ||
    node.disabled === true ||
    node.getAttribute("aria-disabled") === "true" ||
    node.classList.contains("disabled");

  const deadline = Date.now() + timeoutMs;
  let seenBusy = false;
  while (Date.now() < deadline) {
    const current = document.querySelector(selector) || element;
    if (isBusy(current)) {
      seenBusy = true;
    } else if (seenBusy) {
      return true; // went busy and came back: the work finished
    }
    await sleep(150);
  }
  return false;
}

async function humanClick(element) {
  try {
    if (typeof element.scrollIntoView === "function") {
      element.scrollIntoView({ block: "center", inline: "nearest" });
    }
  } catch (error) {
    // Not fatal; the element may not be scrollable.
  }
  const point = aimPoint(element);
  // One pause, not four. Chrome clamps timers in a background tab to ~1 s, and this work
  // tab lives in its own unfocused window on purpose — so each extra `sleep(50..160)` cost a
  // whole second, and a single click measured ~2 s (2026-11-24, audit). The events below
  // still arrive in order; only the human-like spacing between them is gone.
  await sleep(randomBetween(60, 140));

  if (typeof element.dispatchEvent === "function") {
    for (const type of [
      "pointerover",
      "pointerenter",
      "mouseover",
      "mouseenter",
      "pointermove",
      "mousemove",
    ]) {
      element.dispatchEvent(
        type.indexOf("pointer") === 0 ? pointerEvent(type, point) : mouseEvent(type, point)
      );
    }
    element.dispatchEvent(pointerEvent("pointerdown", point));
    element.dispatchEvent(mouseEvent("mousedown", point));
    element.dispatchEvent(pointerEvent("pointerup", point));
    element.dispatchEvent(mouseEvent("mouseup", point));
  }
  clickElement(element);
}

// Type the way most people put a search expression into a form: paste it whole.
// Per-character typing is more "human" in the abstract, but a 40-character query
// spent two seconds on it for no safety gain — nobody types a boolean expression
// by hand. Focus first, so the field looks clicked, then one assignment.
async function humanType(element, text, clear) {
  try {
    if (typeof element.focus === "function") element.focus();
  } catch (error) {
    // A non-focusable field is fine; the value assignment below still applies.
  }
  // One clamped pause instead of two (see `humanClick`): in a background tab each `sleep`
  // rounds up to a second, and the field does not need it.
  await sleep(randomBetween(40, 90));
  element.value = clear === false ? element.value + text : text;
  element.dispatchEvent(new Event("input", { bubbles: true }));
  element.dispatchEvent(new Event("change", { bubbles: true }));
}

function clickElement(element) {
  const href = hrefOf(element);
  const jsHref = typeof href === "string" && href.trim().toLowerCase().startsWith("javascript:");
  if (!jsHref || typeof element.addEventListener !== "function") {
    element.click();
    return;
  }

  const guard = (event) => event.preventDefault();
  element.addEventListener("click", guard, true);
  try {
    element.click();
  } finally {
    element.removeEventListener("click", guard, true);
  }
}

async function run(action, params) {
  let result;
  switch (action) {
    case "wait_for": {
      const state = params.state || "visible";
      const matched = await waitFor(params.selector, params.timeout_ms || 10000, state);
      result = { ok: matched, data: { matched }, error: matched ? undefined : "timeout" };
      break;
    }
    case "type": {
      if (riskPresent()) return withRisk({ ok: false, error: "risk.present" });
      const element = document.querySelector(params.selector);
      if (!element) {
        result = { ok: false, error: "not_found" };
        break;
      }
      await humanType(element, params.text, params.clear);
      result = { ok: true, data: {} };
      break;
    }
    case "click": {
      if (riskPresent()) return withRisk({ ok: false, error: "risk.present" });
      const element = document.querySelector(params.selector);
      if (!element) {
        result = { ok: false, error: "not_found" };
        break;
      }
      await humanClick(element);
      if (params.wait_until === "enabled") {
        const budget = Math.min(params.timeout_ms || 10_000, 15_000);
        const settled = await waitUntilEnabled(element, params.selector, budget);
        result = { ok: true, data: { settled } };
        break;
      }
      result = { ok: true, data: {} };
      break;
    }
    case "select": {
      if (riskPresent()) return withRisk({ ok: false, error: "risk.present" });
      const element = document.querySelector(params.selector);
      if (!element) {
        result = { ok: false, error: "not_found" };
        break;
      }
      element.value = params.value;
      element.dispatchEvent(new Event("change", { bubbles: true }));
      result = { ok: true, data: {} };
      break;
    }
    case "read_html": {
      const html = document.documentElement.outerHTML;
      const cut = utf8Length(html, MAX_HTML_BYTES);
      const truncated = cut < html.length;
      result = {
        ok: true,
        data: { html: truncated ? html.slice(0, cut) : html, truncated },
      };
      break;
    }
    case "read_text": {
      const element = document.querySelector(params.selector);
      if (!element) {
        result = { ok: false, error: "not_found" };
        break;
      }
      // `innerText` is rendered text with whitespace collapsed; `textContent`
      // is the raw node text. A captured network stream must not be
      // normalised, so its callers ask for mode "text".
      const raw =
        params.mode === "text" ? element.textContent || "" : element.innerText || "";
      result = { ok: true, data: { text: raw.trim() } };
      break;
    }
    case "scroll": {
      if (typeof params.by === "number") {
        // Relative scrolling: a person reads their way down the list rather than
        // teleporting to the end, so the plan walks down in a few uneven steps.
        window.scrollBy({ top: params.by, behavior: "smooth" });
      } else {
        window.scrollTo(0, params.to === "top" ? 0 : document.body.scrollHeight);
      }
      result = { ok: true, data: {} };
      break;
    }
    case "sleep": {
      await sleep(Math.min(params.ms || 0, 3000));
      result = { ok: true, data: {} };
      break;
    }
    default:
      result = { ok: false, error: "policy.verb" };
  }
  return withRisk(result);
}

function meta() {
  return { ok: true, data: riskSnapshot() };
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message) return undefined;
  if (message.type === "meta") {
    sendResponse(meta());
    return undefined;
  }
  if (message.type !== "dom_action") return undefined;
  run(message.action, message.params || {})
    .then(sendResponse)
    .catch((error) => sendResponse({ ok: false, error: String(error), data: riskSnapshot() }));
  return true;
});




