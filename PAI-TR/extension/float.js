// PAI-TR floating button. Click translates the page; hover opens settings.
(() => {
  if (window !== window.top) return;
  if (document.getElementById('paitr-float-host')) return;

  const host = document.createElement('div');
  host.id = 'paitr-float-host';
  const root = host.attachShadow({ mode: 'closed' });
  root.innerHTML = `
    <style>
      :host { all: initial; }
      .wrap {
        position: absolute; right: 0; bottom: 0;
        pointer-events: auto;
        font: 13px/1.45 system-ui, "Microsoft YaHei", sans-serif;
      }
      .btn {
        width: 48px; height: 48px; border: 0; border-radius: 50%;
        background: #002FA7; color: #fff; cursor: pointer;
        box-shadow: 0 8px 20px rgba(0, 47, 167, .28);
        font: 700 13px/1 system-ui, "Segoe UI", sans-serif;
        letter-spacing: .04em;
      }
      .btn[data-busy="true"] { opacity: .72; }
      .panel {
        display: none; position: absolute; right: 58px; bottom: 0;
        width: 248px; padding: 12px; border-radius: 14px;
        background: #fff; color: #142c3d;
        box-shadow: 0 12px 28px rgba(20, 44, 61, .18);
        border: 1px solid #d6e0e5;
      }
      .wrap:hover .panel, .wrap:focus-within .panel, .panel.open { display: block; }
      /* Bridge the gap between the button and the panel, in either direction. */
      .panel::after {
        content: ""; position: absolute; left: 100%; bottom: -1px;
        height: calc(100% + 2px); width: 12px;
      }
      .wrap.panel-right .panel::after { left: auto; right: 100%; }
      @media (max-height: 440px) {
        .panel { max-height: calc(100vh - 44px); overflow-y: auto; }
      }
      .row { display: flex; align-items: center; gap: 8px; margin: 8px 0; }
      .opacity input { flex: 1; min-width: 0; margin: 0; accent-color: #002FA7; cursor: pointer; }
      .opacity output { min-width: 36px; text-align: right; color: #294565; font-variant-numeric: tabular-nums; }
      label { color: #516675; }
      select, button.act {
        flex: 1; border: 1px solid #d6e0e5; border-radius: 8px;
        background: #f3f7fa; color: #142c3d; padding: 6px 8px;
      }
      button.act { cursor: pointer; }
      button.primary { background: #002FA7; color: #fff; border-color: #002FA7; }
      .hint { margin: 6px 0 0; color: #516675; font-size: 12px; }
      a { color: #002FA7; }
      .btn { cursor: grab; touch-action: none; }
      .btn.dragging { cursor: grabbing; }
      .wrap.panel-right .panel { right: auto; left: 58px; }
    </style>
    <div class="wrap">
      <div class="panel" id="panel">
        <div class="row">
          <label for="lang">原文</label>
          <select id="lang">
            <option value="auto">自动识别</option>
            <option value="en">英语</option>
            <option value="ja">日语</option>
          </select>
        </div>
        <div class="row">
          <label for="domain">领域</label>
          <select id="domain">
            <option value="">自动识别</option>
            <option value="general">通用</option>
          </select>
        </div>
        <div class="row">
          <button type="button" class="act primary" id="translate">翻译此页</button>
          <button type="button" class="act" id="clear">清除译文</button>
        </div>
        <div class="row">
          <label><input type="checkbox" id="quick"> 本页划词翻译</label>
        </div>
        <div class="row">
          <label><input type="checkbox" id="caption"> 本页视频字幕</label>
        </div>
        <div class="row">
          <label for="captionDisplay">字幕</label>
          <select id="captionDisplay">
            <option value="both">双语显示</option>
            <option value="translation">仅译文</option>
          </select>
          <button type="button" class="act" id="resetCaption" title="恢复本站字幕的自动位置">重置位置</button>
        </div>
        <div class="row opacity">
          <label for="transparency">字幕背景透明度</label>
          <input type="range" id="transparency" min="0" max="100" value="55">
          <output for="transparency" id="percent">55%</output>
        </div>
        <p class="hint" id="status">点击圆形按钮即可翻译当前页。</p>
        <p class="hint"><a href="#" id="glossary">编辑术语表</a></p>
      </div>
      <button type="button" class="btn" id="fab" title="翻译此页" aria-label="翻译此页">TR</button>
    </div>
  `;
  document.documentElement.appendChild(host);

  const fab = root.getElementById('fab');
  const panel = root.getElementById('panel');
  const wrap = root.querySelector('.wrap');
  const langEl = root.getElementById('lang');
  const domains = globalThis.__PAITR_DOMAINS__;
  const domainEl = root.getElementById('domain');
  for (const [id, name] of Object.entries(domains.names)) domainEl.add(new Option(name, id));
  const statusEl = root.getElementById('status');
  const quickEl = root.getElementById('quick');
  const captionEl = root.getElementById('caption');
  const transparency = root.getElementById('transparency');
  const percent = root.getElementById('percent');
  const transparencyKey = 'paitrCaptionTransparency';
  const display = root.getElementById('captionDisplay');
  const displayKey = 'paitrCaptionDisplay';
  const positionKey = 'paitrCaptionPosition:' + location.hostname;
  // Shared with the lazily injected caption controller in the isolated world.
  const captionSettings = globalThis.__PAITR_CAPTION_SETTINGS__ = {
    position: null,
    changes: new EventTarget(),
    get translationOnly() { return display.value === 'translation'; },
    savePosition(position) {
      if (position) chrome.storage.local.set({ [positionKey]: position });
      else chrome.storage.local.remove(positionKey);
    }
  };

  function applyCaptionSettings(values) {
    if (displayKey in values) display.value = values[displayKey] === 'translation' ? 'translation' : 'both';
    if (positionKey in values) {
      const pos = values[positionKey];
      captionSettings.position = Number.isFinite(pos?.x) && Number.isFinite(pos?.y) ? pos : null;
    }
    captionSettings.changes.dispatchEvent(new Event('change'));
  }
  display.addEventListener('change', () => chrome.storage.local.set({ [displayKey]: display.value }));
  root.getElementById('resetCaption').addEventListener('click', () => captionSettings.savePosition(null));
  chrome.storage.local.get([displayKey, positionKey], applyCaptionSettings);

  function applyTransparency(value) {
    transparency.value = Number.isFinite(value) ? value : transparency.defaultValue;
    percent.value = transparency.value + '%';
    transparency.setAttribute('aria-valuetext', percent.value);
    document.documentElement.style.setProperty('--paitr-caption-alpha', (100 - transparency.valueAsNumber) / 100);
  }

  transparency.addEventListener('input', () => applyTransparency(transparency.valueAsNumber));
  transparency.addEventListener('change', () => {
    chrome.storage.local.set({ [transparencyKey]: transparency.valueAsNumber });
  });
  chrome.storage.local.get(transparencyKey, data => {
    if (data[transparencyKey] !== undefined) applyTransparency(data[transparencyKey]);
  });
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== 'local') return;
    if (changes[transparencyKey]) applyTransparency(changes[transparencyKey].newValue);
    if (changes[displayKey] || changes[positionKey]) {
      const values = {};
      if (changes[displayKey]) values[displayKey] = changes[displayKey].newValue;
      if (changes[positionKey]) values[positionKey] = changes[positionKey].newValue;
      applyCaptionSettings(values);
    }
  });
  const POS_KEY = 'paitrFloatPos';
  const HOST_W = 320;
  const HOST_H = 280;
  const BTN = 48;
  const EDGE = 8;
  let busy = false;
  let drag = null;

  function clampHost(left, top) {
    const minLeft = EDGE - (HOST_W - BTN);
    const minTop = EDGE - (HOST_H - BTN);
    const maxLeft = Math.max(minLeft, window.innerWidth - HOST_W - EDGE);
    const maxTop = Math.max(minTop, window.innerHeight - HOST_H - EDGE);
    return {
      left: Math.min(maxLeft, Math.max(minLeft, left)),
      top: Math.min(maxTop, Math.max(minTop, top))
    };
  }

  function placeHost(left, top) {
    const pos = clampHost(left, top);
    host.style.left = pos.left + 'px';
    host.style.top = pos.top + 'px';
    host.style.right = 'auto';
    host.style.bottom = 'auto';
    const buttonLeft = pos.left + HOST_W - BTN;
    wrap.classList.toggle('panel-right', buttonLeft < window.innerWidth / 2);
    return pos;
  }

  function defaultHostPos() {
    return {
      left: window.innerWidth - 18 - HOST_W,
      top: window.innerHeight - 88 - HOST_H
    };
  }

  function savePos(pos) {
    try {
      chrome.storage.local.set({ [POS_KEY]: pos });
    } catch (err) { /* keep the current session position */ }
  }

  function restorePos() {
    const fallback = defaultHostPos();
    placeHost(fallback.left, fallback.top);
    try {
      chrome.storage.local.get(POS_KEY, (data) => {
        const saved = data && data[POS_KEY];
        if (saved && Number.isFinite(saved.left) && Number.isFinite(saved.top)) {
          placeHost(saved.left, saved.top);
        }
      });
    } catch (err) { /* default corner is enough */ }
  }

  function setStatus(text) {
    statusEl.textContent = text;
  }

  domainEl.addEventListener('change', () => {
    domains.select(domainEl.value);
    domainEl.options[0].text = '自动识别';
    quickEl.checked = false;
    setStatus('已切换本页领域。网页请重新翻译，已开启的字幕会自动更新。');
  });
  chrome.runtime.onMessage.addListener(msg => {
    if (msg?.type === 'PAI_TR_CONFIG_CHANGED' || msg?.type === 'PAI_TR_CLEAR') quickEl.checked = false;
  });

  function send(message) {
    return new Promise((resolve) => {
      chrome.runtime.sendMessage(message, (reply) => {
        const err = chrome.runtime.lastError;
        if (err) resolve({ ok: false, error: err.message });
        else resolve(reply || { ok: false, error: '页面未响应' });
      });
    });
  }

  async function run(action) {
    if (busy) return;
    busy = true;
    fab.dataset.busy = 'true';
    setStatus(action === 'clear' ? '正在清除译文…' : '正在翻译当前页面…');
    const reply = await send({
      type: 'PAI_TR_FLOAT_RUN',
      action,
      preferred: langEl.value,
      quick: quickEl.checked
    });
    busy = false;
    fab.dataset.busy = 'false';
    if (!reply.ok) {
      setStatus(reply.error || '翻译失败');
      return;
    }
    if (action === 'clear') setStatus('已清除译文。');
    else setStatus('翻译已开始，可继续阅读。');
  }

  restorePos();
  window.addEventListener('resize', () => {
    if (!host.getClientRects().length) return;
    const rect = host.getBoundingClientRect();
    savePos(placeHost(rect.left, rect.top));
  });

  fab.addEventListener('pointerdown', (event) => {
    if (event.button !== 0) return;
    const rect = host.getBoundingClientRect();
    drag = {
      id: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      left: rect.left,
      top: rect.top,
      moved: false
    };
    fab.setPointerCapture(event.pointerId);
  });
  fab.addEventListener('pointermove', (event) => {
    if (!drag || event.pointerId !== drag.id) return;
    const dx = event.clientX - drag.startX;
    const dy = event.clientY - drag.startY;
    if (!drag.moved && Math.hypot(dx, dy) < 5) return;
    drag.moved = true;
    fab.classList.add('dragging');
    panel.classList.remove('open');
    placeHost(drag.left + dx, drag.top + dy);
  });
  function endDrag(event) {
    if (!drag || event.pointerId !== drag.id) return;
    const moved = drag.moved;
    drag = null;
    fab.classList.remove('dragging');
    try { fab.releasePointerCapture(event.pointerId); } catch (err) { /* already released */ }
    if (moved) {
      const rect = host.getBoundingClientRect();
      savePos(placeHost(rect.left, rect.top));
      return;
    }
    if (event.type === 'pointerup') run('translate');
  }
  fab.addEventListener('pointerup', endDrag);
  fab.addEventListener('pointercancel', endDrag);
  fab.addEventListener('click', event => {
    if (event.detail === 0) run('translate');
  });
  root.getElementById('translate').addEventListener('click', () => run('translate'));
  root.getElementById('clear').addEventListener('click', () => run('clear'));
  quickEl.addEventListener('change', async () => {
    const reply = await send({
      type: 'PAI_TR_FLOAT_RUN',
      action: 'quick',
      preferred: langEl.value,
      quick: quickEl.checked
    });
    if (!reply.ok) {
      quickEl.checked = false;
      setStatus(reply.error || '无法更新划词翻译');
    }
  });
  const videoHost = document.createElement('div');
  videoHost.id = 'paitr-video-toggle';
  videoHost.setAttribute('data-paitr-owned', '1');
  videoHost.setAttribute('translate', 'no');
  const videoRoot = videoHost.attachShadow({ mode: 'open' });
  videoRoot.innerHTML = `
    <style>
      :host { display: flex; align-items: center; flex: none; margin: 8px 8px 8px 0; }
      :host([data-actions]) { margin-block: 0; }
      button {
        border: 0; border-radius: 18px; padding: 0 11px 0 4px; height: 36px;
        display: inline-flex; align-items: center; gap: 8px; white-space: nowrap;
        font: 500 14px system-ui, "Microsoft YaHei", sans-serif;
        background: #f2f2f2; color: #161616; cursor: pointer;
      }
      :host-context(html[dark]) button { background: #303030; color: #fff; }
      button:hover { filter: brightness(.92); }
      button:focus-visible { outline: 2px solid #508cff; outline-offset: 2px; }
      button:disabled { cursor: progress; }
      .badge {
        display: grid; place-items: center; width: 28px; height: 28px; border-radius: 50%;
        background: #002FA7; color: white; font: 700 11px/1 system-ui, sans-serif; letter-spacing: .03em;
      }
      .track { width: 28px; height: 16px; border-radius: 9px; background: #808389; }
      .track::before {
        content: ""; display: block; margin: 2px; width: 12px; height: 12px;
        border-radius: 50%; background: white; transition: transform .15s ease;
      }
      [aria-checked="true"] .track { background: #145dea; }
      [aria-checked="true"] .track::before { transform: translateX(12px); }
      :host([data-bili]) { margin: 0; align-self: flex-start; }
      :host([data-bili]) button {
        position: relative; justify-content: center; width: 42px; height: 22px;
        margin-right: 10px; padding: 0; background: transparent;
      }
      :host-context(.bpx-player-container[data-screen="full"]) button,
      :host-context(.bpx-player-container[data-screen="web"]) button { height: 32px; }
      :host([data-bili]) .badge {
        width: auto; height: 100%; max-height: 28px; aspect-ratio: 1; font-size: 10px;
      }
      :host-context(.bpx-player-container[data-screen="full"]) .badge,
      :host-context(.bpx-player-container[data-screen="web"]) .badge { font-size: 12px; }
      :host([data-bili]) .label, :host([data-bili]) .track { display: none; }
      :host([data-bili]) button:hover { filter: brightness(1.2); }
      :host([data-bili]) button[aria-checked="true"]::after {
        content: ""; position: absolute; bottom: -5px; width: 18px; height: 2px;
        border-radius: 1px; background: #00aeec;
      }
      :host([data-twitch]) { margin: 0; align-self: center; }
      :host([data-twitch]) button {
        position: relative; justify-content: center; width: 34px; height: 32px;
        padding: 0; background: transparent;
      }
      :host([data-twitch]) .badge { width: 26px; height: 26px; }
      :host([data-twitch]) button:hover { filter: brightness(1.2); }
      :host([data-twitch]) button[aria-checked="true"]::after {
        content: ""; position: absolute; bottom: 0; width: 14px; height: 2px;
        border-radius: 1px; background: #69caff;
      }
      :host([data-twitch]) .label, :host([data-twitch]) .track { display: none; }
    </style>
    <button type="button" role="switch" aria-label="视频翻译" aria-checked="false" title="开启视频翻译">
      <span class="badge" aria-hidden="true">TR</span><span class="label">视频翻译</span><span class="track"></span>
    </button>
  `;
  const videoToggle = videoRoot.querySelector('button');
  const biliPlayer = '.bpx-player-container, .bilibili-player';
  const biliControls = '.bpx-player-control-bottom-right, .bilibili-player-video-control-bottom-right';
  const biliQuality = '.bpx-player-ctrl-quality, .bilibili-player-video-btn-quality';
  const twitchGroup = '.player-controls__right-control-group';
  const twitchSettings = '[data-a-target="player-settings-button"]';
  const isTwitch = location.hostname === 'twitch.tv' || location.hostname.endsWith('.twitch.tv');

  function mountTwitchToggle() {
    const players = document.querySelectorAll('[data-a-target="video-ref"], [data-test-selector="video-player__video-container"]');
    let group = null;
    let largest = 0;
    for (const player of players) {
      const video = player.querySelector('video');
      const controls = player.querySelector(twitchGroup);
      if (!video || !controls) continue;
      const area = video.clientWidth * video.clientHeight;
      if (area > largest) {
        group = controls;
        largest = area;
      }
    }
    group ||= document.querySelector(twitchGroup);
    if (!group) return videoHost.remove();
    videoHost.setAttribute('data-twitch', '');
    const settings = group.querySelector(twitchSettings);
    const anchor = Array.from(group.children).find(child => child.contains(settings));
    if (anchor) {
      if (anchor.previousElementSibling !== videoHost) anchor.before(videoHost);
    } else if (group.firstElementChild !== videoHost) {
      group.prepend(videoHost);
    }
  }

  function mountVideoToggle() {
    if (isTwitch) return mountTwitchToggle();
    // Bilibili reserves a fixed height for the player. A sibling covers the like bar.
    const player = document.querySelector('.bpx-docker-major .bpx-player-container') || document.querySelector(biliPlayer);
    if (player) {
      const controls = player.querySelector(biliControls);
      if (!controls || !player.querySelector('video')) {
        videoHost.remove();
        return;
      }
      videoHost.removeAttribute('data-actions');
      videoHost.setAttribute('data-bili', '');
      const quality = controls.querySelector(biliQuality);
      if (quality?.parentElement === controls) {
        if (quality.previousElementSibling !== videoHost) quality.before(videoHost);
      } else if (controls.firstElementChild !== videoHost) {
        controls.prepend(videoHost);
      }
      return;
    }
    videoHost.removeAttribute('data-bili');
    const watch = document.querySelector('ytd-watch-flexy:not([hidden])');
    if (watch && document.querySelector('#movie_player video')) {
      const actions = watch.querySelector('ytd-watch-metadata #actions-inner, #top-row #actions-inner');
      const target = actions || watch.querySelector('#below');
      if (target && videoHost.parentElement !== target) {
        videoHost.toggleAttribute('data-actions', !!actions);
        target.prepend(videoHost);
      }
      return;
    }
    // Avoid inserting switches into thumbnails and autoplay feeds.
    const videos = document.querySelectorAll('video');
    const video = videos.length === 1 ? videos[0] : null;
    const anchor = video?.closest('.html5-video-player, video[controls]');
    if (!anchor || anchor.closest('ytd-thumbnail, ytd-video-preview, ytd-miniplayer, ytd-reel-video-renderer, [hidden]')) {
      videoHost.remove();
      return;
    }
    if (anchor.nextElementSibling !== videoHost) {
      videoHost.removeAttribute('data-actions');
      anchor.after(videoHost);
    }
  }

  let mountTimer = 0;
  function scheduleMount() {
    if (mountTimer) return;
    mountTimer = setTimeout(() => {
      mountTimer = 0;
      mountVideoToggle();
    }, 150);
  }
  mountVideoToggle();
  document.addEventListener('yt-navigate-finish', scheduleMount);
  document.addEventListener('loadedmetadata', scheduleMount, true);
  const mountSelector = isTwitch ? ['video', twitchGroup, twitchSettings].join(', ')
    : ['video', '#below', '#actions-inner', biliControls, biliQuality].join(', ');
  new MutationObserver((records) => {
    if (mountTimer) return;
    for (const record of records) {
      for (const node of [...record.addedNodes, ...record.removedNodes]) {
        if (node.nodeType !== 1 || (node === videoHost && videoHost.isConnected)) continue;
        if (node === videoHost || node.matches(mountSelector) || node.querySelector(mountSelector)) {
          scheduleMount();
          return;
        }
      }
    }
  }).observe(document.documentElement, { childList: true, subtree: true });

  async function setCaptions(enabled) {
    const previous = videoToggle.getAttribute('aria-checked') === 'true';
    captionEl.disabled = videoToggle.disabled = true;
    const reply = await send({
      type: 'PAI_TR_FLOAT_RUN',
      action: 'caption',
      preferred: langEl.value,
      caption: enabled
    });
    captionEl.disabled = videoToggle.disabled = false;
    captionEl.checked = reply.ok ? enabled : previous;
    videoToggle.setAttribute('aria-checked', String(captionEl.checked));
    videoToggle.title = reply.ok ? (enabled ? '关闭视频翻译' : '开启视频翻译') : reply.error || '无法更新视频字幕';
    if (!reply.ok) {
      setStatus(videoToggle.title);
      return;
    }
    setStatus(captionEl.checked ? '正在检查当前字幕与音频…' : '已关闭视频字幕。');
  }
  captionEl.addEventListener('change', () => setCaptions(captionEl.checked));
  videoToggle.addEventListener('dblclick', (event) => event.stopPropagation());
  videoToggle.addEventListener('keydown', (event) => {
    if (event.key === ' ' || event.key === 'Enter') event.stopPropagation();
  });
  videoToggle.addEventListener('click', (event) => {
    event.stopPropagation();
    // The inline control is exposed to the page and may start audio capture.
    if (event.isTrusted) setCaptions(!captionEl.checked);
  });
  window.addEventListener('paitr-caption-status', (event) => {
    const detail = event && event.detail;
    if (!detail || !captionEl.checked) return;
    if (typeof detail.message === 'string' && detail.message) setStatus(detail.message);
  });
  root.getElementById('glossary').addEventListener('click', (event) => {
    event.preventDefault();
    send({ type: 'PAI_TR_FLOAT_RUN', action: 'glossary' });
  });
  let closeTimer = 0;
  host.addEventListener('mouseenter', () => {
    clearTimeout(closeTimer);
    panel.classList.add('open');
    if (!domainEl.value) {
      const detected = domains.preview(captionEl.checked);
      domainEl.options[0].text = '自动识别 · ' + (domains.names[detected] || '通用');
    }
    panel.style.bottom = '0px';
    panel.style.bottom = Math.min(0, panel.getBoundingClientRect().top - 8) + 'px';
  });
  host.addEventListener('mouseleave', () => {
    closeTimer = setTimeout(() => panel.classList.remove('open'), 280);
  });
})();
