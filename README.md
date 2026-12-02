# sync-manager

A self-hosted web app for transferring files and manually synchronizing approved project folders. Run the host on macOS with Docker Desktop. On Windows, use a paired Chrome or Edge browser with folder access, or run the same image with Docker Desktop in Linux container mode.

## Five-minute sample test on the Mac

Start Docker Desktop and run these commands from the project folder. The copies under `projects/` are disposable. The bundled originals remain in `sample/`.

```sh
mkdir -p projects
cp -Rn sample/. projects/
cp -n .env.example .env
open -e .env
```

Set `SYNC_PASSWORD` to a random password of 32 or more characters. For example, use your password manager or run `openssl rand -hex 32` and paste its output. Then start the service.

```sh
docker compose up --build -d
docker compose ps
```

1. Open [http://localhost:8765](http://localhost:8765) and sign in. Open **File transfer**, upload `sample/mac-notes/mac.txt`, and download it.
2. In **Projects**, add a project named **Sample notes** with the relative folder `mac-notes`.
3. To exercise the browser endpoint on the Mac first, open **Devices** and generate a **Browser code**. In another Chrome or Edge profile, open the same localhost URL, select **Pair with a code**, and enter the code.
4. In the paired browser, open **Projects**, choose **Sample notes**, and grant the picker access to `projects/windows-notes`. Select **Scan folders**, select all three sample files, and choose **Preview sync**. Expect one push, one pull, and one conflict in `shared.txt`.
5. Choose **Use server copy** for the conflict and select **Run sync**. Check that both project folders contain `mac.txt`, `windows.txt`, and the Mac copy of `shared.txt`. In **Job history**, open the completed job. In **Projects**, scan again and open **Versions** for `shared.txt` to restore the previous browser copy.

A normal profile is suitable for testing persistent folder mappings. Private windows can discard site storage or limit file permissions. File transfer uses ordinary upload and download controls, so it can also be tested before granting folder access.

If project writes fail with a permissions error, the bind mount must let container user `10001:10001` write to each mapped folder. Check Docker Desktop file sharing and the host folder permissions. For the disposable Mac sample only, `chmod -R a+rwX projects/mac-notes` gives the sample container access. For real projects, grant only the access required by the container.

## Windows without Docker

1. Serve the Mac app at an approved **LAN HTTPS** hostname that the Windows browser already trusts. Keep the Compose port bound to loopback and terminate HTTPS with a reverse proxy on the Mac. A Caddy example for a certificate already trusted by the devices is below. Replace the hostname and both absolute certificate paths. The certificate must cover the hostname, and Windows must be able to resolve it to the Mac.
2. Open the HTTPS URL on Windows with Chrome or Edge. If the page is unreachable, check the approved network route and firewall before proceeding.
3. On the Mac, open **Devices** and generate a **Browser code**. On Windows, select **Pair with a code** and redeem it within 10 minutes.
4. For general transfers use **File transfer**. For project sync, create the Mac mapping first. From Windows, select that project, choose the Windows folder, and grant read/write access. Use the same scan and preview sequence as the sample test.

```caddyfile
mac-sync.example.internal {
    tls /path/to/trusted-fullchain.pem /path/to/private-key.pem
    reverse_proxy 127.0.0.1:8765
}
```

The folder picker needs a secure context, a supported browser, a click, and permission to read and write the selected directory. Plain LAN URLs such as `http://192.168.1.20:8765` do not meet the browser folder requirement. Localhost works for testing on the device hosting the app. A certificate warning or managed browser policy can prevent the workflow. Use an authorized hostname and a certificate the Windows device trusts through its approved trust configuration. The browser can ask for folder permission again after a restart. The saved handle is specific to the paired browser profile and app origin. [Directory picker documentation](https://developer.mozilla.org/en-US/docs/Web/API/Window/showDirectoryPicker), [Chrome File System Access guide](https://developer.chrome.com/docs/capabilities/web-apis/file-system-access), [Edge write-access policy](https://learn.microsoft.com/en-us/deployedge/microsoft-edge-browser-policies/filesystemwriteaskforurls)

Both devices must have an approved network route to the service. Being on the same Wi-Fi does not guarantee that route. A work VPN, host firewall, Wi-Fi client isolation, or device policy can block LAN access. If Windows cannot reach the Mac HTTPS endpoint while the VPN is connected, sync-manager will be unavailable there. Use only files, devices, and routes you are authorized to use.

## Windows with Docker Desktop

Use this option when Windows can run Docker Desktop and you want server-side folder access. Run Docker Desktop in Linux container mode. From the project directory in PowerShell:

```powershell
New-Item -ItemType Directory -Force projects | Out-Null
Get-ChildItem sample -Directory | ForEach-Object {
  $target = Join-Path projects $_.Name
  if (-not (Test-Path $target)) { Copy-Item -Recurse $_.FullName $target }
}
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

1. Set a distinct random `SYNC_PASSWORD` on Windows, save the file, and run `docker compose up --build -d`. For a different approved root, set `SYNC_HOST_PROJECTS=C:/path/to/approved-root` in `.env`. Keep folder paths entered in the app relative to that root and use forward slashes for subfolders. Approve the bind mount in Docker Desktop where required.
2. Sign in on Windows at `http://localhost:8765`, then add a project for `windows-notes`. Use a trusted LAN HTTPS origin for the Windows service so the Mac container can contact it. A Windows host reverse proxy can use the same pattern shown above.
3. On the Mac, set `SYNC_PEER_URL=https://windows-sync.example.internal` in `.env` and restart with `docker compose up -d`. The Mac container must resolve that hostname and trust the certificate. For an authorized private CA, mount a PEM CA bundle into the Mac container through a Compose override and set `SYNC_CA_FILE` to that container path.
4. In Windows **Devices**, generate a **Docker peer code**. On the Mac, open **Devices → Connect to a Docker peer**, name the peer, and enter the Windows code.
5. On the Mac, select the Mac project and Windows Docker peer project, scan, choose files, preview, and run. Push copies Mac → Windows, pull copies Windows → Mac, and bidirectional preview can include both. The coordinator can be either device when its peer is reachable.

`SYNC_ALLOW_HTTP_PEER=1` permits an HTTP peer on an isolated disposable test network. Keep the default HTTPS requirement for real devices and files. General file transfer uses the upload/download inbox of whichever server the browser opens. Docker peer pairing grants access to project folders and their versions.

## How sync works

- A project maps to a folder under an explicitly mounted root. Each Docker instance saves its own mappings in SQLite. Browser folder handles live in IndexedDB, and the host stores the association with the paired browser. Choosing another browser folder creates a fresh comparison baseline. Browser permission and pairing can be revoked independently.
- A scan hashes eligible files with SHA-256. **Preview sync** compares selected paths and folder descendants with the most recent verified common hash for that file and folder pair. Matching files can establish or repair a baseline. Different first copies, both-side changes, and previously synced files missing from one side require a direction or a skip. A one-way run also asks before overwriting a change made only on its destination.
- The app never propagates deletes. A missing previously synced file can be restored by explicitly choosing the surviving copy. Empty directories, timestamps, permissions across devices, and links are outside the sync format.
- Docker verifies incoming bytes, rechecks destination state, saves the current copy, stages beside the target, and publishes atomically. It re-reads the committed bytes before acknowledging the transfer. On an existing file it preserves the destination’s ordinary Unix mode bits. Browser writes use the browser’s staged writable stream and verify the result after closing. A browser interrupted during creation can leave an empty file or directory because the picker API creates handles before committing content.
- A failed or stopped sync preserves previously verified rows. **Stop after current file** stops handing off new files and lets the in-flight one finish. If the tab closes or the connection is lost, the host marks the job interrupted after 20 minutes without a recorded outcome. Reopen the app, check the log, rescan, and preview again. Equal content can repair a baseline when the bytes arrived before the job acknowledgement. Transfers restart at file granularity.
- Earlier copies are captured before overwriting, including before rollback. The default retention is five recent snapshots per file and mapping. Change `SYNC_RETENTION` to a value from 1 to 50. The rule applies as files are overwritten again. Snapshots live on the endpoint’s Docker volume or, for browser writes, in the host’s SQLite state. Restoring a snapshot changes one endpoint. Scan again to decide whether to copy it to the other.

## Safety and limits

- Only the owner can add server mappings, issue invites, pair a Docker peer, or revoke devices. A paired browser can read and write all projects explicitly exposed by that server and use its inbox. A paired Docker coordinator can access every mapped project and its versions. Pair only devices trusted for that complete scope. Codes are single-use and expire after 10 minutes. Owner, browser and Docker credentials expire after 12 hours, 30 days and one year respectively. Browser sign-out revokes its credential. Pairing again creates a new device identity and baseline.
- Docker uses directory-relative operations, disallows traversal, and skips symlinks, hardlinks, and special files. Portable name checks and case-insensitive collision checks cover files and directory prefixes. Browser folder access is bounded by the permission granted by the browser. The web API exposes limited link metadata, so use Docker on both endpoints when you require enforceable OS-level symlink or hardlink rejection. Keep external editors from changing files during a transfer, especially when writing via a browser.
- Built-in exclusions cover Git metadata, dot-env and common credential files, virtual environments, caches, common model weights, and application staging files. Review selected files for sensitive contents. The exclusion list is filename-based.
- This MVP limits files to 64 MiB each, a project scan to 5,000 files and 20,000 directory entries, and the UI to the most recent 200 inbox uploads and about 100 sync jobs per device. The UI holds one transfer file in memory and must stay open while running. Use a single FastAPI process and one outgoing Docker peer per coordinator. Multiple users, background automation, chunk-level resume, file merging, and propagation of deletes are outside the MVP. Browser folder mappings and snapshots do not move across browser profiles.
- On sudden host loss, a hidden `.sync-manager-part-*` staging file can remain. Review it with the service stopped before removing it. File and snapshot history can consume disk space. Back up the `sync-state` volume and the project folders separately. Treat the volume as sensitive because it holds general uploads, snapshots, and the outgoing peer credential. `docker compose down` keeps the volume. Using `down --volumes` erases it.

## Development and builds

Run the backend tests on macOS or Linux with Python 3.13. The Docker image is the native-filesystem runtime for Windows.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements-dev.txt
python -m pytest -q
npm --prefix frontend ci
npm --prefix frontend run build
```

To run without Docker on the Mac for development, build the frontend, set `SYNC_PASSWORD` and `SYNC_PROJECT_ROOT`, and start the FastAPI app from the repository root. Set `SYNC_STATE` if you want a different state directory.

```sh
cd backend
SYNC_STATIC=../frontend/dist SYNC_PROJECT_ROOT=../projects SYNC_STATE=../state \
  uvicorn sync_manager.app:create_app --factory --host 127.0.0.1 --port 8765
```

Use Node.js 22.12 or newer. For Vite hot reload, run `npm --prefix frontend run dev` with the API on port 8765, then use its localhost URL.

For a local image for your current machine, run `docker compose build`. For a portable image index, build both Linux architectures using a Buildx builder with support for both. The example writes a local OCI archive.

```sh
docker buildx create --name sync-manager-multi --driver docker-container
docker buildx build --builder sync-manager-multi \
  --platform linux/arm64,linux/amd64 \
  --tag sync-manager:0.1.0 --output type=oci,dest=sync-manager.oci.tar .
```

With an authorized registry, Buildx can publish the same index using `--push` and a registry-qualified tag. On each device, set `SYNC_IMAGE` to that tag and run `docker compose up --no-build -d`. [Docker multi-platform builds](https://docs.docker.com/build/building/multi-platform/)

`backend/sync_manager/engine.py` contains the independent comparison rules. `files.py` handles filesystem operations, `storage.py` and `jobs.py` persist state, and `app.py` exposes the API. In the frontend, `endpoints.ts` contains the interchangeable Docker and browser adapters and `transfer.ts` drives the previewed actions.
