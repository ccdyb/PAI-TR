// PAI-TR in-page controller. Injected on demand by the popup (manual trigger only).
(() => {
  if (window.__PAITR_LOADED__) return;
  window.__PAITR_LOADED__ = true;

  const TARGET_LANG = 'zh-CN';
  const MAX_CHUNK = 350;          // keep each model request short to avoid timeouts
  const CACHE_LIMIT = 500;        // bounded in-memory page-session cache
  const MAX_ITEMS = 2000;
  const MAX_DIRTY = 400;
  const MAX_CANDIDATES = 5000;
  const SUBTREE_SCAN_LIMIT = 100;
  const REQUEST_TIMEOUT_MS = 65000;
  const STATUS_FADE_MS = 1550;
  const layout = globalThis.__PAITR_LAYOUT__;
  const domains = globalThis.__PAITR_DOMAINS__;

  const isGmail = location.hostname === 'mail.google.com';
  const MAIL_BODY = '.a3s,.ii.gt';
  const MAIL_BLOCK = 'div,p,td,th,li,blockquote,dd,dt,h1,h2,h3,h4,h5,h6,section,article,header,footer,'
    + 'figcaption,caption,address,center,[role="paragraph"]';
  function mailBody(el) {
    return isGmail && el?.closest?.(MAIL_BODY);
  }

  const POST_BODY_SELECTOR = 'blockquote.postMessage,.post .postMessage,.post .post-body,.postbody .content,'
    + '.message-body .bbWrapper,[itemprop="commentText"]';
  const CONTENT_SELECTOR = POST_BODY_SELECTOR + ',p,h1,h2,h3,h4,h5,h6,li,blockquote,dd,dt,figcaption,summary,td,th,caption,'
    + '.gs_rs,.abstract,.abstract-content,[role="paragraph"],[role="heading"],[role="listitem"]'
    + (isGmail ? ',' + MAIL_BODY : '');
  const CONTROL_SELECTOR = 'button,[role="button"],[role="tab"],[role="menuitem"]';
  const UI_SELECTOR = CONTROL_SELECTOR + ',a,label,[role="link"]';
  const FORM_CONTROL_SELECTOR = 'input,select,textarea,[contenteditable]:not([contenteditable="false"]),'
    + '[role="textbox"],[role="combobox"]';
  const PROTECTED_TOKEN_SELECTOR = '.model-name,[data-model-name]';
  const NO_TRANSLATE_SELECTOR = '[translate="no"],.notranslate,[data-no-translate],'
    + '.post .postNum,.post .backlink,.postMessage a.quotelink,'
    + '.html5-video-player,#movie_player,.ytp-caption-segment,.caption-window,.ytp-caption-window-container,'
    + '.bpx-player-container,.bilibili-player,.bpx-player-subtitle-panel-text,.bilibili-player-video-subtitle-content,.player-timedtext-text-container,'
    + '.brand,.branding,.brand-name,.site-brand,.site-logo,.brand-logo,.logo,[data-brand],[data-logo]';
  const CHROME_SELECTOR = 'nav,header,aside,footer,[role="navigation"],[role="toolbar"],[role="tablist"],'
    + '[role="menu"],[role="menubar"]';
  const INLINE_TOKEN_TAGS = new Set(['CODE', 'KBD', 'SAMP', 'MATH', 'VAR']);
  const INLINE_TOKEN_SELECTOR = 'code,kbd,samp,math,var,.katex,.MathJax,mjx-container,[data-math],.formula,.equation';
  const SVG_NAMESPACE = 'http://www.w3.org/2000/svg';
  const SKIP_CONTENT_TAGS = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'TEXTAREA', 'SELECT', 'OPTION',
    'OPTGROUP', 'INPUT', 'BUTTON', 'PRE', 'IFRAME', 'OBJECT', 'EMBED', 'SVG', 'CANVAS', 'FORM', 'DIALOG',
    'IMG', 'VIDEO', 'AUDIO', 'SOURCE', 'TRACK', 'META', 'LINK']);
  const SKIP_SUBTREE_SELECTOR = 'pre,code,script,style,noscript,template,input,textarea,select,option,optgroup,'
    + 'iframe,object,embed,dialog,svg,canvas,img,video,audio,source,track,br,hr';
  const BLOCK_TAGS = new Set(['ADDRESS', 'ARTICLE', 'ASIDE', 'BLOCKQUOTE', 'DD', 'DIV', 'DL', 'DT', 'FIELDSET',
    'FIGCAPTION', 'FIGURE', 'FOOTER', 'FORM', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'HEADER', 'HR', 'LI', 'MAIN',
    'NAV', 'OL', 'P', 'PRE', 'SECTION', 'TABLE', 'TBODY', 'TD', 'TFOOT', 'TH', 'THEAD', 'TR', 'UL']);
  const EDITABLE_SELECTOR = '[contenteditable]:not([contenteditable="false"]),[role="textbox"],[role="combobox"]';
  const ZERO_WIDTH = /[\u200b-\u200d\u2060\ufeff]/g;
  const WRAPPERS = [['[[', ']]'], ['{{', '}}'], ['⟦', '⟧'], ['⟪', '⟫'], ['⟬', '⟭'], ['⦃', '⦄'],
    ['⟮', '⟯'], ['⦗', '⦘'], ['〖', '〗'], ['〔', '〕'], ['【', '】']];
  const BRAND_NAMES = new Set([
    'openai', 'anthropic', 'google', 'gemini', 'microsoft', 'azure', 'meta', 'mistral', 'mixtral',
    'deepseek', 'xai', 'amazon', 'aws', 'nvidia', 'apple', 'github', 'hugging face', 'huggingface',
    'cohere', 'perplexity', 'groq', 'openrouter', 'ollama', 'llama', 'claude', 'chatgpt', 'gpt',
    'copilot', 'windows', 'macos', 'linux', 'chrome', 'chromium', 'firefox', 'safari', 'ios',
    'iphone', 'ipad', 'youtube', 'linkedin', 'whatsapp', 'telegram', 'discord', 'slack', 'notion',
    'docker', 'kubernetes', 'javascript', 'typescript', 'python', 'java', 'golang', 'rust', 'kotlin',
    'swift', 'react', 'angular', 'svelte', 'tailwind', 'stripe', 'vercel', 'saas', 'paas', 'iaas',
    'gemma', 'qwen', 'phi', 'sonnet', 'opus', 'haiku'
  ]);
  const MODEL_WORDS = new Set([
    ...BRAND_NAMES,
    'pro', 'mini', 'max', 'lite', 'ultra', 'flash', 'turbo', 'nano', 'micro', 'plus', 'preview',
    'beta', 'alpha', 'instruct', 'chat', 'base', 'thinking', 'reasoning', 'latest', 'vision'
  ]);
  const UPPER_UI_WORDS = new Set([
    'open', 'close', 'save', 'cancel', 'submit', 'search', 'settings', 'help', 'next', 'back',
    'more', 'show', 'hide', 'edit', 'copy', 'share', 'send', 'buy', 'pay', 'login', 'log in',
    'logout', 'log out', 'sign in', 'sign up', 'done', 'apply', 'reset', 'filter', 'sort', 'view',
    'all', 'none', 'new', 'free', 'low', 'high', 'min', 'max', 'menu', 'home', 'about', 'contact',
    'delete', 'update', 'create', 'add', 'remove', 'yes', 'no', 'on', 'off', 'auto', 'light', 'dark',
    'models', 'frontier', 'code only', 'version', 'upgrade', 'start', 'stop', 'run', 'play', 'pause',
    'download', 'upload', 'refresh', 'reload', 'confirm', 'continue', 'skip', 'previous'
  ]);
  const PRODUCT_STOPWORDS = new Set([
    'version', 'versions', 'release', 'update', 'upgrade', 'download', 'install', 'requires',
    'require', 'supports', 'support', 'using', 'with', 'for', 'from', 'to', 'in', 'on', 'of',
    'and', 'or', 'the', 'a', 'an', 'is', 'are', 'be', 'now', 'get', 'try', 'see', 'learn',
    'read', 'more', 'less', 'free', 'plan', 'pricing', 'price', 'available', 'new', 'latest',
    'current', 'old', 'newer', 'previous', 'stars', 'star', 'rating', 'ratings', 'reviews',
    'review', 'users', 'user', 'items', 'item', 'results', 'result', 'minutes', 'minute', 'mins',
    'hours', 'hour', 'days', 'day', 'seconds', 'second', 'percent', 'off', 'save', 'saved',
    'faster', 'slower', 'speed', 'times', 'tokens', 'token', 'words', 'word', 'characters',
    'chars', 'pages', 'lines', 'files', 'models', 'network', 'service', 'online', 'today'
  ]);

  const state = {
    mode: 'idle',            // idle | running | done | paused | error | cleared
    preferred: 'auto',       // auto | en | ja
    source: null,            // en | ja | mixed
    total: 0,
    completed: 0,
    failed: 0,
    pending: 0,
    error: '',
    errorCode: '',           // '', 'chinese', 'empty', 'stopped', 'placeholder', 'translate', ...
    model: '',
    revision: null,
    truncated: false,
    items: [],
    epoch: 0,
    reqSeq: 0,
    orderSeq: 0,
    configGeneration: 0,
    follow: false,
    pumpTimer: null,
    mutationTimer: null,
    active: null
  };

  let cache = new Map();
  let records = new Set();
  let elItems = new WeakMap();
  let observer = null;
  let listenersBound = false;
  let dirty = new Set();
  let dirtyOverflow = false;
  let cleanupNeeded = false;
  let quick = null;

  // ---------- status host (created but attached only when needed) ----------
  const host = document.createElement('div');
  host.id = 'paitr-status-host';
  host.setAttribute('data-paitr', '1');
  host.setAttribute('data-paitr-status', '1');
  host.style.cssText = 'position:fixed;left:50%;transform:translateX(-50%);bottom:14px;z-index:2147483647;'
    + 'font:12px/1.5 system-ui,"Microsoft YaHei",sans-serif;pointer-events:none;max-width:min(84vw,340px);'
    + 'background:rgba(27,39,46,.94);color:white;border-radius:16px;padding:5px 13px;'
    + 'box-shadow:0 0 0 1px #ffffff30,0 2px 8px #0002;display:none;white-space:normal;';
  const hostText = document.createElement('div');
  hostText.setAttribute('data-paitr', '1');
  hostText.setAttribute('data-paitr-status', '1');
  hostText.style.cssText = 'white-space:pre-wrap;word-break:break-word;';
  host.appendChild(hostText);
  let hostAttached = false;
  let statusFadeTimer = null;
  let statusHideTimer = null;

  function clearStatusTimers() {
    if (statusFadeTimer) { clearTimeout(statusFadeTimer); statusFadeTimer = null; }
    if (statusHideTimer) { clearTimeout(statusHideTimer); statusHideTimer = null; }
  }
  function showStatus(text, opts) {
    if (!hostAttached && document.documentElement) {
      document.documentElement.appendChild(host);
      hostAttached = true;
    }
    clearStatusTimers();
    host.style.transition = 'none';
    host.style.opacity = '1';
    hostText.textContent = text;
    host.style.display = 'block';
    if (opts && opts.autoHide) {
      statusFadeTimer = setTimeout(() => {
        statusFadeTimer = null;
        host.style.transition = 'opacity 0.45s ease';
        host.style.opacity = '0';
        statusHideTimer = setTimeout(() => {
          statusHideTimer = null;
          hideStatus();
        }, 500);
      }, STATUS_FADE_MS);
    }
  }
  function hideStatus() {
    clearStatusTimers();
    host.style.transition = 'none';
    host.style.opacity = '1';
    host.style.display = 'none';
  }
  function removeStatusHost() {
    clearStatusTimers();
    host.style.transition = 'none';
    host.style.opacity = '1';
    host.style.display = 'none';
    if (host.parentNode) host.parentNode.removeChild(host);
    hostAttached = false;
  }

  // ---------- small helpers ----------
  const norm = (s) => String(s == null ? '' : s).replace(/\u00a0/g, ' ').replace(ZERO_WIDTH, '').trim();
  function countOccurrences(hay, needle) {
    if (!needle) return 0;
    return hay.split(needle).length - 1;
  }
  function escapeRegExp(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }
  function classifyLangValue(v) {
    const s = String(v || '').toLowerCase().trim().replace(/_/g, '-');
    if (!s || s === 'und' || s === 'unknown') return null;
    if (/^(zh|cmn|wuu|yue|hak|nan|hans|hant|chinese)([-;,\s]|$)/.test(s) || s === '中文') return 'zh';
    if (/^(ja|jpn|jp|japanese)([-;,\s]|$)/.test(s) || s === '日本語') return 'ja';
    if (/^(en|eng|english)([-;,\s]|$)/.test(s)) return 'en';
    return null;
  }
  function explicitLang(el) {
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.body && cur !== document.documentElement) {
      if (cur.hasAttribute && cur.hasAttribute('lang')) {
        const l = classifyLangValue(cur.getAttribute('lang'));
        if (l) return l;
      }
      cur = cur.parentElement;
    }
    return null;
  }
  function pageLang() {
    if (document.body) {
      const l = classifyLangValue(document.body.getAttribute('lang'));
      if (l) return l;
    }
    if (document.documentElement) {
      const l = classifyLangValue(document.documentElement.getAttribute('lang'));
      if (l) return l;
    }
    const meta = document.querySelector('meta[http-equiv="content-language" i]');
    if (meta) {
      const l = classifyLangValue(meta.getAttribute('content'));
      if (l) return l;
    }
    return null;
  }
  function analyzeTextLang(text) {
    let kana = 0, cjk = 0, latin = 0;
    for (const ch of text) {
      const cp = ch.codePointAt(0);
      if (/\s/.test(ch) || /[0-9]/.test(ch)) continue;
      if ((cp >= 0x3040 && cp <= 0x309f) || (cp >= 0x30a0 && cp <= 0x30ff)
        || (cp >= 0xff66 && cp <= 0xff9f) || (cp >= 0x31f0 && cp <= 0x31ff)) {
        kana++;
      } else if ((cp >= 0x4e00 && cp <= 0x9fff) || (cp >= 0x3400 && cp <= 0x4dbf)
        || (cp >= 0xf900 && cp <= 0xfaff) || (cp >= 0x20000 && cp <= 0x2a6df)) {
        cjk++;
      } else if ((cp >= 0x41 && cp <= 0x5a) || (cp >= 0x61 && cp <= 0x7a)
        || (cp >= 0x00c0 && cp <= 0x024f)) {
        latin++;
      }
    }
    if (kana > 0) return 'ja';
    if (latin > 0) {
      if (cjk > 0 && cjk >= latin * 0.8) return 'zh';
      return 'en';
    }
    if (cjk > 0) return 'zh';
    return null;
  }
  function hasLatinLetter(text) {
    for (const ch of text) {
      const cp = ch.codePointAt(0);
      if ((cp >= 0x41 && cp <= 0x5a) || (cp >= 0x61 && cp <= 0x7a)
        || (cp >= 0x00c0 && cp <= 0x024f)) {
        return true;
      }
    }
    return false;
  }
  function resolveSource(ext, el, preferred) {
    const heur = analyzeTextLang(ext.plainForLang);
    if (!heur) return null;
    const explicit = explicitLang(el);
    const pureZh = heur === 'zh' && !hasLatinLetter(ext.plainForLang);
    if (preferred === 'en' || preferred === 'ja') {
      // Pure Chinese is never sent, even with a manual language selection.
      if (pureZh) {
        if (explicit === 'ja' || (!explicit && pageLang() === 'ja')) return 'ja';
        return 'zh';
      }
      return preferred;
    }
    // A pure Chinese paragraph must not be translated just because an ancestor
    // declares lang="en" (or another language).
    if (pureZh) {
      if (explicit === 'ja' || (!explicit && pageLang() === 'ja')) return 'ja';
      return 'zh';
    }
    if (explicit === 'en' || explicit === 'ja') return explicit;
    if (heur === 'en' || heur === 'ja') return heur;
    if (explicit === 'zh') return 'zh';
    // Kanji-only text on a Japanese page should not be mistaken for Chinese.
    if (pageLang() === 'ja' && !hasLatinLetter(ext.plainForLang)) return 'ja';
    return 'zh';
  }

  const OWN_SELECTOR = '[data-paitr-owned],[data-paitr],[data-paitr-ignore],#paitr-status-host,#paitr-quick-root,#paitr-float-host,#paitr-caption-host';
  function isOwnElement(el) {
    return !!el?.closest?.(OWN_SELECTOR);
  }
  function isOwnNode(node) {
    return isOwnElement(node?.nodeType === 1 ? node : node?.parentElement);
  }
  function inEditable(el) {
    if (!el) return false;
    if (el.isContentEditable) return true;
    return !!(el.closest && el.closest(EDITABLE_SELECTOR));
  }
  function tagNameOf(el) {
    if (!el) return '';
    return String(el.localName || el.tagName || '').toUpperCase();
  }
  // Regions that must never produce or look through a candidate (hidden, editable, chrome).
  function inHardSkipContext(el) {
    if (!el || !el.closest) return true;
    if (el.closest(OWN_SELECTOR)) return true;
    if (el.closest('[role="textbox"],[role="combobox"]')) return true;
    if (inEditable(el)) return true;
    if (el.closest('[hidden],[aria-hidden="true"],[inert]')) return true;
    if (isNoTranslateElement(el)) return true;
    if (el.closest(PROTECTED_TOKEN_SELECTOR)) return true;
    const det = el.closest('details');
    // A closed <details> still renders its first <summary>; only the rest is hidden.
    if (det && !det.open && el !== det) {
      const summary = det.querySelector(':scope > summary');
      if (!summary || !summary.contains(el)) return true;
    }
    return false;
  }
  function inSkippedContext(el) {
    if (!el || !el.closest) return true;
    if (inHardSkipContext(el)) return true;
    if (el.closest(SKIP_SUBTREE_SELECTOR)) return true;
    if (el.closest(INLINE_TOKEN_SELECTOR)) return true;
    return false;
  }
  function isElementVisible(el) {
    if (!el || !el.isConnected) return false;
    if (el.hidden) return false;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (cur.hidden) return false;
      if (cur !== el && cur.getAttribute && cur.getAttribute('aria-hidden') === 'true') return false;
      let cs;
      try { cs = getComputedStyle(cur); } catch (e) { cs = null; }
      if (cs && (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse' || cs.opacity === '0')) {
        return false;
      }
      if (cur === document.documentElement) break;
      cur = cur.parentElement;
    }
    let r;
    try { r = el.getBoundingClientRect(); } catch (e) { return false; }
    return r.width > 0 && r.height > 0;
  }
  function isInlineToken(el) {
    if (!el || el.nodeType !== 1) return false;
    if (INLINE_TOKEN_TAGS.has(tagNameOf(el))) return true;
    if (matchesSelector(el, PROTECTED_TOKEN_SELECTOR)) return true;
    try { return el.matches && el.matches(INLINE_TOKEN_SELECTOR); } catch (e) { return false; }
  }
  function isSkippedElementContent(el) {
    if (!el || el.nodeType !== 1) return true;
    if (el.hidden) return true;
    if (el.getAttribute && el.getAttribute('aria-hidden') === 'true') return true;
    if (el.hasAttribute && el.hasAttribute('inert')) return true;
    if (el.isContentEditable) return true;
    if (el.matches && el.matches(EDITABLE_SELECTOR)) return true;
    // SVG elements keep their lowercase tagName in HTML documents and must never
    // leak chart labels, values or model names into surrounding text.
    if (el.namespaceURI === SVG_NAMESPACE) return true;
    if (SKIP_CONTENT_TAGS.has(tagNameOf(el))) return true;
    if (isNoTranslateElement(el)) return true;
    if (matchesSelector(el, CONTROL_SELECTOR)) return true;
    let cs;
    try { cs = getComputedStyle(el); } catch (e) { cs = null; }
    if (cs && (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse' || cs.opacity === '0')) {
      return true;
    }
    return false;
  }
  function getTokenOriginal(el) {
    // textContent alone would copy hidden spans, form values and scripts into a visible translation.
    const parts = [];
    const visit = node => {
      if (node.nodeType === Node.TEXT_NODE) { parts.push(node.nodeValue || ''); return; }
      if (node.nodeType !== Node.ELEMENT_NODE) return;
      if (node !== el && (isOwnElement(node) || isSkippedElementContent(node) ||
          node.matches('annotation,annotation-xml,details:not([open])'))) return;
      if (node.localName === 'br') parts.push('\n');
      else for (const child of node.childNodes) visit(child);
    };
    visit(el);
    return norm(parts.join('')).replace(/\r\n?/g, '\n');
  }
  function chooseWrapper(allText) {
    for (const [o, c] of WRAPPERS) {
      if (!allText.includes(o) && !allText.includes(c)) return { open: o, close: c };
    }
    for (let k = 0; k < 8; k++) {
      const o = '⟦'.repeat(k + 1) + 'PAITR';
      const c = '⟧'.repeat(k + 1);
      if (!allText.includes(o) && !allText.includes(c)) return { open: o, close: c };
    }
    return { open: '⟦', close: '⟧' };
  }
  function makePreview(original) {
    let p = original.replace(/\s+/g, ' ').trim();
    if (p.length > 120) p = p.slice(0, 117) + '…';
    return p;
  }

  // ---------- candidate classification (shared by full scan, dirty updates and analysis) ----------
  function matchesSelector(el, sel) {
    try { return !!(el && el.nodeType === 1 && el.matches && el.matches(sel)); } catch (e) { return false; }
  }
  function isNoTranslateElement(el) {
    if (!el || !el.closest) return false;
    try {
      // Gmail can disable browser translation on the application shell. Preserve
      // exclusions in the message itself, including individual signatures and links.
      const excluded = el.closest(NO_TRANSLATE_SELECTOR);
      const body = mailBody(el);
      if (excluded && (!body || body.contains(excluded) || !excluded.matches('.notranslate,[translate="no"]'))) return true;
      const tr = el.closest('[translate]');
      if (tr && (!body || body.contains(tr)) && String(tr.getAttribute('translate') || '').trim().toLowerCase() === 'no') return true;
    } catch (e) { /* ignore */ }
    return false;
  }
  function isModelNameElement(el) {
    try { return !!(el && el.closest && el.closest(PROTECTED_TOKEN_SELECTOR)); } catch (e) { return false; }
  }
  function isBlockLikeTag(tag) {
    return BLOCK_TAGS.has(tag) || tag === 'DETAILS';
  }
  function hasContentDescendant(el) {
    if (!el || !el.querySelectorAll) return false;
    let list;
    try { list = el.querySelectorAll(CONTENT_SELECTOR); } catch (e) { return false; }
    for (let i = 0; i < list.length; i++) {
      const n = list[i];
      if (isOwnElement(n)) continue;
      if (inSkippedContext(n)) continue;
      return true;
    }
    return false;
  }
  function hasContentAncestor(el) {
    let cur = el && el.parentElement;
    while (cur && cur !== document.body && cur.nodeType === 1) {
      if (isOwnElement(cur) || inSkippedContext(cur)) { cur = cur.parentElement; continue; }
      if (matchesSelector(cur, CONTENT_SELECTOR)) return true;
      cur = cur.parentElement;
    }
    return false;
  }
  // A list item or similar container is skipped when it holds a heading or
  // paragraph. Plain blocks inside it, such as a mail body, still need their own translation.
  function coveredByEligibleContent(el) {
    let cur = el && el.parentElement;
    while (cur && cur !== document.body && cur.nodeType === 1) {
      if (isOwnElement(cur) || inSkippedContext(cur)) { cur = cur.parentElement; continue; }
      if (matchesSelector(cur, CONTENT_SELECTOR) && isEligibleCandidate(cur)) return true;
      cur = cur.parentElement;
    }
    return false;
  }
  function hasUiAncestor(el) {
    let cur = el && el.parentElement;
    while (cur && cur !== document.body && cur.nodeType === 1) {
      if (isOwnElement(cur) || inSkippedContext(cur)) { cur = cur.parentElement; continue; }
      if (matchesSelector(cur, UI_SELECTOR)) return true;
      if (matchesSelector(cur, CONTENT_SELECTOR)) return false;
      cur = cur.parentElement;
    }
    return false;
  }
  function hasOwnTextOutsideUi(el) {
    let text = '';
    const visit = (node) => {
      if (node.nodeType === 3) { text += node.nodeValue || ''; return; }
      if (node.nodeType !== 1) return;
      if (node !== el && (isOwnElement(node) || isSkippedElementContent(node))) return;
      if (node !== el && (matchesSelector(node, UI_SELECTOR) || matchesSelector(node, CONTROL_SELECTOR))) return;
      for (let i = 0; i < node.childNodes.length; i++) visit(node.childNodes[i]);
    };
    visit(el);
    return text.trim().length > 0;
  }
  function hasVisibleText(el) {
    if (!el || el.nodeType !== 1) return false;
    const stack = [];
    for (let i = el.childNodes.length - 1; i >= 0; i--) stack.push(el.childNodes[i]);
    while (stack.length) {
      const node = stack.pop();
      if (node.nodeType === 3) {
        if (node.nodeValue && node.nodeValue.replace(ZERO_WIDTH, '').trim()) return true;
        continue;
      }
      if (node.nodeType !== 1) continue;
      if (isOwnElement(node) || isSkippedElementContent(node)) continue;
      if (isInlineToken(node)) {
        if (getTokenOriginal(node)) return true;
        continue;
      }
      for (let i = node.childNodes.length - 1; i >= 0; i--) stack.push(node.childNodes[i]);
    }
    return false;
  }
  function genericCandidateAllowed(el) {
    if (!el || el.nodeType !== 1) return false;
    if (tagNameOf(el) === 'FORM') return false;
    const stack = [];
    for (let i = 0; i < el.children.length; i++) stack.push(el.children[i]);
    let uiCount = 0;
    while (stack.length) {
      const e = stack.pop();
      if (isOwnElement(e)) continue;
      if (inSkippedContext(e)) continue;
      if (matchesSelector(e, CONTROL_SELECTOR)) {
        // Icon-only buttons are chrome: keep the text that sits beside them.
        if (!hasVisibleText(e)) continue;
        return false;
      }
      if (matchesSelector(e, CONTENT_SELECTOR) || matchesSelector(e, FORM_CONTROL_SELECTOR)) return false;
      if (isBlockLikeTag(tagNameOf(e))) return false;
      if (matchesSelector(e, 'a,label,[role="link"]')) {
        uiCount++;
        if (uiCount >= 2) return false;
      }
      for (let i = 0; i < e.children.length; i++) stack.push(e.children[i]);
    }
    if (uiCount > 0 && !hasOwnTextOutsideUi(el)) return false;
    return true;
  }
  function findGenericCandidateAncestor(el) {
    if (!el || el.nodeType !== 1) return null;
    let cur = el;
    let owner = null;
    while (cur && cur !== document.body && cur.nodeType === 1) {
      if (isOwnElement(cur)) return owner;
      if (inSkippedContext(cur)) return owner;
      if (matchesSelector(cur, CONTENT_SELECTOR) || matchesSelector(cur, UI_SELECTOR)) break;
      if (genericCandidateAllowed(cur)) owner = cur;
      else if (isBlockLikeTag(tagNameOf(cur))) break;
      cur = cur.parentElement;
    }
    return owner;
  }
  function hasAcceptedGenericAncestor(el) {
    return !!findGenericCandidateAncestor(el && el.parentElement);
  }
  function isEligibleCandidate(el) {
    if (!el || el.nodeType !== 1 || isOwnElement(el)) return false;
    if (mailBody(el)) return el.matches(MAIL_BLOCK) && !el.closest(CONTROL_SELECTOR);
    const isContent = matchesSelector(el, CONTENT_SELECTOR);
    const isControl = matchesSelector(el, CONTROL_SELECTOR);
    const isUi = matchesSelector(el, UI_SELECTOR);
    // Imageboards wrap published posts in a single bulk-deletion form.
    if (!isUi && el.closest('form') && !el.closest(POST_BODY_SELECTOR)) return false;
    if (isContent) return !hasContentDescendant(el);
    if (isControl) {
      if (hasContentDescendant(el)) return false;
      if (hasUiAncestor(el)) return false;
      return true;
    }
    if (isUi) {
      if (hasContentDescendant(el)) return false;
      if (hasContentAncestor(el)) return false;
      if (hasUiAncestor(el)) return false;
      if (hasAcceptedGenericAncestor(el)) return false;
      return true;
    }
    if (coveredByEligibleContent(el)) return false;
    if (hasUiAncestor(el)) return false;
    if (!genericCandidateAllowed(el)) return false;
    if (hasAcceptedGenericAncestor(el)) return false;
    return true;
  }
  function isHeadingCandidate(el) {
    return matchesSelector(el, 'h1,h2,h3,h4,h5,h6,[role="heading"]');
  }
  function shouldSkipNumericBadge(el) {
    if (matchesSelector(el, UI_SELECTOR) || isHeadingCandidate(el)) return true;
    if (matchesSelector(el, CONTENT_SELECTOR)) return false;
    try { return !!(el && el.closest && el.closest(CHROME_SELECTOR)); } catch (e) { return false; }
  }
  function computeCompact(el, plainText) {
    if (mailBody(el)) return false;
    if (matchesSelector(el, UI_SELECTOR) || isHeadingCandidate(el)) return true;
    try { if (el.closest && el.closest('article')) return false; } catch (e) { /* ignore */ }
    const text = String(plainText || '');
    const short = !!text && text.length <= 80 && !/[\r\n]/.test(text) && !/[.!?。！？]$/.test(text);
    if (matchesSelector(el, CONTENT_SELECTOR)) {
      let inChrome = false;
      try { inChrome = !!(el.closest && el.closest(CHROME_SELECTOR)); } catch (e) { inChrome = false; }
      return inChrome && short;
    }
    return short;
  }
  function isNumericBadgeElement(el) {
    if (!el || el.nodeType !== 1) return false;
    if (matchesSelector(el, UI_SELECTOR)) return false;
    try {
      if (el.querySelector(CONTENT_SELECTOR + ',' + UI_SELECTOR + ',' + FORM_CONTROL_SELECTOR)) return false;
    } catch (e) { return false; }
    const txt = getTokenOriginal(el);
    if (!txt) return false;
    return /^[\d\s.,:%+\-–—/|#()]+$/.test(txt) || /^\d[\d.,]*\s*[kKmMbB]$/.test(txt);
  }
  function shouldSkipTranslatable(text, el) {
    const t = String(text || '').trim();
    if (!t) return true;
    if (isModelNameElement(el) || isNoTranslateElement(el)) return true;
    // Let CJK/kana text go through the normal language resolver so Chinese-page detection is unaffected.
    if (/[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]/.test(t)) return false;
    if (!/[A-Za-z\u00c0-\u024f]/.test(t)) return true;
    const lower = t.toLowerCase().replace(/\s+/g, ' ');
    if (BRAND_NAMES.has(lower)) return true;
    if (/^[A-Za-z]$/.test(t)) return true;
    const compactNoSpace = t.replace(/\s+/g, '');
    if (/^(?:[A-Za-z]\.){2,}$/.test(compactNoSpace)) return true;
    if (/^(?:vs|etc|approx|incl|excl|fig|cf)\.?$/i.test(t)) return true;
    const alphaTokens = t.match(/[A-Za-z\u00c0-\u024f]+/g) || [];
    if (alphaTokens.length) {
      const allUpper = alphaTokens.every((w) => w === w.toUpperCase());
      const alphaLen = alphaTokens.join('').length;
      if (allUpper && alphaLen <= 10 && !UPPER_UI_WORDS.has(lower)) return true;
    }
    const tokens = t.split(/\s+/).filter(Boolean)
      .map((tok) => tok.replace(/^[^A-Za-z0-9]+|[^A-Za-z0-9]+$/g, ''))
      .filter(Boolean);
    const hasVersionLike = tokens.some((tok) => (/[A-Za-z]/.test(tok) && /\d/.test(tok)) || /\d+\.\d+/.test(tok));
    const hasModelWord = tokens.some((tok) => MODEL_WORDS.has(tok.toLowerCase()));
    const hasNumber = tokens.some((tok) => /^\d+$/.test(tok));
    const allModelLike = tokens.every((tok) => {
      if (/\d+\.\d+/.test(tok)) return true;
      if (/[A-Za-z]/.test(tok) && /\d/.test(tok)) return true;
      if (/^\d+$/.test(tok)) return true;
      if (MODEL_WORDS.has(tok.toLowerCase())) return true;
      if (/^[A-Za-z]+$/.test(tok) && tok === tok.toUpperCase()) return true;
      return false;
    });
    if (hasVersionLike) {
      if (allModelLike) return true;
      if (!mailBody(el) && tokens.length <= 6 && !/[.!?。！？](?:\s|$)/.test(t)
        && !tokens.some((tok) => PRODUCT_STOPWORDS.has(tok.toLowerCase()))) return true;
    }
    if (hasModelWord && hasNumber) {
      if (allModelLike) return true;
    }
    return false;
  }
  function collectCandidateElements(root) {
    const out = [];
    let truncated = false;
    if (!root || root.nodeType !== 1) return { list: out, truncated };
    const pushCandidate = (el) => {
      if (out.length >= MAX_CANDIDATES) { truncated = true; return; }
      out.push(el);
    };
    // Discover messages independently of the inbox list and its scan limit.
    // Each block owns its inline text; nested blocks get their own translation.
    if (isGmail) {
      const inside = mailBody(root);
      const bodies = inside ? [root] : root.querySelectorAll(MAIL_BODY);
      for (const body of bodies) {
        if (!inside && body.matches('.ii.gt') && body.querySelector('.a3s')) continue;
        if (inSkippedContext(body)) continue;
        if (!body.getClientRects().length && getComputedStyle(body).display !== 'contents') continue;
        if (body.matches(MAIL_BLOCK)) pushCandidate(body);
        for (const block of body.querySelectorAll(MAIL_BLOCK)) {
          if (truncated) break;
          if (!inSkippedContext(block)) pushCandidate(block);
        }
      }
      if (inside) return { list: out, truncated };
    }
    const visitChildren = (el, insideContent) => {
      if (out.length >= MAX_CANDIDATES) { truncated = true; return; }
      const children = el.children;
      for (let i = 0; i < children.length; i++) {
        if (out.length >= MAX_CANDIDATES) { truncated = true; return; }
        visit(children[i], insideContent);
      }
    };
    const visit = (el, insideContent) => {
      if (!el || el.nodeType !== 1) return;
      if (out.length >= MAX_CANDIDATES) { truncated = true; return; }
      if (isOwnElement(el)) return;
      if (isGmail && el.matches(MAIL_BODY)) return;
      if (inSkippedContext(el)) return;
      if (isGmail && getComputedStyle(el).display === 'none') return;
      if (matchesSelector(el, CONTENT_SELECTOR)) {
        pushCandidate(el);
        visitChildren(el, true);
        return;
      }
      if (matchesSelector(el, UI_SELECTOR)) {
        if (insideContent) {
          if (matchesSelector(el, CONTROL_SELECTOR)) {
            if (hasContentDescendant(el)) visitChildren(el, true);
            else if (hasVisibleText(el)) pushCandidate(el);
          }
          return;
        }
        if (hasContentDescendant(el)) {
          visitChildren(el, false);
          return;
        }
        if (!hasVisibleText(el)) return;
        pushCandidate(el);
        return;
      }
      if (insideContent) {
        if (!coveredByEligibleContent(el) && genericCandidateAllowed(el)) {
          pushCandidate(el);
          return;
        }
        visitChildren(el, true);
        return;
      }
      if (genericCandidateAllowed(el)) {
        pushCandidate(el);
        return;
      }
      visitChildren(el, false);
    };
    if (root === document.body) {
      visitChildren(root, false);
    } else {
      if (isOwnElement(root) || inSkippedContext(root)) return { list: out, truncated };
      let insideContent = false;
      let insideUi = false;
      let cur = root.parentElement;
      while (cur && cur !== document.body && cur.nodeType === 1) {
        if (inSkippedContext(cur)) { insideUi = true; break; }
        if (matchesSelector(cur, CONTENT_SELECTOR)) insideContent = true;
        if (matchesSelector(cur, UI_SELECTOR)) { insideUi = true; break; }
        cur = cur.parentElement;
      }
      if (!insideUi) {
        visit(root, insideContent);
      } else if (matchesSelector(root, CONTENT_SELECTOR)) {
        pushCandidate(root);
        visitChildren(root, true);
      }
    }
    return { list: out, truncated };
  }

  // ---------- extraction (never mutates the original DOM) ----------
  function extractText(el, opts) {
    const mail = mailBody(el);
    const pieces = [];
    let curText = '';
    let lastWasSpace = true;
    const flush = () => {
      if (curText) {
        pieces.push({ type: 'text', value: curText });
        curText = '';
      }
    };
    const addText = (raw) => {
      if (!raw) return;
      for (const ch of raw) {
        if (/\s/.test(ch)) {
          if (!lastWasSpace) { curText += ' '; lastWasSpace = true; }
        } else {
          curText += ch;
          lastWasSpace = false;
        }
      }
    };
    const addSpace = () => {
      if (!lastWasSpace) { curText += ' '; lastWasSpace = true; }
    };
    const walk = (node, isRoot) => {
      if (node.nodeType === 3) { addText(node.nodeValue || ''); return; }
      if (node.nodeType !== 1) return;
      const e = node;
      if (!isRoot) {
        if (isOwnElement(e)) return;
        if (mail && e.matches(MAIL_BLOCK)) { addSpace(); return; }
        if (isSkippedElementContent(e)) return;
        if (isInlineToken(e)) {
          const orig = getTokenOriginal(e);
          if (orig) {
            flush();
            pieces.push({ type: 'token', original: orig });
            lastWasSpace = false;
          }
          return;
        }
        if (opts && opts.skipNumericBadge && isNumericBadgeElement(e)) return;
        if (tagNameOf(e) === 'BR') { addSpace(); return; }
        if (tagNameOf(e) === 'DETAILS' && !e.open) {
          const summary = Array.from(e.children).find((c) => tagNameOf(c) === 'SUMMARY');
          if (summary) walk(summary, false);
          return;
        }
      }
      const children = e.childNodes;
      for (let i = 0; i < children.length; i++) walk(children[i], false);
      if (!isRoot && BLOCK_TAGS.has(tagNameOf(e))) addSpace();
    };
    walk(el, true);
    flush();

    while (pieces.length && pieces[0].type === 'text') {
      pieces[0].value = pieces[0].value.replace(/^\s+/, '');
      if (!pieces[0].value) pieces.shift(); else break;
    }
    while (pieces.length && pieces[pieces.length - 1].type === 'text') {
      pieces[pieces.length - 1].value = pieces[pieces.length - 1].value.replace(/\s+$/, '');
      if (!pieces[pieces.length - 1].value) pieces.pop(); else break;
    }
    if (!pieces.length) return null;
    const plain = pieces.filter((p) => p.type === 'text').map((p) => p.value).join('').trim();
    if (!plain) return null;

    const hay = pieces.map((p) => (p.type === 'text' ? p.value : p.original)).join('');
    const wrapper = chooseWrapper(hay);
    const tokens = [];
    let composed = '';
    let idx = 0;
    for (const p of pieces) {
      if (p.type === 'text') {
        composed += p.value;
      } else {
        const preview = makePreview(p.original);
        p.placeholder = wrapper.open + (idx++) + ':' + preview + wrapper.close;
        tokens.push(p);
        composed += p.placeholder;
      }
    }
    composed = composed.replace(/^\s+|\s+$/g, '');
    if (!composed) return null;
    return { composed, plainForLang: plain, tokens };
  }

  function analyzeElement(el, preferred) {
    if (!el || !el.isConnected) return { kind: 'invalid' };
    if (inSkippedContext(el) || inEditable(el)) return { kind: 'invalid' };
    if (!isElementVisible(el)) return { kind: 'invalid' };
    if (isNoTranslateElement(el) || isModelNameElement(el)) return { kind: 'invalid' };
    if (!isEligibleCandidate(el)) return { kind: 'invalid' };
    const ext = extractText(el, { skipNumericBadge: shouldSkipNumericBadge(el) });
    if (!ext) return { kind: 'invalid' };
    const src = resolveSource(ext, el, preferred);
    if (!src) return { kind: 'invalid' };
    if (src === 'zh') return { kind: 'chinese' };
    if (shouldSkipTranslatable(ext.plainForLang, el)) return { kind: 'invalid' };
    const compact = computeCompact(el, ext.plainForLang);
    return {
      kind: 'ok',
      composed: ext.composed,
      plainForLang: ext.plainForLang,
      tokens: ext.tokens,
      source: src,
      compact
    };
  }

  function itemSignature(info) {
    return [info.source, info.composed, info.tokens.map((t) => t.original).join('\u0002'),
      info.compact ? '1' : '0'].join('\u0001');
  }

  // ---------- chunking (safe boundaries, placeholders stay atomic) ----------
  function buildChunks(composed, tokens) {
    const atoms = [];
    if (!tokens || tokens.length === 0) {
      for (const ch of composed) atoms.push({ s: ch, atomic: false, token: null });
    } else {
      const tokenMap = new Map();
      for (const t of tokens) tokenMap.set(t.placeholder, t);
      const re = new RegExp(tokens.map((t) => escapeRegExp(t.placeholder)).join('|'), 'g');
      let last = 0;
      let m;
      while ((m = re.exec(composed))) {
        const text = composed.slice(last, m.index);
        for (const ch of text) atoms.push({ s: ch, atomic: false, token: null });
        const tok = tokenMap.get(m[0]);
        atoms.push({ s: m[0], atomic: true, token: tok });
        last = m.index + m[0].length;
      }
      const tail = composed.slice(last);
      for (const ch of tail) atoms.push({ s: ch, atomic: false, token: null });
    }
    const chunks = [];
    let i = 0;
    while (i < atoms.length) {
      let len = 0;
      let j = i;
      let lastSentence = -1;
      let lastSpace = -1;
      let lastComma = -1;
      while (j < atoms.length) {
        const a = atoms[j];
        if (j > i && len + a.s.length > MAX_CHUNK) break;
        len += a.s.length;
        j++;
        if (!a.atomic) {
          if (/[.!?;。！？；\n]/.test(a.s)) lastSentence = j;
          else if (/\s/.test(a.s)) lastSpace = j;
          else if (/[,、，:：]/.test(a.s)) lastComma = j;
        }
      }
      let end = j;
      if (j < atoms.length) {
        if (lastSentence > i && lastSentence <= j) end = lastSentence;
        else if (lastSpace > i && lastSpace <= j) end = lastSpace;
        else if (lastComma > i && lastComma <= j) end = lastComma;
      }
      if (end <= i) end = i + 1;
      const slice = atoms.slice(i, end);
      const rawText = slice.map((a) => a.s).join('');
      const text = rawText.trim();
      if (text) {
        const chunkTokens = [];
        for (const a of slice) if (a.atomic && a.token) chunkTokens.push(a.token);
        let fallbackText = text;
        for (const t of chunkTokens) {
          fallbackText = fallbackText.split(t.placeholder).join(t.original);
        }
        chunks.push({
          text,
          tokens: chunkTokens,
          fallbackText,
          fallbackTried: false,
          translation: '',
          done: false
        });
      }
      i = end;
    }
    return chunks;
  }

  // ---------- records ----------
  function applyRecordStyle(rec, kind) {
    layout.style(rec, kind);
  }
  function insertRecord(item) {
    if (!item?.el?.isConnected || !item.el.parentNode) return null;
    if (item.record?.isConnected) return item.record;
    if (item.record) removeItemRecord(item);
    const rec = document.createElement('span');
    rec.setAttribute('data-paitr-owned', '1');
    rec.setAttribute('lang', TARGET_LANG);
    if (item.compact) rec.setAttribute('aria-hidden', 'true');
    if (!layout.place(item, rec, mailBody(item.el))) return null;
    records.add(rec);
    item.record = rec;
    return rec;
  }
  function ensurePendingRecord(item) {
    const rec = insertRecord(item);
    if (!rec) return;
    rec.setAttribute('data-paitr', '1');
    rec.setAttribute('data-paitr-owned', '1');
    rec.setAttribute('lang', TARGET_LANG);
    rec.removeAttribute('data-paitr-error');
    rec.removeAttribute('data-paitr-paused');
    rec.setAttribute('data-paitr-pending', '1');
    rec.textContent = '翻译中…';
    applyRecordStyle(rec, 'pending');
  }
  function ensurePausedRecord(item) {
    const rec = insertRecord(item);
    if (!rec) return;
    rec.removeAttribute('data-paitr');
    rec.removeAttribute('data-paitr-pending');
    rec.removeAttribute('data-paitr-error');
    rec.setAttribute('data-paitr-paused', '1');
    rec.setAttribute('data-paitr-owned', '1');
    rec.setAttribute('lang', TARGET_LANG);
    rec.textContent = '已中断（未翻译）';
    applyRecordStyle(rec, 'pending');
  }
  function normalizeShown(text) {
    return String(text || '').replace(/\s+/g, ' ').trim();
  }
  function isRedundantTranslation(item, translation) {
    const source = normalizeShown(item && (item.plainForLang || item.composed));
    const shown = normalizeShown(translation);
    if (!source || !shown) return false;
    if (source === shown) return true;
    // A model echo of an already localized line repeats the source instead of translating it.
    const shorter = source.length <= shown.length ? source : shown;
    const longer = source.length <= shown.length ? shown : source;
    return shorter.length >= 8 && longer.includes(shorter) && shorter.length / longer.length >= 0.72;
  }
  function noteRecordAttach(item) {
    item.attachCount++;
    if (item.attachCount > 4) {
      item.holdRecord = true;
      return false;
    }
    return true;
  }
  function completeRecord(item) {
    if (!item || !item.el || !item.el.isConnected) return;
    if (item.redundant || isRedundantTranslation(item, item.translation)) {
      item.redundant = true;
      removeItemRecord(item);
      return;
    }
    const reattaching = !item.record || !item.record.isConnected;
    // Gmail can redraw one message many times during a long session. Limit
    // rapid removal loops, without counting unrelated redraws hours apart.
    if (isGmail && reattaching && Date.now() - item.attachWindow > 1000) {
      item.attachWindow = Date.now();
      item.attachCount = 0;
      item.holdRecord = false;
    }
    if (item.holdRecord) return;
    if (reattaching && item.status === 'done' && item.attachCount && !noteRecordAttach(item)) {
      removeItemRecord(item);
      return;
    }
    if (reattaching && item.status === 'done' && !item.attachCount) item.attachCount = 1;
    const rec = insertRecord(item);
    if (!rec) return;
    rec.setAttribute('data-paitr', '1');
    rec.setAttribute('data-paitr-owned', '1');
    rec.setAttribute('lang', TARGET_LANG);
    rec.removeAttribute('data-paitr-pending');
    rec.removeAttribute('data-paitr-paused');
    rec.removeAttribute('data-paitr-error');
    rec.textContent = item.translation;
    applyRecordStyle(rec, 'done');
  }
  function ensureErrorRecord(item, message) {
    if (!item || !item.el || !item.el.isConnected) {
      removeItemRecord(item);
      return;
    }
    const rec = insertRecord(item);
    if (!rec) return;
    rec.removeAttribute('data-paitr');
    rec.removeAttribute('data-paitr-pending');
    rec.removeAttribute('data-paitr-paused');
    rec.setAttribute('data-paitr-error', '1');
    rec.setAttribute('data-paitr-owned', '1');
    rec.setAttribute('lang', TARGET_LANG);
    rec.textContent = '翻译失败：' + message;
    applyRecordStyle(rec, 'error');
  }
  function removeItemRecord(item) {
    if (!item || !item.record) return;
    const rec = item.record;
    layout.dispose(rec);
    if (rec.isConnected) rec.remove();
    records.delete(rec);
    item.record = null;
  }

  // ---------- item lifecycle ----------
  function createItem(el, info, order) {
    return {
      el,
      order,
      source: info.source,
      signature: itemSignature(info),
      composed: info.composed,
      plainForLang: info.plainForLang,
      tokens: info.tokens,
      chunks: buildChunks(info.composed, info.tokens),
      compact: !!info.compact,
      translation: '',
      status: 'pending',
      error: '',
      errorCode: '',
      record: null,
      redundant: false,
      holdRecord: false,
      attachWindow: 0,
      attachCount: 0,
      gen: 0
    };
  }
  function releaseStaleRequest(item) {
    // A slow response for a removed message must not block the next thread.
    // The response handler rejects any request that is no longer state.active.
    if (state.active?.item !== item) return;
    clearTimeout(state.active.timer);
    state.active = null;
  }
  function resetItemContent(item, info) {
    releaseStaleRequest(item);
    removeItemRecord(item);
    item.gen++;
    item.redundant = false;
    item.holdRecord = false;
    item.attachWindow = 0;
    item.attachCount = 0;
    item.source = info.source;
    item.signature = itemSignature(info);
    item.composed = info.composed;
    item.plainForLang = info.plainForLang;
    item.tokens = info.tokens;
    item.chunks = buildChunks(info.composed, info.tokens);
    item.compact = !!info.compact;
    item.translation = '';
    item.status = 'pending';
    item.error = '';
    item.errorCode = '';
  }
  function retryItem(item) {
    removeItemRecord(item);
    item.gen++;
    item.status = 'pending';
    item.error = '';
    item.errorCode = '';
    for (const ch of item.chunks) {
      if (!ch.done) ch.fallbackTried = false;
    }
  }
  function removeItem(item) {
    releaseStaleRequest(item);
    const idx = state.items.indexOf(item);
    if (idx >= 0) state.items.splice(idx, 1);
    elItems.delete(item.el);
    removeItemRecord(item);
    item.gen++;
  }
  function clearAllItemsAndRecords() {
    layout.reset();
    for (const rec of records) rec.remove();
    records.clear();
    for (const item of state.items) {
      elItems.delete(item.el);
      item.gen++;
      item.record = null;
    }
    state.items = [];
    elItems = new WeakMap();
  }

  // ---------- cache ----------
  function cacheKey(item, text, domain) {
    return JSON.stringify([state.configGeneration, state.revision, state.model || '', item.source,
      TARGET_LANG, text, item.compact ? 1 : 0, domain]);
  }
  function cacheGet(key) {
    if (!cache.has(key)) return undefined;
    const val = cache.get(key);
    cache.delete(key);
    cache.set(key, val);
    return val;
  }
  function cacheSet(key, val) {
    if (cache.has(key)) cache.delete(key);
    while (cache.size >= CACHE_LIMIT) {
      const first = cache.keys().next().value;
      if (first === undefined) break;
      cache.delete(first);
    }
    cache.set(key, val);
  }

  // ---------- validation / restoration ----------
  function validatePlaceholders(raw, tokens) {
    if (!tokens || tokens.length === 0) return { ok: true, text: raw };
    for (const t of tokens) {
      const c = countOccurrences(raw, t.placeholder);
      if (c === 0) return { ok: false, reason: 'missing' };
      if (c > 1) return { ok: false, reason: 'duplicate' };
    }
    let text = raw;
    for (const t of tokens) {
      text = text.split(t.placeholder).join(t.original);
    }
    return { ok: true, text };
  }
  function validateRawTokens(raw, tokens) {
    if (!tokens || tokens.length === 0) return { ok: true, text: raw };
    const expected = new Map();
    for (const t of tokens) {
      expected.set(t.original, (expected.get(t.original) || 0) + 1);
    }
    for (const [orig, need] of expected) {
      const have = countOccurrences(raw, orig);
      if (have < need) return { ok: false, reason: 'missing' };
      if (have > need) return { ok: false, reason: 'duplicate' };
    }
    return { ok: true, text: raw };
  }
  function placeholderMessage(reason) {
    const kind = reason === 'duplicate' ? '译文占位符重复' : '译文占位符丢失';
    return kind + '，已保留原文（请重试）';
  }

  // ---------- queue / scheduler ----------
  function recount() {
    state.total = state.items.length;
    state.completed = state.items.filter((it) => it.status === 'done').length;
    state.failed = state.items.filter((it) => it.status === 'error').length;
    state.pending = state.items.filter((it) => it.status === 'pending' || it.status === 'paused').length;
  }
  function updateSourceSummary() {
    if (!state.items.length) { state.source = null; return; }
    if (state.preferred === 'en' || state.preferred === 'ja') { state.source = state.preferred; return; }
    const set = new Set(state.items.map((it) => it.source));
    if (set.size === 1) state.source = [...set][0];
    else if (set.size > 1) state.source = 'mixed';
    else state.source = null;
  }
  function snapshot() {
    return {
      mode: state.mode,
      preferred: state.preferred,
      quick: quick?.state() ?? null,
      source: state.source,
      total: state.total,
      completed: state.completed,
      failed: state.failed,
      pending: state.pending,
      error: state.error,
      errorCode: state.errorCode,
      model: state.model,
      revision: state.revision,
      fallback: state.items.reduce((n, it) => n + (it.status === 'done' && it.record?.hasAttribute('data-paitr-fallback') ? 1 : 0), 0),
      truncated: state.truncated
    };
  }
  function updateStatus() {
    const trunc = state.truncated ? '（页面内容过多，已达处理上限）' : '';
    if (state.mode === 'running') {
      const tail = (state.failed ? '，失败 ' + state.failed : '') + '，剩余 ' + state.pending;
      showStatus('PAI-TR 翻译中… ' + state.completed + '/' + state.total + tail + trunc);
    } else if (state.mode === 'done' && state.errorCode === 'empty') {
      showStatus('PAI-TR：没有找到可翻译的内容' + trunc, { autoHide: true });
    } else if (state.mode === 'done' && state.errorCode === 'chinese') {
      showStatus('PAI-TR：检测到中文页面，已跳过' + trunc, { autoHide: true });
    } else if (state.mode === 'done') {
      const n = snapshot().fallback;
      showStatus('已翻译 ' + state.completed + ' 项' + (n ? ' · ' + n + ' 项可悬停查看' : '') + trunc, { autoHide: true });
    } else if (state.mode === 'error') {
      showStatus('PAI-TR：' + (state.error || '翻译未全部成功，可重试') + trunc);
    } else if (state.mode === 'paused') {
      showStatus('PAI-TR：已中断，剩余 ' + state.pending + ' 项未翻译' + trunc);
    } else {
      hideStatus();
    }
  }

  function cancelPump() {
    if (state.pumpTimer) {
      clearTimeout(state.pumpTimer);
      state.pumpTimer = null;
    }
  }
  function schedulePump(delay) {
    if (state.mode !== 'running') return;
    if (state.pumpTimer) return;
    const epoch = state.epoch;
    state.pumpTimer = setTimeout(() => {
      state.pumpTimer = null;
      if (state.mode !== 'running' || state.epoch !== epoch) return;
      pump();
    }, delay || 0);
  }
  function cancelActive() {
    state.epoch++;
    cancelPump();
    if (state.active) {
      if (state.active.timer) clearTimeout(state.active.timer);
      state.active = null;
    }
    if (state.mutationTimer) {
      clearTimeout(state.mutationTimer);
      state.mutationTimer = null;
    }
    dirty.clear();
    dirtyOverflow = false;
    cleanupNeeded = false;
  }

  function compareViewport(a, b) {
    let ra, rb;
    try { ra = a.el.getBoundingClientRect(); rb = b.el.getBoundingClientRect(); } catch (e) {
      return a.order - b.order;
    }
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;
    const va = ra.bottom > 0 && ra.top < vh && ra.width > 0 && ra.height > 0;
    const vb = rb.bottom > 0 && rb.top < vh && rb.width > 0 && rb.height > 0;
    if (va !== vb) return va ? -1 : 1;
    if (va && vb && Math.abs(ra.top - rb.top) > 0.5) return ra.top - rb.top;
    return a.order - b.order;
  }
  function pickNextItem() {
    const pending = state.items.filter((it) => it.status === 'pending'
      && it.el && it.el.isConnected && it.chunks.some((c) => !c.done));
    if (!pending.length) return null;
    pending.sort(compareViewport);
    return pending[0];
  }
  function analyzeCurrent(item) {
    if (!item || !item.el || !item.el.isConnected) return { kind: 'unmounted' };
    const info = analyzeElement(item.el, state.preferred);
    if (!info || info.kind !== 'ok') return { kind: 'invalid', info: info || null };
    if (item.source !== info.source || item.signature !== itemSignature(info)) {
      return { kind: 'changed', info };
    }
    return { kind: 'ok', info };
  }
  function handleInvalidItem(item, check) {
    if (!item) return;
    if (check.kind === 'changed') {
      resetItemContent(item, check.info);
    } else {
      removeItem(item);
    }
    recount();
    updateSourceSummary();
    updateStatus();
  }
  function pump() {
    if (state.mode !== 'running' || state.active) return;
    const item = pickNextItem();
    if (!item) { finishRun(); return; }
    const check = analyzeCurrent(item);
    if (check.kind !== 'ok') {
      handleInvalidItem(item, check);
      schedulePump(0);
      return;
    }
    const chunkIndex = item.chunks.findIndex((c) => !c.done);
    if (chunkIndex < 0) {
      maybeCompleteItem(item);
      schedulePump(0);
      return;
    }
    dispatchChunk(item, chunkIndex, false);
  }
  function finishRun() {
    if (state.mode !== 'running' || state.active) return;
    // Virtualized readers routinely detach a paragraph before the mutation batch is processed.
    // Stale elements are not failures and must not disable subsequent incremental updates.
    for (const it of [...state.items]) {
      if (!it.el?.isConnected) removeItem(it);
    }
    updateSourceSummary();
    recount();
    layout.settle();
    if (state.failed > 0) {
      state.mode = 'error';
      if (!state.error) state.error = '有 ' + state.failed + ' 项翻译失败，可重试';
      state.errorCode = state.errorCode || 'translate';
      if (!isGmail) stopFollowing();
    } else {
      state.mode = 'done';
      state.error = '';
      state.errorCode = '';
    }
    updateStatus();
  }

  function maybeCompleteItem(item) {
    if (!item) return;
    if (!item.chunks.every((c) => c.done)) { recount(); updateStatus(); return; }
    const check = analyzeCurrent(item);
    if (check.kind !== 'ok') {
      handleInvalidItem(item, check);
      if (check.kind === 'changed') schedulePump(0);
      return;
    }
    item.translation = item.chunks.map((c) => c.translation).join('');
    item.status = 'done';
    item.error = '';
    item.errorCode = '';
    completeRecord(item);
    recount();
    updateStatus();
  }
  function failItem(item, code, message) {
    item.gen++;
    item.status = 'error';
    item.errorCode = code;
    item.error = message;
    item.translation = '';
    if (item.el && item.el.isConnected) ensureErrorRecord(item, message);
    else removeItemRecord(item);
    if (!state.error) state.error = message;
    else if (!state.error.includes(message)) state.error += '；' + message;
    state.errorCode = code;
    recount();
    updateStatus();
  }


  // Consecutive IDs in repeated sentences are easy to drop or duplicate.
  // Only enforce a numerical invariant when each sentence carries one sequential integer.
  function numberedParts(text) {
    const parts = text.split(/(?<=[.!?。！？])\s+|(?<=[。！？])(?=\S)/u);
    if (parts.length < 3) return null;
    const ids = parts.map(s => s.match(/\d+/g) || []);
    if (ids.some((row, i) => row.length !== 1 || row[0].length > 9 ||
        (i && Number(row[0]) !== Number(ids[i-1][0]) + 1))) return null;
    return { parts, expected: ids.flat().join('|') };
  }
  function acceptNumberedChunk(item, index, raw) {
    const chunk = item.chunks[index];
    if (chunk.tokens.length) return true;
    const pattern = chunk.numberCheck || numberedParts(chunk.text);
    if (!pattern || (raw.normalize('NFKC').match(/\d+/g) || []).join('|') === pattern.expected) return true;
    if (!chunk.numberCheck) {
      const size = Math.ceil(pattern.parts.length / 4);
      const retry = [];
      for (let i = 0; i < pattern.parts.length; i += size) {
        const text = pattern.parts.slice(i, i + size).join(' ');
        retry.push({text, tokens: [], fallbackText: text, fallbackTried: false, translation: '',
          done: false, numberCheck: {expected: text.match(/\d+/g).join('|')}});
      }
      item.chunks.splice(index, 1, ...retry);
    } else {
      failItem(item, 'numbers', '连续编号有增减或错序，已保留原文，请核对。');
    }
    return false;
  }

  function dispatchChunk(item, chunkIndex, fallback) {
    const chunk = item.chunks[chunkIndex];
    if (!chunk) return;
    const check = analyzeCurrent(item);
    if (check.kind !== 'ok') {
      handleInvalidItem(item, check);
      schedulePump(0);
      return;
    }
    const domain = domains?.resolve(chunk.text);
    if (!fallback) {
      const key = cacheKey(item, chunk.text, domain);
      const hit = cacheGet(key);
      if (hit && typeof hit.raw === 'string') {
        const checked = validatePlaceholders(hit.raw, chunk.tokens);
          if (checked.ok && (!chunk.numberCheck ||
            (hit.raw.normalize('NFKC').match(/\d+/g) || []).join('|') === chunk.numberCheck.expected)) {
          chunk.translation = checked.text;
          chunk.done = true;
          if (hit.model) state.model = hit.model;
          maybeCompleteItem(item);
          schedulePump(0);
          return;
        }
        cache.delete(key);
      }
    }
    const text = fallback ? chunk.fallbackText : chunk.text;
    const reqId = ++state.reqSeq;
    const req = {
      id: reqId,
      epoch: state.epoch,
      item,
      chunkIndex,
      fallback: !!fallback,
      gen: item.gen,
      timer: null
    };
    state.active = req;
    if (!item.compact && item.status === 'pending' && (!item.record || !item.record.isConnected)) ensurePendingRecord(item);
    req.timer = setTimeout(() => {
      if (state.active !== req) return;
      req.timer = null;
      state.active = null;
      if (req.epoch !== state.epoch || state.mode !== 'running') return;
      if (state.items.includes(item) && item.gen === req.gen && item.status === 'pending') {
        failItem(item, 'timeout', '请求超时，请重试');
      }
      schedulePump(0);
    }, REQUEST_TIMEOUT_MS);
    let settled = false;
    const finish = (resp) => {
      if (settled) return;
      settled = true;
      if (req.timer) { clearTimeout(req.timer); req.timer = null; }
      if (state.active !== req) return;
      state.active = null;
      if (req.epoch !== state.epoch) return;
      if (state.mode !== 'running') return;
      if (!state.items.includes(item) || item.gen !== req.gen || item.status !== 'pending') {
        schedulePump(0);
        return;
      }
      const check = analyzeCurrent(item);
      if (check.kind !== 'ok') {
        handleInvalidItem(item, check);
        schedulePump(0);
        return;
      }
      handleChunkResponse(item, chunkIndex, req.fallback, resp, domain);
      schedulePump(0);
    };
    try {
      if (!chrome.runtime || typeof chrome.runtime.sendMessage !== 'function') {
        finish({ ok: false, error: '无法连接扩展后台' });
        return;
      }
      chrome.runtime.sendMessage(
        { type: 'PAI_TR_TRANSLATE', text, domain, source: item.source, target: TARGET_LANG,
          compact: !!item.compact, revision: state.revision ?? undefined },
        (resp) => {
          const le = chrome.runtime.lastError;
          if (le) return finish({ ok: false, error: '无法连接扩展后台：' + le.message });
          if (!resp) return finish({ ok: false, error: '扩展后台无响应' });
          finish(resp);
        }
      );
    } catch (e) {
      finish({ ok: false, error: '发送失败：' + ((e && e.message) || '未知错误') });
    }
  }

  function handleChunkResponse(item, chunkIndex, fallback, resp, domain) {
    const chunk = item.chunks[chunkIndex];
    if (!chunk) return;
    if (resp?.stale || (resp?.ok && ((state.revision && resp.result?.revision !== state.revision)
      || (state.model && resp.result?.model !== state.model)))) {
      resetForConfigChange();
      state.mode = 'error';
      state.errorCode = 'revision';
      state.error = '模型已更换或重启，旧译文已清除。请重新翻译。';
      updateStatus();
      return;
    }
    if (!resp || !resp.ok || !resp.result || typeof resp.result.translation !== 'string'
      || !resp.result.translation.trim()) {
      const message = (resp && resp.error) || '翻译失败';
      failItem(item, 'translate', message);
      return;
    }
    const raw = resp.result.translation;
    if (!state.revision && typeof resp.result.revision === 'string') state.revision = resp.result.revision;
    if (!acceptNumberedChunk(item, chunkIndex, raw)) return;
    const model = resp.result && typeof resp.result.model === 'string' && resp.result.model
      ? resp.result.model : state.model;
    if (model) state.model = model;
    if (fallback) {
      const checked = validateRawTokens(raw, chunk.tokens);
      if (checked.ok) {
        chunk.translation = checked.text;
        chunk.done = true;
        chunk.fallbackTried = true;
        maybeCompleteItem(item);
      } else {
        failItem(item, 'placeholder', placeholderMessage(checked.reason));
      }
      return;
    }
    const checked = validatePlaceholders(raw, chunk.tokens);
    if (checked.ok) {
      chunk.translation = checked.text;
      chunk.done = true;
      const key = cacheKey(item, chunk.text, domain);
      cacheSet(key, { raw, model: state.model || '' });
      maybeCompleteItem(item);
      return;
    }
    if (chunk.tokens && chunk.tokens.length > 0 && !chunk.fallbackTried) {
      chunk.fallbackTried = true;
      dispatchChunk(item, chunkIndex, true);
      return;
    }
    failItem(item, 'placeholder', placeholderMessage(checked.reason));
  }

  // ---------- reconciliation / scanning ----------
  function reconcileFull(opts) {
    const collected = collectCandidateElements(document.body);
    const allEls = collected.list;
    let truncated = !!collected.truncated;
    const validMap = new Map();
    let chineseCount = 0;
    for (const el of allEls) {
      if (!el || !el.isConnected) continue;
      const info = analyzeElement(el, state.preferred);
      if (info.kind === 'chinese') { chineseCount++; continue; }
      if (info.kind !== 'ok') continue;
      validMap.set(el, info);
    }
    for (const item of Array.from(state.items)) {
      if (!validMap.has(item.el)) removeItem(item);
    }
    let ord = 0;
    for (const [el, info] of validMap) {
      let item = elItems.get(el);
      if (!item) {
        if (state.items.length >= MAX_ITEMS) { truncated = true; continue; }
        item = createItem(el, info, ord);
        state.items.push(item);
        elItems.set(el, item);
      } else {
        item.order = ord;
        const sig = itemSignature(info);
        if (item.source !== info.source || item.signature !== sig) {
          resetItemContent(item, info);
        } else if (opts && opts.retryErrors && item.status === 'error') {
          retryItem(item);
        } else if (opts && opts.retryPaused && item.status === 'paused') {
          retryItem(item);
        } else if (item.status === 'done') {
          if (opts?.retryErrors) {
            item.holdRecord = false;
            item.attachCount = 0;
          }
          if (!item.record || !item.record.isConnected) completeRecord(item);
        } else if (item.status === 'error') {
          if (!item.record || !item.record.isConnected) ensureErrorRecord(item, item.error || '翻译失败');
        }
      }
      ord++;
    }
    state.truncated = truncated;
    state.orderSeq = Math.max(state.orderSeq, ord);
    recount();
    updateSourceSummary();
    return { chineseCount, translatableCount: validMap.size };
  }

  // ---------- observers / incremental updates ----------
  function addDirty(el) {
    if (!el) return false;
    if (dirtyOverflow) return true;
    if (dirty.size >= MAX_DIRTY) {
      dirtyOverflow = true;
      dirty.clear();
      return true;
    }
    dirty.add(el);
    return true;
  }
  function markDirtyOverflow() {
    dirtyOverflow = true;
    dirty.clear();
  }
  function candidateAncestorOf(node) {
    if (!node) return null;
    const el = node.nodeType === 1 ? node : node.parentElement;
    if (!el || el.nodeType !== 1 || isOwnNode(el)) return null;
    // A hidden node, emptied control, or nested code span can still own a
    // live record. Reconcile its owner even if fresh discovery would skip it.
    if (elItems.has(el)) return el;
    if (mailBody(el)) return el.closest(MAIL_BLOCK);
    if (inSkippedContext(el)) {
      for (let cur = el.parentElement; cur && cur !== document.body; cur = cur.parentElement) {
        if (elItems.has(cur)) return cur;
      }
      // Editing an inline token (code, kbd, math, formula) changes the enclosing
      // paragraph, so route those mutations to its content/generic owner.
      if (inHardSkipContext(el) || !isInlineToken(el)) return null;
      const holder = el.closest(CONTENT_SELECTOR);
      if (holder && !isOwnElement(holder) && !inHardSkipContext(holder)) return holder;
      const generic = findGenericCandidateAncestor(el);
      if (generic && !inHardSkipContext(generic)) return generic;
      return null;
    }
    const control = el.closest ? el.closest(CONTROL_SELECTOR) : null;
    if (control && !isOwnElement(control) && !inSkippedContext(control)
      && !hasContentDescendant(control)) {
      return control;
    }
    const content = el.closest ? el.closest(CONTENT_SELECTOR) : null;
    if (content && !isOwnElement(content) && !inSkippedContext(content)) return content;
    const ui = el.closest ? el.closest(UI_SELECTOR) : null;
    if (ui && !isOwnElement(ui) && !inSkippedContext(ui) && !hasContentDescendant(ui)) {
      const owner = findGenericCandidateAncestor(ui.parentElement);
      return owner || ui;
    }
    return findGenericCandidateAncestor(el);
  }
  // Hiding, collapsing or restyling a container invalidates translations already
  // inserted for the elements it wraps (including aria-hidden / display:none).
  function invalidateItemsWithin(container) {
    if (!container || container.nodeType !== 1 || !state.items.length) return false;
    let touched = false;
    for (const item of state.items) {
      const el = item.el;
      if (!el) continue;
      if (container.contains(el) && addDirty(el)) touched = true;
    }
    return touched;
  }
  function addCandidatesWithin(root) {
    if (!root || root.nodeType !== 1) return false;
    if (isOwnElement(root)) return false;
    if (inSkippedContext(root) && !(isGmail && root.querySelector(MAIL_BODY))) return false;
    let subs = [];
    try { subs = collectCandidateElements(root).list; } catch (e) { subs = []; }
    if (!subs.length) return false;
    if (subs.length > SUBTREE_SCAN_LIMIT) {
      markDirtyOverflow();
      return true;
    }
    let added = false;
    for (let k = 0; k < subs.length; k++) {
      if (isOwnElement(subs[k])) continue;
      if (addDirty(subs[k])) added = true;
    }
    return added;
  }
  function followingPage() {
    return state.follow && (state.mode === 'running' || state.mode === 'done' ||
      (isGmail && state.mode === 'error' && state.failed > 0));
  }
  function removeQuotedTranslations(root) {
    // Gmail may clone the rendered message into an editable reply. Only remove
    // extension-owned copies, never the original quoted text or typed content.
    const selector = 'span[data-paitr-owned="1"][data-paitr-kind]';
    const copies = root.matches(selector) ? [root] : root.querySelectorAll(selector);
    for (const copy of copies) {
      if (!records.has(copy) && inEditable(copy)) copy.remove();
    }
  }
  function onMutations(mutations) {
    if (!followingPage()) return;
    let touched = false;
    for (const m of mutations) {
      if (m.type === 'childList') {
        if (isOwnNode(m.target)) continue;
        if (isGmail) {
          for (const node of m.addedNodes) {
            if (node.nodeType === 1 && !records.has(node)) removeQuotedTranslations(node);
          }
          for (const node of m.removedNodes) {
            if (records.has(node) && !node.isConnected && addDirty(m.target)) touched = true;
          }
        }
        if ([...m.addedNodes, ...m.removedNodes].every(isOwnNode)) continue;
        const targetCand = candidateAncestorOf(m.target);
        let hasNonOwn = false;
        for (const node of m.addedNodes) {
          if (isOwnNode(node)) continue;
          hasNonOwn = true;
          if (node.nodeType === 3) {
            const cand = candidateAncestorOf(node);
            if (cand && addDirty(cand)) touched = true;
          } else if (node.nodeType === 1) {
            if (isOwnElement(node)) continue;
            const cand = candidateAncestorOf(node);
            if (cand && addDirty(cand)) touched = true;
            if (addCandidatesWithin(node)) touched = true;
          }
        }
        if (hasNonOwn && targetCand && addDirty(targetCand)) touched = true;
        for (const node of m.removedNodes) {
          if (isOwnNode(node)) continue;
          if (node.nodeType === 1) {
            cleanupNeeded = true;
            touched = true;
            if (targetCand && addDirty(targetCand)) touched = true;
          } else if (node.nodeType === 3) {
            if (targetCand && addDirty(targetCand)) touched = true;
          }
        }
      } else if (m.type === 'characterData') {
        const parent = m.target && m.target.parentElement;
        if (!parent || isOwnNode(parent)) continue;
        const cand = candidateAncestorOf(parent);
        if (cand && addDirty(cand)) touched = true;
      } else if (m.type === 'attributes') {
        const el = m.target;
        if (!el || el.nodeType !== 1 || isOwnNode(el)) continue;
        if (isGmail && m.attributeName === 'contenteditable' && inEditable(el)) removeQuotedTranslations(el);
        let any = false;
        const cand = candidateAncestorOf(el);
        if (cand && addDirty(cand)) any = true;
        if (addCandidatesWithin(el)) any = true;
        if (invalidateItemsWithin(el)) any = true;
        if (any) touched = true;
      }
    }
    if (touched && !state.mutationTimer) {
      const epoch = state.epoch;
      state.mutationTimer = setTimeout(() => {
        state.mutationTimer = null;
        if (state.epoch !== epoch) return;
        processDirty();
      }, 120);
    }
  }
  function processDirty() {
    if (!followingPage()) {
      dirty.clear();
      dirtyOverflow = false;
      cleanupNeeded = false;
      return;
    }
    const overflow = dirtyOverflow;
    dirtyOverflow = false;
    const dirtyEls = overflow ? [] : Array.from(dirty);
    dirty.clear();
    let changed = false;
    if (overflow) {
      cleanupNeeded = false;
      reconcileFull({ retryErrors: false, retryPaused: false });
      changed = true;
    } else {
      if (cleanupNeeded) {
        cleanupNeeded = false;
        for (const item of Array.from(state.items)) {
          if (!item.el || !item.el.isConnected) {
            removeItem(item);
            changed = true;
          }
        }
      }
      for (const el of dirtyEls) {
        const existing = elItems.get(el);
        if (!el || !el.isConnected) {
          if (existing && state.items.includes(existing)) {
            removeItem(existing);
            changed = true;
          }
          continue;
        }
        const info = analyzeElement(el, state.preferred);
        if (info.kind === 'ok') {
          if (existing && state.items.includes(existing)) {
            const sig = itemSignature(info);
            if (existing.source !== info.source || existing.signature !== sig) {
              resetItemContent(existing, info);
              changed = true;
            } else if (existing.status === 'done' && !existing.record?.isConnected) {
              // The page may replace its children with the same text, dropping our span.
              completeRecord(existing);
            }
          } else if (!existing) {
            if (state.items.length >= MAX_ITEMS) {
              state.truncated = true;
              changed = true;
              continue;
            }
            const item = createItem(el, info, ++state.orderSeq);
            state.items.push(item);
            elItems.set(el, item);
            changed = true;
          }
        } else if (existing && state.items.includes(existing)) {
          removeItem(existing);
          changed = true;
        }
      }
    }
    if (!changed) return;
    recount();
    updateSourceSummary();
    if (state.mode === 'done' || state.mode === 'error') {
      if (state.items.some((it) => it.status === 'pending')) {
        state.mode = 'running';
        state.error = '';
        state.errorCode = '';
        updateStatus();
        schedulePump(0);
      } else {
        if (!state.failed) {
          state.mode = 'done';
          state.error = '';
          state.errorCode = '';
        }
        updateStatus();
      }
    } else if (state.mode === 'running') {
      updateStatus();
      schedulePump(0);
    }
  }
  function bindListeners() {
    if (listenersBound) return;
    listenersBound = true;
    const onViewport = () => {
      if (!state.follow) return;
      if (state.mode === 'running') {
        // Priority is re-evaluated from current rects on the next queue round.
        schedulePump(0);
      }
    };
    document.addEventListener('scroll', onViewport, { capture: true, passive: true });
    window.addEventListener('resize', onViewport, { passive: true });
  }
  function startFollowing() {
    state.follow = true;
    bindListeners();
    const root = document.documentElement || document.body;
    if (!root) return;
    if (!observer) {
      observer = new MutationObserver(onMutations);
      observer.observe(root, {
        childList: true,
        subtree: true,
        characterData: true,
        attributes: true,
        attributeFilter: ['hidden', 'style', 'lang', 'class', 'role', 'translate', 'aria-hidden',
          'contenteditable', 'open', 'inert', 'aria-expanded']
      });
    }
  }
  function stopFollowing() {
    state.follow = false;
    if (observer) {
      try { observer.disconnect(); } catch (e) { /* ignore */ }
      observer = null;
    }
    if (state.mutationTimer) {
      clearTimeout(state.mutationTimer);
      state.mutationTimer = null;
    }
    dirty.clear();
    dirtyOverflow = false;
    cleanupNeeded = false;
  }

  // ---------- public page actions ----------
  function translatePage(preferredRaw) {
    let preferred = preferredRaw;
    if (preferred !== 'en' && preferred !== 'ja' && preferred !== 'auto') {
      preferred = 'auto';
    }
    const samePref = preferred === state.preferred;

    if (state.mode === 'running') {
      if (samePref) {
        // Repeated trigger while running: never reset active work or duplicate records.
        reconcileFull({ retryErrors: false, retryPaused: false });
        updateStatus();
        schedulePump(0);
        return;
      }
      cancelActive();
      clearAllItemsAndRecords();
      state.mode = 'idle';
      state.total = 0; state.completed = 0; state.failed = 0; state.pending = 0;
      state.error = ''; state.errorCode = ''; state.source = null;
    } else if (!samePref) {
      // Language switch: old translations belong to the previous source choice.
      cancelActive();
      clearAllItemsAndRecords();
      state.total = 0; state.completed = 0; state.failed = 0; state.pending = 0;
      state.error = ''; state.errorCode = ''; state.source = null;
      state.mode = 'idle';
    }
    state.preferred = preferred;
    state.error = '';
    state.errorCode = '';
    state.truncated = false;
    startFollowing();

    const scan = reconcileFull({ retryErrors: true, retryPaused: true });
    if (state.items.length === 0) {
      cancelActive();
      state.mode = 'done';
      state.total = 0; state.completed = 0; state.failed = 0; state.pending = 0;
      state.source = null;
      state.model = '';
      if (scan.chineseCount > 0) {
        state.errorCode = 'chinese';
        state.error = '检测到中文页面，已跳过';
      } else {
        state.errorCode = 'empty';
        state.error = '没有找到可翻译的正文段落';
      }
      updateStatus();
      return;
    }
    if (state.pending === 0 && state.failed === 0) {
      state.mode = 'done';
      updateStatus();
      return;
    }
    // Retry/resume resets failed items to pending in reconcileFull.
    state.mode = 'running';
    state.epoch++;
    state.error = '';
    state.errorCode = '';
    recount();
    updateStatus();
    schedulePump(0);
  }

  function stop() {
    if (state.mode !== 'running') return snapshot();
    cancelActive();
    stopFollowing();
    state.mode = 'paused';
    for (const item of state.items) {
      if (item.status === 'pending' || item.status === 'paused') {
        item.status = 'paused';
        item.gen++;
        ensurePausedRecord(item);
      }
    }
    recount();
    state.error = '已中断，剩余 ' + state.pending + ' 项未翻译'
      + (state.failed ? '（' + state.failed + ' 段失败）' : '');
    state.errorCode = 'stopped';
    updateStatus();
    return snapshot();
  }

  function clearAll() {
    quick?.disable();
    cancelActive();
    state.revision = null;
    stopFollowing();
    clearAllItemsAndRecords();
    cache = new Map();
    state.configGeneration++;
    state.total = 0; state.completed = 0; state.failed = 0; state.pending = 0;
    state.error = ''; state.errorCode = ''; state.model = ''; state.source = null;
    state.truncated = false;
    state.mode = 'cleared';
    removeStatusHost();
    return snapshot();
  }

  function resetForConfigChange() {
    clearAll();
    state.mode = 'idle';
    return snapshot();
  }

  // ---------- messaging ----------
  domains?.changes.addEventListener('change', resetForConfigChange);
  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (!msg || typeof msg.type !== 'string') return false;
    if (msg.type === 'PAI_TR_QUICK_CONFIG') {
      if (!quick && msg.enabled === true) {
        quick = globalThis.__PAITR_CREATE_QUICK__({
          targetLang: TARGET_LANG,
          contentSelector: CONTENT_SELECTOR,
          uiSelector: UI_SELECTOR,
          inSkippedContext, isElementVisible, resolveSource
        });
      }
      quick?.configure(msg.enabled === true, msg.preferred);
      sendResponse(quick?.state() ?? { enabled: false });
      return false;
    }
    if (msg.type === 'PAI_TR_TRANSLATE') {
      try {
        const revision = typeof msg.revision === 'string' ? msg.revision : null;
        const model = typeof msg.model === 'string' ? msg.model : '';
        if ((revision && state.revision && revision !== state.revision) ||
            (model && state.model && model !== state.model)) resetForConfigChange();
        if (revision) state.revision = revision;
        if (model) state.model = model;
        translatePage(msg.preferred);
      } catch (e) {
        state.error = (e && e.message) || '未知错误';
        state.errorCode = 'translate';
        state.mode = 'error';
        updateStatus();
      }
      sendResponse(snapshot());
      return false;
    }
    if (msg.type === 'PAI_TR_STOP') {
      sendResponse(stop());
      return false;
    }
    if (msg.type === 'PAI_TR_CLEAR') {
      sendResponse(clearAll());
      return false;
    }
    if (msg.type === 'PAI_TR_STATUS') {
      sendResponse(snapshot());
      return false;
    }
    if (msg.type === 'PAI_TR_CONFIG_CHANGED') {
      sendResponse(resetForConfigChange());
      return false;
    }
    return false;
  });
})();
