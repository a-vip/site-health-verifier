"""IPv4-preferred networking helper with retry/backoff for Site Health Verifier.

GitHub Actions ubuntu-latest runners intermittently route dual-stack domains over
unreachable IPv6, causing `Errno 101: Network is unreachable` and multi-minute hangs.
"""

from __future__ import annotations

import socket
import time
import urllib.error
import urllib.request
from typing import Optional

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
