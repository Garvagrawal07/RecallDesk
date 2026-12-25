"""Remote HTTPS tunnel (cloudflared) and encrypted endpoint discovery for RecallDesk.

Enables 24-hour no-VPN bidirectional sync between RecallDesk (Windows) and RecallMobile
(Android) across cellular networks and external Wi-Fi.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com\b", re.IGNORECASE)
_NTFY_BASE = "https://ntfy.sh"
_BEACON_HEARTBEAT_SECONDS = 4 * 3600  # ntfy.sh caches ~12h; refresh every 4h for 24h availability

_CLOUDFLARED_CANDIDATES = (
    Path(sys.executable).resolve().parent / "cloudflared.exe",
    Path(sys.executable).resolve().parent / "tools" / "cloudflared.exe",
    Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
    Path(r"C:\Program Files\cloudflared\cloudflared.exe"),
    Path(__file__).resolve().parents[2] / "tools" / "cloudflared.exe",
)


def find_cloudflared() -> Path | None:
    """Locate the official Cloudflare Tunnel CLI binary if installed."""
    on_path = shutil.which("cloudflared")
    if on_path:
        return Path(on_path)
    for candidate in _CLOUDFLARED_CANDIDATES:
        if candidate.is_file():
            return candidate
    return None


def derive_discovery_topic(token: str) -> str:
    """Derive an unguessable 96-bit topic identifier from the pairing token."""
    digest = hashlib.sha256(f"recalldesk-topic:{token}".encode("utf-8")).hexdigest()
    return f"rd-{digest[:24]}"


def _derive_aes_key(token: str) -> bytes:
    return hashlib.sha256(f"recalldesk-aes:{token}".encode("utf-8")).digest()


def encrypt_discovery_payload(token: str, remote_url: str, pc_name: str = "") -> str:
    """Encrypt the active tunnel URL with AES-256-GCM authenticated by the pairing token."""
    key = _derive_aes_key(token)
    nonce = os.urandom(12)
    plaintext = json.dumps(
        {
            "url": remote_url.strip().rstrip("/"),
            "pc": pc_name or socket.gethostname(),
            "ts": int(time.time()),
        },
        separators=(",", ":"),
    ).encode("utf-8")
    ct = AESGCM(key).encrypt(nonce, plaintext, None)
    envelope = {
        "v": 1,
        "n": base64.b64encode(nonce).decode("ascii"),
        "ct": base64.b64encode(ct).decode("ascii"),
    }
    return json.dumps(envelope, separators=(",", ":"))


def decrypt_discovery_payload(token: str, raw_envelope: str) -> dict | None:
    """Decrypt an endpoint discovery envelope using the shared pairing token."""
    try:
        envelope = json.loads(raw_envelope)
        if int(envelope.get("v", 0)) != 1:
            return None
        nonce = base64.b64decode(envelope["n"])
        ct = base64.b64decode(envelope["ct"])
        plaintext = AESGCM(_derive_aes_key(token)).decrypt(nonce, ct, None)
        data = json.loads(plaintext.decode("utf-8"))
        url = str(data.get("url") or "").strip().rstrip("/")
        if not url.startswith("https://"):
            return None
        return data
    except Exception:
        return None


def publish_discovery_beacon(token: str, remote_url: str, pc_name: str = "") -> tuple[bool, str]:
    """Publish encrypted tunnel URL to an opaque topic so RecallMobile can rediscover after reboot."""
    clean_tok = (token or "").strip()
    clean_url = (remote_url or "").strip().rstrip("/")
    if not clean_tok or not clean_url.startswith("https://"):
        return False, "Missing token or HTTPS URL"

    topic = derive_discovery_topic(clean_tok)
    body = encrypt_discovery_payload(clean_tok, clean_url, pc_name=pc_name).encode("utf-8")
    req = urllib.request.Request(
        f"{_NTFY_BASE}/{topic}",
        data=body,
        headers={
            "Content-Type": "text/plain; charset=utf-8",
            "Title": "RecallDesk Bridge Endpoint",
            "Priority": "2",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            if 200 <= resp.status < 300:
                return True, f"Published discovery beacon ({topic})"
            return False, f"HTTP {resp.status}"
    except Exception as exc:
        return False, str(exc)


class TunnelManager:
    """Runs and supervises a zero-VPN Cloudflare HTTPS tunnel to the local RecallDesk server."""

    def __init__(
        self,
        local_port: int,
        auth_token: str,
        *,
        on_url_ready: Callable[[str], None] | None = None,
        on_status_change: Callable[[str], None] | None = None,
    ) -> None:
        self.local_port = local_port
        self.auth_token = auth_token
        self.on_url_ready = on_url_ready
        self.on_status_change = on_status_change

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None
        self.public_url: str = ""
        self.running: bool = False
        self.last_error: str = ""
        self._last_beacon_at: float = 0.0

    def is_available(self) -> bool:
        return find_cloudflared() is not None

    def start(self) -> bool:
        """Start the supervised tunnel thread if cloudflared is present."""
        if not self.is_available():
            self.last_error = "cloudflared.exe not found"
            if self.on_status_change:
                self.on_status_change(self.last_error)
            return False

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run_loop, name="RecallDeskTunnel", daemon=True)
            self._thread.start()
        return True

    def stop(self) -> None:
        """Terminate the active tunnel subprocess cleanly."""
        self._stop_event.set()
        with self._lock:
            proc = self._proc
            self._proc = None
            self.running = False
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _run_loop(self) -> None:
        backoff = 2.0
        while not self._stop_event.is_set():
            exe = find_cloudflared()
            if exe is None:
                self.last_error = "cloudflared binary missing"
                break

            cmd = [
                str(exe),
                "tunnel",
                "--no-autoupdate",
                "--url",
                f"http://127.0.0.1:{self.local_port}",
            ]
            kwargs: dict = {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
            }
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

            try:
                proc = subprocess.Popen(cmd, **kwargs)
            except Exception as exc:
                self.last_error = str(exc)
                if self.on_status_change:
                    self.on_status_change(f"Tunnel failed to start: {exc}")
                self._stop_event.wait(backoff)
                backoff = min(backoff * 2.0, 30.0)
                continue

            with self._lock:
                self._proc = proc
                self.running = True
                self.last_error = ""

            if self.on_status_change:
                self.on_status_change("Connecting Cloudflare HTTPS tunnel...")

            heartbeat_stop = threading.Event()
            heartbeat_thread = threading.Thread(
                target=self._beacon_heartbeat_loop,
                args=(heartbeat_stop,),
                daemon=True,
            )
            heartbeat_thread.start()

            try:
                if proc.stdout is not None:
                    for line in proc.stdout:
                        if self._stop_event.is_set():
                            break
                        match = _TRYCLOUDFLARE_RE.search(line)
                        if match:
                            url = match.group(0).rstrip("/")
                            if url != self.public_url:
                                self.public_url = url
                                backoff = 2.0
                                self._publish_current_url(url)
                                if self.on_url_ready:
                                    self.on_url_ready(url)
                                if self.on_status_change:
                                    self.on_status_change(f"Remote HTTPS active: {url}")
            finally:
                heartbeat_stop.set()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
                with self._lock:
                    if self._proc is proc:
                        self._proc = None
                    self.running = False

            if self._stop_event.is_set():
                break
            self.last_error = f"Tunnel exited (code {proc.returncode}); restarting..."
            if self.on_status_change:
                self.on_status_change(self.last_error)
            self._stop_event.wait(backoff)
            backoff = min(backoff * 2.0, 30.0)

    def _publish_current_url(self, url: str) -> None:
        self._last_beacon_at = time.time()
        threading.Thread(
            target=publish_discovery_beacon,
            args=(self.auth_token, url),
            daemon=True,
        ).start()

    def _beacon_heartbeat_loop(self, heartbeat_stop: threading.Event) -> None:
        while not heartbeat_stop.wait(300) and not self._stop_event.is_set():
            url = self.public_url
            if url and (time.time() - self._last_beacon_at >= _BEACON_HEARTBEAT_SECONDS):
                self._publish_current_url(url)
