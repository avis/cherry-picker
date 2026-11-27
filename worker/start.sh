#!/usr/bin/env bash
# Starts a virtual screen, a VNC server and noVNC (browser-based viewer on :6080),
# then the outreach worker, which drives Chromium on that screen.
set -euo pipefail

export DISPLAY=:99
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99 2>/dev/null || true
mkdir -p "${DATA_DIR:-/data}/browser-profile" "${DATA_DIR:-/data}/screenshots"
# Chromium refuses to start if a previous container left its profile lock behind
rm -f "${DATA_DIR:-/data}/browser-profile/SingletonLock" 2>/dev/null || true

Xvfb :99 -screen 0 1400x940x24 -nolisten tcp &
sleep 1
fluxbox >/dev/null 2>&1 &

if [ -z "${VNC_PASSWORD:-}" ]; then
  echo "VNC_PASSWORD is not set; refusing to start an unprotected live browser view." >&2
  exit 1
fi
mkdir -p ~/.vnc && x11vnc -storepasswd "$VNC_PASSWORD" ~/.vnc/passwd >/dev/null
x11vnc -display :99 -rfbauth ~/.vnc/passwd -forever -shared -localhost -rfbport 5900 -quiet >/dev/null 2>&1 &
websockify --web /usr/share/novnc 6080 localhost:5900 >/dev/null 2>&1 &

exec python -m app.bot.worker
