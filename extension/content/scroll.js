/* wensu bridge — walk the page once so `loading="lazy"` figures are really requested.
 *
 * A capture only carries what the renderer already has. On Wiley and Springer the figures sit
 * below the fold with `loading="lazy"`, and an automated read never scrolls: a fresh capture of
 * `10.1002/pen.23634` held 1 of 12 figures, while the reader's own session held all 12 (ADR 0032).
 *
 * The article is not always scrolled by the window: publisher shells scroll inside a column with
 * `overflow: auto`, and scrolling `window` alone moved nothing (measured: `steps: 1`, because the
 * "am I at the bottom" test was true immediately). So the walk finds every scrollable container
 * and advances all of them, and "done" means "nothing moved" rather than "the window is at the
 * bottom".
 *
 * It builds no request of its own: every image it triggers is one the page already declares.
 */

(() => {
  const STEP_RATIO = 0.9;
  const STEP_PAUSE_MS = 250;
  const MAX_STEPS = 40;
  // Figures are requested as the walk passes them; the bytes still have to arrive. Wiley needed
  // ~2 s, Springer ~5 s for its slower CDN, which is why the settle window is the long part.
  const SETTLE_MS = 6000;
  const MAX_CONTAINERS = 8;

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  const loadedImages = () =>
    Array.from(document.images || []).filter((image) => image.complete && image.naturalWidth > 0)
      .length;

  function scrollTargets() {
    const found = [];
    const root = document.scrollingElement || document.documentElement;
    if (root) found.push(root);
    if (document.body) found.push(document.body);
    // No `overflow` filter: a shell can scroll a `overflow: hidden` column from script, and the
    // filter then finds nothing to move (measured on Springer: 6 steps for a 5,000-word article).
    for (const element of document.querySelectorAll("div, main, section, article")) {
      if (element.scrollHeight > element.clientHeight + 200) found.push(element);
    }
    found.sort((a, b) => (b.scrollHeight || 0) - (a.scrollHeight || 0));
    return found.slice(0, MAX_CONTAINERS);
  }

  async function scrollPass(message) {
    const started = Date.now();
    const declared = Number(message && message.budget_ms);
    const budget = Math.min(Math.max(Number.isFinite(declared) ? declared : 6000, 1000), 12000);
    const step = Math.max(320, Math.round((window.innerHeight || 800) * STEP_RATIO));
    const before = loadedImages();
    const topOf = new Map();

    let steps = 0;
    let movedTotal = 0;
    let targets = scrollTargets();
    const walkUntil = started + Math.max(1200, budget - SETTLE_MS);

    while (steps < MAX_STEPS && Date.now() < walkUntil) {
      let moved = 0;
      for (const target of targets) {
        if (!topOf.has(target)) topOf.set(target, target.scrollTop || 0);
        const from = target.scrollTop || 0;
        target.scrollTop = from + step;
        moved += Math.max(0, (target.scrollTop || 0) - from);
      }
      steps += 1;
      movedTotal += moved;
      if (!moved) break;
      await sleep(STEP_PAUSE_MS);
      // The document grows as images arrive, so the container list is refreshed as we go.
      if (steps % 2 === 0) targets = scrollTargets();
    }

    const settleUntil = Math.min(Date.now() + SETTLE_MS, started + budget);
    while (Date.now() < settleUntil) {
      const pending = Array.from(document.images || []).filter((image) => !image.complete);
      if (!pending.length) break;
      await sleep(150);
    }
    // Walking the containers is not enough on every shell: Springer's figures sit below a column
    // that moves only a little per step, and after four steps nothing was moving while twelve
    // images had never been requested. Asking each still-unloaded image to come into view is the
    // direct form of the same request — no page edit, no extra request beyond what the page
    // already declares for that image.
    let pulled = 0;
    for (const image of Array.from(document.images || [])) {
      if (image.complete || Date.now() >= started + budget) continue;
      try {
        image.scrollIntoView({ block: "center" });
        pulled += 1;
        await sleep(120);
      } catch (error) {
        /* a detached image is not worth failing the pass over */
      }
    }
    const afterPull = Date.now() + Math.min(2000, Math.max(0, started + budget - Date.now()));
    while (Date.now() < afterPull) {
      if (!Array.from(document.images || []).some((image) => !image.complete)) break;
      await sleep(150);
    }
    const pending = Array.from(document.images || []).filter((image) => !image.complete).length;

    for (const [target, top] of topOf) {
      try {
        target.scrollTop = top;
      } catch (error) {
        /* a detached container is not worth failing the pass over */
      }
    }
    if (window.scrollTo) window.scrollTo(0, 0);
    await sleep(120);

    return {
      ok: true,
      steps,
      moved: movedTotal,
      containers: topOf.size,
      images: (document.images || []).length,
      loaded_before: before,
      loaded: loadedImages(),
      pulled,
      pending,
      elapsed_ms: Date.now() - started,
    };
  }

  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (!message || message.type !== "scroll_pass") return false;
    scrollPass(message).then(sendResponse, (error) =>
      sendResponse({ ok: false, error: String((error && error.message) || error) }),
    );
    // Keep the channel open for the async reply.
    return true;
  });
})();
