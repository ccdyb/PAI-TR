// PAI-TR options: edit and persist the local glossary only.
const GLOSSARY_KEY = 'paitrGlossary';
const MAX_ENTRIES = 200;
const MAX_CHARS = 20000;
const MAX_LINE_CHARS = 320;
const MAX_TERM_CHARS = 100;
const MAX_TRANSLATION_CHARS = 200;

const glossaryEl = document.getElementById('glossary');
const saveBtn = document.getElementById('save');
const clearBtn = document.getElementById('clear');
const counterEl = document.getElementById('counter');
const messageEl = document.getElementById('message');
const scopeEl = document.getElementById('scope');
const domains = globalThis.__PAITR_DOMAINS__;
const drafts = new Map();
let scope = '';
for (const [id, name] of Object.entries(domains.names)) scopeEl.add(new Option(name, id));

let busy = false;

function normalizeGlossaryTerm(value) {
  return String(value).trim().replace(/\s+/g, ' ');
}

function parseGlossary(raw) {
  const source = (typeof raw === 'string' ? raw : '').replace(/\r\n?/g, '\n');
  if (!source.trim()) return { ok: true, text: '', count: 0 };
  if (source.length > MAX_CHARS) {
    return { ok: false, error: '术语表过长（最多 ' + MAX_CHARS + ' 字符）' };
  }
  const lines = source.split('\n');
  const terms = [];
  const seen = new Map();
  const normalized = [];
  for (let i = 0; i < lines.length; i++) {
    const lineNo = i + 1;
    const line = lines[i].trim();
    if (!line) continue;
    if (line.length > MAX_LINE_CHARS) {
      return { ok: false, error: '第 ' + lineNo + ' 行过长（最多 ' + MAX_LINE_CHARS + ' 字符）' };
    }
    const eq = line.indexOf('=');
    if (eq < 0) {
      return { ok: false, error: '第 ' + lineNo + ' 行格式错误，应为“原词 = 简中译法”' };
    }
    const original = normalizeGlossaryTerm(line.slice(0, eq));
    const translation = line.slice(eq + 1).trim();
    if (!original || !translation) {
      return { ok: false, error: '第 ' + lineNo + ' 行格式错误，应为“原词 = 简中译法”' };
    }
    if (original.length > MAX_TERM_CHARS) {
      return { ok: false, error: '第 ' + lineNo + ' 行原词过长（最多 ' + MAX_TERM_CHARS + ' 字符）' };
    }
    if (translation.length > MAX_TRANSLATION_CHARS) {
      return { ok: false, error: '第 ' + lineNo + ' 行译法过长（最多 ' + MAX_TRANSLATION_CHARS + ' 字符）' };
    }
    const key = original.toLowerCase();
    if (seen.has(key)) {
      return {
        ok: false,
        error: '第 ' + lineNo + ' 行原词重复：' + original
          + '（首次出现在第 ' + seen.get(key) + ' 行）'
      };
    }
    seen.set(key, lineNo);
    terms.push({ original, translation });
    normalized.push(original + ' = ' + translation);
    if (terms.length > MAX_ENTRIES) {
      return { ok: false, error: '术语条目过多（最多 ' + MAX_ENTRIES + ' 条）' };
    }
  }
  return { ok: true, text: normalized.join('\n'), count: terms.length };
}

function updateCounter() {
  const value = glossaryEl.value || '';
  const lines = value.split(/\r\n?|\n/).filter((line) => line.trim()).length;
  const over = lines > MAX_ENTRIES || value.length > MAX_CHARS;
  counterEl.textContent = '已填写 ' + lines + ' / ' + MAX_ENTRIES + ' 条，'
    + value.length + ' / ' + MAX_CHARS + ' 字符';
  counterEl.classList.toggle('over', over);
}

function setMessage(text, kind) {
  messageEl.textContent = text || '';
  messageEl.className = 'message' + (kind ? ' ' + kind : '');
}

function setBusy(value) {
  busy = value;
  scopeEl.disabled = value;
  glossaryEl.readOnly = value;
  saveBtn.disabled = value;
  clearBtn.disabled = value;
}

async function loadGlossary() {
  setBusy(true);
  try {
    if (drafts.has(scope)) {
      glossaryEl.value = drafts.get(scope);
      updateCounter();
      setMessage('已恢复尚未保存的编辑。', '');
      return;
    }
    if (scope) {
      const key = domains.key(scope);
      const data = await chrome.storage.local.get(key);
      glossaryEl.value = data[key] || '';
      updateCounter();
      setMessage('仅对“' + domains.names[scope] + '”生效。未填写的词沿用通用术语和内置译法。', '');
      return;
    }
    let raw = '';
    try {
      const synced = await chrome.runtime.sendMessage({ type: 'PAI_TR_GET_GLOSSARY' });
      if (synced && synced.ok && synced.result && typeof synced.result.local === 'string') {
        raw = synced.result.local;
      }
    } catch (err) {
      raw = '';
    }
    if (!raw) {
      const data = await chrome.storage.local.get(GLOSSARY_KEY);
      raw = data && typeof data[GLOSSARY_KEY] === 'string' ? data[GLOSSARY_KEY] : '';
    }
    glossaryEl.value = raw;
    updateCounter();
    if (raw) {
      setMessage('已读取本地术语表。', '');
    } else {
      setMessage('尚未添加通用术语。', '');
    }
  } catch (err) {
    setMessage('读取术语表失败：' + ((err && err.message) || '未知错误'), 'error');
  } finally {
    setBusy(false);
  }
}

async function syncGlossaryToService(text) {
  try {
    const result = await chrome.runtime.sendMessage({ type: 'PAI_TR_SET_GLOSSARY', text: text || '' });
    if (result && result.ok && result.result && result.result.unavailable) {
      return 'offline';
    }
    if (!result || !result.ok) {
      return 'error';
    }
    return 'ok';
  } catch (err) {
    return 'offline';
  }
}

async function saveGlossary(clear = false) {
  if (busy) return;
  const parsed = parseGlossary(clear ? '' : glossaryEl.value);
  if (!parsed.ok) {
    setMessage(parsed.error, 'error');
    return;
  }
  setBusy(true);
  try {
    const key = scope ? domains.key(scope) : GLOSSARY_KEY;
    if (parsed.count) await chrome.storage.local.set({ [key]: parsed.text });
    else await chrome.storage.local.remove(key);
    drafts.delete(scope);
    glossaryEl.value = parsed.text;
    updateCounter();
    if (scope) {
      setMessage('已保存“' + domains.names[scope] + '”术语 ' + parsed.count + ' 条。', 'ok');
    } else if (parsed.count === 0) {
      const sync = await syncGlossaryToService('');
      setMessage(sync === 'ok'
        ? '已清空术语表，恢复为默认空列表。'
        : '已清空浏览器中的术语表。本机服务未同步，重连后会再写入。', 'ok');
    } else {
      const sync = await syncGlossaryToService(parsed.text);
      setMessage(sync === 'ok'
        ? '已保存 ' + parsed.count + ' 条术语，已打开页面中的旧译文将被清除。文档翻译将使用同一份术语表。'
        : '已保存 ' + parsed.count + ' 条术语。本机服务未同步，重连后文档翻译才能使用这些术语。', 'ok');
    }
  } catch (err) {
    setMessage('保存术语表失败：' + ((err && err.message) || '未知错误'), 'error');
  } finally {
    setBusy(false);
  }
}

scopeEl.addEventListener('change', () => {
  scope = scopeEl.value;
  glossaryEl.value = '';
  loadGlossary();
});

glossaryEl.addEventListener('input', () => {
  drafts.set(scope, glossaryEl.value);
  updateCounter();
  if (messageEl.classList.contains('error')) setMessage('', '');
});
saveBtn.addEventListener('click', () => saveGlossary());
clearBtn.addEventListener('click', () => saveGlossary(true));
loadGlossary();
