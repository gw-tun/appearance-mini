# Verification results

Appearance Mini uses the pinned SigLIP 2 NaFlex checkpoint `cc24074f717b612951c2dead130904ab9b65a81e` from `google/siglip2-so400m-patch16-naflex`.

## Local Mac demo

The real model ran on the four manually labeled crops in the bundled 36-second Big Buck Bunny clip. The standalone browser workflow passed ingestion of the known fixture, text search, reference-photo upload, Timeline, Vector map, on-demand search and playback.

| Query | Expected object | Rank | Similarity | Preview start (seconds) |
| --- | --- | ---: | ---: | ---: |
| Text, a large white rabbit | Rabbit | 1 | 0.14439556 | 10.0 |
| Photo, saved rabbit crop | Rabbit | 1 | 1.00004292 | 10.0 |
| On-demand, white daisy flowers | Daisies | 1 | 0.10225539 | 13.5 |

The small photo-score difference above 1 reflects the indexed half-precision inner-product calculation. The browser test verified actual playback progression for the previews.

## Regression and Windows preparation

- 29 core, database and portable helper tests passed. One optional duplicate model fixture was skipped during the Windows readiness run.
- Standalone browser acceptance passed with the labeled demo footage and the real encoder.
- Next.js production build, TypeScript, lint and proxy tests passed.
- The Windows package indexes listed binary distributions for the pinned versions of PyTorch, torchvision, PyNvVideoCodec, PyAV, NumPy and psycopg for 64-bit Windows and Python 3.12.
- The CUDA preflight correctly rejected the CPU-only Mac.

A user-reported run on Windows with an NVIDIA GeForce RTX 4090 confirmed PyTorch 2.14.0+cu132, PyNvVideoCodec 2.2.2 and the CUDA 12.8 NVDEC runtime. The exported torchvision detector completed a CUDA forward pass and the probe decoded 48 frames successfully. Windows subsequently returned `0xC0000409` during process shutdown. The launcher isolates that probe and handles the observed post-completion shutdown status while retaining failed-check handling.

Native PostgreSQL provisioning was verified against two disposable pgvector-enabled servers. The fresh server automatically received the dedicated database, limited application login, extension, schema and tables. A precreated empty database retained its original owner, and both instances reused their application login and preserved a recording on restart. The portable and database regression suite passed 40 tests, with two optional fixture-dependent cases skipped.

Supplied connection URLs were verified against a disposable local PostgreSQL instance using synthetic credentials. Both a direct privileged login and a limited login with administrator assistance created the requested hyphenated database, enabled pgvector, initialized the Mini tables and connected again without additional administrator setup.

The direct CLI migration was verified on a disposable database named `appearance-mini`. It created the database and applied five migration files, then reported zero pending migrations on the second run. The regression tests checked dry-run behavior, preserved old recordings, and rejected modified migration checksums. The direct `src.main --no-sources` startup served its initialized recording library on the Mac CPU check. The database and portable regression suite passed 46 tests, with four fixture-dependent cases skipped.

Full detection, tracking and real-footage browser acceptance remain pending on the target Windows server. Run the [Windows guide](../WINDOWS.md) and the included browser test there.
