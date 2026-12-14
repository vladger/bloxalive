# Bloxels Builder Revival Server & APK Patcher

A drop-in replacement backend server and Mono APK patcher for the legacy **Bloxels Builder** Android app (whose original `api.bloxelsbuilder.com`, AWS S3, and Socket.IO services were shut down in 2019).

## Requirements

Make sure the patching prerequisites are installed:
- **Python 3.9+** (`python` / `py -3` in PATH)
- **`.NET 8 SDK`** (`dotnet` in PATH)
- **`apktool`** (`apktool` in PATH, or `apktool.jar` placed inside `patcher\`)
- **Java + `uber-apk-signer.jar`** placed inside `patcher\` (or `uber-apk-signer` / Android SDK `zipalign` + `apksigner` in PATH)

## Repository Layout

- `run_server.bat` — Windows one-click server launcher (auto-installs `aiohttp` if missing and prints your LAN IP).
- `patch_apk.bat` — Windows APK patcher launcher (supports drag-and-drop, interactive prompts, or CLI flags).
- `server/`
  - `server.py` — `aiohttp` HTTP + Engine.IO v4 / Socket.IO WebSocket server implementing `/v2/...` REST endpoints, `/uploadZip`, `/uploadCover`, `/uploadScreenshot`, `/s3-sync/...`, `/glu/...`, and real-time Socket.IO events.
  - `seed_data.py` — Seeds starter Infinity Wall (I-Wall) squares, featured games, default avatars, and news items.
  - `requirements.txt` — Python dependencies (`aiohttp`).
- `patcher/`
  - `patch_apk.py` — Unpacks a Bloxels Builder `.apk` with `apktool`, rewrites hardcoded server URLs in `Assembly-CSharp.dll` via Mono.Cecil, enables `android:usesCleartextTraffic="true"` for HTTP/WS, rebuilds, and signs the APK.
  - `PatchAssembly.csproj` & `PatchAssembly.cs` — .NET 8 Mono.Cecil IL string patcher.

---

## Quick Start (Windows)

### 1. Start the Server
Double-click **`run_server.bat`** (or run `run_server.bat --port 5000` in Command Prompt / PowerShell).

It will:
- Install `aiohttp` from `server\requirements.txt` if needed
- Display your computer's local LAN IPv4 address
- Start the server on `0.0.0.0:5000` with live console logs (including registration verification codes)

SQLite state (`bloxels.db`), uploaded covers/screenshots, and cloud sync files are stored under `server\data\`.

### 2. Patch the Original Android APK

Either:
- **Drag and drop** your `BloxelsBuilder.apk` onto **`patch_apk.bat`** (or double-click `patch_apk.bat` and enter the path, LAN IP, and port), **or**
- Run from Command Prompt:
  ```bat
  patch_apk.bat BloxelsBuilder.apk --host 192.168.1.50 --port 5000 -o BloxelsRevival.apk
  ```

Install on your Android device (add the --bypass-low-target-sdk-block option for Android 13+):
```bat
adb install -r BloxelsRevival.apk
```

---

## Manual CLI Usage (Linux / macOS / Windows)

### Run the Server
```bash
cd server
pip install -r requirements.txt
python3 -u server.py --host 0.0.0.0 --port 5000
```

Optional flags:
- `--host` (default `0.0.0.0`)
- `--port` (default `5000`)
- `--public-url` (optional explicit base URL returned in media links, e.g. `https://bloxels.example.com`)
- `--data-dir` (default `server/data`)

### Patch the APK

#### Option A: Local Wi-Fi / LAN
```bash
cd patcher
python3 patch_apk.py /path/to/BloxelsBuilder.apk --host 192.168.1.50 --port 5000 -o BloxelsRevival.apk
adb install -r BloxelsRevival.apk
```

#### Option B: USB Testing via `adb reverse`
```bash
cd patcher
python3 patch_apk.py /path/to/BloxelsBuilder.apk --host 127.0.0.1 --port 5000 -o BloxelsRevival.apk
adb install -r BloxelsRevival.apk
adb reverse tcp:5000 tcp:5000
```

#### Option C: Public HTTPS Reverse Proxy (Caddy / Nginx)
```bash
python3 patch_apk.py /path/to/BloxelsBuilder.apk --host bloxels.example.com --port 443 --scheme https -o BloxelsRevival.apk
```

---

## Notes
- **Signature changes**: Re-signing changes the APK signature, so uninstall the original Play Store APK before installing `BloxelsRevival.apk`.
- **Windows Firewall**: If your phone cannot reach the server over LAN, allow Python / port `5000` (TCP) through Windows Defender Firewall on your private network.
- **Accounts & Verify Codes**: Existing legacy accounts do not exist on your new server; register a new account in-app. The 6-digit parent verification code is printed directly in the server console window.
- **Partially unimplemented features**: Cloud saving (may nag and try to sync, but this does not work properly), likes (may or may not appear).
