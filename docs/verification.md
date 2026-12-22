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

Automatic NVDEC decoding, detection and tracking have not been acceptance-tested on the target Windows NVIDIA server. Run the [Windows guide](../WINDOWS.md) and the included browser test there with known real footage.
