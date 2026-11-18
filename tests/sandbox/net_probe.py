"""Probe what a sandbox container can reach. Runs inside the container.

Takes pairs of mode and target, and prints one result line per pair:
- get URL: the HTTP status. Uses the proxy env vars if they are set.
- direct HOST:PORT: "open" if a TCP connection works without the proxy.
- proxy HOST:PORT: the proxy's status line for a CONNECT.
A failure prints "fail" and the error.
"""

from __future__ import annotations

import os
import socket
import sys
import urllib.error
import urllib.request
from urllib.parse import urlparse


def _get(url: str, timeout_s: float) -> str:
    """Return the HTTP status of a GET."""
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            return str(response.status)
    except urllib.error.HTTPError as error:
        return str(error.code)


def _direct(target: str, timeout_s: float) -> str:
    """Open a TCP connection without the proxy."""
    host, port = target.rsplit(":", 1)
    with socket.create_connection((host, int(port)), timeout=timeout_s):
        return "open"


def _proxy(target: str, timeout_s: float) -> str:
    """Return the proxy's status line for a CONNECT to target."""
    proxy = urlparse(os.environ["HTTPS_PROXY"])
    address = (proxy.hostname, proxy.port)
    with socket.create_connection(address, timeout=timeout_s) as sock:
        sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        return sock.recv(200).split(b"\r\n")[0].decode()


def main() -> None:
    """Run each mode and target pair and print the results."""
    modes = {"get": _get, "direct": _direct, "proxy": _proxy}
    timeout_s = 10.0
    words = sys.argv[1:]
    for mode, target in zip(words[::2], words[1::2], strict=True):
        try:
            result = modes[mode](target, timeout_s)
        except Exception as error:
            result = f"fail {type(error).__name__}: {error}"
        print(result)


if __name__ == "__main__":
    main()
