# podalign

[![CI](https://github.com/Neru-Neru/podalign/actions/workflows/ci.yml/badge.svg)](https://github.com/Neru-Neru/podalign/actions/workflows/ci.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)

**Turns separately recorded podcast tracks into a publish-ready episode, automatically.**
Runs on your own computer (or home server); you operate it from your browser.

[日本語版 README はこちら / Japanese README](README.ja.md)

> **Status: early release.** Verified extensively against synthetic test material;
> validation on real-world recordings is in progress. Expect rough edges and
> please report what breaks.

## What it does

When you record remotely (talking over a video call while everyone records
locally), you run into two problems once you stack the tracks:

- Each recording starts at a different moment
- Worse, every device's internal clock runs at a slightly different speed, so
  **the tracks drift apart over time** — up to about 0.2 seconds per hour

Lining up the beginnings by hand fixes the first problem but not the second.

podalign uses the call recording as a reference to automatically measure
**both the start offset and the drift rate** of each local track, corrects
them, and then double-checks that the remaining error is within a
thousandth of a second — warning you on screen if it isn't.

After Sync, a manual Trim stage shows speaker A/B/C and the reference track
on one shared timeline. Drag the selection or its left/right handles to cut
the same range from all three or four tracks. Before running Trim, listen to the
reference or individual speakers and preview the selected range.
Automatic silence detection and gap
shortening are intentionally not part of this stage.

After that, it handles the standard podcast finishing steps for you:

- Removing noise and electrical hum
- Evening out everyone's voice level
- Mixing in your music and jingle (the music automatically ducks under speech)
- Bringing the episode to standard podcast loudness (-16 LUFS)

At every step you **listen to before/after from the same position in your
browser and approve it before moving on** — nothing changes your audio behind
your back. At the end you export finished WAV / MP3 / AAC files.

## What you need

Five or six audio files:

| File | Description |
|---|---|
| 2–3 speaker recordings | Each host's local recording (minimum 2, maximum 3 hosts) |
| 1 call recording | The Zoom/call-side recording. **Used only to measure the drift — it never ends up in the final mix** |
| 1 jingle | A short sound for your opening, etc. |
| 1 music track | Background music that will be looped |

## Getting started

### With Docker (recommended)

With [Docker](https://docs.docker.com/get-docker/) (including Docker Compose) and `make`, run one command from the repository root to build and start the app:

```bash
make start
```

Open http://localhost:8000 in your browser and you're set.
Everything needed (including a special build of ffmpeg) is bundled — no other
setup required.
Stop with `Ctrl+C`. Audio and projects are saved in `data/` and survive restarts.

Running just `make` also starts the app. `make stop` stops the app and removes its containers.
To also delete all audio, projects, and exported files, run the command below.
**Deletion cannot be undone. Download any exports you need first.**

```bash
make clean-data
```

### Without Docker

You'll need:

- **ffmpeg** (a build with librubberband enabled — the ones from Ubuntu's
  `apt install ffmpeg` or Homebrew on Mac work as-is)
- **Python 3.10+** with [`uv`](https://docs.astral.sh/uv/)
- **Node 22** (only used once, to build the web UI)

```bash
# First time only: install dependencies and build the UI
uv sync
cd web && npm install && npm run build && cd ..

# Run
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open http://localhost:8000 in your browser.
If your ffmpeg is missing the required feature, podalign stops at startup with
a clear error message, so you'll know right away.

## ⚠️ Keep it on a network only you can reach

podalign has **no login**. Use it on your own machine, your home LAN, or
inside a VPN such as Tailscale. **Do not expose it directly to the internet.**
Anyone who can reach the address can upload audio, run jobs, and delete
projects.

## FAQ

**Q. Will the working files fill up my disk?**
Intermediate files take roughly 3.5 GB per episode. You can delete them from
the UI, and anything deleted is regenerated automatically if it's needed
again — so it's always safe to clean up.

**Q. Can I redo a step I already approved?**
Yes. When you change a setting, only the steps affected by it are redone;
everything else stays as-is.
Old generated files for the rerun stage are removed before processing; partial
outputs are also removed on failure. This cleanup preserves source recordings,
other stages, and completed Export files.

**Q. Can I change how long the BGM continues after the speakers finish?**
Set the BGM tail duration in Mix: 0 seconds ends with the speakers; 3 seconds
keeps music for three more seconds. The start stays unchanged, with a fade-out
over the final three seconds (or the whole BGM if shorter).
New projects default to 3 seconds. Existing projects keep their previous timing
until you set this field. Rerun and approve Mix, then rerun Master and Export.

**Q. Does it work for 2-host or 4-host shows?**
Two- and three-host episodes are supported. Upload at least two of speaker A/B/C; the third recording can be omitted. Four or more hosts are not supported.

**Q. What if noise reduction changes a speaker's voice?**

Cleanup has per-speaker **Auto / Manual / Off** settings. New projects default to Auto,
which applies 0, 3, or 6 dB based on speech and background-noise levels. Insufficient
speech/noise samples, variable noise, or poor separation result in 0 dB with an explanation.
This is a conservative recommendation, not a guarantee of optimal sound.

Manual accepts 0 or 0.1–12 dB. Off and manual 0 dB bypass NR while keeping the other
Cleanup filters. Compare the original, processed audio, and **NR-removed signal** at the
same position. If clear speech appears in the removed signal, reduce NR or turn it off.
The advanced noise-tracking switch controls tracking during processing, independently
of automatic strength selection. Rerun and listen before approving changed settings.

Existing projects retain their previous shared manual settings; changing one speaker
does not change the others. Silero VAD and its ONNX model are bundled: recordings stay
local and no model download is needed at runtime. FFmpeg builds without the optional
gain-smoothing parameter skip it and display a warning.

All NR modes share float intermediates, latency/tail compensation, degradation retries, gain caps, and a final true-peak check. Advanced common/per-track NR modes take precedence over the speaker Auto/Manual/Off controls; select the inherited setting to use those speaker controls. The removed-signal preview is the difference between the aligned pre-NR and actual accepted NR output, before downstream filters and gain.

## For the curious: how it works

<details>
<summary>The sync algorithm (technical)</summary>

1. **Coarse search** — cross-correlate 50 Hz RMS envelopes → ±20 ms accuracy
2. **Piecewise refinement** — split the recording into ~10 windows, correlate
   8 kHz waveforms with GCC-PHAT (tapered, parabolic interpolation) →
   a sub-sample-accurate "time vs. lag" series
3. **Robust fit** — drop windows where the speaker is silent (RMS +
   correlation confidence), Theil–Sen initial estimate + weighted least
   squares → intercept = offset, slope = drift rate
4. **Correction** — sample-accurate `atrim`/`adelay` for the offset;
   `rubberband=tempo=(1+s)` for drift when |s| ≥ 5 ppm
   (`atempo` is a no-op at ppm scale — measured, not assumed)
5. **Verification** — re-correlate after correction; assert residual ≤ ±1 ms

</details>

<details>
<summary>What each stage does (technical)</summary>

All audio processing is done by ffmpeg subprocesses; Python (numpy) only
analyzes and picks parameters. Each stage is a deterministic pure function of
its upstream artifacts + parameters.

| Stage | What it does |
|---|---|
| 0 Ingest | ffprobe validation → unify to 48 kHz / FLAC 24-bit → clipping / DC / silence QC |
| 1 Sync | offset + clock-drift estimation and correction |
| 2 Trim | manually select one shared range from three or four waveforms and trim at 48 kHz sample boundaries |
| 3 Cleanup | high-pass 80 Hz → auto hum notch (50/60 Hz detection) → declick/declip → per-speaker `afftdn` NR (Auto 0/3/6 dB, Manual ≤12 dB, or Off) → de-esser → gentle gate → linear gain to -20 LUFS |
| 4 Dynamics | two-stage compression (glue 2.5:1 → peak 6:1) + subtle EQ |
| 5 Mix | place the jingle, voice bus, and looped/ducked BGM on an absolute timeline → `amix` (by default: jingle at 0, voice at jingle end, BGM 10 seconds later with a 2-second fade-in) |
| 6 Master | two-pass linear `loudnorm` to -16 LUFS / -1.5 dBTP → safety limiter -1.0 dB |
| 7 Export | WAV 24-bit / MP3 192k CBR / AAC 128k + QC report |

</details>

Full design notes, including the measurements behind each decision (currently
in Japanese):

- [docs/design.md](docs/design.md) — full design, including the "atempo
  doesn't work at ppm scale" measurements and the GCC-PHAT pitfalls
- [docs/design-review.md](docs/design-review.md) — pre-implementation design
  review record

Developer notes:

```bash
uv run pytest -q                                      # all tests, incl. E2E (~2 min)
uv run pytest -q --ignore=tests/test_pipeline_e2e.py  # fast tests only
cd web && npm run test:trim && npm run test:cleanup && cd ..  # browser tests; requires Chrome

# frontend development with hot reload
uv run uvicorn app.main:app --reload          # backend on :8000
cd web && npm run dev                          # UI on :5173 (/api proxied to 8000)
```

## License

**AGPL-3.0** (see [LICENSE](LICENSE)).
**Using podalign for yourself or your own show carries no practical
obligations.** The AGPL's source-sharing requirement only applies if you offer
podalign as a network service to others.

The Docker image additionally bundles **ffmpeg with librubberband (GPL)**;
see [NOTICE](NOTICE) for the required attribution and source availability.

Cleanup gain safety and reproducible A/B checks: [docs/audio-safety.md](docs/audio-safety.md).

### Feedback updates (2026-10-24)

The workspace is centered and responsive. Stage headers show elapsed/finished processing time, and original filenames remain visible after upload. Trim accepts mm:ss (including fractional seconds); select a range and press Play to listen on a zero-based timeline for that selection.

Cleanup now offers optional declicking even without clipping. It defaults on for new projects; existing settings are preserved. Drag a range in the Cleanup waveform and right-click **無音にする** to silence it for that speaker, or use the time fields and button. Delete unwanted ranges from the list. Preview uses the upstream audio; rerun Cleanup to apply edits and compare the processed result, then rerun affected downstream stages. Edits use the post-Trim timeline (post-Sync for legacy projects) and preserve duration at 48 kHz sample boundaries.

For long recordings, roughly select the noisy section and click **選択範囲を拡大** (zoom to selection). Zoom in/out or return to the full recording, navigate with the position slider or start-time field, and drag either selection handle to fine-tune the boundaries. Zoomed windows load finer waveform peaks from that interval, including after intermediate FLAC files have been evicted.

The transient filter uses FFmpeg [adeclick](https://ffmpeg.org/ffmpeg-filters.html#adeclick). Sustained rustling or noise overlapping speech may remain; adjust per-speaker NR and listen for voice changes. New projects default to a Mix pan width of 0; existing values are preserved.

Run `cd web && npm run test:feedback` for layout, filenames, and processing-time regressions.
