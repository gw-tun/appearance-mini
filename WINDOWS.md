# Run Appearance Mini on Windows with NVIDIA GPU

These steps run the full Appearance workflow with automatic NVDEC capture, TorchScript object detection, ByteTrack, real SigLIP 2 embeddings and browser search.

## Prepare the server

Use a 64-bit Windows installation with Python 3.12, Node.js 22 (with npm), an NVIDIA GPU with a driver compatible with the pinned PyTorch CUDA wheels, and a video decoding-capable NVIDIA GPU. Run `nvidia-smi` on the server to make sure the GPU is visible.

The pinned Windows NVDEC loader also uses `cudart64_12.dll` from a CUDA 12 runtime. It searches installed CUDA toolkit paths automatically. If the runtime is at a custom location, set `APPEARANCE_MINI_CUDA12_BIN` to the directory containing that DLL.

The database must be PostgreSQL with pgvector and must be dedicated to Appearance Mini. The launcher can create one automatically if the server's Docker CLI reaches a running Linux container engine. If the server already has a separate pgvector database, provide its connection string instead. The project requires no access to the original Semantic VA checkout or its database.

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

If Docker is already configured with a Linux container engine, the launcher creates a dedicated pgvector database on loopback port 55438. The generated password is saved locally under `data` and used on subsequent runs.

If using another dedicated PostgreSQL/pgvector database, enter its connection string privately in the same PowerShell session:

```powershell
$databaseConnection = Read-Host "Appearance Mini database connection string" -AsSecureString
$env:APPEARANCE_MINI_DSN = [System.Net.NetworkCredential]::new('', $databaseConnection).Password
```

If your Windows Server cannot run Linux containers, use this existing-database option with a database provisioned separately. The launcher does not install or change Windows virtualization features.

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

## Test your own recording

1. Open **Ingestion** and choose an MP4 with visible objects supported by the configured detector. For on-demand testing, enter a camera name, recorded start and time zone.
2. Stage the recording, start ingestion and wait for **Completed**.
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
