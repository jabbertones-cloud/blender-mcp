"""Viewport capture MCP result tests."""

import base64
import asyncio

from mcp.server.fastmcp import Image

from server import blender_mcp_server as server


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Z4S0AAAAASUVORK5CYII="
)


def test_viewport_capture_returns_image(monkeypatch):
    encoded = base64.b64encode(PNG_BYTES).decode("ascii")
    monkeypatch.setattr(server, "send_command", lambda command, params: {
        "data": {"base64": encoded, "filepath": "/tmp/capture.png"}
    })

    result = asyncio.run(server.blender_viewport_capture(server.ViewportCaptureInput(base64=True)))

    assert isinstance(result, list)
    assert len(result) == 2
    assert isinstance(result[0], Image)
    assert result[0].data == PNG_BYTES
    assert result[0]._mime_type == "image/png"
    assert isinstance(result[1], str)
    assert encoded not in result[1]


def test_viewport_capture_without_base64_returns_string(monkeypatch):
    payload = {"filepath": "/tmp/capture.png"}
    monkeypatch.setattr(server, "send_command", lambda command, params: payload)

    result = asyncio.run(server.blender_viewport_capture(server.ViewportCaptureInput(base64=False)))

    assert isinstance(result, str)
    assert result == server.format_result(payload)
