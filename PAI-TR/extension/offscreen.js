// PAI-TR offscreen tab-audio capture. Streams 16 kHz mono PCM16 to the
// service worker in memory; it never records, stores, or uploads audio.
(() => {
  const TARGET_RATE = 16000;
  const FLUSH_SAMPLES = 4000; // 250 ms
  const MAX_PENDING_CHUNKS = 8;
  let capture = null;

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

  function stopCapture() {
    const state = capture;
    capture = null;
    if (!state) return;
    state.stopped = true;
    state.queue.length = 0;
    try { state.processor.onaudioprocess = null; } catch (err) { /* ignore */ }
    for (const node of [state.source, state.processor, state.mute, state.playback]) {
      try { if (node) node.disconnect(); } catch (err) { /* ignore */ }
    }
    try { state.stream.getTracks().forEach((track) => track.stop()); } catch (err) { /* ignore */ }
    try {
      const closed = state.ctx.close();
      if (closed && typeof closed.catch === 'function') closed.catch(() => {});
    } catch (err) { /* ignore */ }
  }

  async function pumpQueue(state) {
    if (state.sending || state.stopped || capture !== state) return;
    state.sending = true;
    try {
      while (state.queue.length && !state.stopped && capture === state) {
        const audio = state.queue.shift();
        let reply = null;
        try {
          reply = await chrome.runtime.sendMessage({
            type: 'PAI_TR_ASR_PCM_CHUNK',
            tabId: state.tabId,
            sessionId: state.sessionId,
            audio
          });
        } catch (err) {
          reply = null;
        }
        if (!reply || !reply.ok) {
          stopCapture();
          return;
        }
      }
    } finally {
      state.sending = false;
      if (!state.stopped && state.queue.length && capture === state) {
        pumpQueue(state);
      }
    }
  }

  function enqueueChunk(state, audio) {
    if (state.stopped || capture !== state) return;
    if (state.queue.length >= MAX_PENDING_CHUNKS) state.queue.shift();
    state.queue.push(audio);
    pumpQueue(state);
  }

  async function startCapture(msg) {
    stopCapture();
    if (!msg || typeof msg.streamId !== 'string' || !msg.streamId) {
      throw new Error('缺少标签页音频流');
    }
    if (typeof msg.tabId !== 'number' || typeof msg.sessionId !== 'string' || !msg.sessionId) {
      throw new Error('缺少语音识别会话信息');
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          mandatory: {
            chromeMediaSource: 'tab',
            chromeMediaSourceId: msg.streamId
          }
        },
        video: false
      });
    } catch (err) {
      throw new Error('无法采集标签页音频：' + ((err && err.message) || 'getUserMedia 失败'));
    }
    const audioTracks = stream.getAudioTracks ? stream.getAudioTracks() : [];
    if (!audioTracks.length) {
      try { stream.getTracks().forEach((track) => track.stop()); } catch (err) { /* ignore */ }
      throw new Error('无法采集标签页音频：没有音频轨道');
    }
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) {
      try { stream.getTracks().forEach((track) => track.stop()); } catch (err) { /* ignore */ }
      throw new Error('当前环境不支持 AudioContext');
    }
    let ctx;
    try {
      ctx = new AudioCtx();
      if (ctx.state === 'suspended') {
        try { await ctx.resume(); } catch (err) { /* capture may already run */ }
      }
      const source = ctx.createMediaStreamSource(stream);
      // Route captured audio to the speakers so tab playback is not muted.
      const playback = ctx.createGain();
      playback.gain.value = 1;
      source.connect(playback);
      playback.connect(ctx.destination);
      // ScriptProcessor needs a destination path; keep it silent.
      const processor = ctx.createScriptProcessor(2048, 1, 1);
      const mute = ctx.createGain();
      mute.gain.value = 0;
      source.connect(processor);
      processor.connect(mute);
      mute.connect(ctx.destination);
      const state = {
        tabId: msg.tabId,
        sessionId: msg.sessionId,
        stream,
        ctx,
        source,
        processor,
        mute,
        playback,
        resampler: new LinearResampler(ctx.sampleRate, TARGET_RATE),
        pending: [],
        queue: [],
        sending: false,
        stopped: false
      };
      capture = state;
      processor.onaudioprocess = (event) => {
        if (capture !== state || state.stopped) return;
        const input = event.inputBuffer.getChannelData(0);
        const floats = state.resampler.process(input);
        if (!floats.length) return;
        for (let i = 0; i < floats.length; i++) {
          const sample = Math.max(-1, Math.min(1, floats[i]));
          state.pending.push(sample < 0 ? Math.round(sample * 32768) : Math.round(sample * 32767));
        }
        while (state.pending.length >= FLUSH_SAMPLES) {
          const samples = state.pending.splice(0, FLUSH_SAMPLES);
          enqueueChunk(state, int16ToBase64(new Int16Array(samples)));
        }
      };
      audioTracks[0].addEventListener('ended', () => {
        if (capture !== state) return;
        stopCapture();
        try {
          chrome.runtime.sendMessage({
            type: 'PAI_TR_OFFSCREEN_ENDED',
            tabId: state.tabId,
            sessionId: state.sessionId
          }).catch(() => {});
        } catch (err) { /* background may be restarting */ }
      });
    } catch (err) {
      try { stream.getTracks().forEach((track) => track.stop()); } catch (e) { /* ignore */ }
      if (ctx) {
        try { ctx.close().catch(() => {}); } catch (e) { /* ignore */ }
      }
      if (err && err.message && err.message.startsWith('无法采集')) throw err;
      throw new Error('无法采集标签页音频：' + ((err && err.message) || '初始化失败'));
    }
  }

  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (!msg || typeof msg.type !== 'string') return false;
    if (msg.type === 'PAI_TR_OFFSCREEN_START') {
      startCapture(msg)
        .then(() => sendResponse({ ok: true }))
        .catch((err) => {
          stopCapture();
          sendResponse({ ok: false, error: (err && err.message) || '无法采集标签页音频' });
        });
      return true;
    }
    if (msg.type === 'PAI_TR_OFFSCREEN_STOP') {
      stopCapture();
      sendResponse({ ok: true });
      return false;
    }
    return false;
  });
})();
