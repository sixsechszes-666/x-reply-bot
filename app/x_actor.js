/* ─────────────────────────────────────────────────────────────────────────
   x_actor.js — perform ONE X action in a real (stealth) CloakBrowser session,
   logged in via the account's auth_token cookie. The "human" backend, as an
   alternative to the curl-cffi API path.

   Usage (driven by actors.py):
     node x_actor.js --action reply  --url <tweet_url> --text "<reply>"
     node x_actor.js --action follow --handle <screen_name>
     node x_actor.js --action like   --url <tweet_url>
   Env: AUTH_TOKEN (acting account cookie, required), PROXY (optional),
        CHROME_IDENTITY (optional JSON), X_HEADFUL=1 to watch.
   Prints a single JSON line: {"ok":true,...} or {"ok":false,"error":"..."}.
   ───────────────────────────────────────────────────────────────────────── */
'use strict';

async function getLauncher() {
  try {
    const mod = await import('cloakbrowser');
    return { launch: mod.launch, usingCloak: true };
  } catch (e) {
    const { chromium } = require('playwright');
    return { launch: (opts) => chromium.launch(opts), usingCloak: false };
  }
}

function arg(name, def = '') {
  const a = process.argv.slice(2).find(x => x.startsWith(`--${name}=`));
  if (a) return a.slice(name.length + 3);
  const i = process.argv.indexOf(`--${name}`);
  return i >= 0 && process.argv[i + 1] && !process.argv[i + 1].startsWith('--')
    ? process.argv[i + 1] : def;
}

function parseProxy(raw) {
  raw = (raw || '').trim();
  if (!raw) return null;
  try {
    if (raw.includes('://')) {
      const u = new URL(raw);
      const p = { server: `${u.protocol}//${u.host}` };
      if (u.username) p.username = decodeURIComponent(u.username);
      if (u.password) p.password = decodeURIComponent(u.password);
      return p;
    }
    const parts = raw.split(':');            // host:port[:user:pass]
    if (parts.length >= 2) {
      const p = { server: `http://${parts[0]}:${parts[1]}` };
      if (parts.length >= 4) { p.username = parts[2]; p.password = parts[3]; }
      return p;
    }
  } catch (_) {}
  return null;
}

const sleep = ms => new Promise(r => setTimeout(r, ms));
function done(obj) { console.log(JSON.stringify(obj)); }

(async () => {
  const action = arg('action');
  const url = arg('url');
  const text = arg('text');
  const handle = arg('handle').replace(/^@/, '');
  const headful = !!process.env.X_HEADFUL || process.argv.includes('--headful');
  const token = (process.env.AUTH_TOKEN || '').trim();
  if (!token) return done({ ok: false, error: 'no AUTH_TOKEN' });

  const { launch } = await getLauncher();
  const proxy = parseProxy(process.env.PROXY);
  let browser;
  try {
    // geoip:true needs mmdb-lib; keep it optional so the bot runs out of the box
    const geoip = !!process.env.X_GEOIP;
    browser = await launch({ headless: !headful, humanize: true, geoip,
                             ...(proxy ? { proxy } : {}) });
  } catch (e) {
    return done({ ok: false, error: 'launch failed: ' + e.message });
  }

  let identity = null;
  try { if (process.env.CHROME_IDENTITY) identity = JSON.parse(process.env.CHROME_IDENTITY); } catch (_) {}

  try {
    const context = await browser.newContext(
      identity ? { userAgent: identity.ua } : {});
    // log in by planting the auth_token cookie on x.com (twitter.com mirror too)
    const cookie = { name: 'auth_token', value: token, path: '/', httpOnly: true,
                     secure: true, sameSite: 'None' };
    await context.addCookies([
      { ...cookie, domain: '.x.com' },
      { ...cookie, domain: '.twitter.com' },
    ]);
    const page = await context.newPage();

    async function clickFirst(selectors, timeout = 12000) {
      const deadline = Date.now() + timeout;
      while (Date.now() < deadline) {
        for (const sel of selectors) {
          const el = await page.$(sel);
          if (el) {
            try { await el.click({ timeout: 4000 }); return sel; } catch (_) {}
          }
        }
        await sleep(400);
      }
      throw new Error('selector not found: ' + selectors.join(' | '));
    }

    if (action === 'whoami') {              // non-destructive login smoke test
      await page.goto('https://x.com/home', { waitUntil: 'domcontentloaded', timeout: 45000 });
      await sleep(3000);
      const loggedIn = !!(await page.$('[data-testid="SideNav_AccountSwitcher_Button"]')
                       || await page.$('[data-testid="AppTabBar_Home_Link"]'));
      let who = '';
      try {
        const el = await page.$('[data-testid="SideNav_AccountSwitcher_Button"]');
        if (el) who = (await el.innerText()).split('\n').pop().trim();
      } catch (_) {}
      return done({ ok: loggedIn, action, logged_in: loggedIn, who });
    }

    async function diag(label) {
      let title = '', url = '', loggedIn = false, btns = [];
      try { title = await page.title(); } catch (_) {}
      try { url = page.url(); } catch (_) {}
      try {
        loggedIn = !!(await page.$('[data-testid="AppTabBar_Home_Link"]')
                   || await page.$('[data-testid="SideNav_AccountSwitcher_Button"]'));
      } catch (_) {}
      try {
        btns = await page.$$eval('[role="button"][data-testid]', els =>
          els.map(e => e.getAttribute('data-testid')).filter(Boolean).slice(0, 25));
      } catch (_) {}
      console.error(`[diag:${label}] url=${url} title=${JSON.stringify(title)} loggedIn=${loggedIn} testids=${JSON.stringify(btns)}`);
    }

    if (action === 'follow') {
      if (!handle) throw new Error('no handle');
      await page.goto(`https://x.com/${handle}`, { waitUntil: 'domcontentloaded', timeout: 45000 });
      // wait for the profile to actually render
      try { await page.waitForSelector('[data-testid="primaryColumn"]', { timeout: 20000 }); } catch (_) {}
      await sleep(2500);
      // already following? the button reads "Following" (testid ends -unfollow)
      if (await page.$('[data-testid$="-unfollow"]') || await page.$('[aria-label^="Following @"]')) {
        return done({ ok: true, action, handle, already: true });
      }
      try {
        await clickFirst([
          `[data-testid$="-follow"]`,
          `button[data-testid$="-follow"]`,
          `[aria-label^="Follow @"]`,
          `[data-testid="placementTracking"] [role="button"]`,
          `[data-testid="userActions"] ~ [role="button"]`,
        ], 18000);
      } catch (e) {
        await diag('follow');
        throw e;
      }
      await sleep(1800);
      // verify it flipped to Following
      const ok = !!(await page.$('[data-testid$="-unfollow"]') || await page.$('[aria-label^="Following @"]'));
      return done({ ok: true, action, handle, verified: ok });
    }

    if (action === 'unfollow') {
      if (!handle) throw new Error('no handle');
      await page.goto(`https://x.com/${handle}`, { waitUntil: 'domcontentloaded', timeout: 45000 });
      await sleep(2500);
      // the button reads "Following" — testid ends with "-unfollow"
      await clickFirst([
        `[data-testid$="-unfollow"]`,
        `[aria-label^="Following @"]`,
      ]);
      await sleep(800);
      // X pops a confirmation sheet — click "Unfollow"
      await clickFirst([`[data-testid="confirmationSheetConfirm"]`]);
      await sleep(1500);
      return done({ ok: true, action, handle });
    }

    if (action === 'like' || action === 'reply') {
      if (!url) throw new Error('no url');
      await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45000 });
      await sleep(2500);
      if (action === 'like') {
        await clickFirst([`article [data-testid="like"]`, `[data-testid="like"]`]);
        await sleep(1200);
        return done({ ok: true, action, url });
      }
      // reply
      await clickFirst([`article [data-testid="reply"]`, `[data-testid="reply"]`]);
      await sleep(1500);
      const box = await page.waitForSelector(
        `[data-testid="tweetTextarea_0"]`, { timeout: 12000 });
      await box.click();
      await page.keyboard.type(text, { delay: 18 });
      await sleep(800);
      await clickFirst([
        `[data-testid="tweetButtonInline"]`,
        `[data-testid="tweetButton"]`,
      ]);
      await sleep(2500);
      return done({ ok: true, action, url });
    }

    return done({ ok: false, error: 'unknown action: ' + action });
  } catch (e) {
    return done({ ok: false, error: (e && e.message) || String(e) });
  } finally {
    try { await browser.close(); } catch (_) {}
  }
})();
