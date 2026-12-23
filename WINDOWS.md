# Run Appearance Mini on Windows with NVIDIA GPU

These steps run the full Appearance workflow with automatic NVDEC capture, TorchScript object detection, ByteTrack, real SigLIP 2 embeddings and browser search.

## Prepare the server

Use a 64-bit Windows installation with Python 3.12, Node.js 22 (with npm), an NVIDIA GPU with a driver compatible with the pinned PyTorch CUDA wheels, and a video decoding-capable NVIDIA GPU. Run `nvidia-smi` on the server to make sure the GPU is visible.

The pinned Windows NVDEC loader also uses `cudart64_12.dll` from a CUDA 12 runtime. It searches installed CUDA toolkit paths automatically. If the runtime is at a custom location, set `APPEARANCE_MINI_CUDA12_BIN` to the directory containing that DLL.

The database must be PostgreSQL with the pgvector server extension installed. The launcher can create a dedicated database and application login on an existing local PostgreSQL server, or provision a database through Docker. The project requires no access to the original Semantic VA checkout or its database.

Extract the source bundle on your Windows server. For example, through a Remote Desktop session, open a PowerShell terminal in the extracted `appearance-mini` folder.

## Install dependencies

Run:

```powershell
.\setup-windows.cmd
```

This installs the pinned CUDA Python environment, web dependencies and Chromium browser-test runner. It may download packages from PyPI, the PyTorch wheel index, npm and the browser distribution site. The first SigLIP 2 inference also needs access to the pinned checkpoint on Hugging Face, unless it is already cached.

Copy the trusted Appearance detector used by Semantic VA to `models\detector.pt`, together with `models\detector.pt.labels.json`. An existing detector can also be configured in `cv.model_path` in a local YAML config. Use forward slashes in YAML for absolute Windows paths.

If the original detector is unavailable, you can export the default pretrained torchvision detector:

```powershell
.\setup-windows.cmd --export-detector
```

This uses a different detector artifact if the original Appearance detector was a different model. The rest of the Appearance workflow and SigLIP 2 checkpoint stay the same. The default detector classes are person, car, truck, bus, motorcycle and bicycle.

## Start the full CUDA application

When PostgreSQL is already installed and running on the Windows server, run:

```powershell
.\run-windows.cmd
```

The launcher detects the local PostgreSQL listener on port 5432 by default and asks for an existing PostgreSQL administrator on first setup. It creates the dedicated `appearance_mini` database, a limited application login, the pgvector extension, and the application schema and tables. Only the generated application login credentials are stored under `data/local-postgres.json`, which is ignored by Git. The administrator password is not saved. Subsequent runs reuse the saved application login.

If your local PostgreSQL uses a different port, or you want to choose the native database even when `APPEARANCE_MINI_DSN` is set:

```powershell
.\run-windows.cmd --database local --postgres-port 5433
```

The PostgreSQL server itself must already have the pgvector extension files installed, including support for the `halfvec` type. The launcher enables the extension in the dedicated database; it does not install PostgreSQL binaries or system extensions.

If a local PostgreSQL listener is unavailable and Docker is already configured with a Linux container engine, the launcher can create a dedicated pgvector database on loopback port 55438. Choose Docker explicitly with `--database docker` if needed.

If you have an existing PostgreSQL connection URL for a specific database, run:

```powershell
.\run-windows.cmd --database url
```

Paste that URL into the masked prompt. The launcher keeps the exact database name and role, including names with hyphens. When the URL points to a local server, it creates the named database if needed, enables pgvector and initializes the tables. If the supplied login lacks setup privileges, the command reports the exact PostgreSQL permission error without requesting another login. To opt into administrator-assisted setup, add `--postgres-user postgres`. Neither the supplied URL nor the administrator password is written to the project.

You can also provide a connection string privately in the same PowerShell session:

```powershell
$databaseConnection = Read-Host "Appearance Mini database connection string" -AsSecureString
$env:APPEARANCE_MINI_DSN = [System.Net.NetworkCredential]::new('', $databaseConnection).Password
```

Use the explicit connection string for an already initialized database or for a database on another server. The launcher does not install or change Windows virtualization features.

Then run:

```powershell
.\run-windows.cmd
```

The launcher checks CUDA, NVDEC and a real detector forward pass, builds the web app, starts both services and opens the [browser app](http://127.0.0.1:3000/appearance-mini) **on the Windows server**.

If Windows reports exit status 3221226505 (`0xC0000409`) after the explicit CUDA preflight success message, the launcher may report a native shutdown warning. This exception is limited to the isolated completed probe. A failed or incomplete check still stops startup.

Use the browser inside your Remote Desktop session. The API and browser app bind to the server's loopback address. They need no publicly exposed port.

For a custom config or alternate local browser port:

```powershell
.\run-windows.cmd --config config.server.yaml --web-port 3001
```

For an additional model check before starting, run:

```powershell
.\.venv\Scripts\python.exe -m tools.check_cuda --model
```

It checks both SigLIP 2 embedding towers on CUDA, independent of any ranking claims.

## Direct migration and API commands

If you prefer the same terminal workflow as Semantic VA, enter your dedicated Appearance Mini PostgreSQL URL privately once in PowerShell:

```powershell
$connection = Read-Host "Appearance Mini PostgreSQL URL" -AsSecureString
$dsn = [System.Net.NetworkCredential]::new('', $connection).Password

.\.venv\Scripts\python.exe -m tools.migrate --dsn $dsn
.\.venv\Scripts\python.exe -m src.main --config config.yaml --no-sources --dsn $dsn
```

Use the URL for the dedicated Mini database (for example, the database named `appearance-mini`). The migration command provisions the named local database if needed, enables pgvector, creates the Mini schema and records applied migrations and their checksums. Repeating the command applies only pending SQL files. Use `--dry-run` to inspect pending migrations on an existing database.

The supplied connection string is the only login used by default. If PostgreSQL reports permission denied to create the `vector` extension, a PostgreSQL administrator must enable it once in the dedicated Mini database:

```sql
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
```

Then repeat the exact same migration command with your existing URL. Alternatively, explicitly opt into the administrator-assisted setup by adding `--postgres-user postgres` to the migration command.

The API starts on port 8098, with recordings and crops managed under `data` by default. Mini does not start live sources automatically. Launch the browser interface in a second PowerShell window from the same project directory:

```powershell
npm run dev --prefix web
```

Open [Appearance Mini](http://127.0.0.1:3000/appearance-mini) in your Windows server's browser. Alternatively, use `run-windows.cmd` to start both services.

## Test your own recording

1. Open **Ingestion** and select one or more MP4 files with visible objects supported by the configured detector. For on-demand testing, enter a camera name, time zone and each file's recorded start.
2. Stage the recordings, then click **Start ingestion** to queue all staged files. The worker processes one file at a time in selection order. The library shows progress and completion for each recording.
3. Open **Indexed search**, choose the recording and describe the target's appearance. Open a matching crop to inspect its recording preview.
4. Save the crop and use **Match a photo** to search with that image. Inspect Timeline and Vector map. On-demand search also supports camera and recorded-time scope.

To run an automated browser acceptance test, keep the CUDA app running and open a second terminal in the project folder:

```powershell
.\test-windows.cmd
```

The test asks for the MP4 path on the server. In File Explorer, copy the video file's path and paste it into the prompt. Then enter an expected object class, give its approximate position in the video, and describe how it looks. For example, if a red car is visible at 15 seconds, choose class `car`, time `00:15` and description `a red car`.

The runner uses the real browser and reports text and photo ranks, similarity scores and the preview start offsets. A reference photo is taken from the detected object's saved crop. Keep the test database small and use a disposable instance for acceptance testing.

Press Ctrl+C in the launcher terminal to stop the browser and API services. The local database and indexed footage remain available. If you entered a separate database connection string in PowerShell, you can clear the session variable afterward using `Remove-Item Env:APPEARANCE_MINI_DSN`.

## Mac verification and Windows validation

The same Mini web app, database, model search and playback passed local tests with labeled demo crops. The Windows GPU preflight and automatic tracking acceptance test need to be executed on the target NVIDIA machine.
