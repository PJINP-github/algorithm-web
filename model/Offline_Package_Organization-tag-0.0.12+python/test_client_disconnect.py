"""浏览器中途断开连接（WinError 10053）不应打印 traceback。"""

from __future__ import annotations

import sys
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import interactive_mode as im  # noqa: E402


class ClientDisconnectTest(unittest.TestCase):
    def test_handle_one_request_swallows_connection_error(self) -> None:
        handler = object.__new__(im.ReviewRequestHandler)
        handler.close_connection = False
        with mock.patch.object(
            BaseHTTPRequestHandler,
            "handle_one_request",
            side_effect=ConnectionAbortedError(10053, "你的主机中的软件中止了一个已建立的连接。"),
        ):
            im.ReviewRequestHandler.handle_one_request(handler)
        self.assertTrue(handler.close_connection)

    def test_handle_one_request_swallows_reset_and_broken_pipe(self) -> None:
        for error in (
            ConnectionResetError(10054, "远程主机强迫关闭了一个现有的连接。"),
            BrokenPipeError(32, "Broken pipe"),
            TimeoutError("timed out"),
        ):
            handler = object.__new__(im.ReviewRequestHandler)
            handler.close_connection = False
            with mock.patch.object(
                BaseHTTPRequestHandler,
                "handle_one_request",
                side_effect=error,
            ):
                im.ReviewRequestHandler.handle_one_request(handler)
            self.assertTrue(handler.close_connection, msg=repr(error))

    def test_handle_one_request_keeps_real_errors(self) -> None:
        handler = object.__new__(im.ReviewRequestHandler)
        handler.close_connection = False
        with mock.patch.object(
            BaseHTTPRequestHandler,
            "handle_one_request",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                im.ReviewRequestHandler.handle_one_request(handler)

    def test_server_handle_error_skips_connection_errors(self) -> None:
        server = object.__new__(im.ReviewHTTPServer)
        with mock.patch.object(sys, "exc_info", return_value=(None, ConnectionAbortedError(10053, "aborted"), None)):
            with mock.patch.object(im.ReviewHTTPServer.__mro__[1], "handle_error") as parent:
                im.ReviewHTTPServer.handle_error(server, None, ("127.0.0.1", 1))
                parent.assert_not_called()
        with mock.patch.object(sys, "exc_info", return_value=(None, ValueError("boom"), None)):
            with mock.patch.object(im.ReviewHTTPServer.__mro__[1], "handle_error") as parent:
                im.ReviewHTTPServer.handle_error(server, None, ("127.0.0.1", 1))
                parent.assert_called_once()


if __name__ == "__main__":
    unittest.main()
