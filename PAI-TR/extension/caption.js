// PAI-TR video captions. Uses visible page captions when present; otherwise
// captures local 16 kHz mono audio, runs local ASR, and shows source + Chinese.
(() => {
  if (window !== window.top) return;
  if (window.__PAITR_CAPTION__) return;
  window.__PAITR_CAPTION__ = true;
  const domains = globalThis.__PAITR_DOMAINS__;
  const settings = globalThis.__PAITR_CAPTION_SETTINGS__;
  let drag = null;
  let captionDomain = '';

  const CAPTION_SELECTOR = [
    '.ytp-caption-segment',
    '.bpx-player-subtitle-panel-text',
    '.bilibili-player-video-subtitle-content',
    '.player-timedtext-text-container',
    '.caption-window'
  ].join(',');

  const TARGET_RATE = 16000;
  const PCM_CHUNK_SAMPLES = 4000; // 250 ms at 16 kHz
  const MAX_PENDING_ASR_CHUNKS = 6;
  const CAPTION_GRACE_MS = 1200;
  const CAPTURE_SILENCE_FALLBACK_MS = 1600;
  const MAX_ASR_DISPLAY_CHARS = 180;
  const MAX_ASR_TRANSLATE_CHARS = 180;
  const ASR_IDLE_MS = 2500;

  let enabled = false;
  let preferred = 'auto';
  let host = null;
  let sourceEl = null;
  let zhEl = null;
  let modeEl = null;
  let observer = null;
  let timer = 0;
  let rows = [];
  const styleObserver = new MutationObserver(tick);
  let revision = null;
  let reconnectTimer = 0;
  let reconnectDelay = 1000;
  let lastCaptionAt = 0;
  let lastCaptionVideo = null;
  let lastReportedMode = '';
  let lastReportedMessage = '';
  let eventsBound = false;
  let observedVideo = null;
  const resizeObserver = new ResizeObserver(placeOverlay);
  const controlObserver = new MutationObserver(placeOverlay);
  let observedPlayer = null;
  let observedBar = null;
  const originalCaptions = new Set();
  let cueVideo = null;
  let watchedTracks = null;

  let asrState = null;
  let asrStarting = false;
  let asrStartToken = 0;

  class LinearResampler {
    constructor(inputRate, outputRate) {
      this.step = inputRate / outputRate;
      this.buf = new Float32Array(0);
      this.pos = 0;
    }

    process(input) {
      if (!input || !input.length) return new Float32Array(0);
      const buf = new Float32Array(this.buf.length + input.length);
      buf.set(this.buf);
      buf.set(input, this.buf.length);
      const out = [];
      let pos = this.pos;
      while (pos + 1 < buf.length) {
        const i = Math.floor(pos);
        const frac = pos - i;
        out.push(buf[i] * (1 - frac) + buf[i + 1] * frac);
        pos += this.step;
      }
      const keep = Math.min(Math.floor(pos), buf.length);
      this.buf = buf.slice(keep);
      this.pos = pos - keep;
      return Float32Array.from(out);
    }
  }

  function int16ToBase64(samples) {
    const bytes = new Uint8Array(samples.length * 2);
    const view = new DataView(bytes.buffer);
    for (let i = 0; i < samples.length; i++) {
      view.setInt16(i * 2, samples[i], true);
    }
    let binary = '';
    const step = 0x8000;
    for (let offset = 0; offset < bytes.length; offset += step) {
      binary += String.fromCharCode.apply(null, bytes.subarray(offset, offset + step));
    }
    return btoa(binary);
  }

  function sendRuntime(message) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage(message, (reply) => {
          const err = chrome.runtime.lastError;
          if (err) resolve({ ok: false, error: err.message || '扩展后台不可用' });
          else resolve(reply || { ok: false, error: '扩展后台未响应' });
        });
      } catch (err) {
        resolve({ ok: false, error: (err && err.message) || '无法联系扩展后台' });
      }
    });
  }

  function ensureHost() {
    if (host && host.isConnected) return;
    host = document.createElement('div');
    host.id = 'paitr-caption-host';
    host.setAttribute('data-paitr-owned', '1');
    const root = host.attachShadow({ mode: 'open' });
    root.innerHTML = `
      <style>
        :host { all: initial; pointer-events: none; }
        :host(:popover-open) { position: fixed; inset: 0; margin: 0; border: 0; padding: 0; background: transparent; }
        :host::backdrop { pointer-events: none; }
        .box {
          position: fixed; left: 50%; bottom: 72px; transform: translateX(-50%);
          z-index: 2147483645; box-sizing: border-box; width: max-content;
          max-width: min(720px, calc(100vw - 32px)); overflow-wrap: anywhere;
          padding: 5px 12px; border-radius: 6px;
          background: rgba(0, 0, 0, var(--paitr-caption-alpha, .45)); color: #fff;
          text-shadow: 0 1px 3px #000, 0 0 2px #000b;
          translate: 0 var(--control-offset, 0px);
          transition: translate 160ms ease-out;
          font: 16px/1.35 system-ui, "Microsoft YaHei", sans-serif;
          text-align: center; pointer-events: auto; cursor: grab;
          user-select: none; touch-action: none;
        }
        :host([data-dragging]) .box { cursor: grabbing; transition: none; }
        :host([data-only]) .src:not(.untranslated), :host([data-only]) .waiting,
        :host([data-only]) .box:has(.zh.failed),
        :host([data-only]) #box:has(.zh:empty, .waiting:only-child),
        :host([data-only]) .box:has(.zh.pending):not(:has(.untranslated)) { display: none; }
        @media (prefers-reduced-motion: reduce) { .box { transition: none; } }
        .mode { color: #9fc3e8; font-size: 11px; margin-bottom: 2px; }
        .mode[hidden] { display: none; }
        .src, .zh { overflow: hidden; max-height: var(--line-limit, 3lh); }
        .src { color: #d6e0e5; font-size: .84em; }
        .src[hidden] { display: none; }
        .zh { margin-top: 2px; }
        .zh.pending, .tentative { color: #b7c3cc; }
        .zh.error { color: #ffb4a8; }
        .native {
          padding: 3px 9px; line-height: 1.22; transition: none;
          translate: none; transform: none; bottom: auto;
        }
        .native .src { white-space: pre-line; }
        .native .zh { margin-top: 1px; }
        .native .pending { visibility: hidden; }
      </style>
      <div class="box" id="box" hidden>
        <div class="mode" id="mode" hidden></div>
        <div class="src" id="src" hidden></div>
        <div class="zh" id="zh"></div>
      </div>
    `;
    sourceEl = root.getElementById('src');
    zhEl = root.getElementById('zh');
    modeEl = root.getElementById('mode');
    host.toggleAttribute('data-only', !!settings?.translationOnly);
    root.addEventListener('pointerdown', beginDrag);
    host.addEventListener('pointermove', moveDrag);
    host.addEventListener('pointerup', finishDrag);
    host.addEventListener('lostpointercapture', finishDrag);
    for (const type of ['click', 'dblclick']) root.addEventListener(type, event => event.stopPropagation());
    document.documentElement.appendChild(host);
  }

  settings?.changes.addEventListener('change', () => {
    if (!host) return;
    host.toggleAttribute('data-only', settings.translationOnly);
    if (!drag) placeOverlay();
  });

  // Capture on the persistent host so a cue replacement cannot interrupt a drag.
  function beginDrag(event) {
    if (!event.isTrusted || !event.isPrimary || event.button !== 0 || !event.target.closest('.box')) return;
    const video = visibleVideo();
    if (!video) return;
    event.preventDefault();
    event.stopPropagation();
    const boxes = rows.length ? rows.map(row => row.box) : [host.shadowRoot.getElementById('box')];
    const bounds = boxes.filter(box => box.offsetWidth).map(box => box.getBoundingClientRect());
    const left = Math.min(...bounds.map(b => b.left));
    const right = Math.max(...bounds.map(b => b.right));
    const bottom = Math.max(...bounds.map(b => b.bottom));
    drag = { video, id: event.pointerId, dx: (left + right) / 2 - event.clientX, dy: bottom - event.clientY };
    host.setPointerCapture(event.pointerId);
    host.setAttribute('data-dragging', '');
  }

  function moveDrag(event) {
    if (drag?.id !== event.pointerId) return;
    const rect = drag.video.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    // Store the bottom center as fractions of the video, independent of the viewport.
    drag.position = {
      x: Math.max(0, Math.min(1, (event.clientX + drag.dx - rect.left) / rect.width)),
      y: Math.max(0, Math.min(1, (event.clientY + drag.dy - rect.top) / rect.height))
    };
    placeOverlay();
  }

  function finishDrag(event) {
    if (drag?.id !== event.pointerId) return;
    const position = drag.position;
    drag = null;
    host.removeAttribute('data-dragging');
    if (position && event.type === 'pointerup') settings?.savePosition(position);
    else placeOverlay();
  }

  function positionGroup(rect, position, width, height) {
    const left = rect.left + position.x * rect.width - width / 2;
    const top = rect.top + position.y * rect.height - height;
    return {
      left: Math.max(rect.left, Math.min(left, rect.right - width)),
      top: Math.max(rect.top, Math.min(top, rect.bottom - height))
    };
  }

  function visibleVideo() {
    let best = null;
    let area = 0;
    for (const video of document.querySelectorAll('video')) {
      const rect = video.getBoundingClientRect();
      const next = Math.max(0, rect.width) * Math.max(0, rect.height);
      if (next > area && rect.bottom > 0 && rect.top < window.innerHeight &&
          rect.right > 0 && rect.left < window.innerWidth && video.checkVisibility({ visibilityProperty: true })) {
        if (video.closest('#movie_player')) return video;
        best = video;
        area = next;
      }
    }
    return best;
  }

  function watchControls(player, bar) {
    if (player === observedPlayer && bar === observedBar) return;
    controlObserver.disconnect();
    if (observedBar) resizeObserver.unobserve(observedBar);
    observedPlayer = player;
    observedBar = bar;
    const options = { attributeFilter: ['class', 'style', 'hidden', 'aria-hidden'] };
    if (player) controlObserver.observe(player, options);
    if (bar) {
      controlObserver.observe(bar, options);
      resizeObserver.observe(bar);
    }
  }

  function controlOffset(video, rect, inset) {
    const player = video?.closest('#movie_player, .html5-video-player');
    const bar = player?.querySelector('.ytp-chrome-bottom');
    watchControls(player, bar);
    if (!player) {
      // Native video controls do not expose their visibility through the DOM.
      return Math.min(96, Math.max(64, rect.height * .12), rect.height * .23) - inset;
    }
    if (!bar || player.matches('.ytp-autohide, .ytp-hide-controls') ||
        bar.matches('[aria-hidden="true"], [hidden]') || !bar.checkVisibility({ visibilityProperty: true, opacityProperty: true })) {
      return 0;
    }
    const barRect = bar.getBoundingClientRect();
    if (barRect.height <= 0 || barRect.top >= rect.bottom) return 0;
    // The scrubber can sit just above the control bar, outside its bounds.
    const progress = bar.querySelector('.ytp-progress-bar-container')?.getBoundingClientRect();
    const top = progress?.height ? Math.min(barRect.top, progress.top) : barRect.top;
    return Math.max(0, Math.min(rect.height * .4, rect.bottom - top + 10) - inset);
  }

  function placeOverlay() {
    if (!host) return;
    const box = rows[0]?.box || host.shadowRoot.getElementById('box');
    if (box.hidden) return;
    // A fullscreen element paints above all ordinary z-index layers.
    if (document.fullscreenElement && !host.matches(':popover-open')) {
      host.popover = 'manual';
      host.showPopover();
    } else if (!document.fullscreenElement && host.hasAttribute('popover')) {
      host.removeAttribute('popover');
    }
    const video = visibleVideo();
    if (video !== observedVideo) {
      if (observedVideo) resizeObserver.unobserve(observedVideo);
      observedVideo = video;
      if (video) resizeObserver.observe(video);
    }
    const player = video || document.querySelector('#movie_player, .html5-video-player');
    const rect = player?.getBoundingClientRect();
    const visibility = !video && document.querySelector('video') ? 'hidden' : 'visible';
    box.style.visibility = visibility;
    const position = drag?.position || settings?.position;
    if (rows[0]?.positioned) {
      placeRows(video, rect || new DOMRect(0, 0, innerWidth, innerHeight), visibility, position);
      return;
    }
    if (rect) {
      // Animate only the lift above controls, never the position during scrolling.
      box.style.maxWidth = Math.min(1000, rect.width * .94) + 'px';
      box.style.fontSize = Math.max(14, Math.min(28, rect.width * .02)) + 'px';
      box.style.setProperty('--line-limit', rect.height < 300 || !rows.length ? '2lh' : '3lh');
      if (position) {
        const { left, top } = positionGroup(rect, position, box.offsetWidth, box.offsetHeight);
        box.style.setProperty('--control-offset', '0px');
        box.style.left = (left + box.offsetWidth / 2) + 'px';
        box.style.bottom = (innerHeight - top - box.offsetHeight) + 'px';
      } else {
        const inset = Math.max(10, Math.min(28, rect.height * .03));
        const lift = Math.max(controlOffset(video, rect, inset), captionDomain === 'cs2' ? rect.height * .22 - inset : 0);
        box.style.setProperty('--control-offset', -lift + 'px');
        box.style.left = (rect.left + rect.width / 2) + 'px';
        box.style.bottom = (innerHeight - rect.bottom + inset) + 'px';
      }
    }
    // ASR may include a long committed prefix. Keep the newest lines visible.
    const source = rows[0]?.original || sourceEl;
    const translation = rows[0]?.translation || zhEl;
    source.scrollTop = source.scrollHeight;
    translation.scrollTop = translation.scrollHeight;
  }

  function placeRows(video, rect, visibility, position) {
    const inset = Math.min(10, rect.height * .03);
    const controls = controlOffset(video, rect, inset);
    const lift = Math.max(controls, captionDomain === 'cs2' ? rect.height * .22 - inset : 0);
    const bottom = rect.bottom - inset - (position ? 0 : lift);
    const available = Math.max(1, bottom - rect.top - inset);
    const positions = rows.map(row => ({ row, anchor: row.anchor.getBoundingClientRect() }));
    positions.sort((a, b) => b.anchor.bottom - a.anchor.bottom || a.anchor.left - b.anchor.left);
    const size = Math.max(11, Math.min(28, rect.width * .022, available / rows.length / 3));
    for (const { row } of positions) {
      row.box.style.visibility = visibility;
      row.box.style.fontSize = size + 'px';
      row.box.style.maxWidth = rect.width * .94 + 'px';
    }
    // Anchor each pair to the original center. Lift only overlapping columns.
    const placed = [];
    for (const { row, anchor } of positions) {
      const width = row.box.offsetWidth;
      if (!width) continue;
      const height = row.box.offsetHeight;
      const center = anchor.left + anchor.width / 2;
      const left = Math.max(rect.left, Math.min(center - width / 2, rect.right - width));
      let top = Math.min(bottom, anchor.bottom + height * .25) - height;
      for (const other of placed) {
        if (left < other.right && left + width > other.left) top = Math.min(top, other.top - height - 4);
      }
      placed.push({ box: row.box, left, right: left + width, top, height });
    }
    if (!placed.length) return;
    const first = Math.min(...placed.map(item => item.top));
    const last = Math.max(...placed.map(item => item.top + item.height));
    const scale = Math.min(1, available / Math.max(1, last - first));
    const height = (last - first) * scale;
    let offset = Math.max(rect.top + inset, Math.min(first, bottom - height));
    let shift = 0;
    if (position) {
      const left = Math.min(...placed.map(item => item.left));
      const width = Math.max(...placed.map(item => item.right)) - left;
      const target = positionGroup(rect, position, width, height);
      offset = target.top;
      shift = target.left - left;
    }
    for (const item of placed) {
      item.box.style.left = (item.left + shift) + 'px';
      item.box.style.top = offset + (item.top - first) * scale + 'px';
      item.box.style.transformOrigin = 'center top';
      item.box.style.transform = 'scale(' + scale + ')';
    }
  }

  function replaceOriginals(nodes) {
    const originals = new Set(nodes.map(node => node.closest('.caption-window') || node));
    for (const node of originalCaptions) {
      if (!originals.has(node)) {
        node.removeAttribute('data-paitr-caption-source');
        originalCaptions.delete(node);
      }
    }
    for (const node of originals) {
      if (originalCaptions.has(node)) continue;
      node.setAttribute('data-paitr-caption-source', '');
      originalCaptions.add(node);
    }
  }

  function setCueVideo(video) {
    if (cueVideo === video) return;
    cueVideo?.removeAttribute('data-paitr-cue-source');
    cueVideo = video;
    cueVideo?.setAttribute('data-paitr-cue-source', '');
  }

  function watchTracks(tracks) {
    if (tracks === watchedTracks) return;
    if (watchedTracks) {
      watchedTracks.removeEventListener('change', tick);
      watchedTracks.removeEventListener('addtrack', onNewTrack);
      for (const track of watchedTracks) track.removeEventListener('cuechange', tick);
    }
    watchedTracks = tracks;
    if (!tracks) return;
    tracks.addEventListener('change', tick);
    tracks.addEventListener('addtrack', onNewTrack);
    for (const track of tracks) track.addEventListener('cuechange', tick);
  }

  function onNewTrack(event) {
    event.track.addEventListener('cuechange', tick);
    tick();
  }

  function visibleCaptionNodes() {
    const nodes = [];
    const player = visibleVideo()?.closest('#movie_player, .html5-video-player');
    for (const node of (player || document).querySelectorAll(CAPTION_SELECTOR)) {
      if (node.closest('[data-paitr-owned], [data-paitr]')) continue;
      if (node.matches('.caption-window') && node.querySelector('.ytp-caption-segment')) continue;
      if (!node.checkVisibility({ visibilityProperty: true })) continue;
      if (node.innerText?.trim() || (node.matches('.ytp-caption-segment') && node.textContent)) nodes.push(node);
    }
    return nodes;
  }

  function captionText(nodes = visibleCaptionNodes()) {
    const parts = [];
    for (const node of nodes) {
      let content = node.innerText || '';
      if (node.querySelector('[data-paitr-owned], [data-paitr]')) {
        const copy = node.cloneNode(true);
        copy.querySelectorAll('[data-paitr-owned], [data-paitr]').forEach(item => item.remove());
        content = copy.textContent;
      }
      const text = content.replace(/\s+/g, ' ').trim();
      if (text) parts.push(text);
    }
    if (nodes.length) return parts.join(' ');
    const video = visibleVideo();
    if (!video || !video.textTracks) return '';
    const cues = [];
    for (const track of video.textTracks) {
      if (!['subtitles', 'captions'].includes(track.kind) || !track.activeCues) continue;
      for (const cue of track.activeCues) {
        const value = cue.getCueAsHTML?.().textContent ?? String(cue.text || '').replace(/<[^>]+>/g, '');
        const text = value.replace(/\s+/g, ' ').trim();
        if (text) cues.push(text);
      }
    }
    return cues.join(' ');
  }

  function detectSource(text) {
    if (!/\p{L}/u.test(text)) return null;
    if (/[\u3040-\u30ff]/.test(text)) return 'ja';
    if (/\p{Script=Han}/u.test(text) && preferred !== 'ja') return null;
    if (preferred === 'en' || preferred === 'ja') return preferred;
    // PAI-R passes the intact text to its multilingual model for other scripts.
    if (/(?![A-Za-z])\p{L}/u.test(text)) return 'auto';
    return 'en';
  }

  function chooseAsrLanguage() {
    if (preferred === 'en' || preferred === 'ja') return preferred;
    const lang = String((document.documentElement && document.documentElement.lang) || '').toLowerCase();
    return lang.startsWith('ja') ? 'ja' : 'en';
  }

  function fitText(text, max) {
    const value = String(text || '').replace(/\s+/g, ' ').trim();
    if (!value || value.length <= max) return value;
    let tail = value.slice(value.length - max);
    const breakAt = tail.search(/[\s.!?,;:，。！？；：]/);
    if (breakAt >= 0 && breakAt < 36) tail = tail.slice(breakAt + 1);
    return tail.trim();
  }

  function reportCaptionStatus(mode, message) {
    if (mode === lastReportedMode && message === lastReportedMessage) return;
    lastReportedMode = mode;
    lastReportedMessage = message;
    try {
      window.dispatchEvent(new CustomEvent('paitr-caption-status', {
        detail: { mode, message }
      }));
    } catch (err) { /* status is best effort */ }
  }

  function hideOverlay() {
    clearRows();
    replaceOriginals([]);
    if (!host) return;
    const box = host.shadowRoot && host.shadowRoot.getElementById('box');
    if (box) box.hidden = true;
  }

  // All visible speakers share one recovery loop. Re-read the current cue on
  // recovery so a delayed response cannot bring back a previous line.
  function reconnect(reply) {
    if (!reply?.retryable && !reply?.stale) return false;
    if (reconnectTimer || !enabled) return true;
    revision = null;
    if (asrState || asrStarting) stopAsr('disconnected', true);
    hideOverlay();
    reportCaptionStatus('error', reply.stale ? '本机模型已更新，正在重连…' : '本机翻译离线，正在重连。请确认 PAI-R 已启动。');
    const delay = reply.stale && reconnectDelay === 1000 ? 0 : reconnectDelay;
    const pending = setTimeout(async () => {
      const health = document.hidden ? null : await sendRuntime({ type: 'PAI_TR_HEALTH', probeOnly: true });
      if (pending !== reconnectTimer || !enabled) return;
      reconnectTimer = 0;
      if (document.hidden) return;
      if (!health?.ok) {
        reconnect({ retryable: true });
        return;
      }
      revision = health.result?.revision || null;
      tick();
    }, delay);
    reconnectTimer = pending;
    reconnectDelay = Math.min(8000, reconnectDelay * 2);
    return true;
  }

  function clearRows() {
    styleObserver.disconnect();
    setCueVideo(null);
    for (const row of rows) row.box.remove();
    rows = [];
    if (sourceEl) sourceEl.id = 'src';
    if (zhEl) zhEl.id = 'zh';
  }

  function readBlocks(nodes, text) {
    const windows = new Map();
    for (const node of nodes) {
      if (!node.matches('.ytp-caption-segment, .caption-window')) continue;
      const anchor = node.closest('.caption-window') || node.closest('.caption-visual-line') || node;
      if (!windows.has(anchor)) windows.set(anchor, []);
      windows.get(anchor).push(node);
    }
    if (!windows.size) return [{ text, anchor: null, runs: [] }];
    const blocks = [];
    for (const [anchor, segments] of windows) {
      const lines = new Map();
      for (const node of segments) {
        const line = node.closest('.caption-visual-line') || anchor;
        if (!lines.has(line)) lines.set(line, []);
        const value = node.textContent || '';
        const color = getComputedStyle(node).color;
        lines.get(line).push({ value, color });
      }
      // Preserve separate speakers within a window but translate a wrapped
      // sentence as one unit. Changes in word brightness stay within the line.
      const groups = [];
      for (const [line, runs] of lines) {
        const color = runs.find(run => run.value.trim())?.color;
        if (!color) continue;
        const last = groups.at(-1);
        if (last && last.color === color) {
          last.runs.push({ value: '\n', color }, ...runs);
        } else {
          groups.push({ line, runs, color });
        }
      }
      for (const { line, runs } of groups) {
        const value = runs.map(run => run.value).join('').replace(/\s+/g, ' ').trim();
        const position = groups.length > 1 ? line : anchor;
        blocks.push({ text: value, runs, anchor: position, rect: position.getBoundingClientRect() });
      }
    }
    return blocks.sort((a, b) => a.rect.top - b.rect.top || a.rect.left - b.rect.left);
  }

  function newRow() {
    const box = document.createElement('div');
    box.className = 'box';
    const original = document.createElement('div');
    original.className = 'src';
    const translation = document.createElement('div');
    translation.className = 'zh pending';
    translation.textContent = '…';
    box.append(original, translation);
    host.shadowRoot.append(box);
    return { box, original, translation };
  }

  function paintRow(row, block, positioned) {
    row.anchor = block.anchor;
    row.positioned = positioned;
    row.box.classList.toggle('native', positioned);
    const signature = JSON.stringify(block.runs);
    if (row.signature === signature) return;
    row.signature = signature;
    if (!block.runs.length) {
      row.original.textContent = block.text;
      return;
    }
    const fragments = document.createDocumentFragment();
    let brightest = -1;
    for (const { value, color } of block.runs) {
      const span = document.createElement('span');
      span.textContent = value;
      span.style.color = color;
      fragments.append(span);
      // Word-by-word highlighting often alternates bright and dim shades of one hue.
      const strength = Math.max(...(color.match(/\d+/g) || []).slice(0, 3));
      if (value.trim() && strength > brightest) {
        row.translation.style.color = color;
        brightest = strength;
      }
    }
    row.original.replaceChildren(fragments);
  }

  async function translateRow(row, text, source, domain) {
    const lyrics = text.match(/^([♪♫♬\s]*)(.*?)([♪♫♬\s]*)$/u);
    const [, prefix, words, suffix] = lyrics || ['', '', text, ''];
    const resp = await sendRuntime({
      type: 'PAI_TR_TRANSLATE', text: words, source, domain,
      target: 'zh-CN', revision: revision || undefined
    });
    if (!enabled || !rows.includes(row)) return;
    if (reconnect(resp)) return;
    row.translation.classList.remove('pending');
    if (!resp?.ok || !resp.result?.translation) {
      row.error = resp?.error || '字幕翻译失败';
      row.translation.classList.add('failed');
      row.translation.hidden = true;
      reportCaptionStatus('error', row.error);
    } else {
      reconnectDelay = 1000;
      if (resp.result.revision) revision = resp.result.revision;
      row.translation.textContent = prefix + resp.result.translation.trim() + suffix;
    }
    placeOverlay();
  }

  function displayBlocks(nodes, text) {
    const blocks = readBlocks(nodes, text);
    const domain = domains?.resolve(blocks.map(block => block.text).join(' '), visibleVideo());
    captionDomain = domain;
    if (!blocks.some(block => detectSource(block.text))) {
      hideOverlay();
      return;
    }
    ensureHost();
    host.shadowRoot.getElementById('box').hidden = true;
    sourceEl.removeAttribute('id');
    zhEl.removeAttribute('id');
    const previous = rows.slice();
    styleObserver.disconnect();
    const hidden = [];
    rows = blocks.map((block, index) => {
      const source = detectSource(block.text);
      const key = JSON.stringify([source, block.text, domain]);
      const match = previous.findIndex(item => item.key === key);
      const row = match < 0 ? newRow() : previous.splice(match, 1)[0];
      row.key = key;
      row.original.id = index ? 'src-' + index : 'src';
      row.translation.id = index ? 'zh-' + index : 'zh';
      const positioned = !!block.anchor && (blocks.length > 1 || block.anchor.matches('.caption-window'));
      if (row.positioned !== positioned) row.box.removeAttribute('style');
      paintRow(row, block, positioned);
      if (block.anchor) {
        hidden.push(block.anchor);
        styleObserver.observe(block.anchor, { subtree: true, attributeFilter: ['style', 'class'] });
      }
      row.translation.hidden = !source || !!row.error;
      row.original.classList.toggle('untranslated', !source);
      if (source && match < 0) translateRow(row, block.text, source, domain);
      return row;
    });
    for (const row of previous) row.box.remove();
    replaceOriginals(hidden.length ? hidden : nodes);
    setCueVideo(nodes.length ? null : visibleVideo());
    placeOverlay();
  }

  function showAsrMessage(message, isError) {
    if (isError) {
      hideOverlay();
      reportCaptionStatus('error', message);
      return;
    }
    ensureHost();
    captionDomain = domains?.resolve('', visibleVideo());
    const box = host.shadowRoot.getElementById('box');
    box.hidden = false;
    modeEl.hidden = false;
    modeEl.textContent = '本地语音识别';
    sourceEl.textContent = '';
    sourceEl.hidden = true;
    zhEl.textContent = message || '';
    zhEl.classList.add('pending');
    placeOverlay();
  }

  function showAsr(source, stableZh, tentativeZh, isError) {
    ensureHost();
    const box = host.shadowRoot.getElementById('box');
    box.hidden = false;
    modeEl.hidden = true;
    sourceEl.textContent = source || '';
    sourceEl.hidden = !sourceEl.textContent;
    zhEl.textContent = '';
    zhEl.classList.remove('pending');
    zhEl.classList.toggle('error', !!isError);
    if (stableZh) {
      const stable = document.createElement('span');
      stable.textContent = stableZh;
      zhEl.appendChild(stable);
    }
    if (tentativeZh) {
      const tentative = document.createElement('span');
      tentative.className = 'tentative';
      if (tentativeZh === '翻译中…') tentative.classList.add('waiting');
      tentative.textContent = (stableZh ? ' ' : '') + tentativeZh;
      zhEl.appendChild(tentative);
    }
    placeOverlay();
  }

  function schedule() {
    if (!enabled) return;
    if (timer) return;
    timer = setTimeout(() => {
      timer = 0;
      tick();
    }, 120);
  }

  function cleanupMedia(state) {
    if (!state) return;
    if (state.fallbackTimer) {
      clearTimeout(state.fallbackTimer);
      state.fallbackTimer = 0;
    }
    if (state.processor) {
      try { state.processor.onaudioprocess = null; } catch (err) { /* ignore */ }
      try { state.processor.disconnect(); } catch (err) { /* ignore */ }
    }
    try { if (state.sourceNode) state.sourceNode.disconnect(); } catch (err) { /* ignore */ }
    try { if (state.sink) state.sink.disconnect(); } catch (err) { /* ignore */ }
    if (state.stream) {
      try { state.stream.getTracks().forEach((track) => track.stop()); } catch (err) { /* ignore */ }
    }
    if (state.audioCtx) {
      try {
        const closed = state.audioCtx.close();
        if (closed && typeof closed.catch === 'function') closed.catch(() => {});
      } catch (err) { /* ignore */ }
    }
    state.processor = null;
    state.sourceNode = null;
    state.sink = null;
    state.stream = null;
    state.audioCtx = null;
    state.tracks = [];
    state.pending = [];
    state.chunkQueue = [];
  }

  function stopAsr(reason, notify) {
    asrStartToken++;
    asrStarting = false;
    const state = asrState;
    if (!state) return;
    asrState = null;
    state.stopping = true;
    clearTimeout(state.idleTimer);
    if (state.translateTimer) {
      clearTimeout(state.translateTimer);
      state.translateTimer = 0;
    }
    state.committedSeq++;
    state.tentativeSeq++;
    cleanupMedia(state);
    if (notify !== false) {
      sendRuntime({
        type: 'PAI_TR_ASR_STOP',
        sessionId: state.sessionId,
        reason: reason || 'stopped'
      });
    }
  }

  function createAsrState(video, language, sessionId) {
    return {
      video,
      language,
      sessionId,
      mode: null,
      stream: null,
      audioCtx: null,
      sourceNode: null,
      processor: null,
      sink: null,
      tracks: [],
      resampler: null,
      pending: [],
      chunkQueue: [],
      sendingChunk: false,
      heardAudio: false,
      fallbackRequested: false,
      fallbackTimer: 0,
      stopping: false,
      idleTimer: 0,
      lastWords: '',
      transcriptEnd: null,
      expiredEnd: null,
      displayText: '',
      committedSource: '',
      tentativeSource: '',
      committedZh: '',
      tentativeZh: '',
      committedPending: false,
      tentativePending: false,
      committedSeq: 0,
      tentativeSeq: 0,
      translateTimer: 0
    };
  }

  function setupVideoCapture(state, video) {
    let stream = null;
    try {
      if (typeof video.captureStream === 'function') stream = video.captureStream();
      else if (typeof video.mozCaptureStream === 'function') stream = video.mozCaptureStream();
    } catch (err) {
      throw new Error('视频不支持 captureStream');
    }
    if (!stream) throw new Error('视频不支持 captureStream');
    const audioTracks = stream.getAudioTracks ? stream.getAudioTracks() : [];
    if (!audioTracks.length) {
      try { stream.getTracks().forEach((track) => track.stop()); } catch (err) { /* ignore */ }
      throw new Error('视频没有可用的音频轨道');
    }
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) {
      try { stream.getTracks().forEach((track) => track.stop()); } catch (err) { /* ignore */ }
      throw new Error('当前页面不支持 AudioContext');
    }
    let ctx;
    try {
      ctx = new AudioCtx();
      if (ctx.state === 'suspended') {
        const resumed = ctx.resume();
        if (resumed && typeof resumed.catch === 'function') resumed.catch(() => {});
      }
      const source = ctx.createMediaStreamSource(new MediaStream(audioTracks));
      const processor = ctx.createScriptProcessor(2048, 1, 1);
      const sink = ctx.createGain();
      sink.gain.value = 0;
      source.connect(processor);
      processor.connect(sink);
      sink.connect(ctx.destination);
      state.stream = stream;
      state.audioCtx = ctx;
      state.sourceNode = source;
      state.processor = processor;
      state.sink = sink;
      state.tracks = audioTracks.slice();
      state.resampler = new LinearResampler(ctx.sampleRate, TARGET_RATE);
      state.pending = [];
      state.chunkQueue = [];
      state.sendingChunk = false;
      state.processor.onaudioprocess = (event) => {
        if (asrState !== state || state.stopping) return;
        const input = event.inputBuffer.getChannelData(0);
        let peak = 0;
        for (let i = 0; i < input.length; i++) {
          const value = Math.abs(input[i]);
          if (value > peak) peak = value;
        }
        if (peak > 0.0001) state.heardAudio = true;
        const floats = state.resampler.process(input);
        if (!floats.length) return;
        for (let i = 0; i < floats.length; i++) {
          const sample = Math.max(-1, Math.min(1, floats[i]));
          state.pending.push(sample < 0 ? Math.round(sample * 32768) : Math.round(sample * 32767));
        }
        while (state.pending.length >= PCM_CHUNK_SAMPLES) {
          const samples = state.pending.splice(0, PCM_CHUNK_SAMPLES);
          enqueueContentChunk(state, int16ToBase64(new Int16Array(samples)));
        }
      };
      for (const track of state.tracks) {
        track.addEventListener('ended', () => {
          if (asrState === state && state.mode === 'captureStream' && !state.stopping) {
            fallbackToTabCapture(state, '视频音频轨道已结束');
          }
        });
      }
    } catch (err) {
      try { stream.getTracks().forEach((track) => track.stop()); } catch (e) { /* ignore */ }
      if (ctx) {
        try {
          const closed = ctx.close();
          if (closed && typeof closed.catch === 'function') closed.catch(() => {});
        } catch (e) { /* ignore */ }
      }
      throw new Error('无法从视频采集音频');
    }
  }

  function enqueueContentChunk(state, audio) {
    if (asrState !== state || state.stopping) return;
    if (state.chunkQueue.length >= MAX_PENDING_ASR_CHUNKS) state.chunkQueue.shift();
    state.chunkQueue.push(audio);
    pumpContentChunks(state);
  }

  async function pumpContentChunks(state) {
    if (state.sendingChunk || state.stopping || asrState !== state) return;
    state.sendingChunk = true;
    try {
      while (state.chunkQueue.length && !state.stopping && asrState === state) {
        const audio = state.chunkQueue.shift();
        const reply = await sendRuntime({
          type: 'PAI_TR_ASR_PCM_CHUNK',
          sessionId: state.sessionId,
          audio
        });
        if (asrState !== state || state.mode !== 'captureStream') return;
        if (reconnect(reply)) return;
        if (!reply || !reply.ok) {
          const message = (reply && reply.error) || '本地语音识别失败';
          stopAsr('error', true);
          showAsrMessage(message, true);
          return;
        }
      }
    } finally {
      state.sendingChunk = false;
      if (state.chunkQueue && state.chunkQueue.length && !state.stopping && asrState === state) {
        pumpContentChunks(state);
      }
    }
  }

  async function fallbackToTabCapture(state, reason) {
    if (asrState !== state || state.stopping || state.fallbackRequested) return;
    state.fallbackRequested = true;
    if (state.fallbackTimer) {
      clearTimeout(state.fallbackTimer);
      state.fallbackTimer = 0;
    }
    cleanupMedia(state);
    state.mode = 'tabCapture';
    showAsrMessage('正在改用标签页音频采集…', false);
    reportCaptionStatus('asr', '正在语音识别（切换为标签页音频）…');
    const reply = await sendRuntime({
      type: 'PAI_TR_ASR_USE_TAB_CAPTURE',
      sessionId: state.sessionId,
      language: state.language
    });
    if (asrState !== state) return;
    if (!reply || !reply.ok) {
      const message = (reply && reply.error) || '无法采集音频';
      stopAsr('error', false);
      showAsrMessage(message, true);
      return;
    }
    state.mode = 'tabCapture';
    reportCaptionStatus('asr', '正在语音识别（标签页音频）…');
    if (!state.displayText && !state.committedSource && !state.tentativeSource) {
      showAsrMessage('正在听取标签页音频…', false);
      scheduleAsrExpiry(state);
    }
  }

  async function startAsrCapture(video) {
    if (!enabled || asrStarting || asrState) return;
    const token = ++asrStartToken;
    asrStarting = true;
    const language = chooseAsrLanguage();
    showAsrMessage('正在启动本地语音识别…', false);
    reportCaptionStatus('asr', '正在启动本地语音识别…');
    const reply = await sendRuntime({ type: 'PAI_TR_ASR_START', language });
    if (token !== asrStartToken || !enabled || document.hidden) {
      if (reply && reply.ok && reply.result && reply.result.sessionId) {
        sendRuntime({
          type: 'PAI_TR_ASR_STOP',
          sessionId: reply.result.sessionId,
          reason: 'cancelled'
        });
      }
      if (token === asrStartToken) asrStarting = false;
      return;
    }
    if (captionText()) {
      if (reply && reply.ok && reply.result && reply.result.sessionId) {
        sendRuntime({
          type: 'PAI_TR_ASR_STOP',
          sessionId: reply.result.sessionId,
          reason: 'captions'
        });
      }
      asrStarting = false;
      schedule();
      return;
    }
    asrStarting = false;
    if (reconnect(reply)) return;
    if (!reply || !reply.ok || !reply.result || !reply.result.sessionId) {
      const message = (reply && reply.error) || '本地 ASR 不可用';
      showAsrMessage(message, true);
      return;
    }
    const state = createAsrState(video, language, reply.result.sessionId);
    reconnectDelay = 1000;
    asrState = state;
    state.mode = 'captureStream';
    try {
      setupVideoCapture(state, video);
      reportCaptionStatus('asr', '正在语音识别（页面视频音频）…');
      if (!state.displayText && !state.committedSource && !state.tentativeSource) {
        showAsrMessage('正在听取音频…', false);
        scheduleAsrExpiry(state);
      }
      state.fallbackTimer = setTimeout(() => {
        if (asrState === state && state.mode === 'captureStream' && !state.heardAudio) {
          fallbackToTabCapture(state, '视频音频没有声音');
        }
      }, CAPTURE_SILENCE_FALLBACK_MS);
    } catch (err) {
      fallbackToTabCapture(state, (err && err.message) || '视频音频采集不可用');
    }
  }

  async function requestAsrTranslation(state, part, text, source) {
    const textToSend = fitText(text, MAX_ASR_TRANSLATE_CHARS);
    if (!textToSend) return;
    const seqName = part === 'committed' ? 'committedSeq' : 'tentativeSeq';
    const pendingName = part === 'committed' ? 'committedPending' : 'tentativePending';
    const zhName = part === 'committed' ? 'committedZh' : 'tentativeZh';
    const mySeq = ++state[seqName];
    state[pendingName] = true;
    if (part === 'tentative') state[zhName] = '';
    captionDomain = domains?.resolve(textToSend, state.video);
    renderAsr(state);
    const resp = await sendRuntime({
      type: 'PAI_TR_TRANSLATE',
      asr: true,
      text: textToSend,
      domain: captionDomain,
      source,
      target: 'zh-CN',
      revision: revision || undefined
    });
    if (!enabled || asrState !== state || state[seqName] !== mySeq) return;
    if (reconnect(resp)) return;
    state[pendingName] = false;
    if (!resp?.ok || !resp.result?.translation) {
      state[zhName] = '';
      reportCaptionStatus('error', resp?.error || '字幕翻译失败');
    } else {
      if (resp.result.revision) revision = resp.result.revision;
      state[zhName] = String(resp.result.translation).trim();
    }
    renderAsr(state);
  }

  function renderAsr(state) {
    if (!enabled || asrState !== state) return;
    const source = fitText(
      state.displayText || state.committedSource || state.tentativeSource,
      MAX_ASR_DISPLAY_CHARS
    );
    const stable = state.committedZh || '';
    let tentative = '';
    if (state.tentativeSource) {
      tentative = state.tentativePending ? (state.tentativeZh || '翻译中…') : (state.tentativeZh || '');
    } else if (state.committedPending && !state.committedZh) {
      tentative = '翻译中…';
    }
    if (!source && !stable && !tentative) {
      showAsrMessage('正在听取音频…', false);
      return;
    }
    showAsr(source, stable, tentative, false);
  }

  function scheduleAsrExpiry(state) {
    clearTimeout(state.idleTimer);
    state.idleTimer = setTimeout(() => {
      if (!enabled || asrState !== state) return;
      state.idleTimer = 0;
      state.expiredEnd = state.transcriptEnd;
      clearTimeout(state.translateTimer);
      state.translateTimer = 0;
      state.displayText = '';
      for (const part of ['committed', 'tentative']) {
        // Ignore translations still in flight when the speaker stopped.
        state[part + 'Seq']++;
        state[part + 'Source'] = '';
        state[part + 'Zh'] = '';
        state[part + 'Pending'] = false;
      }
      host.shadowRoot.getElementById('box').hidden = true;
      sourceEl.textContent = '';
      zhEl.textContent = '';
    }, ASR_IDLE_MS);
  }

  function handleAsrUpdate(msg) {
    const state = asrState;
    if (!enabled || !state || msg.sessionId !== state.sessionId) return;
    let full = String(msg.text || '').replace(/\s+/g, ' ').trim();
    let committed = String(msg.committed || '').replace(/\s+/g, ' ').trim();
    let tentative = String(msg.tentative || '').replace(/\s+/g, ' ').trim();
    if (!committed && !tentative && full) tentative = full;
    const transcript = [committed, tentative].filter(Boolean).join(' ');
    if (!transcript) {
      state.lastWords = '';
      state.transcriptEnd = null;
      state.expiredEnd = null;
      return;
    }
    // Audio keeps arriving during gunfire. Only new words extend the reading time.
    const tail = transcript.slice(-MAX_ASR_TRANSLATE_CHARS);
    const words = tail.replace(/[^\p{L}\p{N}]/gu, '').toLowerCase();
    if (!words) return;
    if (words !== state.lastWords) {
      state.lastWords = words;
      scheduleAsrExpiry(state);
    } else if (!state.idleTimer) return;
    const speech = tail.replace(/[\p{P}\s]+$/gu, '');
    state.transcriptEnd = { offset: transcript.length - tail.length + speech.length, suffix: speech.slice(-96) };

    // Streaming ASR appends to earlier speech. Trim the expired prefix even if
    // its final words moved from tentative to committed during the pause.
    if (state.expiredEnd) {
      const { offset, suffix } = state.expiredEnd;
      const sameEnd = transcript.slice(offset - suffix.length, offset).toLowerCase() === suffix.toLowerCase();
      const insideWord = /[a-z0-9]$/i.test(suffix) && /[a-z0-9]/i.test(transcript.charAt(offset));
      if (sameEnd && !insideWord) {
        const rest = transcript.slice(offset).replace(/^[\p{P}\s]+/u, '');
        if (!rest) return;
        const split = Math.max(0, committed.length - (transcript.length - rest.length));
        committed = rest.slice(0, split);
        tentative = rest.slice(split).trimStart();
        full = rest;
      } else {
        state.expiredEnd = null;
      }
    }
    const committedText = fitText(committed, MAX_ASR_TRANSLATE_CHARS);
    const tentativeText = fitText(tentative, MAX_ASR_TRANSLATE_CHARS);
    if (committedText === state.committedSource && tentativeText === state.tentativeSource) return;
    state.displayText = fitText(full || transcript, MAX_ASR_DISPLAY_CHARS);
    const sourceLang = detectSource(committedText || tentativeText) || state.language;
    if (committedText !== state.committedSource) {
      state.committedSource = committedText;
      if (committedText) {
        requestAsrTranslation(state, 'committed', committedText, sourceLang);
      } else {
        state.committedSeq++;
        state.committedZh = '';
        state.committedPending = false;
      }
    }
    if (tentativeText !== state.tentativeSource) {
      state.tentativeSource = tentativeText;
      state.tentativeSeq++;
      state.tentativePending = !!tentativeText;
      state.tentativeZh = '';
      if (state.translateTimer) {
        clearTimeout(state.translateTimer);
        state.translateTimer = 0;
      }
      if (tentativeText) {
        state.translateTimer = setTimeout(() => {
          state.translateTimer = 0;
          if (enabled && asrState === state && state.tentativeSource) {
            requestAsrTranslation(state, 'tentative', state.tentativeSource, sourceLang);
          }
        }, 120);
      } else {
        state.tentativePending = false;
      }
    }
    renderAsr(state);
  }

  function cancelAsrStart() {
    asrStartToken++;
    asrStarting = false;
  }

  function handleNoCaptions() {
    if (!enabled) return;
    if (document.hidden) {
      if (asrState || asrStarting) stopAsr('hidden', true);
      return;
    }
    const video = visibleVideo();
    const now = Date.now();
    const player = video?.closest('#movie_player, .html5-video-player');
    const captionsOn = player?.querySelector('.ytp-subtitles-button[aria-pressed="true"]') ||
      Array.from(video?.textTracks || []).some(track => track.mode === 'showing' && ['subtitles', 'captions'].includes(track.kind));
    if (lastCaptionAt && (now - lastCaptionAt < CAPTION_GRACE_MS || (video === lastCaptionVideo && captionsOn))) {
      if (!asrState && !asrStarting) hideOverlay();
      reportCaptionStatus('captions', '等待下一句字幕…');
      return;
    }
    if (!video) {
      if (asrState || asrStarting) stopAsr('no-video', true);
      hideOverlay();
      reportCaptionStatus('idle', '当前页面没有可识别的视频。');
      return;
    }
    if (video.muted || video.volume === 0) {
      if (asrState || asrStarting) stopAsr('muted', true);
      showAsrMessage('视频处于静音状态，无法进行语音识别。', true);
      return;
    }
    if (video.paused || video.ended) {
      if (asrState || asrStarting) stopAsr('paused', true);
      hideOverlay();
      reportCaptionStatus('idle', '视频未在播放，播放后将进行语音识别。');
      return;
    }
    if (asrState) {
      if (asrState.video && asrState.video !== video) {
        stopAsr('video-changed', true);
        schedule();
      }
      return;
    }
    if (!asrStarting) startAsrCapture(video);
  }

  function tick() {
    if (!enabled || reconnectTimer) return;
    if (document.hidden) {
      if (asrState || asrStarting) stopAsr('hidden', true);
      return;
    }
    const video = visibleVideo();
    watchTracks(video?.textTracks);
    const nodes = visibleCaptionNodes();
    const text = captionText(nodes);
    if (!text) {
      if (rows.length) hideOverlay();
      handleNoCaptions();
      return;
    }
    lastCaptionAt = Date.now();
    lastCaptionVideo = video;
    if (asrStarting) cancelAsrStart();
    if (asrState) stopAsr('captions', true);
    displayBlocks(nodes, text);
    const failed = rows.find(row => row.error);
    if (failed) reportCaptionStatus('error', failed.error);
    else reportCaptionStatus('captions', rows.length ? '正在翻译已有字幕。' : '已保留原字幕。');
  }

  function onVideoPause(event) {
    if (!enabled) return;
    const video = event && event.target;
    if (!video || video.tagName !== 'VIDEO') return;
    if (event.type === 'pause' && !video.paused) return;
    if (visibleVideo() !== video) return;
    if (asrState || asrStarting) stopAsr('paused', true);
    if (!captionText()) {
      hideOverlay();
      reportCaptionStatus('idle', '视频已暂停，等待继续播放。');
    }
  }

  function onMediaChange(event) {
    if (!enabled || event.target.tagName !== 'VIDEO') return;
    if (event.target !== asrState?.video && event.target !== visibleVideo()) return;
    domains?.resetVideo();
    if (asrState || asrStarting) stopAsr('video-changed', true);
    lastCaptionAt = 0;
    lastCaptionVideo = null;
    hideOverlay();
    tick();
  }

  function bindGlobalEvents() {
    if (eventsBound) return;
    eventsBound = true;
    window.addEventListener('resize', placeOverlay);
    window.addEventListener('scroll', placeOverlay, true);
    document.addEventListener('transitionend', event => {
      if (event.target === observedBar) placeOverlay();
    }, true);
    document.addEventListener('fullscreenchange', placeOverlay);
    document.addEventListener('visibilitychange', () => {
      if (!enabled) return;
      if (document.hidden) {
        if (asrState || asrStarting) stopAsr('hidden', true);
        if (!captionText()) hideOverlay();
      } else {
        tick();
      }
    });
    document.addEventListener('timeupdate', schedule, true);
    document.addEventListener('seeking', onMediaChange, true);
    document.addEventListener('emptied', onMediaChange, true);
    document.addEventListener('loadedmetadata', schedule, true);
    window.addEventListener('popstate', schedule);
    window.navigation?.addEventListener('currententrychange', schedule);
    document.addEventListener('play', (event) => {
      if (!enabled) return;
      if (event && event.target && event.target.tagName === 'VIDEO') schedule();
    }, true);
    document.addEventListener('pause', onVideoPause, true);
    document.addEventListener('ended', onVideoPause, true);
  }

  // Process cue replacements in the mutation microtask, before the next paint.
  // Unrelated page updates still use the slower scan for media and ASR state.
  function onMutations(records) {
    for (const record of records) {
      const target = record.target.nodeType === 1 ? record.target : record.target.parentElement;
      if (target?.closest(CAPTION_SELECTOR)) return tick();
      for (const node of record.addedNodes) {
        if (node.nodeType === 1 && (node.matches(CAPTION_SELECTOR) || node.querySelector(CAPTION_SELECTOR))) {
          return tick();
        }
      }
    }
    schedule();
  }

  function start() {
    ensureHost();
    if (!observer) {
      observer = new MutationObserver(onMutations);
      observer.observe(document.documentElement, { childList: true, subtree: true, characterData: true });
    }
    bindGlobalEvents();
    tick();
  }

  function stop() {
    enabled = false;
    drag = null;
    captionDomain = '';
    clearTimeout(reconnectTimer);
    reconnectTimer = 0;
    reconnectDelay = 1000;
    domains?.resetVideo();
    revision = null;
    stopAsr('disabled', true);
    clearRows();
    lastCaptionAt = 0;
    lastCaptionVideo = null;
    lastReportedMode = '';
    lastReportedMessage = '';
    if (observer) observer.disconnect();
    observer = null;
    resizeObserver.disconnect();
    watchTracks(null);
    watchControls(null, null);
    observedVideo = null;
    replaceOriginals([]);
    if (timer) clearTimeout(timer);
    timer = 0;
    if (host) host.remove();
    host = null;
    sourceEl = null;
    zhEl = null;
    modeEl = null;
  }

  function refreshTranslation() {
    if (!enabled) return;
    revision = null;
    hideOverlay();
    if (!asrState) {
      tick();
      return;
    }
    const state = asrState;
    clearTimeout(state.translateTimer);
    state.translateTimer = 0;
    state.committedZh = '';
    state.tentativeZh = '';
    for (const part of ['committed', 'tentative']) {
      const text = state[part + 'Source'];
      state[part + 'Seq']++;
      if (text) requestAsrTranslation(state, part, text, detectSource(text) || state.language);
    }
  }

  domains?.changes.addEventListener('change', refreshTranslation);
  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (!msg || typeof msg.type !== 'string') return false;
    if (msg.type === 'PAI_TR_CONFIG_CHANGED') refreshTranslation();
    if (msg.type === 'PAI_TR_CAPTION_CONFIG') {
      preferred = msg.preferred === 'en' || msg.preferred === 'ja' ? msg.preferred : 'auto';
      if (msg.enabled === true) {
        enabled = true;
        start();
        sendResponse({ ok: true, enabled: true });
      } else {
        stop();
        sendResponse({ ok: true, enabled: false });
      }
      return false;
    }
    if (msg.type === 'PAI_TR_ASR_UPDATE') {
      handleAsrUpdate(msg);
      sendResponse({ ok: true });
      return false;
    }
    if (msg.type === 'PAI_TR_ASR_STOPPED') {
      if (asrState && (!msg.sessionId || msg.sessionId === asrState.sessionId)) {
        stopAsr(msg.reason || 'stopped', false);
        hideOverlay();
        reportCaptionStatus('idle', '语音识别已停止。');
        if (enabled && !document.hidden) schedule();
      }
      sendResponse({ ok: true });
      return false;
    }
    if (msg.type === 'PAI_TR_ASR_ERROR') {
      if (asrState && (!msg.sessionId || msg.sessionId === asrState.sessionId)) {
        if (reconnect(msg)) return false;
        const message = msg.message || '本地语音识别失败';
        stopAsr('error', false);
        showAsrMessage(message, true);
      }
      sendResponse({ ok: true });
      return false;
    }
    return false;
  });
})();
