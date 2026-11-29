import { build } from 'esbuild';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';

const directory = await mkdtemp(join(tmpdir(), 'podalign-cleanup-'));
try {
  const bundle = await build({
    stdin: { resolveDir: resolve('src'), loader: 'tsx', contents: `
import React from 'react';
import { createRoot } from 'react-dom/client';
import StagePanel from './components/StagePanel';
import { parseTime } from './time';
const stage = (params = {}) => ({ params, status: 'done', effective_status: 'done',
  artifacts_evicted: false, input_fingerprint: 'first', started_at: null, finished_at: 'first',
  progress: '', log_tail: [], report: {} });
const params = { highpass_hz: 80, nr_max_db: 12, gate_range_db: -12, target_lufs: -20,
  deess_intensity: 0.3, declick_enabled: true, mute_regions: {}, nr_default: { mode: 'auto', reduction_db: 3, track_noise: false }, nr_by_speaker: {} };
const project = { id: 'test', name: 'test', assets_ready: true,
  assets: { speaker_a: { status: 'ready' }, speaker_b: { status: 'ready' } },
  stage_order: ['sync', 'cleanup'], stages: { sync: { ...stage(), effective_status: 'approved' },
    cleanup: { ...stage(params), report: { tracks: { speaker_a: { nr_mode: 'auto', nr_db: 3,
      recommended_db: 3, confidence: 'high', noise_preview: 'speaker_a_noise' } }, warnings: [] } } } };
let submitted;
let rejectPlay = false;
let trackDuration = 20;
let rejectDetail = false;
const detailRequests = [];
const media = new WeakMap();
const state = element => { if (!media.has(element)) media.set(element, { time: 0, ready: false, playing: false }); return media.get(element); };
Object.defineProperty(HTMLMediaElement.prototype, 'paused', { get() { return !state(this).playing; } });
Object.defineProperty(HTMLMediaElement.prototype, 'duration', { get() { return 20; } });
Object.defineProperty(HTMLMediaElement.prototype, 'currentTime', {
  get() { return state(this).time; },
  set(value) { if (!state(this).ready) throw Error('seek before metadata'); state(this).time = value; }
});
HTMLMediaElement.prototype.load = function() { state(this).ready = false; state(this).time = 0; };
HTMLMediaElement.prototype.pause = function() { state(this).playing = false; };
HTMLMediaElement.prototype.play = function() {
  if (rejectPlay) return Promise.reject(Error('play failed'));
  state(this).playing = true; return Promise.resolve();
};
window.fetch = async (url, options) => {
  if (String(url).endsWith('/run')) submitted = JSON.parse(options.body);
  const query = new URL(String(url), 'http://localhost').searchParams;
  if (query.has('start_s')) {
    const start_s = Number(query.get('start_s')), end_s = Number(query.get('end_s'));
    detailRequests.push({ start_s, end_s });
    if (rejectDetail) return new Response('{}', { status: 500 });
    return new Response(JSON.stringify({ peaks: [.1,.8,.1,.5], duration: trackDuration, start_s, end_s }), { status: 200 });
  }
  return new Response(JSON.stringify({ peaks: [0.2, 0.4], duration: trackDuration }), { status: 200 });
};
const root = createRoot(document.getElementById('root'));
const render = () => root.render(<StagePanel project={structuredClone(project)} stage="cleanup" anyRunning={false} onAction={() => {}} />);
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const check = (condition, message) => { if (!condition) throw Error(message); };
const fields = () => [...document.querySelectorAll('.cleanup-speaker')];
const button = label => [...document.querySelectorAll('button')].find(b => b.textContent === label);
const select = (index, value) => { const input = fields()[index].querySelector('select'); input.value = value; input.dispatchEvent(new Event('change', { bubbles: true })); };
const amount = (index, value) => {
  const input = fields()[index].querySelector('input[type=number]');
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, String(value));
  input.dispatchEvent(new Event('input', { bubbles: true }));
};
const audio = () => document.querySelector('audio');
const ready = async () => { state(audio()).ready = true; audio().dispatchEvent(new Event('loadedmetadata')); await wait(20); };
(async () => {
  render(); await wait(100);
  check(fields().length === 2 && !document.querySelector('.cleanup-fields').textContent.includes('話者C'), 'absent speaker offered');
  check(fields().every(f => f.querySelector('select').value === 'auto'), 'new project must be automatic');
  select(1, 'manual'); await wait(20); amount(1, 5); await wait(20);
  const timer = setInterval(render, 1000); await wait(2200); clearInterval(timer);
  check(fields()[1].querySelector('input[type=number]').value === '5', 'polling overwrote edit');
  check(fields()[0].querySelector('select').value === 'auto', 'other speaker changed');
  check(button('承認して次へ').disabled, 'unapplied changes can be approved');
  button('再実行').click(); await wait(20);
  check(submitted.params.nr_by_speaker.speaker_b.reduction_db === 5, 'wrong submitted amount');
  check(!submitted.params.nr_by_speaker.speaker_a, 'unmodified speaker override was saved');
  await ready(); audio().currentTime = 7.25; await audio().play();
  button('A: 処理前').click(); await wait(20);
  check(audio().src.includes('/stages/sync/preview') && audio().currentTime === 0, 'original switch source or early seek');
  await ready(); check(audio().currentTime === 7.25 && !audio().paused, 'original switch lost position/play state');
  button('NRが除去した成分').click(); await wait(20); await ready();
  check(audio().src.includes('speaker_a_noise') && audio().currentTime === 7.25, 'removed preview lost position');
  rejectPlay = true; button('B: 処理後').click(); await wait(20); await ready();
  check(!!document.querySelector('[role=alert]'), 'play failure hidden'); rejectPlay = false;
  audio().dispatchEvent(new Event('error')); await wait(20);
  check(document.querySelector('[role=alert]').textContent.includes('読み込めません'), 'load failure hidden');
  project.stages.cleanup.params = submitted.params;
  project.stages.cleanup.finished_at = 'second'; project.stages.cleanup.input_fingerprint = 'second';
  project.stages.cleanup.report.tracks.speaker_a.noise_preview = null;
  render(); await wait(50);
  check(!button('NRが除去した成分'), 'obsolete removed preview offered');
  check(audio().src.includes('v=second') && !audio().src.includes('speaker_a_noise'), 'rerun did not refresh audio');
  const { nr_default, nr_by_speaker, ...oldParams } = params;
  project.stages.cleanup.params = oldParams;
  render(); await wait(50);
  check(fields().every(f => f.querySelector('select').value === 'manual'), 'legacy mode migrated silently');
  check(fields().every(f => f.querySelector('input[type=number]').value === '12'), 'legacy amount changed');
  select(1, 'off'); await wait(20); button('再実行').click(); await wait(20);
  check(submitted.params.nr_max_db === 12 && !submitted.params.nr_default, 'legacy default was rewritten');
  check(submitted.params.nr_by_speaker.speaker_b.mode === 'off' && !submitted.params.nr_by_speaker.speaker_a, 'legacy speaker independence broken');

  // Select a region by dragging, open the context menu, and save only this speaker's edit.
  const canvas = document.querySelector('.mute-wave');
  canvas.setPointerCapture = () => {};
  const rect = canvas.getBoundingClientRect();
  const pointer = (type, fraction) => canvas.dispatchEvent(new PointerEvent(type, {
    bubbles: true, button: 0, pointerId: 1, clientX: rect.left + rect.width * fraction, clientY: rect.top + 30,
  }));
  pointer('pointerdown', 0.1); pointer('pointermove', 0.3); pointer('pointerup', 0.3); await wait(20);
  canvas.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, clientX: rect.left + rect.width * 0.3, clientY: rect.top + 30 }));
  await wait(20);
  check(!!document.querySelector('[role=menuitem]'), 'right click did not offer mute menu');
  document.querySelector('[role=menuitem]').click(); await wait(20);
  check(document.querySelector('.mute-list').textContent.includes('00:02') && document.querySelector('.mute-list').textContent.includes('00:06'), 'mute range not shown');
  render(); await wait(20);
  button('再実行').click(); await wait(20);
  check(submitted.params.mute_regions.speaker_a[0].start_s === 2 && submitted.params.mute_regions.speaker_a[0].end_s === 6, 'mute edit lost during polling or wrong range');
  check(!submitted.params.mute_regions.speaker_b, 'other speaker received mute edit');
  document.querySelector('[aria-label="無音範囲1を削除"]').click(); await wait(20);
  button('再実行').click(); await wait(20);
  check(submitted.params.mute_regions.speaker_a.length === 0, 'mute deletion did not submit empty list');
  const speaker = document.querySelector('[aria-label="無音化する話者"]');
  speaker.value = 'speaker_b'; speaker.dispatchEvent(new Event('change', { bubbles: true })); await wait(20);
  check(!document.querySelector('.mute-list') && !document.querySelector('.selection-player'), 'speaker switch kept previous selection');
  const times = document.querySelectorAll('.cleanup-editor .trim-fields input');
  for (const [index, value] of [[0, '00:10'], [1, '00:12']]) {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(times[index], value);
    times[index].dispatchEvent(new Event('input', { bubbles: true })); await wait(20);
  }
  document.querySelector('.cleanup-editor .trim-fields button').click(); await wait(20);
  button('再実行').click(); await wait(20);
  check(submitted.params.mute_regions.speaker_b[0].start_s === 10 && submitted.params.mute_regions.speaker_b[0].end_s === 12, 'time fields did not save entered boundaries');


  // One-hour input: zoom a short selection, edit its handles, and keep absolute times.
  trackDuration = 3600;
  project.stages.sync.report.program_length_samples = 3600 * 48000;
  project.stages.sync.finished_at = 'long-audio';
  render(); await wait(50);
  const editTime = async (index, value) => {
    const input = document.querySelectorAll('.cleanup-editor .trim-fields input')[index];
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true })); await wait(20);
  };
  const selectionTimes = () => [...document.querySelectorAll('.cleanup-editor .trim-fields input')].map(i => parseTime(i.value));
  const checkTimes = (start, end, label) => {
    const times = selectionTimes();
    check(Math.abs(times[0] - start) < 1 / 48000 && Math.abs(times[1] - end) < 1 / 48000, label + ': ' + times);
  };
  await editTime(0, '30:00'); await editTime(1, '30:01.2');
  button('選択範囲を拡大').click(); await wait(250);
  check(document.querySelector('[aria-label="波形の表示範囲"]').textContent.includes('29:59.7'), 'zoom did not center selected range');
  check(detailRequests.some(r => Math.abs(r.start_s - 1799.7) < 1e-6 && Math.abs(r.end_s - 1801.5) < 1e-6), 'zoom did not request detailed source waveform');
  checkTimes(1800, 1801.2, 'zoom changed selection');
  pointer('pointerdown', 0.25); pointer('pointermove', 0.5); pointer('pointerup', 0.5); await wait(20);
  checkTimes(1800.15, 1800.6, 'zoomed selection did not use absolute timeline');
  pointer('pointerdown', 0.5); pointer('pointermove', 0.6); pointer('pointerup', 0.6); await wait(20);
  checkTimes(1800.15, 1800.78, 'zoomed right handle lost start or end');
  pointer('pointerdown', 0.25); pointer('pointermove', 0.2); pointer('pointerup', 0.2); await wait(20);
  checkTimes(1800.06, 1800.78, 'zoomed left handle lost end');
  document.querySelector('.cleanup-editor .trim-fields button').click(); await wait(20);
  button('再実行').click(); await wait(20);
  check(submitted.params.mute_regions.speaker_b.some(r => Math.abs(r.start_s - 1800.06) < 1e-6 && Math.abs(r.end_s - 1800.78) < 1e-6), 'zoomed mute submitted relative times');
  const position = document.querySelector('[aria-label="波形の表示位置"]');
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(position, '2400');
  position.dispatchEvent(new Event('input', { bubbles: true })); await wait(250);
  check(document.querySelector('[aria-label="波形の表示範囲"]').textContent.includes('40:00'), 'pan did not move viewport');
  checkTimes(1800.06, 1800.78, 'pan changed selection');
  const zoomView = document.querySelector('[aria-label="波形の表示範囲"]').textContent;
  render(); await wait(20);
  check(document.querySelector('[aria-label="波形の表示範囲"]').textContent === zoomView, 'polling reset viewport');
  button('全体表示').click(); await wait(20);
  check(!document.querySelector('[aria-label="波形の表示位置"]'), 'full view kept zoom navigation');
  checkTimes(1800.06, 1800.78, 'full view changed edit');
  button('選択範囲を拡大').click(); await wait(250);
  check(document.querySelector('[aria-label="波形の表示位置"]'), 'could not refocus edit after full view');
  rejectDetail = true;
  document.querySelector('[aria-label="表示範囲を後へ"]').click(); await wait(250);
  check(document.querySelector('.mute-waveform [role=status]').textContent.includes('読み込めません'), 'detail load failure was hidden');
  checkTimes(1800.06, 1800.78, 'detail failure changed selection');
  rejectDetail = false;
  const speakerSwitch = document.querySelector('[aria-label="無音化する話者"]');
  speakerSwitch.value = 'speaker_a'; speakerSwitch.dispatchEvent(new Event('change', { bubbles: true })); await wait(50);
  check(!document.querySelector('[aria-label="波形の表示位置"]'), 'speaker switch kept previous viewport');
  document.getElementById('result').textContent = 'PASS';
})().catch(error => { document.getElementById('result').textContent = 'FAIL: ' + error.message; });
` },
    bundle: true, write: false, format: 'iife', define: { 'process.env.NODE_ENV': '"production"' },
  });
  const html = join(directory, 'test.html');
  await writeFile(html, `<div id="root"></div><pre id="result">RUNNING</pre><script>${bundle.outputFiles[0].text}</script>`);
  const result = spawnSync(process.env.CHROME_BIN || 'google-chrome', [
    '--headless', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
    `--user-data-dir=${join(directory, 'profile')}`, '--dump-dom', '--virtual-time-budget=8000', `file://${html}`,
  ], { encoding: 'utf8', timeout: 30000, maxBuffer: 2 * 1024 * 1024 });
  if (!result.stdout?.includes('<pre id="result">PASS</pre>')) {
    throw Error(result.stdout?.match(/<pre id="result">(.*?)<\/pre>/)?.[1] || result.error?.message || result.stderr);
  }
  console.log('PASS: Cleanup settings, legacy compatibility, polling, revisions, and three-way audio comparison, right-click silence edits, and detailed zoom/pan/handles for hour-long audio.');
} finally {
  await rm(directory, { recursive: true, force: true });
}
