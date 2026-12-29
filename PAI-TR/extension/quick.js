// The page controller owns this instance. Only the current selection or hover
// may update the overlay, even if an earlier model response arrives last.
globalThis.__PAITR_CREATE_QUICK__ = (api) => {
  'use strict';
  const HOVER_MS = 400;
  const MAX_CHARS = 500;
  const CLOSE_HINT = '关闭（Esc）';
  const blockSelector = api.contentSelector + ',' + api.uiSelector + ',div,section,article';
  let listeners = null;
  let preferred = 'auto';
  let active = null;
  let layer = null;
  let pointer = null;
  let hoverTimer = 0;
  let frame = 0;
  let dragging = false;

  function allowed(el) {
    return el && el.getRootNode() === document && !el.closest('[role="searchbox"]')
      && !api.inSkippedContext(el) && api.isElementVisible(el);
  }

  // Use the same filtering for every touched text node, including the middle
  // of a multi-element range. Native Selection.toString() includes editable text.
  function readRange(range) {
    const root = range.commonAncestorContainer;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {
      acceptNode(node) {
        if (!range.intersectsNode(node)) return NodeFilter.FILTER_REJECT;
        if (node.nodeType === Node.TEXT_NODE || node.nodeName === 'BR') return NodeFilter.FILTER_ACCEPT;
        return api.inSkippedContext(node) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP;
      }
    });
    let node = root.nodeType === Node.TEXT_NODE ? root : walker.nextNode();
    let text = '';
    let anchor = null;
    let previousBlock = null;
    while (node) {
      const el = node.parentElement;
      if (node.nodeName === 'BR') {
        text += ' ';
      } else if (allowed(el)) {
        const start = node === range.startContainer ? range.startOffset : 0;
        const end = node === range.endContainer ? range.endOffset : node.length;
        const part = node.data.slice(start, end);
        const block = el.closest(blockSelector);
        if (previousBlock && previousBlock !== block) text += ' ';
        if (part.trim()) anchor ??= el;
        text += part;
        previousBlock = block;
        if (text.length > MAX_CHARS) {
          text = text.replace(/\s+/g, ' ');
          if (text.trim().length > MAX_CHARS) break;
        }
      }
      node = walker.nextNode();
    }
    text = text.replace(/\s+/g, ' ').trim();
    if (!anchor || !/\p{L}/u.test(text)) return null;
    return { text, anchor, range };
  }

  function selection() {
    const sel = window.getSelection();
    if (!sel?.rangeCount || sel.isCollapsed || sel.anchorNode.getRootNode() !== document) return null;
    return readRange(sel.getRangeAt(0).cloneRange());
  }

  function hoverSource() {
    if (!pointer) return null;
    const { x, y } = pointer;
    const hit = document.elementFromPoint(x, y);
    if (!allowed(hit)) return null;
    const caret = document.caretPositionFromPoint?.(x, y);
    const node = caret ? caret.offsetNode : document.caretRangeFromPoint?.(x, y)?.startContainer;
    if (node?.nodeType !== Node.TEXT_NODE || !hit.contains(node) || !allowed(node.parentElement)) return null;
    const line = document.createRange();
    line.selectNodeContents(node);
    const rect = [...line.getClientRects()].find(r => x >= r.left && x <= r.right && y >= r.top - 2 && y <= r.bottom + 2);
    if (!rect) return null;
    const holder = node.parentElement.closest(blockSelector) || node.parentElement;
    const range = document.createRange();
    if (holder === document.body || holder === document.documentElement) return null;
    range.selectNodeContents(holder);
    const source = readRange(range);
    if (!source) return null;
    return { ...source, anchor: node.parentElement, hover: true, line, rect };
  }

  function isCurrent(job) {
    if (active !== job || !allowed(job.anchor)) return false;
    const now = job.hover ? readRange(job.range) : selection();
    return now?.text === job.text && (job.hover || now.anchor === job.anchor);
  }

  const CSS = ':host{all:initial;color-scheme:light;'
    + '--bg:#fff;--ink:#142c3d;--muted:#5b6f7d;--line:#d6e0e5;--teal:#002FA7;--soft:#f1f6f9;--bad:#a23d20;}'
    + '@media (prefers-color-scheme:dark){:host{color-scheme:dark;--bg:#1b2731;--ink:#eef4f8;--muted:#a9bcc8;'
    + '--line:#3a4d5c;--teal:#8eafff;--soft:#22333f;--bad:#ffb897;}}'
    + '.card,.chip{position:fixed;z-index:2147483646;box-sizing:border-box;margin:0;padding:0;text-align:left;'
    + 'font:13px/1.55 system-ui,-apple-system,"Segoe UI","Microsoft YaHei","Hiragino Sans",sans-serif;'
    + 'color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:12px;'
    + 'box-shadow:0 6px 22px rgba(0,0,0,.16),0 1px 3px rgba(0,0,0,.1);letter-spacing:normal;text-transform:none}'
    + 'button{font:inherit;color:inherit}'
    + '.card{top:0;left:0;width:max-content;min-width:min(180px,calc(100vw - 16px));max-width:min(360px,calc(100vw - 16px));max-height:min(46vh,300px);display:flex;flex-direction:column;overflow:hidden;border-radius:10px}'
    + '[hidden]{display:none!important}'
    + '.head{display:flex;align-items:center;justify-content:space-between;gap:4px;padding:5px 4px 3px 10px;flex:0 0 auto}'
    + '.label{margin-right:auto;margin-left:3px;font-size:12px;color:var(--muted)}'
    + '.tag{display:inline-grid;place-items:center;min-width:18px;height:18px;padding:0 4px;border-radius:5px;'
    + 'font-size:11px;font-weight:700;background:#002FA7;color:#fff;line-height:1;flex:0 0 auto}'
    + '.close{margin-left:auto;flex:0 0 auto;width:24px;height:24px;border:0;border-radius:6px;background:transparent;color:var(--muted);'
    + 'font-size:17px;line-height:1;cursor:pointer;padding:0;display:grid;place-items:center}'
    + '.close:hover{background:var(--soft);color:var(--ink)}'
    + '.body{padding:0 12px 9px;font-size:14px;line-height:1.6;overflow:auto;min-height:0;outline:none;'
    + 'white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;user-select:text;-webkit-user-select:text;cursor:text;'
    + 'color:var(--ink);background:var(--bg)}'
    + '.card[data-kind="error"] .body,.card[data-kind="notice"] .body,.card[data-kind="loading"] .body{cursor:default;user-select:none;-webkit-user-select:none}'
    + '.card[data-kind="error"] .body{color:var(--bad);font-size:13px;white-space:normal}'
    + '.card[data-kind="notice"] .body{color:var(--muted);font-size:12px;white-space:normal}'
    + '.card[data-kind="loading"] .body{color:var(--muted);font-size:13px}'
    + '.dots::after{content:"";display:inline-block;width:9px;height:9px;margin-left:6px;vertical-align:-1px;'
    + 'border:2px solid var(--line);border-top-color:var(--teal);border-radius:50%;animation:ptspin .8s linear infinite}'
    + '@keyframes ptspin{to{transform:rotate(360deg)}}'
    + '@media (prefers-reduced-motion:reduce){.dots::after{animation:none}}'
    + '.foot{display:flex;justify-content:flex-end;align-items:center;padding:0 8px 6px;flex:0 0 auto;user-select:none}'
    + '.foot[hidden]{display:none!important}'
    + '.copy{border:1px solid var(--line);background:transparent;color:var(--muted);border-radius:6px;'
    + 'font-size:11px;line-height:1;padding:5px 9px;cursor:pointer}'
    + '.copy:hover{color:var(--teal);border-color:var(--teal)}'
    + '.close:focus-visible,.copy:focus-visible,.chip:focus-visible{outline:2px solid var(--teal);outline-offset:1px}'
    + '.chip{width:27px;height:27px;border-radius:50%;display:grid;place-items:center;font-size:13px;font-weight:700;'
    + 'color:#fff;background:#002FA7;border-color:#002FA7;cursor:pointer;padding:0;line-height:1;user-select:none}'
    + '.chip:hover{background:#002688}'
    + '@media (prefers-color-scheme:dark){.chip{background:#3d6dff;border-color:#3d6dff;color:#fff}.chip:hover{background:#5b84ff}}';

  function make(tag, cls, text) {
    const el = document.createElement(tag);
    el.className = cls;
    if (text != null) el.textContent = text;
    return el;
  }
  // Exactly one .chip .card .body .close .copy in the shadow root, mounted while shown.
  function mount() {
    if (layer?.root.isConnected) return layer;
    const root = document.createElement('div');
    root.id = 'paitr-quick-root';
    root.setAttribute('data-paitr-ignore', '1');
    root.setAttribute('data-paitr-owned', '1');
    root.setAttribute('translate', 'no');
    root.lang = api.targetLang;
    const sh = root.attachShadow({ mode: 'open' });
    const style = document.createElement('style');
    style.textContent = CSS;
    const card = make('div', 'card');
    card.setAttribute('role', 'group');
    card.setAttribute('aria-label', 'PAI-TR 划词翻译');
    card.hidden = true;
    const head = make('div', 'head');
    const tag = make('span', 'tag', '译');
    const close = make('button', 'close', '×');
    close.type = 'button';
    close.setAttribute('aria-label', '关闭翻译结果');
    close.title = '关闭（Esc）';
    const label = make('span', 'label');
    head.append(tag, label, close);
    const body = make('div', 'body');
    body.tabIndex = 0;
    body.setAttribute('aria-live', 'polite');
    const foot = make('div', 'foot');
    const copy = make('button', 'copy', '复制');
    copy.type = 'button';
    foot.appendChild(copy);
    card.append(head, body, foot);
    const chip = make('button', 'chip', '译');
    chip.type = 'button';
    chip.setAttribute('aria-label', '翻译所选文字');
    chip.title = '翻译所选文字';
    chip.hidden = true;
    for (const b of [close, copy, chip]) b.addEventListener('mousedown', (e) => e.preventDefault());
    sh.addEventListener('click', e => e.stopPropagation());
    close.addEventListener('click', dismiss);
    chip.addEventListener('click', e => {
      if (!e.isTrusted || !active || !isCurrent(active)) return;
      translate(active);
    });
    copy.addEventListener('click', copyCard);
    sh.append(style, card, chip);
    document.documentElement.appendChild(root);
    layer = { root, card, label, body, foot, copy, chip };
    return layer;
  }

  function place() {
    frame = 0;
    if (!active || !layer) return;
    const box = layer.chip.hidden ? layer.card : layer.chip;
    const visible = r => r.width && r.height && r.bottom > 0 && r.top < innerHeight
      && r.left < innerWidth && r.right > 0;
    const rect = active.rect || [...active.range.getClientRects()].filter(visible).at(-1);
    if (!rect || !visible(rect) || !active.anchor.isConnected) return dismiss();
    const margin = 8;
    const maxLeft = document.documentElement.clientWidth - box.offsetWidth - margin;
    const left = (rect.left + rect.right - box.offsetWidth) / 2;
    const above = rect.top - margin - box.offsetHeight;
    const below = rect.bottom + margin;
    const maxTop = innerHeight - box.offsetHeight - margin;
    const preferAbove = box === layer.chip || below > maxTop;
    box.style.left = Math.round(Math.max(margin, Math.min(left, maxLeft))) + 'px';
    box.style.top = Math.round(Math.max(margin, preferAbove && above >= margin ? above : Math.min(below, maxTop))) + 'px';
  }

  function render(kind, text) {
    const ui = mount();
    ui.chip.hidden = true;
    ui.card.hidden = false;
    ui.card.dataset.kind = kind;
    ui.label.textContent = active.hover ? '悬浮翻译' : '划词翻译';
    ui.body.textContent = text;
    ui.body.scrollTop = 0;
    ui.foot.hidden = kind !== 'result';
    ui.copy.textContent = '复制';
    place();
  }

  async function copyCard(event) {
    if (!event.isTrusted) return;
    const ui = layer;
    try {
      await navigator.clipboard.writeText(ui.body.textContent);
      ui.copy.textContent = '已复制';
    } catch {
      ui.copy.textContent = '请选中译文复制';
    }
  }

  function dismiss() {
    clearTimeout(hoverTimer);
    cancelAnimationFrame(frame);
    frame = 0;
    active = null;
    layer?.root.remove();
    layer = null;
    observer.disconnect();
  }

  function watch(job) {
    dismiss();
    active = job;
    observer.observe(document.body, { childList: true, characterData: true, subtree: true });
    if (job.text.length > MAX_CHARS) {
      render('notice', '内容过长，请缩小选择范围（最多 500 字）。');
      return;
    }
    if (job.hover) return translate(job);
    mount().chip.hidden = false;
    place();
  }

  async function translate(job) {
    const source = api.resolveSource({ plainForLang: job.text }, job.anchor, preferred);
    if (source !== 'en' && source !== 'ja') return render('notice', '请选择英文或日文。');
    render('loading', '翻译中…');
    try {
      const health = await chrome.runtime.sendMessage({ type: 'PAI_TR_HEALTH' });
      if (job !== active) return;
      if (!health?.ok) throw new Error('请先启动 PAI-R 本机服务，再试一次。');
      if (!isCurrent(job)) return dismiss();
      const { revision, model } = health.result;
      const response = await chrome.runtime.sendMessage({
        type: 'PAI_TR_TRANSLATE', text: job.text, source, target: api.targetLang, revision,
        domain: globalThis.__PAITR_DOMAINS__?.resolve(job.text)
      });
      if (job !== active) return;
      if (!isCurrent(job)) return dismiss();
      if (response?.stale) throw new Error('本机模型已更新，请重新翻译。');
      if (!response?.ok) throw new Error(response?.error || '翻译失败，请重试。');
      const result = response.result;
      if (result.model !== model || result.revision !== revision) throw new Error('本机模型已更新，请重新翻译。');
      render('result', result.translation.trim());
    } catch (error) {
      if (job === active) render('error', error.message || '翻译失败，请重试。');
    }
  }

  function onSelection() {
    if (dragging || document.activeElement === layer?.root) return;
    const source = selection();
    if (!source) {
      if (active && !active.hover) dismiss();
      return;
    }
    if (active && !active.hover && active.text === source.text && active.anchor === source.anchor) return;
    watch(source);
  }

  function cancelHover() {
    clearTimeout(hoverTimer);
    if (active?.hover && layer?.card.dataset.kind === 'loading') dismiss();
  }

  function scheduleHover() {
    clearTimeout(hoverTimer);
    if (!pointer || dragging) return;
    hoverTimer = setTimeout(() => {
      const source = hoverSource();
      if (!source) return;
      if (active?.hover && source.anchor === active.anchor && source.text === active.text) return;
      watch(source);
    }, HOVER_MS);
  }

  function onMove(event) {
    if (!event.isTrusted) return;
    pointer = { x: event.clientX, y: event.clientY };
    if (active?.hover && layer?.card.dataset.kind === 'loading') {
      const r = active.rect;
      if (pointer.x < r.left || pointer.x > r.right || pointer.y < r.top - 2 || pointer.y > r.bottom + 2) cancelHover();
    }
    if (event.altKey && !event.ctrlKey && !event.metaKey && !event.buttons) scheduleHover();
    else clearTimeout(hoverTimer);
  }

  function onKey(event) {
    if (!event.isTrusted) return;
    if (event.key === 'Escape' && active) {
      event.preventDefault();
      event.stopPropagation();
      dismiss();
    } else if (event.key === 'Alt' && !event.repeat && !event.ctrlKey && !event.metaKey) {
      scheduleHover();
    } else if (event.key !== 'Alt') {
      clearTimeout(hoverTimer);
    }
  }

  function refresh() {
    if (frame || !active) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      if (!active || !isCurrent(active)) return dismiss();
      if (active.hover) {
        const rect = [...active.line.getClientRects()].find(r => r.width && r.height && r.bottom > 0 && r.top < innerHeight);
        if (!rect) return dismiss();
        active.rect = rect;
      }
      place();
    });
  }
  const observer = new MutationObserver(refresh);

  function disable() {
    listeners?.abort();
    listeners = null;
    dragging = false;
    pointer = null;
    dismiss();
  }

  function configure(enabled, language) {
    disable();
    preferred = ['en', 'ja'].includes(language) ? language : 'auto';
    if (!enabled) return;
    listeners = new AbortController();
    const opts = { signal: listeners.signal, capture: true };
    document.addEventListener('selectionchange', onSelection, opts);
    document.addEventListener('mousedown', event => {
      if (event.target === layer?.root) return;
      dragging = true;
      dismiss();
    }, opts);
    document.addEventListener('mouseup', () => {
      if (!dragging) return;
      dragging = false;
      onSelection();
    }, opts);
    document.addEventListener('keydown', onKey, opts);
    document.addEventListener('keyup', event => { if (event.key === 'Alt') cancelHover(); }, opts);
    document.addEventListener('mousemove', onMove, opts);
    document.addEventListener('mouseleave', event => {
      if (event.target === document) { pointer = null; cancelHover(); }
    }, opts);
    document.addEventListener('scroll', () => { cancelHover(); refresh(); }, opts);
    document.addEventListener('visibilitychange', () => { if (document.hidden) cancelHover(); }, opts);
    window.addEventListener('resize', refresh, opts);
    window.addEventListener('blur', () => { dragging = false; cancelHover(); }, { signal: listeners.signal });
    window.addEventListener('pagehide', disable, opts);
    onSelection();
  }

  return { configure, disable, state: () => ({ enabled: !!listeners, preferred }) };
};
