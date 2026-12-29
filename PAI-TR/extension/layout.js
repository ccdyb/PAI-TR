// PAI-TR 0.3.1 layout helper. Injected before content.js in the same isolated world.
(() => {
  'use strict';

  const existing = globalThis.__PAITR_LAYOUT__;
  if (existing && typeof existing.place === 'function' && typeof existing.style === 'function'
    && typeof existing.dispose === 'function' && typeof existing.reset === 'function') {
    return;
  }

  const COMPACT_STYLE = 'display:inline-block;font:inherit;font-size:inherit;line-height:1.25;'
    + 'color:inherit;background:transparent;border:0;margin:0 0 0 .35em;padding:0;'
    + 'white-space:nowrap;word-break:keep-all;overflow-wrap:normal;flex:0 0 auto;'
    + 'text-align:inherit;text-indent:0;vertical-align:baseline;'
    + 'pointer-events:none;unicode-bidi:isolate;letter-spacing:inherit;box-sizing:border-box;';
  const BODY_STYLE = 'display:block;font:inherit;font-size:inherit;line-height:1.55;'
    + 'color:inherit;background:transparent;border:0;border-left:2px solid currentColor;'
    + 'border-left-color:color-mix(in srgb,currentColor 30%,transparent);'
    + 'margin:.3em 0 .15em;padding:0 0 0 .65em;'
    + 'white-space:pre-wrap;overflow-wrap:break-word;word-break:normal;'
    + 'text-align:inherit;text-indent:0;unicode-bidi:isolate;letter-spacing:inherit;box-sizing:border-box;';

  const VOID_TAGS = new Set(['AREA', 'BASE', 'BR', 'COL', 'EMBED', 'HR', 'IMG', 'INPUT', 'LINK',
    'META', 'PARAM', 'SOURCE', 'TRACK', 'WBR']);
  const NO_SIBLING_PARENTS = new Set(['UL', 'OL', 'DL', 'TABLE', 'THEAD', 'TBODY', 'TFOOT', 'TR',
    'COLGROUP', 'SELECT', 'OPTGROUP']);

  const live = new Map();
  let viewportBound = false;
  let shownInfo = null;
  let navSheet = null;
  let resizeFrame = 0;

  function displayOf(el) {
    if (!el || el.nodeType !== 1) return '';
    try {
      return getComputedStyle(el).display || '';
    } catch (e) {
      return '';
    }
  }
  function isLayoutDisplay(ds) {
    return ds === 'flex' || ds === 'inline-flex' || ds === 'grid' || ds === 'inline-grid';
  }
  function isLayoutContainer(el) {
    return isLayoutDisplay(displayOf(el));
  }
  function canHostChildren(el) {
    return !!(el && el.nodeType === 1 && !VOID_TAGS.has((el.tagName || '').toUpperCase()));
  }
  function canInsertSiblingAfter(el) {
    const parent = el && el.parentNode;
    if (!parent || parent.nodeType !== 1) return false;
    if (isLayoutContainer(parent)) return false;
    const pt = (parent.tagName || '').toUpperCase();
    if (NO_SIBLING_PARENTS.has(pt)) return false;
    return true;
  }
  function isOwnElement(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.hasAttribute && el.hasAttribute('data-paitr-owned')) return true;
    return !!(el.closest && el.closest('[data-paitr-owned]'));
  }
  function isCompactTag(el) {
    const tag = (el && el.tagName ? el.tagName : '').toUpperCase();
    if (tag === 'BUTTON' || tag === 'A' || tag === 'LABEL' || tag === 'SUMMARY') return true;
    if (/^H[1-6]$/.test(tag)) return true;
    let role = '';
    try {
      role = (el.getAttribute && (el.getAttribute('role') || '')).toLowerCase();
    } catch (e) {
      role = '';
    }
    return role === 'button' || role === 'link' || role === 'heading' || role === 'tab'
      || role === 'menuitem';
  }

  function rectOf(el) {
    let r;
    try {
      r = el.getBoundingClientRect();
    } catch (e) {
      r = null;
    }
    if (!r) return { l: 0, t: 0, r: 0, b: 0, w: 0, h: 0 };
    return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height };
  }

  function snapshot(host) {
    const doc = host.ownerDocument || document;
    const hostRect = rectOf(host);
    const chain = [];
    let cur = host;
    for (let i = 0; cur && cur.nodeType === 1 && i < 8; i++) {
      let cs = null;
      try {
        cs = getComputedStyle(cur);
      } catch (e) {
        cs = null;
      }
      chain.push({
        el: cur,
        rect: rectOf(cur),
        sw: cur.scrollWidth || 0,
        sh: cur.scrollHeight || 0,
        cw: cur.clientWidth || 0,
        ch: cur.clientHeight || 0,
        ox: cs ? cs.overflowX : 'visible',
        oy: cs ? cs.overflowY : 'visible'
      });
      if (cur === doc.body || cur === doc.documentElement) break;
      cur = cur.parentElement;
    }
    const sibs = [];
    const parent = host.parentElement;
    if (parent) {
      const kids = parent.children || [];
      const lim = Math.min(kids.length, 80);
      for (let i = 0; i < lim; i++) {
        const k = kids[i];
        if (!k || k === host || k.nodeType !== 1 || isOwnElement(k)) continue;
        const r = rectOf(k);
        if (r.w > 0 && r.h > 0) sibs.push({ el: k, w: r.w, h: r.h, overflow: k.scrollWidth - k.clientWidth });
      }
    }
    const ink = [];
    let textCount = 0;
    const textTops = [];
    try {
      const walker = doc.createTreeWalker(host, 4);
      let node;
      while ((node = walker.nextNode())) {
        const value = node.nodeValue;
        if (!value || !value.trim()) continue;
        const pe = node.parentElement;
        if (pe && isOwnElement(pe)) continue;
        let range;
        try {
          range = doc.createRange();
          range.selectNodeContents(node);
        } catch (e) {
          continue;
        }
        let rects;
        try {
          rects = range.getClientRects();
        } catch (e) {
          rects = null;
        }
        if (!rects) continue;
        for (let i = 0; i < rects.length; i++) {
          const r = rects[i];
          if (r.width > 0 && r.height > 0) {
            ink.push(r);
            textCount++;
            let known = false;
            for (let j = 0; j < textTops.length; j++) {
              if (Math.abs(textTops[j] - r.top) < Math.max(2, r.height * 0.35)) {
                known = true;
                break;
              }
            }
            if (!known) textTops.push(r.top);
          }
        }
      }
    } catch (e) {
      /* ignore measurement errors */
    }
    let rootSw = 0;
    let rootCw = 0;
    try {
      const root = doc.documentElement;
      if (root) {
        rootSw = root.scrollWidth || 0;
        rootCw = root.clientWidth || 0;
      }
    } catch (e) {
      /* ignore measurement errors */
    }
    return {
      hostRect,
      chain,
      sibs,
      textCount, ink,
      textLines: textTops.length,
      rootSw,
      rootCw
    };
  }

  function lineCount(el) {
    const doc = el.ownerDocument || document;
    const tops = [];
    try {
      const walker = doc.createTreeWalker(el, 4);
      let node;
      while ((node = walker.nextNode())) {
        if (!node.nodeValue || !node.nodeValue.trim()) continue;
        const range = doc.createRange();
        range.selectNodeContents(node);
        const rects = range.getClientRects();
        for (let i = 0; i < rects.length; i++) {
          const r = rects[i];
          if (!(r.width > 0 && r.height > 0)) continue;
          let known = false;
          for (let j = 0; j < tops.length; j++) {
            if (Math.abs(tops[j] - r.top) < Math.max(2, r.height * 0.35)) {
              known = true;
              break;
            }
          }
          if (!known) tops.push(r.top);
        }
      }
    } catch (e) {
      /* ignore measurement errors */
    }
    return tops.length;
  }

  function siblingsOk(before, after) {
    if (!before.sibs.length) return true;
    const map = new Map();
    for (const s of before.sibs) map.set(s.el, s);
    const seen = new Set();
    for (const s of after.sibs) {
      const b = map.get(s.el);
      if (!b) continue;
      seen.add(s.el);
      // A growing heading can yield unused space to a neighbouring control.
      if (s.w + 2 < b.w && s.overflow > Math.max(b.overflow, 1) + 1 &&
          !/^(auto|scroll)$/.test(getComputedStyle(s.el).overflowX)) return false;
    }
    for (const b of before.sibs) {
      if (!seen.has(b.el)) return false;
    }
    return true;
  }

  function fits(info, before, after, rec) {
    const host = info.host;
    const doc = host.ownerDocument || document;
    if (!(after.hostRect.w > 0 && after.hostRect.h > 0)) return false;

    if (before.textCount > 0 && after.textCount === 0) return false;
    if (before.textCount > 0 && after.textLines > before.textLines) return false;
    const recRect = rectOf(rec);
    if (!(recRect.w > 0 && recRect.h > 0)) return false;
    let cs = null;
    try {
      cs = getComputedStyle(rec);
    } catch (e) {
      cs = null;
    }
    const fs = cs ? (parseFloat(cs.fontSize) || 12) : 12;
    const lines = lineCount(rec);
    if (recRect.w < fs * 1.4 && lines > 1) return false;
    if (lines > (info.wrap ? 10 : 1)) return false;
    const overlaps = r => Math.min(r.right, recRect.r) - Math.max(r.left, recRect.l) > 1 &&
      Math.min(r.bottom, recRect.b) - Math.max(r.top, recRect.t) > 1;
    if (after.ink.some(overlaps)) return false;
    for (const icon of host.querySelectorAll('svg,img,input')) {
      if (overlaps(icon.getBoundingClientRect())) return false;
    }
    if (after.rootSw > after.rootCw + 1 && after.rootSw > before.rootSw + 2) return false;

    const afterChain = after.chain;
    const beforeChain = before.chain;
    for (let i = 0; i < afterChain.length; i++) {
      const a = afterChain[i];
      const b = beforeChain[i];
      if (!b || a.el !== b.el) continue;
      if (a.el === doc.documentElement) {
        if (a.sw > a.cw + 1 && a.sw > b.sw + 2) return false;
      }
      if (a.el === doc.body || a.el === doc.documentElement) continue;
      if (a.sw > a.cw + 1 && a.sw > b.sw + 1) {
        if (a.ox !== 'auto' && a.ox !== 'scroll') return false;
      }
      if (a.sh > a.ch + 1 && a.sh > b.sh + 1) {
        if (a.oy !== 'auto' && a.oy !== 'scroll') return false;
      }
      const clipX = a.ox === 'hidden' || a.ox === 'clip';
      const clipY = a.oy === 'hidden' || a.oy === 'clip';
      if (clipX && (recRect.r > a.rect.r + 1 || recRect.l < a.rect.l - 1)) return false;
      if (clipY && (recRect.b > a.rect.b + 1 || recRect.t < a.rect.t - 1)) return false;
    }
    return siblingsOk(before, after);
  }

  function applyBaseStyle(rec, kind, mode) {
    const info = live.get(rec);
    const m = mode || (info ? info.mode : 'body');
    const k = kind === 'done' || kind === 'error' ? kind : 'pending';
    rec.style.cssText = m === 'compact' ? COMPACT_STYLE : BODY_STYLE;
    rec.setAttribute('data-paitr-owned', '1');
    rec.setAttribute('data-paitr-kind', k);
    applyKindStyle(rec, k);
  }
  function applyKindStyle(rec, kind) {
    if (kind === 'error') {
      rec.style.opacity = '1';
      rec.style.textDecoration = 'underline dotted';
      rec.style.textUnderlineOffset = '2px';
    } else if (kind === 'pending') {
      rec.style.opacity = '0.68';
      rec.style.textDecoration = 'none';
    } else {
      rec.style.opacity = '1';
      rec.style.textDecoration = 'none';
    }
  }

  function hideShown() {
    const info = shownInfo;
    if (!info) return;
    shownInfo = null;
    info.shown = false;
    info.tip?.remove();
    info.tip = null;
  }

  function showFallback(info) {
    if (!info || !info.fallback || !info.rec || !info.host) return;
    if (info.shown && shownInfo === info) return;
    const host = info.host;
    if (!info.rec.isConnected || !host.isConnected) return;
    if (shownInfo && shownInfo !== info) hideShown();
    shownInfo = info;
    info.shown = true;
    // Escape transformed or clipped ancestors without moving the original record.
    const rec = document.createElement('span');
    info.tip = rec;
    rec.setAttribute('data-paitr-owned', '1');
    rec.setAttribute('aria-hidden', 'true');
    rec.textContent = info.rec.textContent;
    rec.setAttribute('data-paitr-fallback-active', '1');
    rec.style.cssText = info.mode === 'compact' ? COMPACT_STYLE : BODY_STYLE;
    applyKindStyle(rec, info.kind || 'pending');
    rec.setAttribute('data-paitr-kind', info.kind || 'pending');
    rec.style.position = 'fixed';
    rec.style.display = info.mode === 'compact' ? 'inline-block' : 'block';
    rec.style.margin = '0';
    rec.style.padding = '5px 9px';
    rec.style.background = '#20252a';
    rec.style.color = '#fff';
    rec.style.borderRadius = '6px';
    rec.style.boxShadow = '0 2px 8px #0003';
    rec.style.whiteSpace = 'normal';
    rec.style.overflowWrap = 'anywhere';
    rec.style.font = '14px/1.5 system-ui,"Microsoft YaHei",sans-serif';
    rec.style.border = '0';
    rec.style.left = '0px';
    rec.style.top = '0px';
    rec.style.zIndex = '2147483640';
    rec.style.pointerEvents = 'none';
    rec.style.visibility = 'hidden';
    const vw = (typeof window !== 'undefined' && window.innerWidth)
      || docElClientWidth() || 800;
    const vh = (typeof window !== 'undefined' && window.innerHeight)
      || docElClientHeight() || 600;
    rec.style.maxWidth = Math.max(32, Math.min(360, vw - 16)) + 'px';
    document.documentElement.appendChild(rec);
    const rr = rectOf(rec);
    const hr = rectOf(host);
    const w = rr.w || Math.min(360, vw - 16);
    const h = rr.h || 0;
    let left = hr.l;
    if (left + w > vw - 8) left = vw - w - 8;
    if (left < 8) left = 8;
    let top = hr.b + 4;
    if (top + h > vh - 8) top = hr.t - h - 4;
    if (top < 8) top = 8;
    rec.style.left = Math.round(left) + 'px';
    rec.style.top = Math.round(top) + 'px';
    rec.style.visibility = 'visible';
  }
  function docElClientWidth() {
    try {
      return document.documentElement.clientWidth || 0;
    } catch (e) {
      return 0;
    }
  }
  function docElClientHeight() {
    try {
      return document.documentElement.clientHeight || 0;
    } catch (e) {
      return 0;
    }
  }

  function attachFallback(info) {
    if (!info || info.listeners || !info.host || !info.host.addEventListener) return;
    const host = info.host;
    const show = () => showFallback(info);
    const hideUnlessInside = (ev) => {
      if (ev && ev.relatedTarget && host.contains && host.contains(ev.relatedTarget)) return;
      if (shownInfo === info) hideShown();
    };
    const handlers = {
      mouseenter: show,
      mouseleave: hideUnlessInside,
      mouseover: show,
      mouseout: hideUnlessInside,
      focus: show,
      blur: hideUnlessInside,
      focusin: show,
      focusout: hideUnlessInside
    };
    for (const type of Object.keys(handlers)) host.addEventListener(type, handlers[type]);
    info.listeners = handlers;
  }

  function detachFallback(info) {
    if (!info || !info.listeners) return;
    const host = info.host;
    if (host && host.removeEventListener) {
      for (const type of Object.keys(info.listeners)) {
        host.removeEventListener(type, info.listeners[type]);
      }
    }
    info.listeners = null;
    if (shownInfo === info) hideShown();
  }

  function narrowRow(host) {
    const row = host.parentElement;
    if (!row || row.childElementCount < 3 || row.clientWidth > 340 || !row.clientWidth) return false;
    const count = [...row.children].filter(el => el.offsetWidth && el.offsetHeight).length;
    if (count < 3) return false;
    const css = getComputedStyle(row);
    return css.display.includes('flex') && css.flexDirection.startsWith('row') &&
      css.flexWrap === 'nowrap' && !/^(auto|scroll)$/.test(css.overflowX) &&
      row.clientWidth / count < 88 && !isLayoutContainer(host);
  }

  // Plain-text tabs in a tall scrolling strip can share two lines. Limit the
  // rule to controls with a live translation, so clearing restores the page.
  function balanceNav(host) {
    const nav = host.parentElement;
    if (!nav?.matches('nav,[role="tablist"],[role="navigation"]') ||
        nav.clientHeight < 42 || !/^(auto|scroll)$/.test(getComputedStyle(nav).overflowX)) return;
    const root = document.documentElement;
    if (nav.scrollWidth <= nav.clientWidth + 1 && root.scrollWidth <= root.clientWidth + 1 &&
        !nav.querySelector('[data-paitr-stack="tab"]')) return;
    const entries = [];
    for (const el of nav.children) {
      const rec = el.lastElementChild;
      if (!el.matches('button,[role="tab"],a') || el.children.length !== 1 ||
          !live.has(rec) || !displayOf(el).includes('flex') || rec.hasAttribute('data-paitr-fallback')) continue;
      if (el.clientHeight < parseFloat(getComputedStyle(el).fontSize) * 2.7) continue;
      entries.push(rec);
    }
    if (!entries.length) return;
    if (!navSheet) {
      try {
        const sheet = new CSSStyleSheet();
        sheet.replaceSync(':is(button,a,[role="tab"]):has(> [data-paitr-owned][data-paitr-stack="tab"]:only-child)' +
          '{flex-direction:column!important;align-items:center!important;justify-content:center!important;gap:2px!important}' +
          ':is(nav,[role="tablist"],[role="navigation"]):has(> * > [data-paitr-stack="tab"][data-paitr-tight])' +
          '{column-gap:12px!important}');
        document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
        navSheet = sheet;
      } catch { return; }
    }
    const height = nav.clientHeight;
    for (const rec of entries) {
      rec.setAttribute('data-paitr-stack', 'tab');
      rec.style.margin = '0';
    }
    if (nav.clientHeight > height + 1 || entries.some(rec => {
      const el = rec.parentElement;
      return getComputedStyle(el).flexDirection !== 'column' || el.scrollHeight > el.clientHeight + 1 ||
        el.scrollWidth > el.clientWidth + 1;
    })) {
      for (const rec of entries) {
        rec.removeAttribute('data-paitr-stack');
        rec.style.margin = '0 0 0 .35em';
      }
    }
  }

  // Controls translated later (for example a filter on the right) can
  // shrink an earlier tab strip. Measure once after the queue drains.
  function settle() {
    const strips = new Set();
    for (const {host, mode} of live.values()) {
      if (mode === 'compact' && host.isConnected &&
          host.parentElement?.matches('nav,[role="navigation"],[role="tablist"]')) strips.add(host.parentElement);
    }
    for (const nav of strips) {
      if (nav.scrollWidth <= nav.clientWidth + 1 || !nav.firstElementChild) continue;
      balanceNav(nav.firstElementChild);
      const gap = parseFloat(getComputedStyle(nav).columnGap);
      if (gap > 12 && nav.scrollWidth > nav.clientWidth + 1) {
        for (const rec of nav.querySelectorAll(':scope > * > [data-paitr-stack="tab"]')) {
          if (live.has(rec)) rec.setAttribute('data-paitr-tight', '');
        }
      }
    }
  }

  function evaluate(info) {
    const rec = info.rec;
    const host = info.host;
    if (!rec || !rec.isConnected || !host || !host.isConnected) return;
    if (shownInfo === info) hideShown();
    applyBaseStyle(rec, info.kind || 'pending', info.mode);
    rec.removeAttribute('data-paitr-fallback');
    rec.removeAttribute('data-paitr-stack');
    rec.style.display = 'none';
    const before = snapshot(host);
    const stack = narrowRow(host);
    info.wrap = host.matches('h1,h2,h3,h4,h5,h6,[role="heading"]') &&
      (rec.textContent.length > 18 || before.textLines > 1) && !isLayoutContainer(host);
    const tryLayout = below => {
      rec.style.display = below ? 'block' : 'inline-block';
      rec.style.margin = below ? '2px 0 0' : '0 0 0 .4em';
      if (info.wrap) {
        rec.style.whiteSpace = 'normal';
        rec.style.wordBreak = 'normal';
        rec.style.overflowWrap = 'anywhere';
      }
      balanceNav(host);
      return fits(info, before, snapshot(host), rec);
    };
    const below = stack || info.wrap;
    let ok = tryLayout(below);
    if (!ok && !below && !isLayoutContainer(host)) ok = tryLayout(true);
    if (ok) {
      rec.removeAttribute('data-paitr-fallback');
      info.fallback = false;
      detachFallback(info);
    } else {
      rec.setAttribute('data-paitr-fallback', '1');
      rec.style.display = 'none';
      info.fallback = true;
      attachFallback(info);
    }
  }

  function onResize() {
    hideShown();
    if (!live.size || resizeFrame) return;
    resizeFrame = requestAnimationFrame(() => {
      resizeFrame = 0;
      const active = [...live.values()].filter(i =>
        i.mode === 'compact' && i.rec.isConnected && i.host.isConnected);
      for (const {rec} of active) {
        rec.removeAttribute('data-paitr-stack');
        rec.removeAttribute('data-paitr-tight');
        rec.style.display = 'none';
      }
      for (const info of active) evaluate(info);
      settle();
    });
  }
  function onScroll() {
    if (shownInfo) hideShown();
  }
  function bindViewport() {
    if (viewportBound || typeof window === 'undefined' || !window.addEventListener) return;
    viewportBound = true;
    window.addEventListener('resize', onResize, { passive: true });
    document.fonts?.addEventListener('loadingdone', onResize);
    window.addEventListener('scroll', onScroll, { passive: true, capture: true });
  }
  function unbindViewport() {
    if (!viewportBound || typeof window === 'undefined' || !window.removeEventListener) return;
    viewportBound = false;
    window.removeEventListener('resize', onResize);
    document.fonts?.removeEventListener('loadingdone', onResize);
    window.removeEventListener('scroll', onScroll, true);
  }

  function place(item, rec, mailBody) {
    if (!item || !item.el || !rec || rec.nodeType !== 1) return false;
    const el = item.el;
    if (!el.isConnected || !el.parentNode) return false;
    if (live.has(rec)) dispose(rec);
    bindViewport();
    const compact = item.compact != null ? !!item.compact : isCompactTag(el);
    const mode = compact ? 'compact' : 'body';
    let fallbackUnsafe = false;
    rec.setAttribute('data-paitr-owned', '1');
    if (compact) {
      if (!canHostChildren(el)) return false;
      if (rec.parentNode !== el) el.appendChild(rec);
    } else {
      if (!canHostChildren(el)) return false;
      const ds = displayOf(el);
      if (isLayoutDisplay(ds) || ds === 'contents') {
        if (canInsertSiblingAfter(el)) {
          if (rec.parentNode !== el.parentNode || rec.previousSibling !== el) {
            el.parentNode.insertBefore(rec, el.nextSibling);
          }
        } else {
          if (rec.parentNode !== el) el.appendChild(rec);
          // A message inside nested flex/grid containers needs a visible translation.
          fallbackUnsafe = !mailBody;
        }
      } else if (rec.parentNode !== el) {
        el.appendChild(rec);
      }
    }
    rec.setAttribute('data-paitr-owned', '1');
    rec.setAttribute('data-paitr-layout', mode);
    rec.removeAttribute('data-paitr-fallback');
    rec.removeAttribute('data-paitr-fallback-active');
    const info = {
      rec,
      item,
      host: el,
      mode,
      kind: 'pending',
      fallback: false,
      fallbackUnsafe,
      listeners: null,
      shown: false
    };
    live.set(rec, info);
    applyBaseStyle(rec, 'pending', mode);
    if (fallbackUnsafe) {
      rec.setAttribute('data-paitr-fallback', '1');
      rec.style.display = 'none';
      info.fallback = true;
      attachFallback(info);
    }
    return true;
  }

  function style(rec, kind) {
    if (!rec || rec.nodeType !== 1) return false;
    const k = kind === 'done' || kind === 'error' ? kind : 'pending';
    const info = live.get(rec);
    if (!info) {
      rec.setAttribute('data-paitr-owned', '1');
      rec.removeAttribute('data-paitr-fallback-active');
      rec.style.cssText = BODY_STYLE;
      rec.setAttribute('data-paitr-kind', k);
      applyKindStyle(rec, k);
      return true;
    }
    info.kind = k;
    if (info.mode === 'compact') {
      evaluate(info);
    } else {
      if (shownInfo === info) hideShown();
      applyBaseStyle(rec, k, info.mode);
      if (info.fallbackUnsafe) {
        rec.setAttribute('data-paitr-fallback', '1');
        rec.style.display = 'none';
        info.fallback = true;
        attachFallback(info);
      } else {
        rec.removeAttribute('data-paitr-fallback');
        info.fallback = false;
        detachFallback(info);
      }
    }
    return true;
  }

  function dispose(rec) {
    if (!rec || rec.nodeType !== 1) return false;
    const info = live.get(rec);
    if (info) {
      if (shownInfo === info) hideShown();
      detachFallback(info);
      live.delete(rec);
    }
    rec.removeAttribute('data-paitr-fallback-active');
    return true;
  }

  function reset() {
    hideShown();
    for (const info of Array.from(live.values())) detachFallback(info);
    live.clear();
    if (resizeFrame) cancelAnimationFrame(resizeFrame);
    resizeFrame = 0;
    if (navSheet) {
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== navSheet);
      navSheet = null;
    }
    unbindViewport();
    return true;
  }

  globalThis.__PAITR_LAYOUT__ = { place, style, dispose, reset, settle };
})();
