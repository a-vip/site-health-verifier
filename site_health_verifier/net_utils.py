"""IPv4-preferred networking helper with retry/backoff for Site Health Verifier.

GitHub Actions ubuntu-latest runners intermittently route dual-stack domains over
unreachable IPv6, causing `Errno 101: Network is unreachable` and multi-minute hangs.
"""

from __future__ import annotations

import random
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from typing import Dict, Optional, Tuple

_ORIG_GETADDRINFO = socket.getaddrinfo
_PATCHED = False


def enable_ipv4_preferred() -> None:
    """Patch socket.getaddrinfo once to return AF_INET (IPv4) results first."""
    global _PATCHED
    if _PATCHED:
        return

    def _ipv4_first(host, port, family=0, type=0, proto=0, flags=0):
        res = _ORIG_GETADDRINFO(host, port, family, type, proto, flags)
        ipv4 = [r for r in res if r[0] == socket.AF_INET]
        return ipv4 if ipv4 else res

    socket.getaddrinfo = _ipv4_first  # type: ignore[assignment]
    _PATCHED = True


def fetch_via_curl_ipv4_http2(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 15.0,
    retries: int = 3,
    backoff: float = 1.5,
) -> Tuple[int, str, str]:
    """Fetch URL via `curl -4 --http2 --compressed` returning (http_status, body, error)."""
    if not shutil.which("curl"):
        return 0, "", "curl not available"

    last_err = ""
    for attempt in range(1, retries + 1):
        cmd = [
            "curl", "-4", "-sS", "-L", "--http2", "--compressed",
            "--max-time", str(int(max(5, timeout))),
            "-w", "\n__HTTP_CODE__:%{http_code}",
        ]
        for hk, hv in (headers or {}).items():
            cmd.extend(["-H", f"{hk}: {hv}"])
        cmd.append(url)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout + 10,
                encoding="utf-8",
                errors="replace",
            )
            out = proc.stdout or ""
            if "\n__HTTP_CODE__:" in out:
                body, code_str = out.rsplit("\n__HTTP_CODE__:", 1)
                code = int(code_str.strip() or "0")
                if code >= 200 and code < 500 and code != 429:
                    return code, body, ""
                last_err = f"HTTP {code}" if code else (proc.stderr or f"curl rc={proc.returncode}").strip()
                if code and attempt == retries:
                    return code, body, last_err
            else:
                last_err = (proc.stderr or f"curl rc={proc.returncode}").strip()
        except Exception as exc:
            last_err = str(exc)
        if attempt < retries:
            time.sleep(backoff * attempt + random.uniform(0.2, 0.7))

    return 0, "", last_err or "curl failed"


def open_with_retry(
    req: urllib.request.Request,
    *,
    timeout: float = 15.0,
    retries: int = 3,
    backoff: float = 1.5,
    opener: Optional[urllib.request.OpenerDirector] = None,
):
    """Open a urllib Request preferring IPv4 with retry/backoff on transient network errors."""
    enable_ipv4_preferred()
    do_open = opener.open if opener is not None else urllib.request.urlopen

    last_err: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            return do_open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == retries:
                raise
            last_err = e
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as e:
            last_err = e
            if attempt == retries:
                raise
        time.sleep(backoff * attempt)
    if last_err:
        raise last_err
    raise RuntimeError("open_with_retry failed without exception")
