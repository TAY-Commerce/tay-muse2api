# Muse Hub

Standalone local hub for **1 `muse.ai` account** + **Proxy (`NordVPN` / `SOCKS5` / `HTTPS` / `HTTP`)** + **MCP (`/mcp`) & REST API (`/v1`)**.

## Setup (Windows)

1. Create venv and install packages:
   ```powershell
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.in
   ```
2. Install Muse gateway & Chromium (requires `git` and `uv`):
   ```powershell
   .venv\Scripts\python.exe scripts\setup-engines.py
   ```
3. Start Muse Hub:
   ```powershell
   run-hub.bat
   ```
   Opens `http://127.0.0.1:27900` automatically. Stop with `run-hub.bat stop`.

## Connect from Another Project
- **MCP**: `http://127.0.0.1:27900/mcp`
  ```bash
  claude mcp add --transport http --scope user muse-hub http://127.0.0.1:27900/mcp
  ```
- **REST API**: `http://127.0.0.1:27900/v1` (`POST /v1/videos`, `POST /v1/images`, `GET /v1/jobs/{id}?wait=50`, `GET /health`)
