"""Small HTTP client that keeps connections open between requests.

Every `urllib` request opens a fresh TCP + TLS connection, which costs 100-300 ms
per call. Voice answers are latency-bound, so the AI backends reuse connections
from this pool instead. Errors are raised as the same exception types urllib
uses (`urllib.error.HTTPError` with `.code` and `.read()`, `OSError` for network
problems), so callers can handle both the same way.
"""
from __future__ import annotations

import http.client
import io
import json
import threading
import urllib.error
import urllib.parse
from typing import Iterator

_lock = threading.Lock()
_idle: dict[tuple[str, str, int], list[http.client.HTTPConnection]] = {}
_MAX_IDLE = 4


def _key(url: str) -> tuple[str, str, int, str]:
    u = urllib.parse.urlsplit(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    path = u.path or "/"
    if u.query:
        path += "?" + u.query
    return u.scheme, u.hostname or "", port, path


def _take(scheme: str, host: str, port: int, timeout: float) -> tuple[http.client.HTTPConnection, bool]:
    with _lock:
        pool = _idle.get((scheme, host, port))
        if pool:
            conn = pool.pop()
            conn.timeout = timeout
            if conn.sock is not None:
                conn.sock.settimeout(timeout)
            return conn, True
    cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    return cls(host, port, timeout=timeout), False


def _give_back(scheme: str, host: str, port: int, conn: http.client.HTTPConnection) -> None:
    with _lock:
        pool = _idle.setdefault((scheme, host, port), [])
        if len(pool) < _MAX_IDLE:
            pool.append(conn)
            return
    conn.close()


def _open(method: str, url: str, body: bytes | None, headers: dict, timeout: float):
    """Send the request; returns (connection, response, pool key). Retries once on a stale connection."""
    scheme, host, port, path = _key(url)
    for attempt in (0, 1):
        conn, reused = _take(scheme, host, port, timeout)
        try:
            conn.request(method, path, body=body, headers=headers)
            return conn, conn.getresponse(), (scheme, host, port)
        except (http.client.HTTPException, ConnectionError, BrokenPipeError) as e:
            conn.close()
            if reused and attempt == 0:
                continue  # the server closed the idle connection: try a fresh one
            raise OSError(f"connection to {host} failed: {e}") from e
        except OSError:
            conn.close()
            raise
    raise OSError(f"connection to {host} failed")  # not reached


def _raise_for_status(url: str, resp, data: bytes) -> None:
    if resp.status >= 400:
        raise urllib.error.HTTPError(url, resp.status, resp.reason, resp.headers, io.BytesIO(data))


def request(method: str, url: str, body: bytes | None = None, headers: dict | None = None,
            timeout: float = 15) -> bytes:
    conn, resp, key = _open(method, url, body, dict(headers or {}), timeout)
    try:
        data = resp.read()
    except Exception:
        conn.close()
        raise
    if resp.will_close:
        conn.close()
    else:
        _give_back(*key, conn)
    _raise_for_status(url, resp, data)
    return data


def post_json(url: str, body: dict, headers: dict | None = None, timeout: float = 15) -> dict:
    data = request("POST", url, json.dumps(body).encode(),
                   {"Content-Type": "application/json", **(headers or {})}, timeout)
    return json.loads(data or b"{}")


def get_json(url: str, headers: dict | None = None, timeout: float = 10):
    return json.loads(request("GET", url, None, headers, timeout) or b"null")


def stream_sse(url: str, body: dict, headers: dict | None = None, timeout: float = 30) -> Iterator[dict]:
    """POST and yield each `data: {...}` event of a server-sent-events response as JSON."""
    payload = json.dumps(body).encode()
    conn, resp, key = _open("POST", url, payload,
                            {"Content-Type": "application/json", **(headers or {})}, timeout)
    if resp.status >= 400:
        data = resp.read()
        conn.close()
        _raise_for_status(url, resp, data)
    finished = False
    try:
        while True:
            line = resp.readline()
            if not line:
                finished = True
                break
            line = line.strip()
            if line.startswith(b"data:"):
                chunk = line[5:].strip()
                if chunk and chunk != b"[DONE]":
                    yield json.loads(chunk)
    finally:
        if finished and not resp.will_close:
            _give_back(*key, conn)
        else:
            conn.close()


def warm(url: str, timeout: float = 5) -> None:
    """Open (and pool) a connection to the URL's host now, so the next request skips the handshake."""
    scheme, host, port, _ = _key(url)
    try:
        conn, reused = _take(scheme, host, port, timeout)
        if not reused:
            conn.connect()
        _give_back(scheme, host, port, conn)
    except OSError:
        pass
