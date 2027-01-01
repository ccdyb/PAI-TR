// PAI-TR popup: sends short commands to the active tab on user action only.
// Translation runs in the page; this panel only polls status while open and running.
const langEl = document.getElementById('lang');
const translateBtn = document.getElementById('translate');
const stopBtn = document.getElementById('stop');
const clearBtn = document.getElementById('clear');
const retryBtn = document.getElementById('retry');
const statusTextEl = document.getElementById('status-text');
const progressEl = document.getElementById('progress');
const scopeEl = document.getElementById('scope');
const errorBox = document.getElementById('error-box');
const errorTextEl = document.getElementById('error-text');

const SOURCE_NAMES = { auto: '自动识别', en: '英语', ja: '日语', mixed: '英日混合' };
let tab = null;
let ticker = null;
let tickerBusy = false;
let tickerFails = 0;
let opSeq = 0;
const IDLE_STATUS = '优先翻译屏幕内的正文、标题和界面文字。';
const OFFLINE_HINT = '请启动 PAI-R，再点击“翻译此页”。';
let offlineHintShown = false;

const connection = document.getElementById('connection');
const modelEl = document.getElementById('model');
const switchBtn = document.getElementById('switch');
const modelNote = document.getElementById('model-note');
const meter = document.getElementById('meter');
const quickEl = document.getElementById('quick');
let health = null;
let switching = false;
let probeId = 0;
let restricted = false;
let quickPending = false;
let quickSeq = 0;

function syncQuick() {
  quickEl.disabled = quickPending || switching || restricted || tab?.id == null;
}

// The worker broadcasts changes to content scripts in tabs. A toolbar popup
// also needs to reflect an edit made from the glossary options page.
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && changes.paitrGlossary) {
    quickSeq++;
    quickEl.checked = false;
  }
});

function setBusy(busy) {
  translateBtn.hidden = busy;
  langEl.disabled = busy || switching || restricted;
  retryBtn.disabled = busy || switching;
  translateBtn.disabled = busy || switching || restricted;
  clearBtn.disabled = restricted;
  syncQuick();
  if (stopBtn) stopBtn.hidden = !busy;
}

function showError(message) {
  if (!message) {
    errorBox.hidden = true;
    errorTextEl.textContent = '';
    return;
  }
  errorBox.hidden = false;
  errorTextEl.textContent = message;
}

function render(d) {
  if (!d) return;
  const mode = d.mode || 'idle';
  const preferred = d.preferred || 'auto';
  const sourceName = SOURCE_NAMES[d.source || ''] || '—';
  const doneCount = (d.completed || 0) + (d.failed || 0);
  const isChineseSkip = mode === 'done' && d.errorCode === 'chinese';

  let text = '';
  if (mode === 'idle') text = IDLE_STATUS;
  else if (mode === 'running') text = '正在翻译当前页面…';
  else if (mode === 'done' && d.errorCode === 'empty') text = '没有识别到可翻译的文字。';
  else if (mode === 'done' && d.errorCode === 'chinese') text = '检测到中文页面，已跳过。';
  else if (mode === 'done') text = d.truncated ? '已达处理上限，仅翻译了部分内容。' : '已翻译识别到的内容，新增文字会继续翻译。';
  else if (mode === 'paused') text = '已中断，可继续翻译剩余段落。';
  else if (mode === 'error') text = '翻译未全部成功，可重试。';
  else if (mode === 'cleared') text = '译文已清除。';
  statusTextEl.textContent = text;
  offlineHintShown = false;
  meter.hidden = mode !== 'running' || !d.total;
  meter.max = d.total || 1;
  meter.value = doneCount;

  if (mode === 'running' || mode === 'paused' || mode === 'error'
    || (mode === 'done' && (d.total || 0) > 0 && d.errorCode !== 'chinese')) {
    progressEl.textContent = '进度 ' + doneCount + ' / ' + (d.total || 0)
      + (d.failed ? '（失败 ' + d.failed + '）' : '')
      + (d.pending ? '，剩余 ' + d.pending : '')
      + (d.fallback ? '，' + d.fallback + ' 项可悬停查看' : '');
  } else {
    progressEl.textContent = '';
  }

  if ((d.total || 0) > 0 && mode !== 'cleared') {
    const scope = isChineseSkip
      ? '已跳过（' + d.total + ' 段）'
      : '模式 ' + (SOURCE_NAMES[preferred] || preferred) + '，来源 ' + sourceName + '，已识别 ' + d.total + ' 项';
    let full = scope;
    if (d.model && !isChineseSkip) full += '，模型 ' + d.model;
    scopeEl.textContent = full;
  } else {
    scopeEl.textContent = '';
  }

  const hasFailed = mode === 'error';
  if (hasFailed && d.error) showError(d.error);
  else if (mode === 'done' && d.errorCode === 'empty') showError('随后加载的段落会自动补译。');
  else showError('');

  translateBtn.textContent = mode === 'paused' ? '继续翻译' : hasFailed ? '重试' : '翻译此页';
  retryBtn.hidden = !(hasFailed || (mode === 'done' && d.errorCode === 'empty'));
  retryBtn.textContent = mode === 'done' && d.errorCode === 'empty' ? '重新扫描' : '重试失败段落';
  setBusy(mode === 'running');
  if (mode === 'running') startTicker(); else stopTicker();
}

function renderWaiting(preferred, label) {
  meter.hidden = true;
  statusTextEl.textContent = label;
  offlineHintShown = false;
  progressEl.textContent = '';
  scopeEl.textContent = '模式 ' + (SOURCE_NAMES[preferred] || preferred);
  showError('');
  if (stopBtn) stopBtn.hidden = true;
  stopTicker();
}

async function getTab() {
  const [t] = await chrome.tabs.query({ active: true, currentWindow: true });
  return t || null;
}

async function ensureScript(t) {
  await chrome.scripting.executeScript({ target: { tabId: t.id }, files: ['layout.js', 'content.js'] });
}

function sendToTab(t, message) {
  return new Promise((resolve) => {
    try {
      chrome.tabs.sendMessage(t.id, message, (resp) => {
        const le = chrome.runtime.lastError;
        if (le) return resolve({ ok: false, error: '无法连接页面：' + le.message });
        resolve({ ok: true, value: resp });
      });
    } catch (e) {
      resolve({ ok: false, error: (e && e.message) || '发送失败' });
    }
  });
}

function isRestrictedUrl(url) {
  return /^(chrome|edge|about|chrome-extension|moz-extension|view-source|devtools):/i.test(url || '')
    || /^https:\/\/chrome\.google\.com\/webstore/i.test(url || '')
    || /^https:\/\/chromewebstore\.google\.com/i.test(url || '');
}

function startTicker() {
  if (ticker) return;
  tickerFails = 0;
  ticker = setInterval(async () => {
    if (!tab || tickerBusy) return;
    tickerBusy = true;
    const seq = opSeq;
    let r;
    try {
      r = await sendToTab(tab, { type: 'PAI_TR_STATUS' });
    } catch (e) {
      r = { ok: false };
    }
    tickerBusy = false;
    if (seq !== opSeq) return;
    if (!r.ok || !r.value) {
      tickerFails++;
      if (tickerFails >= 3) stopTicker();
      return;
    }
    tickerFails = 0;
    render(r.value);
  }, 400);
}

function stopTicker() {
  if (ticker) { clearInterval(ticker); ticker = null; }
  tickerBusy = false;
}

async function refresh() {
  const seq = opSeq;
  tab = await getTab();
  if (seq !== opSeq) return;
  if (!tab || tab.id == null) {
    showError('未找到当前标签页。');
    return;
  }
  restricted = isRestrictedUrl(tab.url);
  if (restricted) {
    statusTextEl.textContent = '当前页面（浏览器内置页或扩展商店）无法注入脚本，请切换到普通网页。';
    translateBtn.disabled = true;
    clearBtn.disabled = true;
    syncQuick();
    if (stopBtn) stopBtn.hidden = true;
    return;
  }
  const r = await sendToTab(tab, { type: 'PAI_TR_STATUS' });
  if (seq !== opSeq) return;
  const state = r.ok && r.value ? r.value : { mode: 'idle', preferred: 'auto' };
  if (!quickPending) {
    quickEl.checked = !!state.quick?.enabled;
    langEl.value = quickEl.checked ? state.quick.preferred : state.preferred;
  }
  render(state);
}

async function run(message, preferred) {
  if (!tab || tab.id == null) return;
  const seq = ++opSeq;
  renderWaiting(preferred, preferred === 'auto' ? '英日文 → 简体中文' : SOURCE_NAMES[preferred] + ' → 简体中文');
  statusTextEl.textContent = '正在开始翻译…';
  setBusy(true);
  try {
    await ensureScript(tab);
  } catch (e) {
    if (seq !== opSeq) return;
    // The script may already be injected; only fail if messaging also fails.
  }
  if (seq !== opSeq) return;
  try {
    showError('');
    statusTextEl.textContent = '正在翻译当前页面…';
    progressEl.textContent = '进度 0 / …';
    const current = await checkHealth();
    if (seq !== opSeq) return;
    if (!current) {
      render({mode:'idle'});
      offlineHintShown = true;
      statusTextEl.textContent = OFFLINE_HINT;
      return;
    }
    const msg = { ...message, preferred, revision: current.revision, model: current.model };
    const r = await sendToTab(tab, msg);
    if (seq !== opSeq) return;
    if (r.ok && r.value && !quickPending) quickEl.checked = !!r.value.quick?.enabled;
    if (!r.ok) {
      stopTicker();
      setBusy(false);
      showError('页面未响应：' + r.error);
      return;
    }
    render(r.value);
  } catch (e) {
    if (seq !== opSeq) return;
    stopTicker();
    setBusy(false);
    showError('翻译失败：' + ((e && e.message) || '未知错误'));
  }
}

translateBtn.addEventListener('click', () => {
  const preferred = readPreferred();
  run({ type: 'PAI_TR_TRANSLATE' }, preferred);
});

retryBtn.addEventListener('click', () => {
  const preferred = readPreferred();
  run({ type: 'PAI_TR_TRANSLATE' }, preferred);
});

if (stopBtn) {
  stopBtn.addEventListener('click', async () => {
    if (!tab || tab.id == null) return;
    const seq = ++opSeq;
    stopTicker();
    const r = await sendToTab(tab, { type: 'PAI_TR_STOP' });
    if (seq !== opSeq) return;
    if (r.ok && r.value) render(r.value);
  });
}

clearBtn.addEventListener('click', async () => {
  if (!tab || tab.id == null) return;
  const seq = ++opSeq;
  quickSeq++;
  stopTicker();
  renderWaiting(readPreferred(), '正在清除译文…');
  try { await ensureScript(tab); } catch (e) { /* nothing to clear */ }
  if (seq !== opSeq) return;
  const r = await sendToTab(tab, { type: 'PAI_TR_CLEAR' });
  if (seq !== opSeq) return;
  quickEl.checked = false;
  if (r.ok && r.value) render({ ...r.value, mode: 'cleared', total: 0, completed: 0, failed: 0, pending: 0, truncated: false, model: '', error: '' });
  else render({ mode: 'cleared', preferred: langEl.value || 'auto', total: 0 });
  // Re-read status so a late in-flight reply can never re-show old progress.
  const s = await sendToTab(tab, { type: 'PAI_TR_STATUS' });
  if (seq !== opSeq) return;
  if (s.ok && s.value && s.value.mode === 'cleared') render({ ...s.value, total: 0, completed: 0, failed: 0, pending: 0, truncated: false, model: '', error: '' });
});

function readPreferred() {
  const v = langEl && langEl.value;
  return v === 'en' || v === 'ja' ? v : 'auto';
}

langEl.addEventListener('change', async () => {
  const preferred = readPreferred();
  // Language switch resets displayed progress; never keep stale numbers from an old run.
  opSeq++;
  stopTicker();
  renderWaiting(preferred, '已切换语言，点击“翻译此页”开始。');
  translateBtn.textContent = '翻译此页';
  retryBtn.hidden = true;
  setBusy(false);
  if (quickEl.checked) await configureQuick(true, false);
});

async function configureQuick(enabled, inject) {
  const seq = ++quickSeq;
  quickPending = true;
  syncQuick();
  try {
    if (inject) {
      await chrome.scripting.executeScript({
        target: { tabId: tab.id }, files: ['layout.js', 'content.js', 'quick.js']
      });
    }
    if (seq !== quickSeq) return;
    const reply = await sendToTab(tab, {
      type: 'PAI_TR_QUICK_CONFIG', enabled, preferred: readPreferred()
    });
    if (seq !== quickSeq) return;
    if (!reply.ok || reply.value?.enabled !== enabled) throw new Error('页面未响应');
    quickEl.checked = reply.value.enabled;
  } catch (err) {
    if (seq !== quickSeq) return;
    quickEl.checked = false;
    showError('无法更新划词翻译，请刷新网页后重试。');
  } finally {
    quickPending = false;
    syncQuick();
  }
}

quickEl.addEventListener('change', () => configureQuick(quickEl.checked, quickEl.checked));

window.addEventListener('pagehide', stopTicker);
window.addEventListener('beforeunload', stopTicker);

// The background also informs injected tabs, even when this popup is closed.
if (chrome.runtime && chrome.runtime.onMessage) {
  chrome.runtime.onMessage.addListener((msg) => {
    if (!msg || msg.type !== 'PAI_TR_CONFIG_CHANGED') return false;
    opSeq++;
    quickSeq++;
    stopTicker();
    quickEl.checked = false;
    render({ mode: 'idle', preferred: readPreferred(), total: 0 });
    if (!switching) checkHealth();
    return false;
  });
}

function modelName(stem) {
  return String(stem || '').replace(/-Q4_K_M$/, '');
}
function note(text, problem = false) {
  modelNote.textContent = text;
  modelNote.classList.toggle('problem', problem);
}
function setControls() {
  syncQuick();
  modelEl.disabled = switching || !health || !health.models || health.models.length < 2;
  switchBtn.disabled = modelEl.disabled || modelEl.value === health.model;
  connection.disabled = switching;
  switchBtn.textContent = switching ? '加载中' : '切换';
}
function deviceLabel(info) {
  if (!info || !info.device) return '';
  if (info.device === 'gpu') {
    if (info.gpu_backend === 'vulkan') return 'GPU(Vulkan)';
    if (info.gpu_backend === 'cuda') return 'GPU(CUDA)';
    return 'GPU';
  }
  if (info.device === 'cpu') return 'CPU';
  return '';
}
function showHealth(info) {
  health = info;
  connection.textContent = info ? '本机在线' : '离线 · 重连';
  connection.dataset.online = String(Boolean(info));
  if (info) {
    for (const opt of modelEl.options) opt.disabled = !info.models?.includes(opt.value);
    modelEl.value = info.model;
    modelEl.title = info.model;
    const dev = deviceLabel(info);
    if (info.device === 'gpu') {
      note('当前使用 ' + modelName(info.model) + ' · ' + dev + ' 加速，仅在本机翻译。');
    } else if (info.device === 'cpu') {
      note('当前使用 ' + modelName(info.model) + ' · CPU 模式（速度较慢；有显卡可重跑 Setup-PAI-TR.cmd 开启 GPU 加速）。');
    } else {
      note('当前使用 ' + modelName(info.model) + '，仅在本机翻译。');
    }
  } else {
    modelEl.selectedIndex = -1;
    modelEl.title = '';
  }
  if (info) {
    if (offlineHintShown && statusTextEl.textContent === OFFLINE_HINT) {
      statusTextEl.textContent = IDLE_STATUS;
    }
    offlineHintShown = false;
  }
  setControls();
}
async function request(msg) {
  const response = await chrome.runtime.sendMessage(msg);
  if (!response?.ok || !response.result?.model) {
    throw new Error(response?.error || 'PAI-R 未响应，请重新启动服务。');
  }
  return response.result;
}
async function checkHealth() {
  const id = ++probeId;
  try {
    const info = await request({type:'PAI_TR_HEALTH'});
    if (id === probeId) showHealth(info);
    return info;
  } catch (e) {
    if (id === probeId) {
      showHealth(null);
      note('请先运行 Start-PAI-TR.cmd，等待服务就绪。' + (e.message || ''), true);
    }
    return null;
  }
}
connection.addEventListener('click', checkHealth);
document.getElementById('glossary').addEventListener('click', () => chrome.runtime.openOptionsPage());
modelEl.addEventListener('change', () => {
  setControls();
  if (!health) return;
  if (modelEl.value === health.model) showHealth(health);
  else note('当前为 ' + modelName(health.model) + '。切换会清除所有标签页的旧译文，重启服务恢复默认。');
});
switchBtn.addEventListener('click', async () => {
  if (switching || switchBtn.disabled) return;
  const desired = modelEl.value;
  switching = true;
  probeId++;
  opSeq++;
  stopTicker();
  setControls();
  translateBtn.disabled = langEl.disabled = retryBtn.disabled = true;
  note('正在加载 ' + modelName(desired) + '，请稍候…');
  try {
    const info = await request({type:'PAI_TR_SET_MODEL', model:desired});
    if (info.model !== desired) throw new Error('服务返回的模型与所选模型不同。');
    showHealth(info);
    render({mode:'idle'});
    note('已切换至 ' + modelName(info.model) + '。请重新翻译页面。');
  } catch (e) {
    const current = await checkHealth();
    note('切换失败。' + (current ? '当前使用 ' + modelName(current.model) + '。' : '请检查本机服务。') + e.message, true);
  } finally {
    switching = false;
    setControls();
    setBusy(false);
    await refresh();
  }
});
refresh();
checkHealth();
