# Performance

Status: draft (OP-033). The tooling is in place; first measured CI numbers are still to be added.

## Targets

From the product requirements (section 6.2): scroll frame at most 16.7 ms p95 with under 1 % of frames over 50 ms; a server-cached thumbnail in 30 ms or less; upload to visible in 2 s or less for a 12 MP photo; ingest of at least 8 photos per second; client JS heap at most 300 MB (10k assets) and 500 MB (100k assets); video proxy at least 1x real time.

Heavy files matter as much: 60 to 100 MP DSLR JPEGs, 45 to 120 MB RAW, medium format RAW up to 400 MB, pixel-shift 180 to 400 MP, and 16-bit TIFF exports of 300 MB to 2 GB.

## Tools

- `scripts/synth_library.py`: deterministic generator. `plan`, `files OUT` (files on disk for real uploads), `seed` (direct DB rows, optional real tiny thumbnails), `thumb OUT`. Profiles: `smoke`, `ci`, `stress`.
- `scripts/perf_bench.py`: scenarios `pipeline` (upload throughput, upload-complete to thumbnail time per class, worker and decoder peak memory, bucket bytes read per RAW preview), `grid` (listing latency when `GET /api/assets` exists, thumbnail latency), `sweep` (upload concurrency settings).
- `perf/client`: Playwright tests for grid scrolling (first-paint thumbnails and bytes, requests, long tasks, heap) and upload hashing speed in Chromium.
- `scripts/perf_report.py`: Markdown summary and comparison against `perf/baseline.json`.

## Running locally

Needs Docker, libvips and ffmpeg on the host, and `uv` for the server environment.

    cd server
    uv sync --frozen
    uv run python ../scripts/perf_bench.py --profile smoke --scenarios pipeline,grid --out ../perf-results/server.json
    npm run build
    uv run python ../scripts/synth_library.py thumb ../perf-results/thumb.webp
    npx playwright test -c perf/client/playwright.config.ts
    python scripts/perf_report.py --server perf-results/server.json --client perf-results/client.json --profile smoke

Scenarios that need an endpoint that is not on main yet (the asset listing, OP-030) are skipped with a message.

## CI

`.github/workflows/perf.yml` runs nightly and on manual dispatch (profile `ci`), and a smoke subset on pull requests that touch media, uploads, jobs or `src/upload`. A run fails only when a metric is more than 50 % worse than `perf/baseline.json` and beyond a per-unit noise floor. GitHub runners are shared VMs: expect 20 to 40 % timing variance between runs; memory and byte counts vary far less. The baseline starts empty; run the workflow with `update_baseline` and commit the artifact. `workflow_dispatch` only works once the workflow is on the default branch.

## Local client measurements (Windows dev machine, loaded, not CI numbers)

The current 0.1.0 grid renders every card (no virtualization). With 3000 photos: 3000 images in the DOM, 30k DOM nodes, 64 thumbnails requested at first paint (769 kB), 149 long tasks during a fast scroll, frame p95 about 217 ms. Virtualizing the grid (OP-030) is the main client finding. Native `crypto.subtle` SHA-256 ran at about 96 MB/s on that machine; the worker hasher figure needs a quiet machine and is deferred to CI.

## Recommendations (provisional, pending CI numbers)

- Keep the client upload defaults (3 files, 2 parts each) until the sweep job shows otherwise.
- The 2 GiB scratch tmpfs is tight for a 2 GB TIFF decoded next to another heavy job; the `stress` profile checks this. Consider 4 GiB where RAM allows.
- Keep the 5 GiB worker memory limit until measured decoder peaks are in.
- Whether a WASM SHA-256 hasher is warranted depends on the CI MB/s for 1 GB files.

## Still to do

First CI numbers, baseline file, final recommendations.
