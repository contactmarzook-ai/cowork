#!/usr/bin/env node
// Records the Star Desk product demo (SPEC §17):
//   demo/stardesk-demo.mp4  — 1920×1080, ~50 s, H.264
//   demo/stardesk-demo.gif  — 960 px wide, 12 fps (README)
//
//   cd frontend && npm run record-demo          (needs backend/.venv, Playwright + Chromium, FFmpeg)
//
// Everything is local and scripted: the real backend runs in dev mode (COWORK_DEV=1) against the
// fake llama-server (backend/tests/fake_llama_server.py) which replays the tool calls below, a
// simulated Classic Outlook (COWORK_DEMO_OUTLOOK=1), and a generated Finance_Demo workspace with two
// scanned invoices — OCR, Excel writing, approvals, previews and undo history are all real.
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const FRONTEND = path.join(ROOT, 'frontend');
const OUT = path.join(ROOT, 'demo');
const WORK = path.join(OUT, '.work');
const WIN = process.platform === 'win32';
const BACKEND_PORT = Number(process.env.DEMO_BACKEND_PORT || 8765);
const UI_PORT = Number(process.env.DEMO_UI_PORT || 4174);
const PROMPT =
  'Extract invoice totals from these scanned PDFs, update tracker.xlsx, and draft an Outlook email with the summary.';

const require = createRequire(path.join(FRONTEND, 'package.json'));
function loadPlaywright() {
  for (const req of [require, createRequire(import.meta.url)]) {
    try {
      return req('playwright');
    } catch {
      /* next */
    }
  }
  throw new Error('Playwright is not installed. Run: npm i -D playwright && npx playwright install chromium');
}

const log = (m) => console.log(`[demo] ${m}`);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function which(cmd) {
  const r = spawnSync(WIN ? 'where' : 'which', [cmd], { encoding: 'utf-8' });
  return r.status === 0 ? r.stdout.split(/\r?\n/)[0].trim() : null;
}

function python() {
  if (process.env.PYTHON) return process.env.PYTHON;
  const venv = WIN
    ? path.join(ROOT, 'backend', '.venv', 'Scripts', 'python.exe')
    : path.join(ROOT, 'backend', '.venv', 'bin', 'python');
  return fs.existsSync(venv) ? venv : WIN ? 'python' : 'python3';
}

async function waitFor(url, ms, headers = {}) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    try {
      const r = await fetch(url, { headers });
      if (r.ok) return r.json();
    } catch {
      /* not yet */
    }
    await sleep(300);
  }
  throw new Error(`timed out waiting for ${url}`);
}

const H = { 'X-Cowork-Token': 'dev-token', 'Content-Type': 'application/json' };
async function api(method, p, body) {
  const r = await fetch(`http://127.0.0.1:${BACKEND_PORT}${p}`, { method, headers: H, body: body ? JSON.stringify(body) : undefined });
  if (!r.ok) throw new Error(`${method} ${p} → ${r.status} ${await r.text()}`);
  return r.status === 204 ? null : r.json();
}

function serveDist(port) {
  const dist = path.join(FRONTEND, 'dist');
  const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png' };
  const srv = http.createServer((req, res) => {
    const u = decodeURIComponent((req.url || '/').split('?')[0]);
    let f = path.normalize(path.join(dist, u === '/' ? 'index.html' : u));
    if (!f.startsWith(dist) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) f = path.join(dist, 'index.html');
    res.writeHead(200, { 'Content-Type': types[path.extname(f)] || 'application/octet-stream' });
    fs.createReadStream(f).pipe(res);
  });
  return new Promise((resolve) => srv.listen(port, '127.0.0.1', () => resolve(srv)));
}

// ---------------------------------------------------------------------------
// the scripted "model": one step per completion request (see fake_llama_server.py)
// ---------------------------------------------------------------------------
function modelScript(ws) {
  const p = (f) => path.join(ws, f);
  const rows = [
    ['Initech Software', 'IN-0990', '2026-11-18', 23400, 'Paid'],
    ['Umbrella Facilities', 'UF-311', '2026-11-25', 61875, 'Paid'],
    ['Stark Electricals', 'SE-2207', '2026-11-29', 15990, 'Pending'],
    ['ACME Supplies Pvt Ltd', 'INV-1042', '2026-12-02', 48250, 'New'],
    ['Globex Logistics', 'GX-7781', '2026-12-04', 112600, 'New'],
  ];
  return [
    {
      delay: 2.0,
      tools: [
        { tool: 'pdf_extract_text', args: { path: p('invoice_acme_INV-1042.pdf') } },
        { tool: 'pdf_extract_text', args: { path: p('invoice_globex_GX-7781.pdf') } },
      ],
    },
    { delay: 2.4, tool: 'excel_inspect', args: { path: p('tracker.xlsx') } },
    {
      delay: 2.2,
      tool: 'excel_write_table',
      args: {
        path: p('tracker.xlsx'),
        sheet: 'Invoices',
        if_exists: 'replace_sheet',
        columns: ['Vendor', 'Invoice No', 'Date', 'Amount', 'Status'],
        rows,
        number_formats: { Amount: '#,##0.00' },
      },
    },
    {
      delay: 2.0,
      tool: 'outlook_create_draft',
      args: {
        to: ['finance.lead@example.com'],
        subject: 'Invoices received — ACME & Globex (₹1,60,850)',
        body:
          'Hi,\n\nTwo new invoices are in and the tracker is updated:\n' +
          '• ACME Supplies Pvt Ltd — INV-1042 — 48,250.00\n' +
          '• Globex Logistics — GX-7781 — 112,600.00\n\n' +
          'Total new: 160,850.00. Both are marked "New" in tracker.xlsx (attached).\n\nThanks',
        attachments: [p('tracker.xlsx')],
      },
    },
    {
      delay: 0.8,
      text:
        'Done! I read both scanned invoices (ACME **48,250.00**, Globex **112,600.00**), added them to the Invoices sheet ' +
        'in tracker.xlsx, and saved an unsent Outlook draft to finance.lead@example.com with the summary and the tracker ' +
        'attached. Everything is in Undo History if you want to roll it back.',
    },
  ];
}

// ---------------------------------------------------------------------------
// on-screen cursor (Playwright's video has none)
// ---------------------------------------------------------------------------
const CURSOR = `
(() => {
  const add = () => {
    if (document.getElementById('__demo_cursor')) return;
    const c = document.createElement('div');
    c.id = '__demo_cursor';
    c.style.cssText = 'position:fixed;left:0;top:0;width:22px;height:22px;margin:-4px 0 0 -4px;z-index:2147483647;' +
      'pointer-events:none;transition:transform 60ms linear;';
    c.innerHTML = '<svg width="22" height="22" viewBox="0 0 22 22"><path d="M3 2 L3 18 L7.5 13.8 L10.6 20.4 L13.2 19.2 L10.2 12.8 L16.4 12.6 Z" fill="#111" stroke="#fff" stroke-width="1.4"/></svg>';
    const ring = document.createElement('div');
    ring.style.cssText = 'position:fixed;width:34px;height:34px;margin:-17px 0 0 -17px;border-radius:50%;z-index:2147483646;' +
      'pointer-events:none;border:3px solid rgba(79,70,229,.75);opacity:0;transform:scale(.4);transition:all .35s ease-out;';
    document.body.append(c, ring);
    addEventListener('mousemove', (e) => { c.style.transform = 'translate(' + e.clientX + 'px,' + e.clientY + 'px)'; }, true);
    addEventListener('mousedown', (e) => {
      ring.style.left = e.clientX + 'px'; ring.style.top = e.clientY + 'px';
      ring.style.transition = 'none'; ring.style.opacity = '1'; ring.style.transform = 'scale(.4)';
      requestAnimationFrame(() => { ring.style.transition = 'all .45s ease-out'; ring.style.opacity = '0'; ring.style.transform = 'scale(1.6)'; });
    }, true);
  };
  if (document.readyState === 'loading') addEventListener('DOMContentLoaded', add); else add();
})();`;

async function main() {
  const ffmpeg = process.env.FFMPEG || which('ffmpeg');
  if (!ffmpeg) throw new Error('FFmpeg not found on PATH (set FFMPEG=...)');
  const py = python();

  fs.rmSync(WORK, { recursive: true, force: true });
  fs.mkdirSync(WORK, { recursive: true });

  // 1. workspace + data folder + a placeholder model file (the fake server ignores it)
  const fx = spawnSync(py, [path.join(ROOT, 'scripts', 'demo_fixtures.py'), WORK], { encoding: 'utf-8' });
  if (fx.status !== 0) throw new Error(`fixtures failed: ${fx.stderr}`);
  const ws = JSON.parse(fx.stdout.trim().split('\n').pop()).workspace;
  const data = path.join(WORK, 'data');
  fs.mkdirSync(path.join(data, 'models'), { recursive: true });
  fs.writeFileSync(path.join(data, 'models', 'demo-assistant-q4.gguf'), Buffer.concat([Buffer.from('GGUF'), Buffer.alloc(4096)]));
  const bin = path.join(WORK, 'bin');
  fs.mkdirSync(bin);
  const fake = path.join(ROOT, 'backend', 'tests', 'fake_llama_server.py');
  const llama = path.join(bin, WIN ? 'llama-server.cmd' : 'llama-server');
  fs.writeFileSync(llama, WIN ? `@"${py}" "${fake}" %*\r\n` : `#!/bin/sh\nexec "${py}" "${fake}" "$@"\n`);
  if (!WIN) fs.chmodSync(llama, 0o755);
  const scriptFile = path.join(WORK, 'model-script.json');
  fs.writeFileSync(scriptFile, JSON.stringify(modelScript(ws), null, 2));

  // 2. backend (dev mode, scripted model, simulated Outlook)
  const backendLog = fs.openSync(path.join(WORK, 'backend.log'), 'w');
  const backend = spawn(py, [path.join(ROOT, 'backend', 'main.py'), '--port', String(BACKEND_PORT)], {
    cwd: path.join(ROOT, 'backend'),
    env: {
      ...process.env,
      COWORK_DEV: '1',
      COWORK_DATA_DIR: data,
      COWORK_LLAMA_BIN: llama,
      COWORK_RESOURCES_DIR: path.join(WORK, 'resources'),
      COWORK_DEMO_OUTLOOK: '1',
      FAKE_LLAMA_SCRIPT: scriptFile,
      FAKE_LLAMA_WORD_DELAY: '0.05',
      PYTHONUNBUFFERED: '1',
    },
    stdio: ['ignore', backendLog, backendLog],
  });
  let ui;
  let browser;
  try {
    await waitFor(`http://127.0.0.1:${BACKEND_PORT}/health`, 60_000);
    await api('POST', '/api/onboarding/complete', { workspaces: [ws], outlook: 'connected' });
    await api('PATCH', '/api/settings', { hitl: { tier2_requires_approval: false } });
    const deadline = Date.now() + 60_000;
    for (;;) {
      const h = await waitFor(`http://127.0.0.1:${BACKEND_PORT}/health`, 5_000);
      if (['ready', 'mock'].includes(h.llm.state)) break;
      if (Date.now() > deadline) throw new Error(`model not ready: ${JSON.stringify(h.llm)}`);
      if (h.llm.state === 'stopped' || h.llm.state === 'error') await api('POST', '/api/models/activate', { file: 'demo-assistant-q4.gguf' }).catch(() => null);
      await sleep(500);
    }
    log('backend ready');

    // 3. UI build + static server
    if (!fs.existsSync(path.join(FRONTEND, 'dist', 'index.html')) || process.argv.includes('--build')) {
      log('building the UI…');
      const b = spawnSync(WIN ? 'npx.cmd' : 'npx', ['vite', 'build'], { cwd: FRONTEND, stdio: 'inherit', shell: WIN });
      if (b.status !== 0) throw new Error('vite build failed');
    }
    ui = await serveDist(UI_PORT);

    // 4. record
    const { chromium } = loadPlaywright();
    browser = await chromium.launch();
    const videoDir = path.join(WORK, 'video');
    const ctx = await browser.newContext({
      // recorded at 1536×864 and scaled ×1.25 to 1920×1080 by FFmpeg: text stays readable in the 1080p video
      viewport: { width: 1536, height: 864 },
      deviceScaleFactor: 1,
      recordVideo: { dir: videoDir, size: { width: 1536, height: 864 } },
    });
    await ctx.addInitScript(CURSOR);
    const t0 = Date.now();
    const page = await ctx.newPage();
    const errors = [];
    page.on('pageerror', (e) => errors.push(String(e)));
    await page.goto(`http://127.0.0.1:${UI_PORT}/`);
    const box = page.locator('textarea').first();
    await box.waitFor({ timeout: 30_000 });
    await page.mouse.move(768, 432);
    // open the workspace in the file tree so the invoices are visible
    try {
      await page.getByText('Finance_Demo', { exact: false }).first().click({ timeout: 3000 });
    } catch {
      /* tree already open */
    }
    await sleep(1200);
    const trimStart = (Date.now() - t0) / 1000;
    log(`recording starts at ${trimStart.toFixed(1)} s`);

    const glide = async (loc, click = true) => {
      const b = await loc.boundingBox();
      if (!b) return;
      await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2, { steps: 28 });
      await sleep(250);
      if (click) await page.mouse.click(b.x + b.width / 2, b.y + b.height / 2);
    };

    await sleep(1500);
    await glide(box);
    await sleep(400);
    await page.keyboard.type(PROMPT, { delay: 55 }); // human typing speed
    await sleep(900);
    await page.keyboard.press('Enter');

    // live plan + OCR / Excel badges turning green, Excel preview on the right
    await page.getByText(/Look at|Inspect|tracker\.xlsx/i).first().waitFor({ timeout: 60_000 }).catch(() => null);
    const modal = page.getByRole('button', { name: /^approve/i });
    await modal.waitFor({ timeout: 90_000 });
    log('Tier 3 approval shown');
    await sleep(3000); // hold on the approval modal
    await glide(modal);
    await page.getByText(/Done! I read both/).waitFor({ timeout: 90_000 });
    await sleep(2500);
    // the unsent Outlook draft
    const draft = page.getByRole('button', { name: /^preview/i }).last();
    if (await draft.count()) {
      await glide(draft);
      await sleep(3500);
    }
    // the draft email preview, then the Excel preview of the updated tracker
    const out = page.getByRole('button', { name: /tracker\.xlsx/ }).last();
    if (await out.count()) {
      await glide(out);
      await sleep(2500);
    }
    // Undo History
    const hist = page.getByRole('button', { name: /history/i }).first();
    await glide(hist);
    await sleep(4000);
    const undo = page.getByRole('button', { name: /undo/i }).first();
    if (await undo.count()) await glide(undo, false);
    await sleep(2500);
    const total = (Date.now() - t0) / 1000;
    await ctx.close();
    const webm = fs.readdirSync(videoDir).find((f) => f.endsWith('.webm'));
    if (!webm) throw new Error('no video recorded');
    if (errors.length) log(`page errors: ${errors.join(' | ')}`);

    // 5. encode
    fs.mkdirSync(OUT, { recursive: true });
    const src = path.join(videoDir, webm);
    const mp4 = path.join(OUT, 'stardesk-demo.mp4');
    const gif = path.join(OUT, 'stardesk-demo.gif');
    const ss = trimStart.toFixed(2);
    const run = (args) => {
      const r = spawnSync(ffmpeg, ['-y', '-loglevel', 'error', ...args], { stdio: 'inherit' });
      if (r.status !== 0) throw new Error(`ffmpeg failed: ${args.join(' ')}`);
    };
    run(['-ss', ss, '-i', src, '-vf', 'scale=1920:1080:flags=lanczos,fps=30', '-c:v', 'libx264', '-preset', 'slow',
      '-crf', '22', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', '-an', mp4]);
    run(['-ss', ss, '-i', src, '-vf',
      'fps=12,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle',
      '-loop', '0', gif]);
    const mb = (f) => (fs.statSync(f).size / 1024 / 1024).toFixed(1);
    log(`video ${(total - trimStart).toFixed(1)} s → ${path.relative(ROOT, mp4)} (${mb(mp4)} MB), ${path.relative(ROOT, gif)} (${mb(gif)} MB)`);
  } finally {
    await browser?.close().catch(() => null);
    ui?.close();
    try {
      await api('POST', '/api/system/shutdown');
    } catch {
      /* already down */
    }
    await sleep(800);
    if (backend.exitCode === null) backend.kill();
  }
}

main().catch((e) => {
  console.error(`[demo] FAILED: ${e.message}`);
  console.error(`[demo] backend log: ${path.join(WORK, 'backend.log')}`);
  process.exit(1);
});
