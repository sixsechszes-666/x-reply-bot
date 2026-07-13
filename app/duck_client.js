/* ─────────────────────────────────────────────────────────────────────────
   duck_client.js — talks to duck.ai's /duckchat/v1/chat WITHOUT a browser,
   reusing the hashes / cookies captured by duck_capture.js.

   How it works:
     • Loads the captured session (headers incl. x-vqd-hash-1, cookies, model)
       from duck_capture.json (or --session=<file>).
     • Sends the chat request with plain Node fetch and parses the SSE stream
       into plain text.
     • duck.ai's x-vqd-hash-1 is reusable for a while, but eventually expires.
       When a request fails (non-200 / bad-hash), this client AUTO-REFRESHES by
       re-running duck_capture.js once, then retries — so steady state is
       browserless and it self-heals when the token goes stale.

   Usage:
     node duck_client.js "your prompt"
     node duck_client.js --model gpt-5-mini "your prompt"
     node duck_client.js --session=duck_capture.json "prompt"
     node duck_client.js --no-refresh "prompt"     # don't auto-launch browser
     node duck_client.js --raw "prompt"            # print raw SSE instead of text

   As a module:
     const { ask } = require('./duck_client');
     const answer = await ask('hello', { model: 'gpt-5-mini' });
   ───────────────────────────────────────────────────────────────────────── */
'use strict';

const path = require('path');
const fs   = require('fs');
const { spawnSync } = require('child_process');

const CHAT_URL  = 'https://duck.ai/duckchat/v1/chat';
const DEFAULT_SESSION = path.join(__dirname, 'duck_capture.json');

/* headers that fetch/undici must set itself — never copy these from capture */
const STRIP = new Set([
  'content-length', 'accept-encoding', 'connection', 'host',
  ':authority', ':method', ':path', ':scheme',
]);

function loadSession(file) {
  if (!fs.existsSync(file)) {
    throw new Error(`session file not found: ${file} — run "node duck_capture.js" first`);
  }
  return JSON.parse(fs.readFileSync(file, 'utf8'));
}

/* build the fetch headers from the captured request headers */
function buildHeaders(session) {
  const src = session.requestHeaders || {};
  const headers = {};
  for (const k of Object.keys(src)) {
    if (k.startsWith(':') || STRIP.has(k.toLowerCase())) continue;
    headers[k] = src[k];
  }
  // attach cookies if any were captured (chat doesn't need them, but harmless)
  if (Array.isArray(session.cookies) && session.cookies.length) {
    const cookie = session.cookies.map(c => `${c.name}=${c.value}`).join('; ');
    if (cookie) headers['cookie'] = cookie;
  }
  return headers;
}

/* parse a full text/event-stream body into the assistant's text */
function parseSSE(text) {
  let msg = '';
  for (const line of text.split('\n')) {
    if (!line.startsWith('data:')) continue;
    const payload = line.slice(line.indexOf(':') + 1).trim();
    if (payload === '[DONE]' || !payload) continue;
    try {
      const o = JSON.parse(payload);
      if (typeof o.message === 'string') msg += o.message;
    } catch (_) { /* reasoning / status events without a message field */ }
  }
  return msg;
}

/* one HTTP attempt. returns { status, text, newHash } */
async function postChat(headers, body) {
  const res = await fetch(CHAT_URL, { method: 'POST', headers, body: JSON.stringify(body) });
  const text = await res.text();
  return { status: res.status, text, newHash: res.headers.get('x-vqd-hash-1') };
}

/* pull duck.ai's error type (ERR_CHALLENGE / ERR_RATE_LIMIT / …) out of a body */
function errType(text) {
  try { const o = JSON.parse(text); if (o && o.type) return o.type; } catch (_) {}
  const m = String(text).match(/"type":"(ERR_[A-Z_]+)"/);
  return m ? m[1] : null;
}

/* re-run the browser capture to refresh the hash, then reload the session.
   modelLabel keeps the refreshed session on the same model (no drift to GPT-5). */
function refreshSession(file, headful, modelLabel) {
  console.error('[client] token stale — refreshing via browser capture…');
  const args = ['duck_capture.js', '--out=' + file, 'refresh ping'];
  if (modelLabel) args.push('--model=' + modelLabel);
  if (headful) args.splice(1, 0, '--headful');
  // send the child's stdout+stderr to OUR stderr, so our stdout stays clean
  // (only the final answer) for callers that parse it (e.g. nvidia_client.py).
  const r = spawnSync(process.execPath, args, { cwd: __dirname, stdio: ['ignore', 2, 2] });
  if (r.status !== 0) throw new Error('duck_capture.js failed (exit ' + r.status + ')');
  return loadSession(file);
}

/**
 * Ask duck.ai a question without a browser.
 * @param {string|Array} prompt  a string, or a full messages array
 * @param {object} opts  { model, session, reasoningEffort, raw, autoRefresh, headful }
 */
async function ask(prompt, opts = {}) {
  const file = opts.session || DEFAULT_SESSION;
  let session = loadSession(file);

  let messages = Array.isArray(prompt)
    ? prompt.slice()
    : [{ role: 'user', content: String(prompt) }];

  // duck.ai rejects role:"system" (400), so fold the system prompt into the
  // first user message instead.
  if (opts.system && String(opts.system).trim()) {
    const sys = String(opts.system).trim();
    if (messages.length && messages[0].role === 'user') {
      messages[0] = { role: 'user', content: sys + '\n\n' + messages[0].content };
    } else {
      messages.unshift({ role: 'user', content: sys });
    }
  }

  const sb = session.bodyParsed || {};
  const body = {
    model: opts.model || sb.model || 'gpt-5-mini',
    metadata: { toolChoice: { NewsSearch: false, VideosSearch: false, LocalSearch: false, WeatherForecast: false } },
    messages,
    canUseTools: false,
    // reasoningEffort is model-specific (gpt-5: "minimal"/"low"…, claude: "none").
    // mirror whatever the captured session used so we don't send an invalid value.
    reasoningEffort: opts.reasoningEffort || sb.reasoningEffort || 'minimal',
    canUseApproxLocation: null,
    canDelegateImageGeneration: null,
  };

  let headers = buildHeaders(session);
  let { status, text } = await postChat(headers, body);

  if (status !== 200) {
    const type = errType(text);
    // 429: IP rate-limited — a fresh hash won't help, so fail fast and let the
    // caller fall back to another provider.
    if (type === 'ERR_RATE_LIMIT' || status === 429) {
      const err = new Error('duck.ai rate limited (429)');
      err.status = 429; err.errType = type; err.body = text; err.rateLimited = true;
      throw err;
    }
    // 418 (stale hash / challenge) or other: recapture once and retry.
    if (opts.autoRefresh !== false) {
      session = refreshSession(file, opts.headful, session.modelLabel);
      headers = buildHeaders(session);
      // after a refresh the session may carry a different model id — keep the
      // body in sync unless the caller explicitly pinned a model.
      if (!opts.model && session.bodyParsed && session.bodyParsed.model) {
        body.model = session.bodyParsed.model;
      }
      ({ status, text } = await postChat(headers, body));
    }
  }

  if (status !== 200) {
    const err = new Error(`duck.ai returned ${status}`);
    err.status = status; err.errType = errType(text); err.body = text;
    throw err;
  }
  return opts.raw ? text : parseSSE(text);
}

module.exports = { ask, parseSSE, buildHeaders, loadSession };

/* ── CLI ──────────────────────────────────────────────────────────────── */
function readStdin() {
  return new Promise(resolve => {
    let d = '';
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', c => { d += c; });
    process.stdin.on('end', () => { process.stdin.pause(); process.stdin.unref(); resolve(d); });
  });
}

if (require.main === module) {
  const argv = process.argv.slice(2);
  const opts = { autoRefresh: true };
  let useStdin = false;
  const rest = [];
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--model') opts.model = argv[++i];
    else if (a.startsWith('--model=')) opts.model = a.slice(8);
    else if (a.startsWith('--session=')) opts.session = a.slice(10);
    else if (a === '--reasoning') opts.reasoningEffort = argv[++i];
    else if (a === '--raw') opts.raw = true;
    else if (a === '--no-refresh') opts.autoRefresh = false;
    else if (a === '--headful') opts.headful = true;
    else if (a === '--stdin') useStdin = true;
    else rest.push(a);
  }

  (async () => {
    let prompt;
    if (useStdin) {
      // expects JSON: { system?, user|prompt|messages, model?, reasoningEffort? }
      const inp = JSON.parse(await readStdin());
      if (inp.model) opts.model = inp.model;
      if (inp.system) opts.system = inp.system;
      if (inp.reasoningEffort) opts.reasoningEffort = inp.reasoningEffort;
      prompt = inp.messages || inp.user || inp.prompt || '';
    } else {
      prompt = rest.join(' ').trim() || 'Say hello in one short sentence.';
    }
    return ask(prompt, opts);
  })()
    .then(answer => { process.stdout.write(answer + '\n'); process.exitCode = 0; })
    .catch(err => {
      // structured, single-line error on stderr so callers can parse the type
      console.error('DUCK_ERROR ' + JSON.stringify({
        message: err.message, status: err.status || null,
        errType: err.errType || null, rateLimited: !!err.rateLimited,
      }));
      if (err.body) console.error(String(err.body).slice(0, 500));
      // use exitCode (not process.exit) so stdin teardown doesn't crash on Windows
      process.exitCode = err.rateLimited ? 3 : 1;
    });
}
