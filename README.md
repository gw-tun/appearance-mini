# Appearance Mini

Run a single-operator Appearance search and model evaluation locally. The [final specification](.craft/appearance-mini/specification.md) and [data model](.craft/appearance-mini/data-model.md) describe the workflow. This project includes its own Next.js browser app, FastAPI service, pgvector migrations and test fixture. No other source checkout is required.

## Run on a Windows NVIDIA server

Follow the [Windows setup guide](WINDOWS.md). Use the Windows setup, launcher and browser-test scripts for the full automatic detection and tracking workflow.

## Run the Mac demo

With Docker Desktop running, double-click [run-demo.command](run-demo.command), or run it from this project directory:

```sh
./run-demo.command
```

The launcher starts a dedicated loopback database, the API and the web app, then opens [Appearance Mini](http://127.0.0.1:3000/appearance-mini). It uses the installed Python and web dependencies. If setting up a fresh Mac, install `requirements.txt` and run `npm ci --prefix web` first. The first run of SigLIP 2 may need to download the pinned model.

1. Click **Load demo footage** and wait for the four crops to finish embedding.
2. Open **Indexed search**, click **Use sample query** and then **Search**.
3. Inspect the rabbit result. Click **Download crop for photo search**, choose **Match a photo**, upload the downloaded crop, then search again.
4. Inspect **Timeline** and **Vector map**. In **On-demand search**, click **Use sample interval and query** and start a search for daisies.

The demo uses four manually labeled source-resolution crops from the bundled 36-second Big Buck Bunny video. It runs the same real SigLIP 2 encoder, store, text and photo ranking, Timeline, map and playback code as the CUDA application. The sample uses two-second clips at one-second intervals. Demo mode only accepts the original bundled MP4, and its database schema and managed data are separate from CUDA mode. No automatic detection or tracking takes place in demo mode.

Press Ctrl+C in the launcher terminal to stop the app. The sample data remains available for the next run. The launcher uses database port 55439, API port 8098 and browser port 3000 by default. Run `./run-demo.command --web-port 3001` to choose a different browser port. Pass `--no-browser` for an automated run, or set `APPEARANCE_MINI_DSN` to use an existing dedicated pgvector database.

## Setup

Use Python 3.12, Node.js 22 and PostgreSQL with pgvector. For automatic ingestion, use an NVIDIA host with CUDA 13.2 compatible drivers and NVDEC. From the project root, in a POSIX shell, run

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-cuda.txt
npm ci --prefix web
```

For CPU model evaluation on a Mac, install `requirements.txt` in place of `requirements-cuda.txt`. Copy `config.yaml` to `config.local.yaml` and set `model.device` to `cpu` to start the API in query-only mode. The labeled fixture test below also runs on CPU without starting the API.

For automatic tracking, provide a trusted TorchScript detector at `models/detector.pt` and its class list at `models/detector.pt.labels.json`, or set `cv.model_path` in your configuration. To export a compatible detector with torchvision, run `python -m tools.export_detector --source torchvision:fasterrcnn_mobilenet_v3_large_fpn`. The first model run needs access to the pinned Hugging Face checkpoint or a populated local cache.

## Start

Use a dedicated pgvector database. To create one with Docker Compose, set a private password on first use and retain it for subsequent starts. This example generates a URL-safe value. Keep it outside version control.

```sh
export APPEARANCE_MINI_DB_PASSWORD="$(openssl rand -hex 24)"
docker compose up -d --wait db
export APPEARANCE_MINI_DSN="postgresql://postgres:${APPEARANCE_MINI_DB_PASSWORD}@127.0.0.1:55438/appearance_mini"
python -m tools.migrate
python -m src.main --config config.yaml --no-sources
```

Use `--config config.local.yaml` for local overrides. In another terminal from the project root, run `npm run dev --prefix web`. Open [Appearance Mini](http://127.0.0.1:3000/appearance-mini). The web app proxies to the API on 127.0.0.1 port 8098. Keep both services on loopback. Stop them with Ctrl+C and stop the optional database with `docker compose stop db`.

## Verify

```sh
python -m pytest -q tests/test_appearance_mini.py
npm test --prefix web
npm run build --prefix web
```

For database and SigLIP 2 integration tests, use a disposable pgvector database. Each test creates and drops its own schema. With the dedicated local test database configured above, run

```sh
export APPEARANCE_MINI_TEST_DSN="$APPEARANCE_MINI_DSN"
export APPEARANCE_MINI_MODEL_FOOTAGE="$PWD/tests/fixtures/big-buck-bunny.mp4"
python -m pytest -q tests/test_appearance_mini_database.py
```

The [demo video](tests/fixtures/big-buck-bunny.credits.txt) has known crop coordinates. This test supplies those crops to the real encoder, search, and playback pipeline. For automatic detection and ByteTrack, use the [browser test instructions](src/appearance_mini/README.md#verify-a-known-recording) with a labeled MP4 on CUDA. Install the browser runner with `python -m pip install -r tools/requirements-e2e.txt` and `python -m playwright install chromium`.

The workflow code was extracted from Semantic VA revision `1bfab2a`. The [verification results](docs/verification.md) summarize the model and browser tests and the remaining Windows GPU acceptance. The demo video now lives in `tests/fixtures/`.
