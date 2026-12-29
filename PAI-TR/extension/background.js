// PAI-TR service worker: the only place that talks to the local backend.
importScripts('domains.js');
const domains = globalThis.__PAITR_DOMAINS__;
const SERVICE_ORIGIN = 'http://127.0.0.1:18761';
const TRANSLATE_ENDPOINT = SERVICE_ORIGIN + '/v1/translate';
const HEALTH_ENDPOINT = SERVICE_ORIGIN + '/health';
const MODEL_ENDPOINT = SERVICE_ORIGIN + '/v1/model';
const GLOSSARY_ENDPOINT = SERVICE_ORIGIN + '/v1/glossary';
const ASR_START_ENDPOINT = SERVICE_ORIGIN + '/v1/asr/start';
const ASR_CHUNK_ENDPOINT = SERVICE_ORIGIN + '/v1/asr/chunk';
const ASR_STOP_ENDPOINT = SERVICE_ORIGIN + '/v1/asr/stop';
const TRANSLATE_TIMEOUT_MS = 60000;
const MODEL_TIMEOUT_MS = 90000;
const HEALTH_TIMEOUT_MS = 15000;
const ASR_START_TIMEOUT_MS = 120000;
const ASR_CHUNK_TIMEOUT_MS = 20000;
const ASR_MAX_AUDIO_BASE64_CHARS = 180000;
const OFFSCREEN_DOCUMENT = 'offscreen.html';

const GLOSSARY_KEY = 'paitrGlossary';
const GLOSSARY_PENDING_KEY = 'paitrGlossaryPending';
const ALLOWED_MODELS = ['Hy-MT3-1.8B-Q4_K_M', 'HY-MT1.5-1.8B-Q4_K_M'];

const GLOSSARY_MAX_LINES = 200;
const GLOSSARY_MAX_CHARS = 20000;
const GLOSSARY_MAX_LINE_CHARS = 320;
const GLOSSARY_MAX_TERM_CHARS = 100;
const GLOSSARY_MAX_TRANSLATION_CHARS = 200;

// One initial request plus at most four smaller split requests when glossary
// markers cannot be restored from a response. The total is strictly bounded.
const MAX_GLOSSARY_REQUESTS = 5;
const MAX_SPLIT_PIECES = 4;

const PLACEHOLDER_WRAPPERS = [
  ['[[', ']]'], ['{{', '}}'], ['⟦', '⟧'], ['⟪', '⟫'], ['⟬', '⟭'],
  ['⦃', '⦄'], ['⟮', '⟯'], ['⦗', '⦘'], ['〖', '〗'], ['〔', '〕'], ['【', '】']
];

// Parsing the glossary is repeated for every short label in dense UI areas;
// key it on the raw stored string so real glossary edits always win.
const glossaryRawCache = new Map();

function escapeRegExp(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function countOccurrences(hay, needle) {
  if (!needle) return 0;
  return hay.split(needle).length - 1;
}

function pickModel(payload) {
  if (payload && typeof payload.model === 'string' && payload.model) return payload.model;
  return 'unknown';
}

// ---------- glossary parsing (kept in sync with options.js) ----------
function normalizeGlossaryTerm(value) {
  return String(value).trim().replace(/\s+/g, ' ');
}

function parseGlossaryText(raw) {
  const source = typeof raw === 'string' ? raw.replace(/\r\n?/g, '\n') : '';
  if (!source.trim()) return { text: '', terms: [] };
  if (source.length > GLOSSARY_MAX_CHARS) {
    throw new Error('术语表过长（最多 ' + GLOSSARY_MAX_CHARS + ' 字符）');
  }
  const lines = source.split('\n');
  const terms = [];
  const seen = new Map();
  const normalizedLines = [];
  for (let i = 0; i < lines.length; i++) {
    const lineNo = i + 1;
    const line = lines[i].trim();
    if (!line) continue;
    if (line.length > GLOSSARY_MAX_LINE_CHARS) {
      throw new Error('第 ' + lineNo + ' 行过长（最多 ' + GLOSSARY_MAX_LINE_CHARS + ' 字符）');
    }
    const eq = line.indexOf('=');
    if (eq < 0) {
      throw new Error('第 ' + lineNo + ' 行格式错误，应为“原词 = 简中译法”');
    }
    const original = normalizeGlossaryTerm(line.slice(0, eq));
    const translation = line.slice(eq + 1).trim();
    if (!original || !translation) {
      throw new Error('第 ' + lineNo + ' 行格式错误，应为“原词 = 简中译法”');
    }
    if (original.length > GLOSSARY_MAX_TERM_CHARS) {
      throw new Error('第 ' + lineNo + ' 行原词过长（最多 ' + GLOSSARY_MAX_TERM_CHARS + ' 字符）');
    }
    if (translation.length > GLOSSARY_MAX_TRANSLATION_CHARS) {
      throw new Error('第 ' + lineNo + ' 行译法过长（最多 ' + GLOSSARY_MAX_TRANSLATION_CHARS + ' 字符）');
    }
    const key = original.toLowerCase();
    if (seen.has(key)) {
      throw new Error('第 ' + lineNo + ' 行原词重复：' + original
        + '（首次出现在第 ' + seen.get(key) + ' 行）');
    }
    seen.set(key, lineNo);
    terms.push({ original, translation, key, custom: true });
    normalizedLines.push(original + ' = ' + translation);
    if (terms.length > GLOSSARY_MAX_LINES) {
      throw new Error('术语条目过多（最多 ' + GLOSSARY_MAX_LINES + ' 条）');
    }
  }
  return { text: normalizedLines.join('\n'), terms };
}

function storedTerms(data, key) {
  const raw = data?.[key];
  if (raw === undefined || raw === null || raw === '') return [];
  if (typeof raw !== 'string') {
    throw new Error('本地术语表格式错误（请在设置页重新保存）');
  }
  const cached = glossaryRawCache.get(key);
  if (cached?.raw === raw) return cached.terms;
  try {
    const terms = parseGlossaryText(raw).terms;
    glossaryRawCache.set(key, { raw, terms });
    return terms;
  } catch (err) {
    throw new Error('本地术语表格式错误：' + ((err && err.message) || '无法解析'));
  }
}

async function readGlossaryTerms(domain) {
  const scopedKey = Object.hasOwn(domains.names, domain) ? domains.key(domain) : null;
  let data;
  try {
    data = await chrome.storage.local.get(scopedKey ? [GLOSSARY_KEY, scopedKey] : GLOSSARY_KEY);
  } catch (err) {
    throw new Error('无法读取本地术语表');
  }
  const common = storedTerms(data, GLOSSARY_KEY);
  if (!scopedKey) return common;
  const scoped = storedTerms(data, scopedKey);
  if (!scoped.length) return common;
  const overrides = new Set(scoped.map(term => term.key));
  return scoped.concat(common.filter(term => !overrides.has(term.key)));
}

// ---------- compact UI labels (exact whole-label matches only) ----------
// Only consulted when the page controller marks a short element with
// compact: true. Matching is on the normalized whole label, never a substring
// of page HTML or normal prose, and user glossary entries always take priority.
const COMPACT_UI_MAX_LABEL_CHARS = 48;
const COMPACT_UI_TERM_PAIRS = [
  // Model comparison dashboards and charts
  ['Data from Artificial Analysis', '数据来自 Artificial Analysis'],
  ['Try T3 Code', '试用 T3 Code'],
  ['Benchmarks', '基准测试'],
  ['Benchmark', '基准测试'],
  ['Usage', '用量'],
  ['Cost', '成本'],
  ['Cost vs intelligence', '成本与智能'],
  ['Cost vs. intelligence', '成本与智能'],
  ['Time per task', '单次任务耗时'],
  ['Time per task vs intelligence', '单次任务耗时与智能'],
  ['Time per task vs. intelligence', '单次任务耗时与智能'],
  ['Tokens per task', '每项任务的 Token 数'],
  ['Total tokens', '总 Token 数'],
  ['Cost per task', '单次任务成本'],
  ['Total cost', '总成本'],
  ['Code only', '仅代码'],
  ['Pareto line', '帕累托线'],
  ['Linear', '线性'],
  ['Log', '对数'],
  ['Bars', '柱状图'],
  ['Scatter', '散点图'],
  ['Model', '模型'],
  ['Models', '模型'],
  ['Reasoning', '推理'],
  ['none', '无'],
  ['minimal', '最低'],
  ['low', '低'],
  ['medium', '中'],
  ['high', '高'],
  ['xhigh', '超高'],
  ['max', '最高'],
  ['persistent', '持久'],
  ['Frontier', '前沿'],
  ['Small', '小'],
  ['Large', '大'],
  ['Notable', '值得关注'],
  ['All', '全部'],
  ['Show all models', '显示全部模型'],
  ['Find models', '查找模型'],
  ['Search models', '搜索模型'],
  ['Price', '价格'],
  ['Pricing', '定价'],
  ['Intelligence', '智能'],
  ['Task', '任务'],
  ['Tasks', '任务'],
  ['Context', '上下文'],
  ['Context window', '上下文窗口'],
  ['Parameters', '参数'],
  ['Release date', '发布日期'],
  ['Last updated', '最近更新'],
  ['Version', '版本'],
  ['License', '许可证'],
  ['Open source', '开源'],
  ['Performance', '性能'],
  ['Quality', '质量'],
  ['Latency', '延迟'],
  ['Speed', '速度'],
  ['Total', '总计'],
  ['Average', '平均'],
  ['Compare', '对比'],
  ['Comparison', '对比'],
  ['Chart', '图表'],
  // Common interface actions and navigation
  ['Search', '搜索'],
  ['Filter', '筛选'],
  ['Filters', '筛选'],
  ['Sort', '排序'],
  ['Sort by', '排序方式'],
  ['Settings', '设置'],
  ['Save', '保存'],
  ['Cancel', '取消'],
  ['Close', '关闭'],
  ['Delete', '删除'],
  ['Edit', '编辑'],
  ['Add', '添加'],
  ['Update', '更新'],
  ['Refresh', '刷新'],
  ['Reload', '重新加载'],
  ['Loading', '加载中'],
  ['Loading...', '加载中'],
  ['Loading…', '加载中'],
  ['More', '更多'],
  ['Show more', '显示更多'],
  ['Show less', '显示更少'],
  ['Show all', '显示全部'],
  ['See more', '查看更多'],
  ['See all', '查看全部'],
  ['View all', '查看全部'],
  ['Read more', '阅读更多'],
  ['Learn more', '了解更多'],
  ['Log in', '登录'],
  ['Sign in', '登录'],
  ['Log out', '退出登录'],
  ['Sign out', '退出登录'],
  ['Sign up', '注册'],
  ['Copy', '复制'],
  ['Download', '下载'],
  ['Upload', '上传'],
  ['Share', '分享'],
  ['Help', '帮助'],
  ['Home', '首页'],
  ['Next', '下一步'],
  ['Previous', '上一步'],
  ['Back', '返回'],
  ['Continue', '继续'],
  ['Submit', '提交'],
  ['Send', '发送'],
  ['Confirm', '确认'],
  ['Done', '完成'],
  ['Apply', '应用'],
  ['Reset', '重置'],
  ['Clear', '清除'],
  ['Clear all', '全部清除'],
  ['Open', '打开'],
  ['View', '查看'],
  ['Details', '详情'],
  ['Yes', '是'],
  ['No', '否'],
  ['On', '开'],
  ['Off', '关'],
  ['Enabled', '已启用'],
  ['Disabled', '已禁用'],
  ['Default', '默认'],
  ['Auto', '自动'],
  ['Custom', '自定义'],
  ['New', '新'],
  ['Beta', '测试版'],
  ['Popular', '热门'],
  ['Trending', '趋势'],
  ['Featured', '精选'],
  ['Recommended', '推荐'],
  ['Free', '免费'],
  ['Paid', '付费'],
  ['Pro', '专业版'],
  ['Enterprise', '企业版'],
  ['Docs', '文档'],
  ['Documentation', '文档'],
  ['Blog', '博客'],
  ['About', '关于'],
  ['Contact', '联系'],
  ['Privacy', '隐私'],
  ['Terms', '条款'],
  ['Status', '状态'],
  ['Language', '语言'],
  ['Theme', '主题'],
  ['Dark', '深色'],
  ['Light', '浅色'],
  ['Table', '表格'],
  ['List', '列表'],
  ['Grid', '网格'],
  ['Cards', '卡片'],
  ['Export', '导出'],
  ['Import', '导入'],
  ['Retry', '重试'],
  ['Try again', '重试'],
  ['Expand', '展开'],
  ['Collapse', '收起'],
  ['Expand all', '全部展开'],
  ['Collapse all', '全部收起'],
  ['Select', '选择'],
  ['Select all', '全选'],
  ['Deselect', '取消选择'],
  ['Remove', '移除'],
  ['Rename', '重命名'],
  ['Pin', '置顶'],
  ['Unpin', '取消置顶'],
  ['Bookmark', '收藏'],
  ['Favorites', '收藏'],
  ['History', '历史记录'],
  ['Recent', '最近'],
  ['Saved', '已保存'],
  ['Public', '公开'],
  ['Private', '私有'],
  ['Account', '账户'],
  ['Profile', '个人资料'],
  ['Notifications', '通知'],
  ['Preferences', '偏好设置'],
  ['General', '通用'],
  ['Advanced', '高级'],
  ['Appearance', '外观'],
  ['Extensions', '扩展'],
  ['Plugins', '插件'],
  ['Integrations', '集成'],
  ['Upgrade', '升级'],
  ['Get started', '开始使用'],
  ['Today', '今天'],
  ['Yesterday', '昨天'],
  ['This week', '本周'],
  ['This month', '本月'],
  ['Last 7 days', '最近 7 天'],
  ['Last 30 days', '最近 30 天'],
  ['Daily', '每日'],
  ['Weekly', '每周'],
  ['Monthly', '每月'],
  ['Unlimited', '无限制'],
  // Japanese interface labels
  ['検索', '搜索'],
  ['検索する', '搜索'],
  ['検索結果', '搜索结果'],
  ['設定', '设置'],
  ['保存する', '保存'],
  ['キャンセル', '取消'],
  ['閉じる', '关闭'],
  ['削除', '删除'],
  ['削除する', '删除'],
  ['編集', '编辑'],
  ['編集する', '编辑'],
  ['追加', '添加'],
  ['更新する', '更新'],
  ['詳細', '详情'],
  ['詳細を見る', '查看详情'],
  ['詳しく見る', '了解更多'],
  ['一覧', '列表'],
  ['表示', '显示'],
  ['非表示', '隐藏'],
  ['戻る', '返回'],
  ['次へ', '下一步'],
  ['前へ', '上一步'],
  ['完了', '完成'],
  ['確認', '确认'],
  ['登録', '注册'],
  ['登録する', '注册'],
  ['ログイン', '登录'],
  ['ログアウト', '退出登录'],
  ['送信', '发送'],
  ['コピー', '复制'],
  ['ダウンロード', '下载'],
  ['アップロード', '上传'],
  ['共有', '分享'],
  ['ヘルプ', '帮助'],
  ['ホーム', '首页'],
  ['絞り込み', '筛选'],
  ['並び替え', '排序'],
  ['すべて', '全部'],
  ['すべて表示', '显示全部'],
  ['もっと見る', '查看更多'],
  ['続きを読む', '阅读更多'],
  ['読み込み中', '加载中'],
  ['読み込み中...', '加载中'],
  ['エラー', '错误'],
  ['失敗', '失败'],
  ['はい', '是'],
  ['いいえ', '否'],
  ['オン', '开'],
  ['オフ', '关'],
  ['有効', '已启用'],
  ['無効', '已禁用'],
  ['デフォルト', '默认'],
  ['自動', '自动'],
  ['カスタム', '自定义'],
  ['新規', '新建'],
  ['人気', '热门'],
  ['おすすめ', '推荐'],
  ['無料', '免费'],
  ['有料', '付费'],
  ['料金', '定价'],
  ['ドキュメント', '文档'],
  ['ブログ', '博客'],
  ['について', '关于'],
  ['お問い合わせ', '联系'],
  ['プライバシー', '隐私'],
  ['利用規約', '使用条款'],
  ['ステータス', '状态'],
  ['言語', '语言'],
  ['テーマ', '主题'],
  ['ダーク', '深色'],
  ['ライト', '浅色'],
  ['比較', '对比'],
  ['エクスポート', '导出'],
  ['インポート', '导入'],
  ['テーブル', '表格'],
  ['リスト', '列表'],
  ['合計', '总计'],
  ['スコア', '得分'],
  ['ランキング', '排名'],
  ['名前', '名称'],
  ['プロバイダー', '提供商'],
  ['パラメータ', '参数'],
  ['コンテキスト', '上下文'],
  ['入力', '输入'],
  ['出力', '输出'],
  ['レイテンシ', '延迟'],
  ['サイズ', '大小'],
  ['利用可能', '可用'],
  ['インストール済み', '已安装'],
  ['必須', '必填'],
  ['任意', '可选'],
  ['始める', '开始使用'],
  ['アップグレード', '升级'],
  ['アカウント', '账户'],
  ['一般', '通用'],
  ['外観', '外观'],
  ['拡張機能', '扩展'],
  ['連携', '集成'],
  ['利用量', '用量'],
  ['使用量', '用量'],
  ['無制限', '无限制'],
  ['今日', '今天'],
  ['昨日', '昨天'],
  ['今週', '本周'],
  ['今月', '本月'],
  ['モデル', '模型'],
  ['ベンチマーク', '基准测试'],
  ['推論', '推理'],
  ['最小', '最低'],
  ['すべてのモデル', '全部模型'],
  ['モデルを検索', '查找模型'],
  ['コスト', '成本'],
  ['トークン', 'Token'],
  ['タスク', '任务'],
  ['総トークン', '总 Token 数'],
  ['総コスト', '总成本'],
  ['タスクあたりのコスト', '单次任务成本'],
  ['タスクあたりのトークン', '每项任务的 Token 数'],
  ['コードのみ', '仅代码'],
  ['線形', '线性'],
  ['対数', '对数'],
  ['棒グラフ', '柱状图'],
  ['散布図', '散点图'],
  ['パレート線', '帕累托线']
];
const COMPACT_UI_TERM_PATTERNS = [
  // Model count labels such as "Models 8" or "Models8": the page already shows
  // the badge number next to the label, so the label alone is enough.
  { re: /^models?\s*\d{1,4}$/i, translation: '模型' }
];

function normalizeCompactUiLabel(value) {
  return String(value == null ? '' : value)
    .replace(/\u00a0/g, ' ')
    .replace(/[\u200b-\u200d\u2060\ufeff]/g, '')
    .trim()
    .replace(/\s+/g, ' ');
}

const COMPACT_UI_TERMS = (() => {
  const map = new Map();
  for (const pair of COMPACT_UI_TERM_PAIRS) {
    const key = normalizeCompactUiLabel(pair[0]).toLowerCase();
    if (!key || map.has(key)) continue;
    map.set(key, pair[1]);
  }
  return map;
})();

function lookupCompactUiTerm(text) {
  if (typeof text !== 'string') return null;
  const label = normalizeCompactUiLabel(text);
  if (!label || label.length > COMPACT_UI_MAX_LABEL_CHARS) return null;
  if (/[\r\n]/.test(label)) return null;
  const direct = COMPACT_UI_TERMS.get(label.toLowerCase());
  if (direct !== undefined) return direct;
  for (const pattern of COMPACT_UI_TERM_PATTERNS) {
    if (pattern.re.test(label)) return pattern.translation;
  }
  return null;
}

// A local label still reports the real service model/revision from /health and
// still rejects stale revisions. If /health is unavailable, fall back to the
// regular model chain so real service errors are surfaced unchanged.
async function compactUiResult(translation, revision) {
  let health;
  try {
    health = await fetchHealth();
  } catch (err) {
    return null;
  }
  if (revision !== undefined && health.revision !== revision) throw staleSession();
  return makeTranslateResult(health, translation);
}

// ---------- content-script placeholder protection ----------
const CONTENT_PLACEHOLDER_RES = PLACEHOLDER_WRAPPERS.map(([open, close]) =>
  new RegExp(escapeRegExp(open) + '\\d+:[\\s\\S]*?' + escapeRegExp(close), 'g')
);
const REPEATED_CONTENT_PLACEHOLDER_RE = /⟦+PAITR\d+:[\s\S]*?⟧+/g;

function mergeRanges(ranges) {
  if (!ranges.length) return [];
  const sorted = ranges.slice().sort((a, b) => a.start - b.start || a.end - b.end);
  const merged = [];
  for (const range of sorted) {
    if (!merged.length || range.start > merged[merged.length - 1].end) {
      merged.push({ start: range.start, end: range.end });
    } else if (range.end > merged[merged.length - 1].end) {
      merged[merged.length - 1].end = range.end;
    }
  }
  return merged;
}

function findProtectedRanges(text) {
  const ranges = [];
  for (const re of CONTENT_PLACEHOLDER_RES) {
    re.lastIndex = 0;
    let m;
    while ((m = re.exec(text))) {
      if (!m[0]) { re.lastIndex++; continue; }
      ranges.push({ start: m.index, end: m.index + m[0].length });
    }
  }
  REPEATED_CONTENT_PLACEHOLDER_RE.lastIndex = 0;
  let rm;
  while ((rm = REPEATED_CONTENT_PLACEHOLDER_RE.exec(text))) {
    if (!rm[0]) { REPEATED_CONTENT_PLACEHOLDER_RE.lastIndex++; continue; }
    ranges.push({ start: rm.index, end: rm.index + rm[0].length });
  }
  return mergeRanges(ranges);
}

// ---------- glossary matching / placeholder preparation ----------
// Match IDs across current matches and older broadcasts, independent of transfers.
// https://www.hltv.org/ranking/teams/2026/december/28
const CS2_PLAYERS = [
  'FalleN yuurih YEKINDAR KSCERATO molodoy',
  'torzsi Spinx xertioN PR xelex',
  'apEX ropz ZywOo flameZ mezii',
  'Aleksib iM b1t w0nderful makazze jL s1mple',
  'sh1ro magixx tN1R donk syph0 zont1x chopper',
  'huNter- NertZ r1nkle HeavyGod MATYS',
  'SunPayus xfl0ud dem0n Krabeni dziugss',
  'XANTARES woxic Jimpphat kyxsan Wicadia',
  'Boombl4 zorte S1ren d1Ledez Magnojez',
  'Ax1Le nafany BELCHONOKK fame ArtFr0st',
  'nin9 bLitz Techno 910 cobrazera Senzu mzinho',
  'NiKo TeSeS m0NESY kyousuke karrigan',
  'KaiR0N- Xant3r robo khaN',
  'stavn sjuush Krimbo adamb xKacpersky',
  'HObbit FL1T Jame xiELO zweih',
  'arT dumau latto try HUASOPEEK n1ssim',
  'NAF EliGE malbsMd JT Jorko',
  'LNZ nqz insani venomzera tomaszin',
  'device rain Gizmy sirah poiii',
  'MisteM regali soulfly Kvem jottAAA',
  'alex666 npl kensizor esenthial s1zzi',
  'Brollan nilo susp MartinezSa Chr1zN',
  'frozen Twistzz Neityu jcobbb JBOEN broky',
  'tabseN JDC faveN blameF gr1ks',
  'fEAR jambo jackasmo cairne mazay',
  'n0rb3r7 kade0 mizu dwushka frontales',
  'jks aliStair INS Vexite nettik max dgt luchov',
  'REZ shalfey Tauson FL4MUS hypex',
  'MaSvAl lattykk sFade8 AW tenzy',
  'JamYoung Moseyuh Mercury Starry 259 somebody Summer advent'
].join(' ').split(' ');

const CS2_AMBIGUOUS = new Set([
  'try', 'art', 'im', 'rain', 'device', 'frozen', 'fallen', 'apex', 'fear', 'max', 'fame',
  'blitz', 'techno', 'chopper', 'mercury', 'summer', 'somebody', 'advent', 'starry', 'aw', 'pr', 'ins', '910', '259'
]);

function playerMention(name, segment, index) {
  const word = segment.slice(index, index + name.length);
  if (word === name && /[a-z]/.test(name) && /[A-Z]/.test(name)) return true;
  const before = segment.slice(0, index);
  const after = segment.slice(index + name.length);
  const pair = after.match(/^(?:\s+and\s+(\S+))?\s+(?:traded|trade|hold|push|peek|are|were|have)\b/i);
  const teammate = pair && (pair[1] || before.match(/(\S+)\s+and\s+$/i)?.[1]);
  if (teammate && CS2_PLAYER_KEYS.has(teammate.toLowerCase())) return true;
  if (name === 'try' && (/^\s+(?:to|and)\b/i.test(after) || /\b(?:will|can|to|a|they|we)\s+$/i.test(before))) return false;
  if (/\b(?:a|an|the|this|that|your|my)\s+$/i.test(before)) return false;
  if (/^\s+(?:opens? up|opened up|takes? down|steps? up|comes? through|gets? away|on the (?:awp|flank)|with (?:the|an?) (?:awp|kill|double|triple|headshot))\b/i.test(after)) return true;
  return /^(?:['’]s\b|\s+(?:gets|got|takes|took|picks|finds|found|kills|killed|wins|won|clutches|holds|peeks|swings|drops|goes|misses|saves|plants|defuses|rotates|pushes|hits?|falls|called|traded|is (?:holding|peeking|pushing|last|alone)|has (?:the bomb|an? AWP))\b)/i.test(after) ||
    /\b(?:kills|finds|eliminates|against|versus|vs\.?|taken down by|frag from|shot from|down to)\s+$/i.test(before);
}

// Spoken names from the English recognizer. Use the same glossary markers as
// written IDs, so user corrections still take precedence over these spellings.
const CS2_SPOKEN_NAMES = {
  NiKo: ['nico', 'neeko', 'neko'],
  TeSeS: ['tess', 'tes', 'tesses', 'tessess', 'te ses', 'tess es', 'tess s', 'tessis'],
  m0NESY: ['monesy', 'monezy', 'monessy', 'monessi', 'monisi', 'monasy', 'monacy', 'monesty', 'monesee', 'modesty'],
  karrigan: ['kerrigan', 'carrigan', 'karigan'],
  kyousuke: ['kyosuke', 'kyoske', 'kyouske', 'kiosuke'],
  n1ssim: ['nissim'],
  latto: ['lato', 'lattoh'],
  dumau: ['dumao', 'dumow', 'du mau'],
  sh1ro: ['shiro'],
  ZywOo: ['zy woo', 'zai woo', 'zywu', 'zywo'],
  s1mple: ['simple'],
  b1t: ['bit'],
  w0nderful: ['wonderful']
};
const CS2_CONTEXT_ALIASES = new Set(['modesty', 'simple', 'bit', 'wonderful']);
const CS2_PLAYER_KEYS = new Set([
  ...CS2_PLAYERS.map(name => name.toLowerCase()),
  ...Object.values(CS2_SPOKEN_NAMES).flat().filter(alias => !CS2_CONTEXT_ALIASES.has(alias))
]);

function addSpokenNames(terms, normalized) {
  for (const [name, aliases] of Object.entries(CS2_SPOKEN_NAMES)) {
    for (const key of aliases) {
      if (!normalized.includes(key) || terms.some(term => term.key === key)) continue;
      const override = terms.find(term => term.key === name.toLowerCase());
      const applies = (segment, index) => {
        if (key === 'modesty') {
          const context = segment.slice(Math.max(0, index - 110), index + 110);
          return /\b(?:ni[ck]o|tesse?s?|karrigan|falcons|awp|bombsite)\b/i.test(context) || playerMention(key, segment, index);
        }
        if (CS2_CONTEXT_ALIASES.has(key)) return playerMention(key, segment, index);
        return true;
      };
      terms.push({ key, original: key, translation: override?.translation ?? name, applies, spaceEnglish: true });
    }
  }
}

const DOMAIN_TERMS = {
  minecraft: [
    ['minecraft', 'Minecraft'], ['minecraft manhunt', 'Minecraft 猎人游戏'],
    ['speedrunner', '速通者'], ['speedrunners', '速通者'], ['hunters', '猎人'],
    ['the nether', '下界'], ['nether portal', '下界传送门'], ['nether fortress', '下界要塞'],
    ['ender dragon', '末影龙'], ['ender pearl', '末影珍珠'], ['ender pearls', '末影珍珠'],
    ['blaze rod', '烈焰棒'], ['blaze rods', '烈焰棒'], ['stronghold', '要塞'],
    ['water bucket', '水桶'], ['crafting table', '工作台'], ['end portal', '末地传送门'],
    ['stay on him', '跟紧他'], ['i missed the jump', '我没跳过去'],
    ['georgenotfound', 'GeorgeNotFound'], ['sapnap', 'Sapnap'], ['badboyhalo', 'BadBoyHalo'],
    ['antfrost', 'Antfrost'], ['awesamdude', 'awesamdude'], ['captainpuffy', 'CaptainPuffy']
  ],
  ai: [
    ['large language model', '大语言模型'], ['large language models', '大语言模型'],
    ['context window', '上下文窗口'], ['fine-tuning', '微调'], ['fine tuning', '微调'],
    ['retrieval-augmented generation', '检索增强生成'], ['machine learning', '机器学习'],
    ['neural network', '神经网络'], ['neural networks', '神经网络'],
    ['大規模言語モデル', '大语言模型'], ['機械学習', '机器学习'], ['エージェント', '智能体']
  ],
  software: [
    ['pull request', '拉取请求'], ['pull requests', '拉取请求'], ['merge request', '合并请求'],
    ['repository', '代码仓库'], ['repositories', '代码仓库'], ['branch', '分支'], ['branches', '分支'],
    ['source code', '源代码'], ['code review', '代码审查'], ['dependency', '依赖项'],
    ['dependencies', '依赖项'], ['プルリクエスト', '拉取请求'], ['リポジトリ', '代码仓库'], ['ブランチ', '分支']
  ],
  research: [
    ['confidence interval', '置信区间'], ['confidence intervals', '置信区间'],
    ['control group', '对照组'], ['control groups', '对照组'], ['sample size', '样本量'],
    ['effect size', '效应量'], ['odds ratio', '比值比'], ['hazard ratio', '风险比'],
    ['statistical significance', '统计学显著性'], ['peer review', '同行评审'],
    ['信頼区間', '置信区间'], ['対照群', '对照组'], ['サンプルサイズ', '样本量']
  ],
  finance: [
    ['basis point', '基点'], ['basis points', '基点'], ['bond yield', '债券收益率'],
    ['bond yields', '债券收益率'], ['yield curve', '收益率曲线'], ['earnings per share', '每股收益'],
    ['interest rate', '利率'], ['interest rates', '利率'], ['monetary policy', '货币政策'],
    ['政策金利', '政策利率'], ['利回り', '收益率'], ['ベーシスポイント', '基点']
  ],
  cs2: [
    'Mirage', 'Inferno', 'Dust2', 'Nuke', 'Ancient', 'Anubis', 'Overpass', 'Vertigo',
    'Clutch', 'AWP', 'AK-47', 'CT', 'Eco', 'Retake', 'NAVI', 'Vitality', 'FaZe', 'G2',
    'Falcons', 'Legacy', 'Spirit', 'Team Spirit', 'MOUZ', 'FURIA', 'The MongolZ', 'MongolZ',
    'Team Liquid', 'NIP', 'MIBR', 'Aurora', 'TYLOO', 'Lynn Vision', 'Eternal Fire', 'PARIVISION',
    ...CS2_PLAYERS
  ].map(name => [name.toLowerCase(), name]).concat([
    ['na vi', 'NAVI'],
    ['hold long', '架住长道'], ['holding long', '架住长道'], ['long players', '长道上的队员'],
    ['are holding long', '正在架长道'], ['is holding long', '正在架长道'],
    ['hold these long players', '牵制长道上的对手'], ['hold the long players', '牵制长道上的对手'],
    ['opened up tunnels', '打开了隧道的突破口'], ['opens up tunnels', '打开了隧道的突破口'],
    ['are holding b site', '正在守 B 点'], ['are holding a site', '正在守 A 点'],
    ['long a', 'A 大'],
    ['dust 2', 'Dust2'], ['dust ii', 'Dust2'], ['エーダブリューピー', 'AWP'], ['クラッチ', 'Clutch']
  ])
};

function domainTerms(text, domain, userTerms) {
  if (domain === 'general') return userTerms;
  const normalized = normalizeGlossaryTerm(text).toLowerCase();
  const terms = userTerms.slice();
  if (domain === 'minecraft') {
    for (const name of ['Dream', 'Bad', 'George']) {
      const key = name.toLowerCase();
      if (!normalized.includes(key) || userTerms.some(term => term.key === key)) continue;
      const applies = (segment, index) => {
        if (!segment.startsWith(name, index)) return false;
        if (name === 'Dream') return !/\b(?:a|the|my|your|his|her) $/i.test(segment.slice(0, index));
        if (name !== 'Bad') return true;
        return /^(?:Bad[,!?]|Bad['’]s\b|Bad (?:is|was|has|can|will|just|got|went|fell|you|he|run)\b)/.test(segment.slice(index)) ||
          /\b(?:hey|oh|help|follow|where is|kill|chase|watch|save|to) $/i.test(segment.slice(0, index));
      };
      terms.push({ key, original: key, translation: name, applies, spaceEnglish: true });
    }
  }
  if (domain === 'cs2') {
    addSpokenNames(terms, normalized);
    const matchups = new Set(normalized.match(/\b[1-5]\s*v(?:s\.?)?\s*[1-5]\b/g));
    for (const key of matchups) {
      if (!userTerms.some(term => term.key === key)) {
        terms.push({ key, original: key, translation: key[0] + 'v' + key.at(-1), spaceEnglish: true });
      }
    }
  }
  for (const [key, translation] of DOMAIN_TERMS[domain] || []) {
    if (!normalized.includes(key)) continue;
    if (userTerms.some(term => term.key === key)) continue;
    const applies = domain === 'cs2' && CS2_AMBIGUOUS.has(key)
      ? (segment, index) => playerMention(translation, segment, index) : undefined;
    terms.push({ key, original: key, translation, applies, spaceEnglish: /^[a-z]/i.test(translation) });
  }
  if (domain && domain !== 'ai') return terms;
  return contextualTerms(text, domain === 'ai', terms);
}

const NON_AI_AGENT_PREFIX = /\b(?:FBI|CIA|secret|special|federal|undercover|intelligence|border|real estate|estate|travel|insurance|literary|sports|talent|customer service|support|sales|user|cleaning|chemical|thickening|raising|leavening|binding|reducing|oxidizing|infectious|causative)[-\s]+$/i;
const AGENT_PHRASES = [
  ['ai ', 'AI 智能体'], ['artificial intelligence ', 'AI 智能体'],
  ['coding ', '编程智能体'], ['multi-', '多智能体'], ['multi ', '多智能体']
];

const MODEL_VOCABULARY = /\b(?:tokenizers?|context window|inference|chatbots?|generative)\b|プロンプト/i;
const TOKEN_CONTEXT = /\b(?:(?:input|output|per|many|each|fewer|more|total|\d+[km]?) tokens?|token (?:usage|count|budget|limit|cost|window))\b/i;
const PROMPT_CONTEXT = /\b(?:(?:system|user|developer|custom|image|text|negative) prompts?|prompt (?:engineering|injection|caching|templates?|chaining)|prompts?\b.*\btokens?)\b/i;
const ORIGINAL_TERMS = [
  ['token', 'Token'], ['tokens', 'Token'], ['トークン', 'Token'],
  ['prompt', 'Prompt'], ['prompts', 'Prompt'], ['プロンプト', 'Prompt']
];

function isModelTerm(segment, index) {
  const tail = segment.slice(index);
  const before = segment.slice(0, index);
  if (/^tokens?\b/i.test(tail)) {
    return !/\b(?:subway|arcade|game|bus|casino|crypto|currency|access|refresh|auth|security|session|bearer|API|parking|transit|authentication)[- ]$/i.test(before) &&
      !/^tokens? (?:of|gesture|amount|payment|vote|fee|gift|sum)\b/i.test(tail);
  }
  if (/\b(?:to|will|may|can|should|could|would|might|please|command|shell) $/i.test(before)) return false;
  // A noun can introduce an infinitive, as in "shorten the prompt to save tokens".
  if (/^prompt\s+(?:reply|replies|responses?|answers?|assistance|help|action|attention|payment|delivery|service|arrival|recovery)\b/i.test(tail)) return false;
  return !/^prompts?\s+(?:you|me|them|us|users?|people|him|her|the model to)\b/i.test(tail);
}

function contextualTerms(text, ai, terms) {
  if (!/\b(?:agents?|tokens?|prompts?)\b|トークン|プロンプト/i.test(text)) return terms;
  const normalized = normalizeGlossaryTerm(text).toLowerCase();
  const defaults = [];
  const modelContext = ai || MODEL_VOCABULARY.test(text) ||
    TOKEN_CONTEXT.test(text) || PROMPT_CONTEXT.test(text) || /^(?:tokens?|prompts?)$/i.test(normalized);
  if (modelContext) {
    for (const [key, translation] of ORIGINAL_TERMS) {
      if (!normalized.includes(key) || terms.some(term => term.key === key)) continue;
      defaults.push({ key, original: key, translation, applies: isModelTerm, spaceEnglish: true });
    }
  }
  if (!ai || !/\bagents?\b/i.test(text)) return terms.concat(defaults);
  // Decide per occurrence: one sentence may mention both an AI agent and a secret agent.
  const isAiAgent = (segment, index) => !NON_AI_AGENT_PREFIX.test(segment.slice(0, index)) &&
    !/^agents? (?:of change|provocateur|orange)\b/i.test(segment.slice(index));
  for (const key of ['agent', 'agents']) {
    if (terms.some(term => term.key === key)) continue;
    const translation = terms.find(term => term.key === 'agent')?.translation ?? '智能体';
    defaults.push({ key, original: key, translation, applies: isAiAgent });
    for (const [prefix, translation] of AGENT_PHRASES) {
      const phrase = prefix + key;
      if (!normalized.includes(phrase)) continue;
      if (terms.some(term => term.key === phrase)) continue;
      defaults.push({ key: phrase, original: phrase, translation });
    }
  }
  return terms.concat(defaults);
}

function termToRegexSource(original) {
  const parts = original.split(/\s+/).filter(Boolean).map(escapeRegExp);
  let source = parts.join('\\s+');
  if (!source) source = escapeRegExp(original);
  // Terms containing ASCII word characters require English word boundaries.
  // Pure Japanese terms have no boundary and can match inside continuous text.
  if (/[A-Za-z0-9_]/.test(original)) {
    source = '(?<![A-Za-z0-9_])' + source + '(?![A-Za-z0-9_])';
  }
  return source;
}

function buildTermTable(terms, marker) {
  // Longest terms first so "New York" wins over "York".
  const sorted = terms.slice().sort((a, b) => b.original.length - a.original.length);
  const entries = sorted.map((term, index) => ({
    key: term.key,
    original: term.original,
    translation: term.translation,
    custom: term.custom,
    applies: term.applies,
    spaceEnglish: term.spaceEnglish,
    token: marker ? marker.open + 'PAI_T' + index + marker.close : ''
  }));
  const byKey = new Map();
  for (const entry of entries) {
    if (!byKey.has(entry.key)) byKey.set(entry.key, entry);
  }
  function patternFor(group) {
    if (!group.length) return null;
    return new RegExp(group.map(entry => termToRegexSource(entry.original)).join('|'), 'giu');
  }
  const custom = patternFor(entries.filter(entry => entry.custom));
  const defaults = patternFor(entries.filter(entry => !entry.custom));
  return { entries, byKey, custom, defaults };
}

// Reserve user phrases first. A default starting earlier (e.g. "pull request")
// must not consume the start of a correction (e.g. "request review").
function segmentMatches(segment, table) {
  const matches = [];
  for (const pattern of [table.custom, table.defaults]) {
    if (!pattern) continue;
    const reserved = matches.length;
    let next = 0;
    pattern.lastIndex = 0;
    let match;
    while ((match = pattern.exec(segment))) {
      const start = match.index;
      const end = pattern.lastIndex;
      while (next < reserved && matches[next].end <= start) next++;
      if (next < reserved && matches[next].start < end) {
        pattern.lastIndex = matches[next].end;
        continue;
      }
      const entry = table.byKey.get(normalizeGlossaryTerm(match[0]).toLowerCase());
      if (!entry || (entry.applies && !entry.applies(segment, start))) continue;
      matches.push({ start, end, entry });
    }
  }
  return matches.sort((a, b) => a.start - b.start);
}

function chooseGlossaryMarker(text) {
  for (const [open, close] of PLACEHOLDER_WRAPPERS) {
    if (!text.includes(open) && !text.includes(close)) return { open, close };
  }
  for (let k = 1; k <= text.length + 2; k++) {
    const open = '⟦'.repeat(k) + 'PAI';
    const close = '⟧'.repeat(k);
    if (!text.includes(open) && !text.includes(close)) return { open, close };
  }
  return { open: '\uE000PAI', close: '\uE001' };
}

function replaceSegmentTerms(segment, table, expected) {
  let out = '';
  let last = 0;
  for (const { start, end, entry } of segmentMatches(segment, table)) {
    out += segment.slice(last, start) + entry.token;
    expected.set(entry.token, (expected.get(entry.token) || 0) + 1);
    last = end;
  }
  if (!last) return { changed: false, text: segment };
  out += segment.slice(last);
  return { changed: true, text: out };
}

function prepareGlossary(text, terms) {
  const protectedRanges = findProtectedRanges(text);
  const marker = chooseGlossaryMarker(text);
  const table = buildTermTable(terms, marker);
  const expected = new Map();
  const tokenEntries = new Map(table.entries.map(entry => [entry.token, entry]));

  let changed = false;
  let out = '';
  let pos = 0;
  for (const range of protectedRanges) {
    if (range.start > pos) {
      const res = replaceSegmentTerms(text.slice(pos, range.start), table, expected);
      if (res.changed) changed = true;
      out += res.text;
    }
    out += text.slice(range.start, range.end);
    pos = range.end;
  }
  if (pos < text.length) {
    const res = replaceSegmentTerms(text.slice(pos), table, expected);
    if (res.changed) changed = true;
    out += res.text;
  }
  return {
    changed,
    text: changed ? out : text,
    expected,
    tokenEntries,
    marker
  };
}

function restoreGlossaryTranslation(raw, prep) {
  if (!prep.changed) return { ok: true, text: raw };
  for (const [token, need] of prep.expected) {
    const have = countOccurrences(raw, token);
    if (have < need) return { ok: false, reason: 'missing', token };
    if (have > need) return { ok: false, reason: 'duplicate', token };
  }
  const markerRe = new RegExp(
    escapeRegExp(prep.marker.open) + 'PAI_T\\d+' + escapeRegExp(prep.marker.close), 'g'
  );
  let mm;
  while ((mm = markerRe.exec(raw))) {
    if (!prep.expected.has(mm[0])) return { ok: false, reason: 'unknown' };
  }
  const tokens = Array.from(prep.expected.keys()).sort((a, b) => b.length - a.length);
  const tokenRe = new RegExp(tokens.map(escapeRegExp).join('|'), 'g');
  const text = raw.replace(tokenRe, (tok, offset) => {
    const entry = prep.tokenEntries.get(tok);
    if (entry?.spaceEnglish) {
      const adjacent = /[\p{L}\p{N}]/u;
      const left = adjacent.test(raw.charAt(offset - 1)) ? ' ' : '';
      const right = adjacent.test(raw.charAt(offset + tok.length)) ? ' ' : '';
      return left + entry.translation + right;
    }
    return entry?.translation ?? tok;
  });
  return { ok: true, text };
}

function placeholderFailureMessage(reason) {
  const label = reason === 'duplicate'
    ? '术语占位符重复'
    : reason === 'unknown'
      ? '译文包含未知术语占位符'
      : '术语占位符丢失';
  return label + '，无法安全还原术语译文（已保留原文，请重试）';
}

// ---------- bounded split retry for missing glossary markers ----------
function clipRanges(ranges, start, end) {
  const out = [];
  for (const r of ranges) {
    if (r.end <= start || r.start >= end) continue;
    out.push({
      start: Math.max(r.start, start) - start,
      end: Math.min(r.end, end) - start
    });
  }
  return out;
}

function collectAtomicRanges(text, terms) {
  const base = findProtectedRanges(text);
  const result = base.map((r) => ({ start: r.start, end: r.end }));
  if (terms && terms.length) {
    const table = buildTermTable(terms, null);
    const scan = (segment, offset) => {
      for (const { start, end } of segmentMatches(segment, table)) {
        result.push({ start: offset + start, end: offset + end });
      }
    };
    let pos = 0;
    for (const range of base) {
      if (range.start > pos) scan(text.slice(pos, range.start), pos);
      pos = range.end;
    }
    if (pos < text.length) scan(text.slice(pos), pos);
  }
  return mergeRanges(result);
}

function isSafeCutIndex(segment, ranges, index) {
  if (index <= 0 || index >= segment.length) return false;
  for (const r of ranges) {
    if (index > r.start && index < r.end) return false;
  }
  const prev = segment.charCodeAt(index - 1);
  const next = segment.charCodeAt(index);
  if (prev >= 0xD800 && prev <= 0xDBFF && next >= 0xDC00 && next <= 0xDFFF) return false;
  return true;
}

function pickSafeCutIndex(segment, ranges, target) {
  let best = -1;
  let bestScore = Infinity;
  const length = segment.length;
  const bias = Math.max(2, length * 0.08);
  for (let i = 1; i < length; i++) {
    if (!isSafeCutIndex(segment, ranges, i)) continue;
    const prevCh = segment[i - 1];
    let priority = 3;
    if (/[.!?;。！？；\n]/.test(prevCh)) priority = 0;
    else if (/\s/.test(prevCh)) priority = 1;
    else if (/[,、，:：]/.test(prevCh)) priority = 2;
    const score = Math.abs(i - target) + priority * bias;
    if (score < bestScore) {
      bestScore = score;
      best = i;
    }
  }
  return best;
}

function chooseSplitCuts(core, ranges, maxPieces) {
  const cuts = [];
  const recurse = (start, end, want) => {
    if (want <= 1 || end - start < 2) return;
    const localRanges = clipRanges(ranges, start, end);
    const target = Math.floor((end - start) / 2);
    const cutLocal = pickSafeCutIndex(core.slice(start, end), localRanges, target);
    if (cutLocal <= 0 || cutLocal >= end - start) return;
    const cut = start + cutLocal;
    cuts.push(cut);
    const leftWant = Math.ceil(want / 2);
    recurse(start, cut, leftWant);
    recurse(cut, end, want - leftWant);
  };
  recurse(0, core.length, maxPieces);
  cuts.sort((a, b) => a - b);
  return cuts.filter((c, i, arr) => i === 0 || c !== arr[i - 1]);
}

function splitOriginalTextForRetry(text, terms) {
  const leadMatch = text.match(/^\s*/);
  const trailMatch = text.match(/\s*$/);
  const leading = leadMatch ? leadMatch[0] : '';
  const trailingOuter = trailMatch ? trailMatch[0] : '';
  const core = text.slice(leading.length, text.length - trailingOuter.length);
  if (!core) return null;
  const ranges = collectAtomicRanges(core, terms);
  const cuts = chooseSplitCuts(core, ranges, MAX_SPLIT_PIECES);
  if (!cuts.length) return { leading, pieces: [{ core, gapBefore: '' }], trailing: trailingOuter };
  const segments = [];
  let prev = 0;
  for (const cut of cuts) {
    segments.push(core.slice(prev, cut));
    prev = cut;
  }
  segments.push(core.slice(prev));

  const pieces = [];
  let pendingGap = '';
  for (const raw of segments) {
    const lm = (raw.match(/^\s*/) || [''])[0];
    const tm = (raw.match(/\s*$/) || [''])[0];
    pendingGap += lm;
    const trimmed = raw.slice(lm.length, raw.length - tm.length);
    if (!trimmed) {
      if (raw.length > lm.length) pendingGap += raw.slice(lm.length);
      continue;
    }
    pieces.push({ core: trimmed, gapBefore: pendingGap });
    pendingGap = tm;
  }
  return { leading, pieces, trailing: pendingGap + trailingOuter };
}

// ---------- network ----------
function staleSession() {
  const err = new Error('本机模型已更换或重启，请重新翻译。');
  err.stale = true;
  return err;
}

function serviceUnavailable(message) {
  const error = new Error(message);
  error.retryable = true;
  return error;
}

async function translateOnce(text, source, target, revision) {
  const payload = { text, source, target };
  if (revision !== undefined && revision !== null) payload.revision = revision;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TRANSLATE_TIMEOUT_MS);
  try {
    let res;
    try {
      res = await fetch(TRANSLATE_ENDPOINT, {
        method: 'POST',
        redirect: 'error',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal: controller.signal
      });
    } catch (err) {
      if (controller.signal.aborted) throw serviceUnavailable('请求超时');
      throw serviceUnavailable('无法连接本地服务 http://127.0.0.1:18761（或发生了重定向）');
    }

    let body = null;
    try {
      body = await res.json();
    } catch (err) {
      body = null;
    }

    if (res.status === 409) throw staleSession();
    if ([502, 503, 504].includes(res.status)) throw serviceUnavailable('本机翻译暂时不可用');
    if (res.status === 400 && source === 'auto' && body?.error?.code === 'invalid_source') {
      throw new Error('请重启 PAI-R 以启用多语种字幕');
    }
    if (!res.ok) {
      const detail = body && typeof body.error === 'string' ? '：' + body.error : '';
      throw new Error('本地服务返回 HTTP ' + res.status + detail);
    }
    if (body && body.ok === false) {
      throw new Error('本地服务拒绝翻译' + (typeof body.error === 'string' ? '：' + body.error : ''));
    }
    if (!body || typeof body.translation !== 'string' || !body.translation.trim()) {
      throw new Error('本地服务返回格式错误（缺少 translation）');
    }
    if (body.backend !== 'real') {
      throw new Error('本地服务 backend 不是 real（收到 ' + String(body.backend) + '）');
    }
    const model = pickModel(body);
    if (revision != null && body.revision !== revision) throw staleSession();
    const returnedRevision = body.revision ?? null;
    return { translation: body.translation, backend: 'real', model, revision: returnedRevision };
  } finally {
    clearTimeout(timer);
  }
}

function makeTranslateResult(response, translation) {
  return {
    translation,
    model: response.model,
    backend: 'real',
    revision: response.revision
  };
}

async function translateGlossaryText(originalText, initialPrep, source, target, revision, terms, repair) {
  let remaining = MAX_GLOSSARY_REQUESTS;
  const requestPrepared = async (prep) => {
    if (remaining <= 0) {
      throw new Error('术语占位符校验失败，重试次数已达上限（已保留原文）');
    }
    remaining--;
    const response = await translateOnce(prep.text, source, target, revision);
    const restored = restoreGlossaryTranslation(repair(response.translation), prep);
    return { response, restored };
  };

  const first = await requestPrepared(initialPrep);
  if (first.restored.ok) return makeTranslateResult(first.response, first.restored.text);

  // Marker was lost or duplicated: retry with a few smaller, safe slices.
  const split = splitOriginalTextForRetry(originalText, terms);
  if (!split || split.pieces.length <= 1) {
    throw new Error(placeholderFailureMessage(first.restored.reason));
  }

  let output = split.leading;
  let model = first.response.model;
  let finalRevision = first.response.revision;
  for (let i = 0; i < split.pieces.length; i++) {
    if (remaining <= 0) {
      throw new Error('术语占位符校验失败，重试次数已达上限（已保留原文）');
    }
    const piece = split.pieces[i];
    const prep = prepareGlossary(piece.core, terms);
    if (!prep.changed) {
      remaining--;
      const response = await translateOnce(piece.core, source, target, revision);
      output += piece.gapBefore + repair(response.translation);
      if (response.model) model = response.model;
      finalRevision = response.revision;
    } else {
      const { response, restored } = await requestPrepared(prep);
      if (!restored.ok) throw new Error(placeholderFailureMessage(restored.reason));
      output += piece.gapBefore + restored.text;
      if (response.model) model = response.model;
      finalRevision = response.revision;
    }
    if (i === split.pieces.length - 1) output += split.trailing;
  }
  return { translation: output, model, backend: 'real', revision: finalRevision };
}

async function fetchGlossaryRemote() {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), HEALTH_TIMEOUT_MS);
  try {
    const res = await fetch(GLOSSARY_ENDPOINT, {
      method: 'GET',
      redirect: 'error',
      cache: 'no-store',
      signal: controller.signal
    });
    if (res.status === 503 || res.status === 404) return null;
    const body = await res.json();
    if (!res.ok || !body || typeof body.text !== 'string') {
      throw new Error('本地服务术语表读取失败');
    }
    return body.text;
  } finally {
    clearTimeout(timer);
  }
}

async function pushGlossaryRemote(text) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), HEALTH_TIMEOUT_MS);
  try {
    const res = await fetch(GLOSSARY_ENDPOINT, {
      method: 'POST',
      redirect: 'error',
      headers: {
        'Content-Type': 'application/json',
        'X-PAI-TR': '1'
      },
      body: JSON.stringify({ text: text || '' }),
      signal: controller.signal
    });
    if (res.status === 503 || res.status === 404) return { synced: false, unavailable: true };
    const body = await res.json().catch(() => null);
    if (!res.ok) {
      const detail = body && body.error && body.error.message ? '：' + body.error.message : '';
      throw new Error('本地服务术语表保存失败' + detail);
    }
    return { synced: true, text: body && typeof body.text === 'string' ? body.text : (text || '') };
  } finally {
    clearTimeout(timer);
  }
}

async function glossaryPending() {
  if (!chrome.storage || !chrome.storage.local) return false;
  const data = await chrome.storage.local.get(GLOSSARY_PENDING_KEY);
  return !!(data && data[GLOSSARY_PENDING_KEY]);
}

async function setGlossaryPending(value) {
  if (!chrome.storage || !chrome.storage.local) return;
  if (value) await chrome.storage.local.set({ [GLOSSARY_PENDING_KEY]: true });
  else await chrome.storage.local.remove(GLOSSARY_PENDING_KEY);
}

async function syncGlossaryWithService() {
  const data = await chrome.storage.local.get(GLOSSARY_KEY);
  const local = data && typeof data[GLOSSARY_KEY] === 'string' ? data[GLOSSARY_KEY] : '';
  const pending = await glossaryPending();
  let remote = null;
  try {
    remote = await fetchGlossaryRemote();
  } catch (err) {
    return { local, remote: null, synced: false };
  }
  if (remote === null) return { local, remote: null, synced: false };
  if (pending || local) {
    if (pending || local !== remote) {
      const pushed = await pushGlossaryRemote(local);
      if (pushed && pushed.synced) await setGlossaryPending(false);
    } else {
      await setGlossaryPending(false);
    }
    return { local, remote: local, synced: true };
  }
  if (remote) {
    await chrome.storage.local.set({ [GLOSSARY_KEY]: remote });
    return { local: remote, remote, synced: true };
  }
  return { local: '', remote: '', synced: true };
}

async function fetchHealth() {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), HEALTH_TIMEOUT_MS);
  try {
    let res;
    try {
      res = await fetch(HEALTH_ENDPOINT, {
        method: 'GET',
        redirect: 'error',
        cache: 'no-store',
        signal: controller.signal
      });
    } catch (err) {
      if ((err && err.name === 'AbortError') || controller.signal.aborted) {
        throw new Error('健康检查请求超时');
      }
      throw new Error('无法连接本地服务 http://127.0.0.1:18761（或发生了重定向）');
    }
    let body = null;
    try {
      body = await res.json();
    } catch (err) {
      body = null;
    }
    if (!res.ok) {
      const detail = body && typeof body.error === 'string' ? '：' + body.error : '';
      throw new Error('本地服务 /health 返回 HTTP ' + res.status + detail);
    }
    if (body && body.ok === false) {
      throw new Error('本地服务 /health 返回错误' + (typeof body.error === 'string' ? '：' + body.error : ''));
    }
    return normalizeHealthBody(body);
  } finally {
    clearTimeout(timer);
  }
}

function normalizeHealthBody(body) {
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    throw new Error('本地服务 /health 返回格式错误');
  }
  let source = body;
  if (body.result && typeof body.result === 'object' && !Array.isArray(body.result)
    && body.model === undefined && body.models === undefined) {
    source = body.result;
  }
  const result = Object.assign({}, source);
  if (result.status !== 'ok' || result.backend !== 'real' || typeof result.model !== 'string' || !result.model) {
    throw new Error('未检测到就绪的本地翻译模型。');
  }
  if (!Array.isArray(result.models)) result.models = [];
  if (!Object.prototype.hasOwnProperty.call(result, 'revision')) result.revision = null;
  return result;
}

function looksLikeHealthPayload(body) {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return false;
  let source = body;
  if (body.result && typeof body.result === 'object' && !Array.isArray(body.result)
    && body.model === undefined && body.models === undefined) {
    source = body.result;
  }
  if (!source || typeof source !== 'object') return false;
  const hasModel = typeof source.model === 'string' && source.model.length > 0;
  const hasModels = Array.isArray(source.models);
  const hasRevision = Object.prototype.hasOwnProperty.call(source, 'revision');
  return (hasModel && hasModels) || (hasModel && hasRevision);
}

async function postModel(model) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), MODEL_TIMEOUT_MS);
  try {
    let res;
    try {
      res = await fetch(MODEL_ENDPOINT, {
        method: 'POST',
        redirect: 'error',
        headers: {
          'Content-Type': 'application/json',
          'X-PAI-TR': '1'
        },
        body: JSON.stringify({ model }),
        signal: controller.signal
      });
    } catch (err) {
      if ((err && err.name === 'AbortError') || controller.signal.aborted) {
        throw new Error('模型切换请求超时（90 秒）');
      }
      throw new Error('无法连接本地服务 http://127.0.0.1:18761（或发生了重定向）');
    }
    let body = null;
    try {
      body = await res.json();
    } catch (err) {
      body = null;
    }
    if (!res.ok) {
      const detail = body && typeof body.error === 'string' ? '：' + body.error : '';
      throw new Error('本地服务切换模型返回 HTTP ' + res.status + detail);
    }
    if (body && body.ok === false) {
      throw new Error('模型切换失败' + (typeof body.error === 'string' ? '：' + body.error : ''));
    }
    if (body && typeof body.error === 'string' && body.ok !== true
      && body.model === undefined && body.models === undefined) {
      throw new Error('模型切换失败：' + body.error);
    }
    return body;
  } finally {
    clearTimeout(timer);
  }
}

async function switchModel(model) {
  if (typeof model !== 'string' || !ALLOWED_MODELS.includes(model)) {
    throw new Error('不支持的模型：' + String(model));
  }
  const body = await postModel(model);
  // The model has changed on the backend; tell existing pages to drop old work
  // even if the following health lookup fails.
  await notifyConfigChanged();
  if (looksLikeHealthPayload(body)) return normalizeHealthBody(body);
  return await fetchHealth();
}

// ---------- local ASR session bridge (audio stays in memory) ----------
let activeAsr = null;

function asrErrorDetail(body) {
  if (!body) return { code: '', message: '' };
  if (body.error && typeof body.error === 'object') {
    return {
      code: typeof body.error.code === 'string' ? body.error.code : '',
      message: typeof body.error.message === 'string' ? body.error.message : ''
    };
  }
  if (typeof body.error === 'string') return { code: '', message: body.error };
  return { code: '', message: '' };
}

function readableAsrError(status, body) {
  const detail = asrErrorDetail(body);
  if (status === 503 || detail.code === 'asr_unavailable') {
    return '本地 ASR 不可用（请确认 transcribe_cpp 与语音模型已就绪）';
  }
  if (detail.code === 'session_not_found') {
    return '语音识别会话已失效，请重新开启字幕';
  }
  if (status === 413 || detail.code === 'payload_too_large') {
    return '音频块过大，无法送入本地语音识别';
  }
  if (status === 400) {
    return '语音识别请求无效' + (detail.message ? '：' + detail.message : '');
  }
  return '本地语音识别失败' + (detail.message ? '：' + detail.message : '（HTTP ' + status + '）');
}

async function asrRequest(endpoint, payload, timeoutMs) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    let res;
    try {
      res = await fetch(endpoint, {
        method: 'POST',
        redirect: 'error',
        headers: {
          'Content-Type': 'application/json',
          'X-PAI-TR': '1'
        },
        body: JSON.stringify(payload),
        signal: controller.signal
      });
    } catch (err) {
      if ((err && err.name === 'AbortError') || controller.signal.aborted) {
        throw serviceUnavailable('本地语音识别请求超时');
      }
      throw serviceUnavailable('本地 ASR 不可用：无法连接本地服务 http://127.0.0.1:18761');
    }
    let body = null;
    try {
      body = await res.json();
    } catch (err) {
      body = null;
    }
    if (!res.ok) throw new Error(readableAsrError(res.status, body));
    if (!body || typeof body !== 'object' || Array.isArray(body)) {
      throw new Error('本地语音识别返回格式错误');
    }
    if (body.ok === false) {
      throw new Error(readableAsrError(500, body));
    }
    return body;
  } finally {
    clearTimeout(timer);
  }
}

function asrTabIdOfSender(sender) {
  return sender && sender.tab && typeof sender.tab.id === 'number' ? sender.tab.id : null;
}

function isOffscreenSender(sender) {
  if (!sender || typeof sender.url !== 'string') return false;
  let base = '';
  try {
    base = chrome.runtime.getURL(OFFSCREEN_DOCUMENT);
  } catch (err) {
    base = '';
  }
  return !!base && sender.url === base;
}

function notifyTabAsr(tabId, message) {
  if (typeof tabId !== 'number' || !chrome.tabs || typeof chrome.tabs.sendMessage !== 'function') {
    return Promise.resolve();
  }
  try {
    return Promise.resolve(chrome.tabs.sendMessage(tabId, message)).catch(() => {});
  } catch (err) {
    return Promise.resolve();
  }
}

async function hasOffscreenDocument() {
  if (!chrome.offscreen) return false;
  if (typeof chrome.offscreen.hasDocument === 'function') {
    try {
      return await chrome.offscreen.hasDocument();
    } catch (err) {
      return false;
    }
  }
  if (chrome.runtime && typeof chrome.runtime.getContexts === 'function') {
    try {
      const contexts = await chrome.runtime.getContexts({
        contextTypes: ['OFFSCREEN_DOCUMENT'],
        documentUrls: [chrome.runtime.getURL(OFFSCREEN_DOCUMENT)]
      });
      return Array.isArray(contexts) && contexts.length > 0;
    } catch (err) {
      return false;
    }
  }
  return false;
}

async function sendOffscreenMessage(message) {
  let lastError = null;
  for (let attempt = 0; attempt < 6; attempt++) {
    try {
      return await chrome.runtime.sendMessage(message);
    } catch (err) {
      lastError = err;
      await new Promise((resolve) => setTimeout(resolve, 80));
    }
  }
  throw lastError || new Error('无法连接 offscreen 音频文档');
}

async function ensureOffscreenDocument() {
  if (!chrome.offscreen) throw new Error('当前 Chrome 不支持 offscreen 音频采集');
  if (await hasOffscreenDocument()) return;
  try {
    await chrome.offscreen.createDocument({
      url: OFFSCREEN_DOCUMENT,
      reasons: ['USER_MEDIA'],
      justification: 'Capture current tab audio for local speech recognition when page video audio is unavailable.'
    });
  } catch (err) {
    const text = String((err && err.message) || err || '');
    if (!/single offscreen|Only a single offscreen/i.test(text)) {
      throw new Error('无法创建音频采集页面：' + (text || '未知错误'));
    }
  }
}

async function stopOffscreenCapture() {
  try {
    await chrome.runtime.sendMessage({ type: 'PAI_TR_OFFSCREEN_STOP' });
  } catch (err) { /* document may already be gone */ }
}

async function stopActiveAsr(reason, notify) {
  const current = activeAsr;
  if (!current) return;
  activeAsr = null;
  current.stopping = true;
  if (current.source === 'tabCapture') {
    await stopOffscreenCapture();
  }
  try {
    await asrRequest(ASR_STOP_ENDPOINT, { session_id: current.sessionId }, ASR_CHUNK_TIMEOUT_MS);
  } catch (err) { /* session may already be gone on the local server */ }
  if (notify !== false) {
    await notifyTabAsr(current.tabId, {
      type: 'PAI_TR_ASR_STOPPED',
      sessionId: current.sessionId,
      reason: reason || 'stopped'
    });
  }
}

async function startTabCapture(tabId, sessionId) {
  if (!chrome.tabCapture || typeof chrome.tabCapture.getMediaStreamId !== 'function') {
    throw new Error('无法采集音频：当前 Chrome 不支持 tabCapture');
  }
  let streamId;
  try {
    streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tabId });
  } catch (err) {
    const raw = String((err && err.message) || '');
    if (/invoked|user gesture/i.test(raw)) {
      throw new Error('无法采集音频：Chrome 要求先点击扩展工具栏图标后再试');
    }
    if (/active tab/i.test(raw)) {
      throw new Error('无法采集音频：只能捕获当前活动标签页');
    }
    throw new Error('无法采集音频：' + (raw || 'tabCapture 被拒绝'));
  }
  if (typeof streamId !== 'string' || !streamId) {
    throw new Error('无法采集音频：未取得标签页音频流');
  }
  try {
    await ensureOffscreenDocument();
  } catch (err) {
    throw new Error('无法采集音频：' + ((err && err.message) || '无法创建音频采集页面'));
  }
  let reply;
  try {
    reply = await sendOffscreenMessage({
      type: 'PAI_TR_OFFSCREEN_START',
      streamId,
      tabId,
      sessionId
    });
  } catch (err) {
    throw new Error('无法采集音频：标签页音频采集页面未响应');
  }
  if (!reply || !reply.ok) {
    throw new Error('无法采集音频：' + ((reply && reply.error) || '标签页音频采集失败'));
  }
}

async function handleAsrStart(msg, sender) {
  const tabId = asrTabIdOfSender(sender);
  if (tabId == null) throw new Error('仅允许当前网页启动语音识别');
  const language = msg && msg.language === 'ja' ? 'ja' : 'en';
  await stopActiveAsr('replaced', true);
  const result = await asrRequest(ASR_START_ENDPOINT, { language }, ASR_START_TIMEOUT_MS);
  if (typeof result.session_id !== 'string' || !result.session_id) {
    throw new Error('本地 ASR 未返回会话编号');
  }
  activeAsr = {
    tabId,
    sessionId: result.session_id,
    language: result.language === 'ja' ? 'ja' : language,
    source: 'captureStream',
    queue: Promise.resolve(),
    stopping: false
  };
  return {
    sessionId: result.session_id,
    language: result.language === 'ja' ? 'ja' : language,
    model: typeof result.model === 'string' ? result.model : '',
    backend: typeof result.backend === 'string' ? result.backend : '',
    supportsStreaming: result.supports_streaming === true,
    warmed: result.warmed === true
  };
}

function enqueueAsrChunk(tabId, sessionId, audio) {
  const current = activeAsr;
  if (!current || current.tabId !== tabId || current.sessionId !== sessionId) {
    return Promise.reject(new Error('语音识别会话已失效，请重新开启字幕'));
  }
  if (typeof audio !== 'string' || !audio || audio.length > ASR_MAX_AUDIO_BASE64_CHARS) {
    return Promise.reject(new Error('音频块无效或过大'));
  }
  const run = async () => {
    if (activeAsr !== current || current.stopping) {
      throw new Error('语音识别会话已停止');
    }
    const result = await asrRequest(
      ASR_CHUNK_ENDPOINT,
      { session_id: sessionId, audio },
      ASR_CHUNK_TIMEOUT_MS
    );
    if (activeAsr !== current || current.stopping) return result;
    await notifyTabAsr(tabId, {
      type: 'PAI_TR_ASR_UPDATE',
      sessionId,
      text: typeof result.text === 'string' ? result.text : '',
      committed: typeof result.committed === 'string' ? result.committed : '',
      tentative: typeof result.tentative === 'string' ? result.tentative : '',
      final: result.final === true
    });
    return result;
  };
  const next = current.queue.then(run, run).catch((err) => {
    if (activeAsr === current) {
      stopActiveAsr('error', false).then(() => notifyTabAsr(tabId, {
        type: 'PAI_TR_ASR_ERROR',
        sessionId,
        retryable: !!err?.retryable,
        message: (err && err.message) || '本地语音识别失败'
      }));
    }
    throw err;
  });
  current.queue = next.catch(() => {});
  return next;
}

async function handleAsrChunkMessage(msg, sender) {
  const current = activeAsr;
  if (!current) throw new Error('语音识别会话已失效，请重新开启字幕');
  let tabId = null;
  if (isOffscreenSender(sender)) {
    tabId = current.tabId;
    if (msg.tabId !== current.tabId || msg.sessionId !== current.sessionId) {
      throw new Error('语音识别会话已失效，请重新开启字幕');
    }
    if (current.source !== 'tabCapture') {
      throw new Error('语音识别会话已失效，请重新开启字幕');
    }
  } else {
    tabId = asrTabIdOfSender(sender);
    if (tabId == null || tabId !== current.tabId || msg.sessionId !== current.sessionId) {
      throw new Error('语音识别会话已失效，请重新开启字幕');
    }
    if (current.source !== 'captureStream') {
      throw new Error('语音识别会话已失效，请重新开启字幕');
    }
  }
  return await enqueueAsrChunk(tabId, msg.sessionId, msg.audio);
}

async function handleAsrUseTabCapture(msg, sender) {
  const tabId = asrTabIdOfSender(sender);
  const current = activeAsr;
  if (tabId == null || !current || current.tabId !== tabId || current.sessionId !== msg.sessionId) {
    throw new Error('语音识别会话已失效，请重新开启字幕');
  }
  current.source = 'tabCapture';
  try {
    await startTabCapture(tabId, current.sessionId);
  } catch (err) {
    await stopActiveAsr('error', false);
    throw err;
  }
  return { source: 'tabCapture' };
}

async function handleAsrStop(msg, sender) {
  const tabId = asrTabIdOfSender(sender);
  const current = activeAsr;
  if (!current) return { stopped: true };
  if (tabId != null && current.tabId !== tabId) return { stopped: true };
  if (msg && typeof msg.sessionId === 'string' && msg.sessionId && current.sessionId !== msg.sessionId) {
    return { stopped: true };
  }
  await stopActiveAsr((msg && msg.reason) || 'stopped', false);
  return { stopped: true };
}

// ---------- page notification (no tabs permission, no tab URLs/history) ----------
async function notifyConfigChanged() {
  if (!chrome.tabs || typeof chrome.tabs.query !== 'function') return;
  try {
    const tabs = await chrome.tabs.query({});
    await Promise.allSettled(tabs.filter(t => t.id >= 0).map(t =>
      chrome.tabs.sendMessage(t.id, { type: 'PAI_TR_CONFIG_CHANGED' })));
  } catch (err) { /* tabs API unavailable */ }
}

function isInternalExtensionSender(sender) {
  if (!sender || typeof sender !== 'object') return false;
  if (chrome.runtime && typeof chrome.runtime.id === 'string'
    && typeof sender.id === 'string' && sender.id && sender.id !== chrome.runtime.id) {
    return false;
  }
  let base = '';
  try {
    base = chrome.runtime.getURL('');
  } catch (err) {
    base = '';
  }
  if (!base && chrome.runtime && typeof chrome.runtime.id === 'string') {
    base = 'chrome-extension://' + chrome.runtime.id + '/';
  }
  if (typeof sender.url === 'string' && sender.url.length > 0) {
    return !!base && sender.url.startsWith(base);
  }
  if (typeof sender.origin === 'string' && sender.origin.length > 0) {
    const baseNoSlash = base.replace(/\/$/, '');
    return !!base && (sender.origin === baseNoSlash || sender.origin.startsWith(base));
  }
  // A content script always carries sender.tab. Extension pages do not need to.
  if (sender.tab) return false;
  return true;
}

// ---------- message handling ----------
async function handleTranslateMessage(msg, pageTitle = '') {
  const source = ['en', 'ja', 'auto'].includes(msg.source) ? msg.source : null;
  if (!source || typeof msg.text !== 'string' || !msg.text.trim()) {
    throw new Error('无效的翻译请求');
  }
  const target = (msg.target === undefined || msg.target === null) ? 'zh-CN' : msg.target;
  if (target !== 'zh-CN') throw new Error('无效的翻译请求');
  const revision = (msg.revision !== undefined && msg.revision !== null) ? msg.revision : undefined;

  const domain = typeof msg.domain === 'string' && (Object.hasOwn(domains.names, msg.domain) || msg.domain === 'general')
    ? msg.domain : domains.detect(msg.text) || domains.detect(pageTitle);
  const userTerms = await readGlossaryTerms(domain);
  const terms = domainTerms(msg.text, domain, userTerms);
  const prep = terms.length ? prepareGlossary(msg.text, terms) : null;
  // Repair raw model output before restoring user-defined glossary markers.
  const repair = domain === 'cs2' && msg.asr ? restoreSpokenIds : text => text;
  if (prep?.changed) {
    // A stand-alone term needs no model rewrite of its placeholder.
    if (prep.expected.size === 1 && prep.expected.has(prep.text.trim())) {
      const exact = restoreGlossaryTranslation(prep.text, prep);
      const local = await compactUiResult(exact.text, revision);
      if (local) return local;
    }
    return translateGlossaryText(msg.text, prep, source, target, revision, terms, repair);
  }
  if (msg.compact === true) {
    const compactTranslation = lookupCompactUiTerm(msg.text);
    if (compactTranslation !== null) {
      const local = await compactUiResult(compactTranslation, revision);
      if (local) return local;
    }
  }
  const response = await translateOnce(msg.text, source, target, revision);
  return makeTranslateResult(response, repair(response.translation));
}

function restoreSpokenIds(text) {
  const names = text.replace(/尼科(?!拉)|尼可(?!拉)|尼寇/g, 'NiKo')
    .replace(/泰丝|特丝|泰斯(?!特)|特塞斯/g, 'TeSeS')
    .replace(/卡里根|凯瑞甘|卡瑞甘/g, 'karrigan');
  return /NiKo|TeSeS|karrigan|Falcons/i.test(names)
    ? names.replace(/莫德斯蒂|莫内西|莫尼西/g, 'm0NESY') : names;
}

async function handleFloatRun(msg, sender) {
  const tabId = sender && sender.tab && sender.tab.id;
  if (tabId == null) throw new Error('未找到当前标签页');
  const action = msg && msg.action;
  const preferred = msg && (msg.preferred === 'en' || msg.preferred === 'ja') ? msg.preferred : 'auto';
  if (action === 'glossary') {
    await chrome.runtime.openOptionsPage();
    return { opened: true };
  }
  if (action === 'quick') {
    const files = msg.quick ? ['layout.js', 'content.js', 'quick.js'] : ['layout.js', 'content.js'];
    await chrome.scripting.executeScript({ target: { tabId }, files });
    return chrome.tabs.sendMessage(tabId, {
      type: 'PAI_TR_QUICK_CONFIG',
      enabled: msg.quick === true,
      preferred
    });
  }
  if (action === 'caption') {
    await chrome.scripting.executeScript({ target: { tabId }, files: ['caption.js'] });
    return chrome.tabs.sendMessage(tabId, {
      type: 'PAI_TR_CAPTION_CONFIG',
      enabled: msg.caption === true,
      preferred
    });
  }
  if (action === 'clear') {
    await chrome.scripting.executeScript({ target: { tabId }, files: ['layout.js', 'content.js'] });
    return chrome.tabs.sendMessage(tabId, { type: 'PAI_TR_CLEAR' });
  }
  if (action !== 'translate') throw new Error('不支持的浮动按钮操作');
  await chrome.scripting.executeScript({ target: { tabId }, files: ['layout.js', 'content.js'] });
  const health = await fetchHealth();
  return chrome.tabs.sendMessage(tabId, {
    type: 'PAI_TR_TRANSLATE',
    preferred,
    revision: health.revision,
    model: health.model
  });
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || typeof msg.type !== 'string') return false;
  if (msg.type === 'PAI_TR_ASR_START') {
    handleAsrStart(msg, sender)
      .then((result) => sendResponse({ ok: true, result }))
      .catch((err) => sendResponse({ ok: false, retryable: !!err?.retryable, error: err?.message || '本地 ASR 不可用' }));
    return true;
  }
  if (msg.type === 'PAI_TR_ASR_PCM_CHUNK') {
    handleAsrChunkMessage(msg, sender)
      .then((result) => sendResponse({ ok: true, result }))
      .catch((err) => sendResponse({ ok: false, retryable: !!err?.retryable, error: err?.message || '本地语音识别失败' }));
    return true;
  }
  if (msg.type === 'PAI_TR_ASR_USE_TAB_CAPTURE') {
    handleAsrUseTabCapture(msg, sender)
      .then((result) => sendResponse({ ok: true, result }))
      .catch((err) => sendResponse({ ok: false, error: (err && err.message) || '无法采集音频' }));
    return true;
  }
  if (msg.type === 'PAI_TR_ASR_STOP') {
    handleAsrStop(msg, sender)
      .then((result) => sendResponse({ ok: true, result }))
      .catch(() => sendResponse({ ok: true, result: { stopped: true } }));
    return true;
  }
  if (msg.type === 'PAI_TR_OFFSCREEN_ENDED') {
    if (activeAsr && activeAsr.tabId === msg.tabId && activeAsr.sessionId === msg.sessionId) {
      stopActiveAsr('capture-ended', true).catch(() => {});
    }
    sendResponse({ ok: true });
    return false;
  }
  if (msg.type === 'PAI_TR_TRANSLATE') {
    handleTranslateMessage(msg, sender.tab?.title)
      .then((result) => sendResponse({ ok: true, result }))
      .catch((err) => sendResponse({ ok: false, stale: !!err?.stale, retryable: !!err?.retryable, error: err?.message || '翻译失败' }));
    return true;
  }
  if (msg.type === 'PAI_TR_FLOAT_RUN') {
    handleFloatRun(msg, sender)
      .then((result) => sendResponse({ ok: true, result }))
      .catch((err) => sendResponse({ ok: false, error: (err && err.message) || '浮动按钮操作失败' }));
    return true;
  }
  if (msg.type === 'PAI_TR_HEALTH') {
    fetchHealth()
      .then(async (result) => {
        if (!msg.probeOnly) {
          try { await syncGlossaryWithService(); } catch (err) { /* keep local glossary if sync fails */ }
        }
        sendResponse({ ok: true, result });
      })
      .catch((err) => sendResponse({ ok: false, error: (err && err.message) || '读取本地服务状态失败' }));
    return true;
  }
  if (msg.type === 'PAI_TR_SET_GLOSSARY') {
    if (!isInternalExtensionSender(sender)) {
      sendResponse({ ok: false, error: '仅允许扩展内部页面保存术语表' });
      return false;
    }
    const text = typeof msg.text === 'string' ? msg.text : '';
    setGlossaryPending(true)
      .then(() => pushGlossaryRemote(text))
      .then(async (result) => {
        if (result && result.synced) await setGlossaryPending(false);
        sendResponse({ ok: true, result });
      })
      .catch((err) => sendResponse({ ok: false, error: (err && err.message) || '同步术语表失败' }));
    return true;
  }
  if (msg.type === 'PAI_TR_GET_GLOSSARY') {
    if (!isInternalExtensionSender(sender)) {
      sendResponse({ ok: false, error: '仅允许扩展内部页面读取术语表' });
      return false;
    }
    syncGlossaryWithService()
      .then((result) => sendResponse({ ok: true, result }))
      .catch((err) => sendResponse({ ok: false, error: (err && err.message) || '读取术语表失败' }));
    return true;
  }
  if (msg.type === 'PAI_TR_SET_MODEL') {
    if (!isInternalExtensionSender(sender)) {
      sendResponse({ ok: false, error: '仅允许扩展内部页面切换模型' });
      return false;
    }
    const model = msg.model;
    if (typeof model !== 'string' || !ALLOWED_MODELS.includes(model)) {
      sendResponse({ ok: false, error: '不支持的模型：' + String(model) });
      return false;
    }
    switchModel(model)
      .then((result) => sendResponse({ ok: true, result }))
      .catch((err) => sendResponse({ ok: false, error: (err && err.message) || '模型切换失败' }));
    return true;
  }
  return false;
});

// The options page only writes explicitly edited glossary entries. Any real
// glossary change invalidates old on-page translations and caches.
if (chrome.storage && chrome.storage.onChanged && typeof chrome.storage.onChanged.addListener === 'function') {
  chrome.storage.onChanged.addListener((changes, areaName) => {
    if (areaName !== 'local' || !changes) return;
    const keys = [GLOSSARY_KEY, ...Object.keys(domains.names).map(domains.key)];
    if (keys.some(key => changes[key] && changes[key].oldValue !== changes[key].newValue)) {
      notifyConfigChanged();
    }
  });
}

// On install/update, clear any pre-existing page translations so pages rendered
// by an older extension version are not mixed with the new configuration.
if (chrome.runtime && chrome.runtime.onInstalled && typeof chrome.runtime.onInstalled.addListener === 'function') {
  chrome.runtime.onInstalled.addListener(() => {
    notifyConfigChanged();
  });
}

if (chrome.tabs && chrome.tabs.onActivated && typeof chrome.tabs.onActivated.addListener === 'function') {
  chrome.tabs.onActivated.addListener(() => {
    if (activeAsr) {
      stopActiveAsr('tab-switched', true).catch(() => {});
    }
  });
}

if (chrome.tabs && chrome.tabs.onRemoved && typeof chrome.tabs.onRemoved.addListener === 'function') {
  chrome.tabs.onRemoved.addListener((tabId) => {
    if (activeAsr && activeAsr.tabId === tabId) {
      stopActiveAsr('tab-closed', false).catch(() => {});
    }
  });
}
