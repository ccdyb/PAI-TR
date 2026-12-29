// Shared by the worker, settings and the isolated world of each tab.
(() => {
  const names = {
    ai: '人工智能', software: '软件开发', research: '学术研究',
    finance: '金融市场', cs2: 'CS2', minecraft: 'Minecraft'
  };
  const signals = {
    minecraft: /\b(?:minecraft|ender pearls?|ender dragon|netherite|nether fortress|badboyhalo|georgenotfound|sapnap|blaze rods?)\b|我的世界|マインクラフト|末影珍珠|下界要塞/i,
    cs2: /\b(?:CS ?2|CS:GO|Counter[- ]Strike|HLTV|ESL Pro League|BLAST Premier|IEM Katowice|bombsite|eco round|AWP|1v[2-5] clutch)\b|反恐精英|カウンターストライク/i,
    ai: /\b(?:AI|LLMs?|GPTs?|ChatGPT|OpenAI|Anthropic|Claude|Codex|LangChain|LangGraph|MCP|agentic|artificial intelligence|machine learning|deep learning|neural networks?|language models?|tool calling|function calling|context window|fine[- ]tuning|retrieval[- ]augmented generation|(?:system|developer|user) prompts?|prompt (?:engineering|injection|caching)|(?:input|output) tokens?|token (?:budget|usage|count))\b|人工智能|大语言模型|智能体|機械学習|大規模言語モデル|生成系?AI|人工知能/i,
    software: /\b(?:GitHub|GitLab|git (?:merge|branch|commit|rebase)|pull requests?|merge requests?|source code|code review|software development|TypeScript|JavaScript|Python|npm|Kubernetes|Docker|compilers?)\b|软件开发|源代码|拉取请求|ソースコード|プルリクエスト/i,
    research: /\b(?:arXiv|PubMed|Google Scholar|peer[- ]review(?:ed)?|clinical trials?|control groups?|confidence intervals?|p[- ]values?|statistical(?:ly significant| significance)|meta-analysis|randomi[sz]ed controlled|cohort study|research paper)\b|学术论文|临床试验|信頼区間|臨床試験|対照群/i,
    finance: /\b(?:stock markets?|central banks?|federal reserve|monetary policy|treasury yields?|interest rates?|basis points?|bond yields?|earnings per share|equity markets?|S&P 500|Nasdaq)\b|金融市场|美联储|日本銀行|政策金利|株式市場/i
  };

  function detect(text) {
    if (!text) return '';
    if (/\b(?:multi|coding|software|autonomous|LLM)[- ]agents?\b|\bagents? (?:SDK|framework|workflows?|orchestration|mode|tools?)\b/i.test(text)) return 'ai';
    if (/\bagents? (?:can |will )?(?:calls?|invokes?|uses?) (?:a |the |external )?tools?\b/i.test(text)) return 'ai';
    for (const [domain, pattern] of Object.entries(signals)) {
      if (pattern.test(text)) return domain;
    }
    return '';
  }

  const api = { names, detect, key: domain => 'paitrGlossary_' + domain };
  globalThis.__PAITR_DOMAINS__ = api;
  if (typeof document === 'undefined' || location.protocol === 'chrome-extension:') return;

  let manual = '';
  let recent = null;
  api.changes = new EventTarget();
  api.select = value => {
    manual = value;
    api.changes.dispatchEvent(new Event('change'));
  };
  api.resetVideo = () => { recent = null; };
  api.preview = captions => api.resolve('', captions ? recent?.video ?? document.querySelector('video') : undefined);

  function pageDomain() {
    return detect(document.title) || detect(document.querySelector('h1')?.textContent?.slice(0, 240)) ||
      detect(location.hostname.split('.').join(' '));
  }

  function twitchDomain() {
    if (location.hostname !== 'twitch.tv' && !location.hostname.endsWith('.twitch.tv')) return '';
    const category = document.querySelector('[data-a-target="stream-game-link"], [data-a-target="stream-game-name"]');
    const game = detect(category?.textContent);
    if (game) return game;
    const title = detect(document.querySelector('[data-a-target="stream-title"]')?.textContent);
    if (title) return title;
    if (/^\/(?:blastpremier|eslcs|esl_csgo|pgl_cs2|perfectworldcs)(?:_\w+)?\/?$/i.test(location.pathname)) return 'cs2';
    return '';
  }

  api.resolve = (text, video) => {
    if (manual) return manual;
    const signal = detect(text);
    if (video === undefined) return signal || pageDomain();
    const stream = twitchDomain();
    if (stream) return stream;

    // Retain a classification, never the cue or audio. Keep it local to this video.
    const now = performance.now();
    const identity = location.href + '\n' + (video?.currentSrc || '');
    if (signal) recent = { signal, identity, video, at: now };
    if (recent && (recent.video !== video || recent.identity !== identity || now - recent.at > 30000)) {
      recent = null;
    }
    if (recent) return recent.signal;
    const channel = document.querySelector('ytd-watch-metadata #channel-name, #owner #channel-name, .up-name, [data-a-target="stream-title"]');
    return detect(video?.title) || detect(channel?.textContent?.slice(0, 160)) || pageDomain();
  };
})();
