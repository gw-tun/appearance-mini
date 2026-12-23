# Appearance Mini

Appearance Mini is the local model-evaluation app defined in the [specification](../../.craft/appearance-mini/specification.md) and [data model](../../.craft/appearance-mini/data-model.md).

## Start the app

For the Mac sample, run `./run-demo.command` from the project root. The demo runs CPU SigLIP 2 on four labeled crops with the same search and evidence workflow. Read the [local demo instructions](../../README.md#run-the-mac-demo).

Use a CUDA host with the project's PyTorch/NVDEC runtime and the detector TorchScript model configured in `cv.model_path`. Provision a dedicated PostgreSQL database with pgvector, and set `APPEARANCE_MINI_DSN` in the backend process environment. The database role needs permission to create the `appearance_mini` schema. Install the vector extension first if the role cannot create extensions.

From the repository root, with the project environment active:

```sh
python -m tools.migrate
python -m src.main --config config.yaml --no-sources --data-dir /path/to/appearance-mini-data
```

In a second terminal:

```sh
cd web
npm run dev
```

Open `http://127.0.0.1:3000/appearance-mini`. The server-side web proxy uses `http://127.0.0.1:8098` by default. Set `APPEARANCE_MINI_API` in the web server environment when using a different loopback port. Both services are for a single local operator. Stop them with Ctrl+C.

1. In **Ingestion**, select one or more MP4 files. Set a camera, time zone and each file's recorded start to test on-demand search. Stage the files, then click **Start ingestion** to queue them. The worker processes one recording at a time in selection order.
2. In **Indexed search**, use the known object's description, then open the result and download its displayed crop. Use **Match a photo** to reupload it and compare the top result. Inspect Timeline, Vector map, and the recording preview.
3. In **On-demand search**, select the same camera and interval. The job reranks the compatible stored appearances against the new text. Stage further recordings to exercise a search that includes footage requiring analysis.

## Verify a known recording

Use an MP4 that the configured detector can recognize and whose target class and nonzero source time are known. Set `APPEARANCE_MINI_E2E_URL`, `APPEARANCE_MINI_E2E_MP4`, `APPEARANCE_MINI_E2E_DESCRIPTION`, `APPEARANCE_MINI_E2E_CLASS` and `APPEARANCE_MINI_E2E_AT` (seconds). The browser acceptance check uses a disposable Mini instance and creates a new recording for each run. Install the existing browser-test dependencies in [requirements-e2e.txt](../../tools/requirements-e2e.txt), including the Playwright Chromium runtime.

```sh
python -m pytest -s -q tests/e2e/test_appearance_mini.py
```

The API and database checks use `APPEARANCE_MINI_TEST_DSN` and create a temporary schema per test. The optional local SigLIP check uses the repo's 36-second, 320×180 demo clip at `tests/fixtures/big-buck-bunny.mp4` as `APPEARANCE_MINI_MODEL_FOOTAGE`. It supplies labeled crops from known frames, then runs the real encoder, database, ranking, and playback boundaries. The CUDA/browser check exercises capture and tracking as well.

```sh
python -m pytest -q tests/test_appearance_mini.py tests/test_appearance_mini_database.py
```
