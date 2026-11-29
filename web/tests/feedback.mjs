import { build } from 'esbuild';
import { mkdtemp, writeFile, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';

const directory = await mkdtemp(join(tmpdir(), 'podalign-feedback-'));
try {
  const bundle = await build({
    stdin: { resolveDir: resolve('src'), loader: 'tsx', contents: `
import React from 'react';
import { createRoot } from 'react-dom/client';
import Pipeline from './components/Pipeline';
const roles = ['speaker_a', 'speaker_b', 'reference', 'jingle', 'bgm'];
const assets = Object.fromEntries(roles.map(role => [role, {
  status: 'ready', bytes: 1000, received: 1000, orig_name: role + '-recording-with-a-long-original-filename.wav'
}]));
const started = Date.now() - 65000;
const stage = { params: {}, status: 'running', effective_status: 'running', started_at: new Date(started).toISOString(),
  finished_at: null, artifacts_evicted: false, progress: '音声を検証中', report: {}, log_tail: [] };
const project = { id: 'test', name: 'Feedback preview', assets_ready: true, assets,
  stage_order: ['ingest'], stages: { ingest: stage } };
window.fetch = async url => new Response(JSON.stringify(String(url).endsWith('/usage')
  ? { total_bytes: 1000, disk_free_bytes: 2000 }
  : String(url).includes('/peaks') ? { peaks: [.1,.3,.2], duration: 10 } : project), { status: 200 });
createRoot(document.getElementById('root')).render(<Pipeline projectId="test" onBack={() => {}} />);
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const check = (condition, message) => { if (!condition) throw Error(message); };
(async () => {
  await wait(100);
  const layout = document.querySelector('.layout');
  const rect = layout.getBoundingClientRect();
  const viewportWidth = document.documentElement.clientWidth;
  check(Math.abs(rect.left - (viewportWidth - rect.right)) < 2, 'layout is not centered');
  check(document.documentElement.scrollWidth <= viewportWidth, 'horizontal overflow');
  if (innerWidth > 1440) check(rect.width === 1440 && rect.left > 0, 'wide display must have balanced margins');
  if (innerWidth < 600) check(document.querySelector('.sidebar').getBoundingClientRect().top >= document.querySelector('.main').getBoundingClientRect().bottom, 'mobile sidebar must stack');
  for (const role of roles) check(document.querySelector('.main').textContent.includes(assets[role].orig_name), 'ready filename hidden: ' + role);
  const runtime = () => document.querySelector('.stage-runtime').textContent;
  check(runtime().includes('経過 01:05'), 'elapsed time missing');
  await wait(1100); check(!runtime().includes('01:05'), 'running clock froze');
  stage.status = 'done'; stage.effective_status = 'done'; stage.finished_at = new Date(started + 70000).toISOString();
  await wait(1100);
  check(runtime() === '処理時間 01:10', 'finished duration wrong');
  await wait(1100); check(runtime() === '処理時間 01:10', 'finished duration keeps ticking');
  document.getElementById('result').textContent = 'PASS';
})().catch(error => { document.getElementById('result').textContent = 'FAIL: ' + error.message; });
` },
    bundle: true, write: false, format: 'iife', define: { 'process.env.NODE_ENV': '"production"' },
  });
  const styles = await readFile(resolve('src/styles.css'), 'utf8');
  const html = join(directory, 'test.html');
  await writeFile(html, `<meta name="viewport" content="width=device-width, initial-scale=1"><style>${styles}</style><div id="root"></div><pre id="result">RUNNING</pre><script>${bundle.outputFiles[0].text}</script>`);
  for (const width of [390, 1920, 2560]) {
    const result = spawnSync(process.env.CHROME_BIN || 'google-chrome', [
      '--headless', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
      `--window-size=${width},1080`, `--user-data-dir=${join(directory, 'profile-' + width)}`,
      '--dump-dom', '--virtual-time-budget=4500', `file://${html}`,
    ], { encoding: 'utf8', timeout: 30000, maxBuffer: 2 * 1024 * 1024 });
    if (!result.stdout?.includes('<pre id="result">PASS</pre>')) {
      throw Error(width + 'px: ' + (result.stdout?.match(/<pre id="result">(.*?)<\/pre>/)?.[1] || result.error?.message || result.stderr));
    }
  }
  console.log('PASS: centered responsive layout, persistent filenames, running clock, and finished duration at 390/1920/2560px.');
} finally {
  await rm(directory, { recursive: true, force: true });
}
