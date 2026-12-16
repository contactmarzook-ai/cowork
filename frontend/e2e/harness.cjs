/**
 * Star Desk end-to-end harness (SPEC §40).
 *
 * Drives the real Electron app and the real backend with a scripted, OpenAI-compatible model and a local web
 * site, in a throw-away data folder. Each scenario checks the window, the backend API and the files on disk.
 *
 *   cd frontend && npm run build && npm run e2e:harness            (or: xvfb-run -a node e2e/harness.cjs dark)
 *
 * Writes e2e/out/report.json, e2e/out/report.md and a screenshot per scenario. Exit code 1 if any scenario fails.
 * Needs: backend/.venv (pip install -r backend/requirements.txt), Playwright and Electron from npm install.
 */
const path = require('path');
const fs = require('fs');
const os = require('os');
const http = require('http');
let electron;
try {
  ({ _electron: electron } = require('playwright'));
} catch {
  ({ _electron: electron } = require('playwright-core')); // CI: npm i --no-save playwright-core
}

const FRONTEND = path.resolve(__dirname, '..');
const ROOT = path.resolve(FRONTEND, '..');
const THEME = process.argv[2] === 'dark' ? 'dark' : 'light';
const OUT = process.env.HARNESS_OUT || path.join(__dirname, 'out');
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'stardesk-e2e-'));
const WS = path.join(TMP, 'ws');
const DATA = path.join(TMP, 'data');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------------------
// scripted model: the first user message decides the script; `n` = tool results seen since that message
// ---------------------------------------------------------------------------
const requests = []; // every request body the "model" received
let WEB = ''; // base URL of the local web site
const SCRIPTS = [
  { re: /what does the budget/i, steps: [['list_dir', () => ({ path: WS })], ['read_text_file', () => ({ path: path.join(WS, 'budget.txt') })], 'The budget file says: Q3 total ₹ 4,20,000.'] },
  { re: /write a note/i, steps: [['write_text_file', () => ({ path: path.join(WS, 'note.txt'), content: 'Call the auditor on Monday.' })], 'Saved note.txt.'] },
  { re: /delete old-notes/i, steps: [['delete_path', () => ({ path: path.join(WS, 'old-notes.txt') })], 'Deleted old-notes.txt (it is in the Recycle Bin).'] },
  { re: /delete keep-me/i, steps: [['delete_path', () => ({ path: path.join(WS, 'keep-me.txt') })], 'OK, I did not delete keep-me.txt.'] },
  { re: /region totals/i, steps: [['excel_write_table', () => ({ path: path.join(WS, 'region-totals.xlsx'), columns: ['Region', 'Amount'], rows: [['North', 150], ['South', 80], ['West', 55]] })], 'Created region-totals.xlsx.'] },
  { re: /sales by region/i, steps: [['run_python', () => ({ code: "import pandas as pd\ndf = pd.read_csv(INPUTS[0])\nprint(df.groupby('region')['amount'].sum())", inputs: [path.join(WS, 'sales.csv')] })], 'Totals by region are in the output.'] },
  { re: /leave page/i, steps: [['web_fetch', () => ({ url: WEB + '/hr/leave' })], 'The leave page says 24 days of paid leave.'] },
  { re: /^(explain|how many) leave/i, steps: ['You get 24 days of paid leave a year.'] },
  { re: /demo ledger/i, steps: [['desktop_read_window', () => ({ window: 'Demo Ledger' })], ['desktop_type', () => ({ window: 'Demo Ledger', element: 5, text: 'Acme Traders' })], ['desktop_read_window', () => ({ window: 'Demo Ledger' })], 'Vendor is now Acme Traders.'] },
  { re: /pan of the vendor/i, steps: ['Noted.'] },
  { re: /visual ledger entry/i, steps: [['app_read_window', () => ({ window: 'Demo Ledger' })], ['app_type', () => ({ window: 'Demo Ledger', element: 5, text: 'Zed Exports' })], ['app_type', () => ({ window: 'Demo Ledger', element: 6, text: '5,000' })], ['app_click', () => ({ window: 'Demo Ledger', element: 8 })], 'Saved the Zed Exports invoice on screen.'] },
  { re: /correct the north figure/i, steps: [['excel_update_cells', () => ({ path: path.join(WS, 'region-totals.xlsx'), updates: [{ cell: 'B2', value: 999 }] })], 'Updated the North total.'] },
  { re: /correct the south figure/i, steps: [['excel_update_cells', () => ({ path: path.join(WS, 'region-totals.xlsx'), updates: [{ cell: 'B3', value: 777 }] })], 'Updated the South total.'] },
  { re: /slow request/i, steps: [{ delay: 15000, text: 'Too late.' }] },
];
const chunk = (delta, fin = null) => 'data: ' + JSON.stringify({ id: 'x', object: 'chat.completion.chunk', created: 1, model: 'harness', choices: [{ index: 0, delta, finish_reason: fin }] }) + '\n\n';
const firstUser = (msgs) => {
  const users = msgs.filter((m) => m.role === 'user');
  const last = users[users.length - 1];
  return { last, text: typeof last?.content === 'string' ? last.content : JSON.stringify(last?.content ?? '') };
};
const model = http.createServer((req, res) => {
  let body = '';
  req.on('data', (c) => (body += c));
  req.on('end', async () => {
    const j = JSON.parse(body || '{}');
    requests.push(j);
    const msgs = j.messages || [];
    const { last, text } = firstUser(msgs);
    const n = msgs.slice(msgs.indexOf(last)).filter((m) => m.role === 'tool').length;
    const sc = SCRIPTS.find((s) => s.re.test(text.trim()));
    let step = sc ? sc.steps[Math.min(n, sc.steps.length - 1)] : 'OK.';
    if (step && step.delay) {
      await sleep(step.delay);
      step = step.text;
    }
    res.writeHead(200, { 'Content-Type': 'text/event-stream' });
    if (Array.isArray(step)) {
      res.write(chunk({ role: 'assistant', tool_calls: [{ index: 0, id: 'call_' + requests.length, type: 'function', function: { name: step[0], arguments: JSON.stringify(step[1]()) } }] }));
      res.write(chunk({}, 'tool_calls'));
    } else {
      for (const p of String(step).match(/[\s\S]{1,12}/g)) res.write(chunk({ content: p }));
      res.write(chunk({}, 'stop'));
    }
    res.end('data: [DONE]\n\n');
  });
});

// a small intranet site for the web scenarios
const siteHits = [];
const site = http.createServer((req, res) => {
  if (req.url === '/robots.txt') {
    res.writeHead(404);
    return res.end();
  }
  siteHits.push(req.url);
  res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
  res.end('<html><head><title>Leave policy</title></head><body><h1>Leave policy</h1><p>24 days of paid leave.</p></body></html>');
});

// ---------------------------------------------------------------------------
const results = [];
async function main() {
  await new Promise((r) => model.listen(0, '127.0.0.1', r));
  await new Promise((r) => site.listen(0, '127.0.0.1', r));
  WEB = `http://localhost:${site.address().port}`;
  fs.mkdirSync(path.join(DATA, 'models', 'whisper'), { recursive: true });
  fs.mkdirSync(WS, { recursive: true });
  fs.mkdirSync(OUT, { recursive: true });
  for (const f of fs.readdirSync(OUT)) if (f.startsWith(THEME + '-')) fs.rmSync(path.join(OUT, f), { recursive: true, force: true });
  fs.writeFileSync(path.join(WS, 'budget.txt'), 'Q3 total ₹ 4,20,000');
  fs.writeFileSync(path.join(WS, 'old-notes.txt'), 'old');
  fs.writeFileSync(path.join(WS, 'keep-me.txt'), 'keep');
  fs.writeFileSync(path.join(WS, 'sales.csv'), 'region,amount\nNorth,120\nSouth,80\nNorth,30\nWest,55\n');
  const llama = path.join(TMP, 'llama-server');
  const venv = path.join(ROOT, 'backend/.venv/bin/python');
  const py = process.env.HARNESS_PYTHON || (fs.existsSync(venv) ? venv : 'python3');
  fs.writeFileSync(llama, `#!/bin/sh\nexec "${py}" "${path.join(ROOT, 'backend/tests/fake_llama_server.py')}" "$@"\n`, { mode: 0o755 });

  const app = await electron.launch({
    executablePath: path.join(FRONTEND, 'node_modules/electron/dist/electron'),
    args: ['--no-sandbox', `--user-data-dir=${path.join(TMP, 'electron')}`, FRONTEND],
    env: { ...process.env, NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost', COWORK_DATA_DIR: DATA, COWORK_LLAMA_BIN: llama,
      COWORK_DEMO_OFFICE: '1', COWORK_DEMO_AUDIO: '1', COWORK_DEMO_DESKTOP: '1' },
  });
  let win = null;
  for (let i = 0; i < 300 && !win; i++) {
    win = app.windows().find((w) => w.url().includes('index.html')) || null;
    if (!win) await sleep(100);
  }
  await win.waitForLoadState();
  await win.setViewportSize({ width: 1400, height: 900 }).catch(() => {});
  const pageErrors = [];
  win.on('pageerror', (e) => pageErrors.push(String(e)));

  let b;
  for (let i = 0; i < 240; i++) {
    b = await win.evaluate(() => window.cowork.getBackend());
    if (b.status === 'ready') break;
    await sleep(500);
  }
  const H = { 'X-Cowork-Token': b.token, 'Content-Type': 'application/json' };
  const api = async (method, p, body) => {
    const r = await fetch(b.baseUrl + p, { method, headers: H, body: body ? JSON.stringify(body) : undefined });
    const t = await r.text();
    let j = null;
    try { j = JSON.parse(t); } catch { j = t; }
    return { status: r.status, body: j };
  };
  const box = () => win.getByPlaceholder(/Ask me to work/);
  const newChat = async () => {
    await win.getByRole('button', { name: /New chat/i }).first().click().catch(() => {});
    await sleep(500);
  };
  const ask = async (text) => {
    await newChat();
    await box().fill(text);
    await box().press('Enter');
  };
  const see = (re, timeout = 30000) => win.getByText(re).first().waitFor({ timeout });
  const slug = (name) => name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60);
  const shot = (name) => win.screenshot({ path: path.join(OUT, `${THEME}-${slug(name)}.png`) }).catch(() => {});
  const since = () => requests.length;
  const toolMsgs = (from) => requests.slice(from).flatMap((r) => (r.messages || []).filter((m) => m.role === 'tool').map((m) => String(m.content)));
  const ok = (cond, msg) => { if (!cond) throw new Error(msg); };

  async function scenario(name, fn) {
    const t0 = Date.now();
    let error = null;
    try {
      await fn();
    } catch (e) {
      error = String(e && e.message ? e.message : e).split('\n')[0].slice(0, 300);
    }
    await shot(name);
    // leave no modal behind for the next scenario
    for (const label of [/^Reject$/, /^Cancel$/, /^Close$/]) {
      const btn = win.getByRole('button', { name: label }).last();
      if (await btn.isVisible().catch(() => false)) await btn.click().catch(() => {});
    }
    await win.keyboard.press('Escape').catch(() => {});
    const r = { name, ok: !error, ms: Date.now() - t0, error };
    results.push(r);
    console.log(`${r.ok ? 'PASS' : 'FAIL'}  ${name}  (${r.ms} ms)${error ? '  — ' + error : ''}`);
  }

  // ---------------- setup ----------------
  await scenario('startup: backend ready, version, onboarding', async () => {
    const info = await api('GET', '/api/system/info');
    ok(info.status === 200 && /^\d+\.\d+\.\d+$/.test(info.body.version), 'system info');
    const pkg = JSON.parse(fs.readFileSync(path.join(FRONTEND, 'package.json'), 'utf8'));
    ok(info.body.version === pkg.version, `backend ${info.body.version} != app ${pkg.version}`);
    ok((await api('POST', '/api/onboarding/complete', { workspaces: [WS], outlook: 'skipped' })).status === 200, 'onboarding');
    ok((await api('PUT', '/api/settings/api-keys/openai', { api_key: 'sk-harness' })).status === 200, 'api key');
    const s = await api('PATCH', '/api/settings', {
      pii: { mode: 'off' }, hitl: { tier2_requires_approval: false }, agent: { plan_mode: 'off', preview_plan: 'off' },
      llm: { mode: 'cloud', cloud: { provider: 'openai', models: { openai: 'harness' }, base_urls: { openai: `http://127.0.0.1:${model.address().port}/v1` } } },
      web: { enabled: true, allowed_domains: ['localhost'], respect_robots: true, min_interval_ms: 0 },
      code_runner: { enabled: true, online_help: 'ask' }, desktop: { enabled: true },
    });
    ok(s.status === 200, 'settings: ' + JSON.stringify(s.body).slice(0, 200));
    await win.evaluate((t) => { localStorage.setItem('stardesk.theme', t); localStorage.setItem('stardesk.web', '0'); localStorage.setItem('stardesk.answerStyle', 'normal'); }, THEME);
    await win.reload();
    await win.getByLabel('Settings', { exact: true }).waitFor({ timeout: 30000 });
    await sleep(1000);
  });

  // ---------------- chat and tools ----------------
  await scenario('chat: read-only tools run without asking', async () => {
    await ask('What does the budget file say?');
    await see(/Q3 total ₹ 4,20,000\./);
    ok(toolMsgs(0).some((t) => t.includes('4,20,000')), 'the model did not get the file text');
  });

  await scenario('files: Tier 2 write, then undo from history', async () => {
    await ask('Write a note to call the auditor');
    await see(/Saved note\.txt/);
    const f = path.join(WS, 'note.txt');
    ok(fs.existsSync(f) && fs.readFileSync(f, 'utf8').includes('auditor'), 'note.txt not written');
    const h = await api('GET', '/api/history');
    const items = Array.isArray(h.body) ? h.body : h.body.items || [];
    const op = items.find((o) => JSON.stringify(o).includes('note.txt'));
    ok(op, 'no history entry for note.txt');
    ok((await api('POST', `/api/history/${op.op_id || op.id}/undo`)).status === 200, 'undo failed');
    ok(!fs.existsSync(f), 'note.txt still there after undo');
  });

  await scenario('approval: Tier 3 delete waits, then runs on Approve', async () => {
    await ask('Delete old-notes.txt');
    await win.getByRole('button', { name: /^Approve/ }).waitFor({ timeout: 30000 });
    ok(fs.existsSync(path.join(WS, 'old-notes.txt')), 'deleted before approval');
    await shot('approval-modal');
    await win.getByRole('button', { name: /^Approve/ }).click();
    await see(/Deleted old-notes\.txt/);
    ok(!fs.existsSync(path.join(WS, 'old-notes.txt')), 'not deleted after approval');
  });

  await scenario('approval: Reject keeps the file', async () => {
    await ask('Delete keep-me.txt');
    await win.getByRole('button', { name: /^Reject$/ }).waitFor({ timeout: 30000 });
    await win.getByRole('button', { name: /^Reject$/ }).click();
    await see(/did not delete keep-me/);
    ok(fs.existsSync(path.join(WS, 'keep-me.txt')), 'keep-me.txt was deleted');
    ok(toolMsgs(0).some((t) => t.includes('rejected')), 'the model was not told about the rejection');
  });

  await scenario('excel: write a table, preview it', async () => {
    await ask('Put region totals in a new workbook');
    await see(/Created region-totals\.xlsx/);
    ok(fs.existsSync(path.join(WS, 'region-totals.xlsx')), 'xlsx missing');
    await win.getByText('region-totals.xlsx').first().click();
    await see(/North/, 15000);
  });

  // ---------------- v2.9: copy-first file safety ----------------
  const sha = (f) => require('crypto').createHash('sha256').update(fs.readFileSync(f)).digest('hex');
  await scenario('copy-first: editing an existing workbook defaults to a copy', async () => {
    const orig = path.join(WS, 'region-totals.xlsx');
    const before = sha(orig);
    await ask('Correct the North figure in the regional workbook');
    await win.getByTestId('file-choice').first().waitFor({ timeout: 30000 });
    ok(await win.getByRole('radio', { name: /Work on a copy/ }).isChecked(), 'copy is not the default');
    ok(sha(orig) === before, 'changed before approval');
    await shot('copy-first-card');
    await win.getByRole('button', { name: /^Approve/ }).click();
    await win.getByTestId('copy-banner').first().waitFor({ timeout: 30000 });
    await see(/Completed on copy — your original file is untouched\./);
    ok(sha(orig) === before, 'the original was changed');
    ok(fs.existsSync(path.join(WS, 'region-totals_StarDesk_Copy.xlsx')), 'no copy made');
    await shot('copy-first-banner');
  });

  await scenario('copy-first: "Modify original" edits in place only when chosen', async () => {
    const orig = path.join(WS, 'region-totals.xlsx');
    const before = sha(orig);
    await ask('Correct the South figure in the regional workbook');
    await win.getByTestId('file-choice').first().waitFor({ timeout: 30000 });
    await win.getByRole('radio', { name: /Modify original/ }).check();
    await win.getByRole('button', { name: /^Approve/ }).click();
    await see(/Updated the South total/);
    ok(sha(orig) !== before, 'the original was not changed');
    ok((await win.getByTestId('copy-banner').count()) === 0, 'copy banner shown for an in-place edit');
  });

  await scenario('hardware guide: ⓘ "What your PC can do" popover', async () => {
    await win.getByRole('button', { name: 'What your PC can do' }).first().click();
    await win.getByTestId('capability-guide').waitFor({ timeout: 15000 });
    await see(/GB RAM/);
    await see(/8 GB RAM \/ CPU — 3B model/);
    await see(/Cloud Mode \+ Local PII Guard/);
    ok((await win.getByText('This PC').count()) === 1, 'exactly one profile is marked as this PC');
    await shot('hardware-guide');
    await win.keyboard.press('Escape');
  });

  await scenario('python: sandboxed run + "Not what I wanted" button', async () => {
    await ask('Total sales by region from sales.csv');
    const ap = win.getByRole('button', { name: /^Approve/ });
    // the run may or may not ask; once this scenario is over, the waiter must not click a later scenario's card
    let over = false;
    await Promise.race([
      ap.waitFor({ timeout: 40000 }).then(() => (over ? undefined : ap.click({ timeout: 5000 }))),
      see(/Totals by region/, 40000),
    ]).catch(() => {});
    over = true;
    await see(/Totals by region/, 60000);
    ok(toolMsgs(0).some((t) => /North\s+150/.test(t)), 'python output not seen by the model');
    await win.getByText('Not what I wanted — ask the online model').first().waitFor({ timeout: 10000 });
  });

  // ---------------- v2.8: web toggle and answer length ----------------
  await scenario('web off: web tools hidden and refused, site not contacted', async () => {
    ok((await win.getByLabel('Web search').getAttribute('aria-pressed')) === 'false', 'web pill should start off');
    const from = since();
    siteHits.length = 0;
    await ask('Read the leave page');
    await see(/24 days of paid leave/);
    const offered = (requests[from].tools || []).map((t) => t.function?.name);
    ok(offered.length && !offered.some((n) => /^web_/.test(n)), 'web tools offered while off');
    ok(toolMsgs(from).some((t) => t.includes('Web search is off')), 'web_fetch was not refused');
    ok(siteHits.length === 0, 'the site was contacted: ' + siteHits.join(','));
  });

  await scenario('web on: page read through the allow-list', async () => {
    await win.getByLabel('Web search').click();
    ok((await win.getByLabel('Web search').getAttribute('aria-pressed')) === 'true', 'web pill did not turn on');
    const from = since();
    siteHits.length = 0;
    await ask('Read the leave page');
    await see(/24 days of paid leave/);
    ok((requests[from].tools || []).some((t) => t.function?.name === 'web_fetch'), 'web_fetch not offered');
    ok(siteHits.includes('/hr/leave'), 'site not read');
    ok(toolMsgs(from).some((t) => t.includes('external content from localhost')), 'page text not framed');
    await win.getByLabel('Web search').click();
  });

  for (const [style, needle, maxTokens] of [['Short', 'Answer length: SHORT', 4096], ['Deep dive', 'Answer length: DEEP DIVE', 8192], ['Normal', null, 4096]]) {
    await scenario(`answer length: ${style}`, async () => {
      await win.getByRole('radio', { name: style }).click();
      const from = since();
      await ask('Explain leave rules');
      await see(/24 days of paid leave a year/);
      const r = requests[from];
      const sys = (r.messages || []).find((m) => m.role === 'system')?.content || '';
      ok(needle ? sys.includes(needle) : !sys.includes('Answer length'), `system prompt for ${style}`);
      const mt = r.max_tokens ?? r.max_completion_tokens;
      ok(mt === maxTokens, `max_tokens ${mt} != ${maxTokens}`);
    });
  }

  // ---------------- v2.7: desktop, privacy guard ----------------
  await scenario('desktop: read a window, type after approval', async () => {
    const from = since();
    await ask('Put Acme Traders as vendor in the Demo Ledger');
    await win.getByRole('button', { name: /^Approve/ }).waitFor({ timeout: 30000 });
    await win.getByRole('button', { name: /^Approve/ }).click();
    await see(/Vendor is now Acme Traders/);
    ok(toolMsgs(from).some((t) => t.includes('Edit \\"Vendor\\" = \\"Acme Traders\\"') || t.includes('Edit "Vendor" = "Acme Traders"')), 'the field did not change');
    ok(!toolMsgs(from).some((t) => /Password.*=/.test(t)), 'a password field value was read');
  });

  // ---------------- v2.10: Visual flows ----------------
  await scenario('visual: pill + banner, run on screen, save as Visual flow, highlight dry run, replay by text', async () => {
    const name = 'Visual ledger entry for Zed Exports';
    const pill = win.getByRole('button', { name: 'Visual mode' });
    await pill.click();
    ok((await pill.getAttribute('aria-pressed')) === 'true', 'Visual pill did not turn on');
    await win.getByRole('note', { name: 'About Visual mode' }).waitFor({ timeout: 5000 });
    await see(/Press Esc twice anytime to stop/);
    const from = since();
    await ask(name);
    await see(/Saved the Zed Exports invoice on screen/);
    const offered = (requests[from].tools || []).map((t) => t.function?.name);
    ok(offered.includes('app_click') && offered.includes('browser_open'), 'visual tools not offered with Visual on');
    // the last model request carries the whole turn: its tool messages are the four visual steps, once each
    const outs = (requests[requests.length - 1].messages || []).filter((m) => m.role === 'tool').map((m) => String(m.content)).slice(-4);
    const bad = outs.filter((t) => !t.includes('"ok": true'));
    ok(outs.length === 4 && bad.length === 0, 'visual steps failed: ' + bad.map((t) => t.slice(0, 160)).join(' | '));
    ok(outs.some((t) => t.includes('locked_args') && t.includes('"automation_id": "save"')), 'no locked selector');
    ok((await api('GET', '/api/visual/state')).body.active === false, 'badge still active after the run');
    // save → Visual flow with the typed text as inputs
    await win.getByRole('button', { name: /Save as flow/ }).click();
    await win.getByRole('radio', { name: /Visual/ }).first().waitFor({ timeout: 10000 });
    ok((await win.getByRole('radio', { name: /🖱️ Visual/ }).getAttribute('aria-checked')) === 'true', 'flow not saved as Visual');
    await win.getByLabel('Flow editor').getByRole('note', { name: 'About Visual mode' }).waitFor({ timeout: 5000 });
    const flows = (await api('GET', '/api/flows')).body.items;
    const fl = flows.find((f) => f.name === name);
    ok(fl && fl.mode === 'visual', 'flow list: ' + JSON.stringify(flows).slice(0, 200));
    const full = (await api('GET', `/api/flows/${fl.id}`)).body;
    ok(full.inputs.some((i) => i.default === 'Zed Exports') && JSON.stringify(full.steps).includes('{{input.'), 'typed text did not become an input');
    ok(!JSON.stringify(full.steps).includes('"element"'), 'element numbers saved instead of selectors');
    // highlight-only dry run: no model, nothing clicked
    const before = since();
    await win.getByRole('button', { name: /Highlight-only dry run/ }).click();
    await win.getByLabel('Run result').getByText(/Highlight-only dry run: 4 step\(s\) shown/).waitFor({ timeout: 30000 });
    // back to the chat, then "run the … flow" typed in the chat box replays it with no model
    await win.getByRole('button', { name: '← Chat' }).click();
    await box().fill(`Run the ${name} flow`);
    await box().press('Enter');
    await win.getByLabel('Run result').getByText(/Flow finished: 4 step\(s\) ran/).waitFor({ timeout: 30000 });
    await see(/No AI was used/);
    ok(since() === before, `the model was called ${since() - before} time(s) during dry run / replay`);
    await win.getByRole('button', { name: '← Chat' }).click();
    await pill.click();
    ok((await pill.getAttribute('aria-pressed')) === 'false', 'Visual pill did not turn off');
  });

  await scenario('visual off: visual tools not offered', async () => {
    const pill = win.getByRole('button', { name: 'Visual mode' });
    if ((await pill.getAttribute('aria-pressed')) === 'true') {
      await win.getByRole('button', { name: '← Chat' }).click({ timeout: 2000 }).catch(() => {});
      await pill.click();
      throw new Error('the Visual pill was still on (the previous scenario stopped early)');
    }
    const from = since();
    await ask('What does the budget file say?');
    await see(/Q3 total/);
    const offered = (requests[from].tools || []).map((t) => t.function?.name);
    ok(!offered.some((n) => /^(app_|browser_)/.test(n)), 'visual tools offered with Visual off: ' + offered.filter((n) => /^(app_|browser_)/.test(n)));
  });

  await scenario('privacy guard: PAN is masked before it leaves the PC', async () => {
    ok((await api('PATCH', '/api/settings', { pii: { mode: 'warn' } })).status === 200, 'pii on');
    const from = since();
    await ask('Remember the PAN of the vendor is ABCPE1234F');
    await win.getByRole('button', { name: 'Mask & Send' }).click({ timeout: 30000 });
    await see(/^Noted\.$/);
    const sent = JSON.stringify(requests.slice(from));
    ok(!sent.includes('ABCPE1234F'), 'the PAN reached the model');
    ok(/\[PAN/.test(sent), 'no [PAN] placeholder');
    await api('PATCH', '/api/settings', { pii: { mode: 'off' } });
  });

  await scenario('stop: a running request can be cancelled', async () => {
    await ask('Slow request please');
    await win.getByRole('button', { name: /Stop/ }).first().click({ timeout: 15000 });
    await sleep(1500);
    ok(!(await win.getByText('Too late.').first().isVisible().catch(() => false)), 'answer arrived after Stop');
    await box().waitFor();
  });

  // ---------------- around the chat ----------------
  await scenario('settings: every section opens, v2.7/v2.8 sections present', async () => {
    await win.getByLabel('Settings', { exact: true }).click();
    await sleep(800);
    const heads = await win.evaluate(() => [...document.querySelectorAll('h2,h3')].map((h) => h.textContent.trim()));
    for (const h of ['Connected (online)', 'Teams chat', 'Team reporting', 'Code runner', 'Visual mode', 'Desktop apps', 'Audit Log', 'Diagnostics & Repair']) ok(heads.includes(h), 'missing section ' + h);
    await win.getByLabel('Allow Visual mode').scrollIntoViewIfNeeded();
    ok(await win.getByLabel('Allow Visual mode').isChecked(), 'Visual mode not allowed by default');
    await win.getByRole('button', { name: 'Forget portal sign-ins' }).waitFor({ timeout: 3000 });
    await win.getByLabel('Web scraping options').scrollIntoViewIfNeeded();
    await win.getByLabel('Online code help').first().scrollIntoViewIfNeeded();
    await win.getByLabel('Let the assistant drive desktop apps').scrollIntoViewIfNeeded();
    await win.keyboard.press('Escape');
    await win.getByLabel('Close', { exact: true }).click({ timeout: 2000 }).catch(() => {});
  });

  await scenario('audit log: approvals and rejections recorded', async () => {
    const a = await api('GET', '/api/audit?limit=200');
    const rows = a.body.items || a.body.entries || a.body.rows || [];
    ok(rows.length > 0, 'audit is empty');
    const del = rows.filter((r) => r.tool === 'delete_path');
    ok(del.some((r) => r.approval_status === 'approved') && del.some((r) => r.approval_status === 'rejected'), 'delete approvals missing: ' + JSON.stringify(del.map((r) => r.approval_status)));
    ok(rows.some((r) => r.tool === 'web_fetch'), 'web_fetch not audited');
  });

  await scenario('schedules: create, list, delete', async () => {
    const skills = await api('GET', '/api/skills');
    const list = Array.isArray(skills.body) ? skills.body : skills.body.skills || [];
    ok(list.length > 0, 'no skills');
    const inputs = Object.fromEntries((list[0].inputs || []).map((i) => [i.name, path.join(WS, 'sales.csv')]));
    const c = await api('POST', '/api/schedules', { name: 'Harness weekly', skill_id: list[0].id, inputs, cron_or_preset: 'Every Friday at 17:00', enabled: false });
    ok(c.status === 200 && c.body.id, 'create: ' + JSON.stringify(c.body).slice(0, 200));
    const all = await api('GET', '/api/schedules');
    ok(JSON.stringify(all.body).includes('Harness weekly'), 'not listed');
    ok((await api('DELETE', `/api/schedules/${c.body.id}`)).status === 204, 'delete');
  });

  await scenario('diagnostics: self-check runs', async () => {
    const d = await api('GET', '/api/diagnostics/doctor');
    ok(d.status === 200 && JSON.stringify(d.body).length > 50, 'doctor');
  });

  await scenario('search: finds earlier chats', async () => {
    await win.getByPlaceholder(/Search chats/).fill('budget');
    await see(/budget/i, 10000);
    await win.getByPlaceholder(/Search chats/).fill('');
  });

  await scenario('theme: switch light ↔ dark', async () => {
    const before = await win.evaluate(() => document.documentElement.classList.contains('dark'));
    ok(before === (THEME === 'dark'), 'theme not applied at start');
    const radios = win.getByRole('radiogroup', { name: 'Theme' });
    if (await radios.isVisible().catch(() => false)) await radios.getByRole('radio', { name: before ? /light/i : /dark/i }).click();
    else {
      const t = win.locator('button[aria-label^="Theme"]').first();
      await t.click();
      if ((await win.evaluate(() => document.documentElement.classList.contains('dark'))) === before) await t.click();
    }
    await sleep(400);
    ok((await win.evaluate(() => document.documentElement.classList.contains('dark'))) !== before, 'theme did not change');
    await win.evaluate((t) => localStorage.setItem('stardesk.theme', t), THEME);
  });

  await scenario('quick-prompt bar opens', async () => {
    await win.evaluate(() => window.cowork.setDesktopPrefs({ pill: true }));
    let pill = null;
    for (let i = 0; i < 80 && !pill; i++) { pill = app.windows().find((w) => w.url().includes('pill.html')); if (!pill) await sleep(100); }
    ok(pill, 'floating button did not open');
    await win.evaluate(() => window.cowork.pill.click());
    let quick = null;
    for (let i = 0; i < 80 && !quick; i++) { quick = app.windows().find((w) => w.url().includes('quick.html')); if (!quick) await sleep(100); }
    ok(quick, 'quick-prompt bar did not open');
  });

  await scenario('no page errors in the window', async () => {
    ok(pageErrors.length === 0, pageErrors.join(' | ').slice(0, 300));
  });

  await shutdown(app);
  model.close();
  site.close();
}

/** Quit the app; Star Desk may keep running in the tray, so fall back to killing it and its backend. */
async function shutdown(app) {
  await app.evaluate(({ app: a }) => a.quit()).catch(() => {});
  await Promise.race([app.close().catch(() => {}), sleep(10000)]);
  try { app.process().kill('SIGKILL'); } catch { /* already gone */ }
  if (process.platform !== 'linux') return;
  for (const pid of fs.readdirSync('/proc').filter((d) => /^\d+$/.test(d))) {
    try {
      if (fs.readFileSync(`/proc/${pid}/environ`, 'utf8').includes(DATA) && Number(pid) !== process.pid) process.kill(Number(pid), 'SIGKILL');
    } catch { /* not ours or gone */ }
  }
}

function report() {
  const pass = results.filter((r) => r.ok).length;
  const summary = { theme: THEME, passed: pass, failed: results.length - pass, total: results.length, when: new Date().toISOString(), results };
  fs.writeFileSync(path.join(OUT, `report-${THEME}.json`), JSON.stringify(summary, null, 2));
  const md = [`# Star Desk harness — ${THEME}`, '', `${pass}/${results.length} passed · ${summary.when}`, '', '| # | Scenario | Result | Time | Detail |', '|---|---|---|---|---|',
    ...results.map((r, i) => `| ${i + 1} | ${r.name} | ${r.ok ? '✅ pass' : '❌ fail'} | ${(r.ms / 1000).toFixed(1)} s | ${(r.error || '').replace(/\|/g, '\\|')} |`)].join('\n');
  fs.writeFileSync(path.join(OUT, `report-${THEME}.md`), md + '\n');
  console.log(`\n${pass}/${results.length} passed — report in ${OUT}`);
  fs.rmSync(TMP, { recursive: true, force: true });
  return summary.failed === 0;
}

// a hung scenario must not hang CI: report what ran and fail
const WATCHDOG_MS = Number(process.env.HARNESS_TIMEOUT_MS || 600000);
setTimeout(() => {
  results.push({ name: 'watchdog', ok: false, ms: WATCHDOG_MS, error: `harness did not finish in ${WATCHDOG_MS / 1000} s` });
  report();
  process.exit(1);
}, WATCHDOG_MS).unref();

main()
  .catch((e) => results.push({ name: 'harness', ok: false, ms: 0, error: String(e).slice(0, 300) }))
  .then(() => process.exit(report() ? 0 : 1));
