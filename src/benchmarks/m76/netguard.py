"""Prove a block of code makes no network connection.

Used by the dry-run CLI and the tests: inside ``no_network()`` any attempt to
resolve a name or open a socket raises, so "the dry run makes no API requests" is
checked, not assumed. Process-global and not thread-safe; for the benchmark
process only.
"""
from __future__ import annotations

import contextlib
import socket
from collections.abc import Iterator


class NetworkAttempted(RuntimeError):
    pass


@contextlib.contextmanager
def no_network() -> Iterator[None]:
    originals = (socket.socket.connect, socket.create_connection, socket.getaddrinfo)

    def _blocked(*args, **kwargs):
        raise NetworkAttempted("a network connection was attempted inside no_network()")

    socket.socket.connect = _blocked  # type: ignore[method-assign]
    socket.create_connection = _blocked  # type: ignore[assignment]
    socket.getaddrinfo = _blocked  # type: ignore[assignment]
    try:
        yield
    finally:
        socket.socket.connect, socket.create_connection, socket.getaddrinfo = originals  # type: ignore[method-assign,assignment]
