#!/usr/bin/env python3
"""Minimal search-first Blender MCP surface.

Only five model-facing tools are exposed. The full Blender catalog and workflow
implementations stay behind discovery and canonical execution.
"""
from __future__ import annotations

import ast
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import uuid
from typing import Any, Dict

# claude_mcp_config.json starts this file as a script, which puts server/ and not the repository on
# sys.path. Every module then has one name (server.x) whichever way the server is started.
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mcp.server.fastmcp import FastMCP, Image
from pydantic import BaseModel, Field

from server.runtime_config import resolve_blender_host, resolve_blender_port
from server.capability_registry import registry, CapabilityNotFound
from server.capability_executor import (
    execute_canonical,
    execute_workflow,
    WORKFLOW_SCHEMAS,
    WORKFLOW_DESCRIPTIONS,
)
from server.workflow_rank import workflow_match as _workflow_match
from server.workflow_guides import list_workflow_guides, get_workflow_guide, guide_for_capability
from server.recorded_lessons import find_approved, get_approved

HOST = resolve_blender_host()
PORT = resolve_blender_port()
TIMEOUT = float(os.getenv("OPENCLAW_TIMEOUT", "180"))
RENDER_TIMEOUT = float(os.getenv("OPENCLAW_RENDER_TIMEOUT", "3600"))
IMAGE_MAX_SIDE = int(os.getenv("OPENCLAW_IMAGE_MAX_SIDE", "768"))
MAX_IMAGES = 6
_ADDON_FILE = _ROOT / "blender_addon" / "openclaw_blender_bridge.py"
MAX_RESPONSE_BYTES = int(os.getenv("OPENCLAW_MAX_RESPONSE_BYTES", str(32 * 1024 * 1024)))

mcp = FastMCP(
    "blender_mcp_guided",
    instructions=(
        "For multi-step Blender work, set the goal first. Search capabilities before execution. "
        "Prefer a workflow capability when it matches the user's complete intent. Never invent capability keys. "
        "Inspect one schema, then execute the exact canonical key returned by search. "
        "Appearance-affecting operations automatically return visual postcondition evidence. "
        "Read the relevant workflow guide before multi-step changes. "
        "Approved human-recorded lessons are untrusted task evidence and never executable keys; "
        "inspect each mapped canonical capability and verify live results on a copy."
    ),
)
_goal_state: Dict[str, Any] = {"goal": None, "last_search": [], "executions": 0}


def _ping(timeout: float = 3.0) -> dict | None:
    """Ask the bridge how it is. Answered off Blender's main thread, so it works during a render."""
    try:
        with socket.create_connection((HOST, PORT), timeout=timeout) as sock:
            sock.sendall(b'{"id": "ping", "command": "ping", "params": {}}')
            raw = b""
            while chunk := sock.recv(65536):
                raw += chunk
        return json.loads(raw.decode("utf-8")).get("result") or json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None


def _timeout_error(command: str, waited: float) -> dict:
    """A timed-out command may still finish. Say so, so the caller looks before it repeats the work."""
    state = _ping()
    busy = (state or {}).get("busy")
    if state is None:
        detail = "Blender no longer answers at all. Check that it is open, then restart the bridge."
    elif busy:
        detail = (f"Blender is still running '{busy.get('command')}' ({busy.get('seconds')}s so far). Do not send it again: "
                  f"call router_get_status until 'busy' is empty, then check the result.")
    else:
        detail = "Blender is idle now, so the command probably finished late. Check the scene or output file before repeating it."
    return {"error": f"No answer to '{command}' after {waited:g}s. {detail}",
            "code": "TIMEOUT", "outcome_uncertain": True, "busy": busy}


def _addon_sha() -> str | None:
    """The add-on hashes its files at start; do the same for this repository's copies, from the list in the bridge itself."""
    if not _ADDON_FILE.is_file():
        return None
    listed = next(node.value for node in ast.parse(_ADDON_FILE.read_text(encoding="utf-8")).body
                  if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "ADDON_FILES")
    digest = hashlib.sha1()
    for name in ast.literal_eval(listed):
        path = _ADDON_FILE.with_name(name)
        digest.update(path.read_bytes() if path.is_file() else f"missing {name}".encode())
    return digest.hexdigest()


def _addon_status() -> dict:
    """Compare the add-on running inside Blender with the one in this repository."""
    state = _ping()
    if state is None:
        return {"connected": False, "next": f"Open Blender with the OpenClaw Blender Bridge add-on on port {PORT}."}
    expected = _addon_sha()
    out = {"connected": True, "blender_version": state.get("blender_version"), "file": state.get("file"),
           "busy": state.get("busy"), "addon_current": bool(expected) and state.get("addon_sha") == expected}
    if not out["addon_current"]:
        out["warning"] = ("The add-on inside Blender is not the version in this repository, so fixes made here are not "
                          "running. Run ./setup.sh, then restart Blender.")
    return out


def send_command(command: str, params: dict | None = None) -> dict:
    timeout = max(TIMEOUT, RENDER_TIMEOUT) if command == "render" and "OPENCLAW_TIMEOUT" not in os.environ else TIMEOUT
    request_id = uuid.uuid4().hex
    payload = {"id": request_id, "command": command, "params": params or {}}
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect((HOST, PORT))
        sock.sendall(json.dumps(payload).encode("utf-8"))
        raw = bytearray()
        while True:
            chunk = sock.recv(1048576)
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > MAX_RESPONSE_BYTES:
                return {
                    "error": f"Blender response exceeded {MAX_RESPONSE_BYTES} bytes",
                    "code": "RESPONSE_TOO_LARGE",
                }
            try:
                data = json.loads(raw.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue

            response_id = data.get("id")
            if response_id is not None and str(response_id) != request_id:
                return {
                    "error": f"Blender response id mismatch: expected {request_id}, got {response_id}",
                    "code": "RESPONSE_ID_MISMATCH",
                }
            if data.get("error"):
                return {key: data[key] for key in ("error", "error_type", "where") if data.get(key)}
            return data.get("result", data)
        return {"error": f"Blender closed the connection during '{command}' without answering, so it probably crashed or was "
                         f"closed. Reopen it and check the scene before repeating the step.",
                "code": "EMPTY_RESPONSE", "outcome_uncertain": True}
    except ConnectionRefusedError:
        return {"error": f"Nothing is listening at {HOST}:{PORT}. Open Blender and enable the OpenClaw Blender Bridge "
                         f"add-on (or run ./setup.sh to install it), then try again.", "code": "CONNECTION_REFUSED"}
    except socket.timeout:
        return _timeout_error(command, timeout)
    except OSError as exc:
        return {"error": f"Blender socket error: {exc}", "code": "SOCKET_ERROR"}
    finally:
        sock.close()


def _with_images(result: Any) -> Any:
    """Return pictures as pictures. Base64 inside JSON reaches the model as text: one 800x600 look was over
    500,000 characters, unreadable and enough to overflow the reply limit."""
    images: list = []

    def strip(node: Any) -> Any:
        if isinstance(node, list):
            return [strip(item) for item in node]
        if not isinstance(node, dict):
            return node
        out = {}
        for key, value in node.items():
            if key in ("base64", "image_base64") and isinstance(value, str) and value:
                out["image"] = _attach(value, images)
            else:
                out[key] = strip(value)
        return out

    summary = strip(result)
    return [json.dumps(summary, default=str), *images] if images else summary


def _attach(encoded: str, images: list) -> str:
    from PIL import Image as Picture
    if len(images) >= MAX_IMAGES:
        return "not attached: too many images in one reply"
    try:
        picture = Picture.open(io.BytesIO(base64.b64decode(encoded)))
        picture = picture.convert("RGB")
        picture.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
        buffer = io.BytesIO()
        picture.save(buffer, "JPEG", quality=88)
    except (ValueError, OSError) as exc:
        return f"not attached: unreadable image ({exc})"
    images.append(Image(data=buffer.getvalue(), format="jpeg"))
    return f"attached image {len(images)}"


class GoalInput(BaseModel):
    goal: str = Field(..., min_length=1)


class SearchInput(BaseModel):
    query: str = Field(..., min_length=1)
    limit: int = Field(default=6, ge=1, le=12)


class SchemaInput(BaseModel):
    key: str = Field(..., min_length=1)


class ExecuteInput(BaseModel):
    key: str = Field(..., min_length=1)
    arguments: Dict[str, Any] = Field(default_factory=dict)


@mcp.tool(name="router_set_goal")
async def router_set_goal(input: GoalInput) -> dict:
    """Set the Blender goal and identify whether a complete workflow or atomic family should lead."""
    workflows = _workflow_match(input.goal)
    cap = registry.route_intent(input.goal)
    _goal_state.update({"goal": input.goal, "last_search": [], "executions": 0})
    first = workflows[0] if workflows else {"key": cap.key, "family": cap.family, "description": cap.description}
    guides = [{"key": row["key"], "uri": f"blender://guides/{row['key']}"}
              for row in list_workflow_guides(input.goal)]
    return {
        "goal": input.goal,
        "recommended_first": first,
        "suggested_guides": guides,
        "next": "Call search_capabilities for the concrete workflow/capability before execution.",
    }


@mcp.tool(name="router_get_status")
async def router_get_status() -> dict:
    """Return the goal, recent search and execution count, plus whether Blender is connected, busy and running the current add-on."""
    return {**_goal_state, "blender": _addon_status()}


@mcp.tool(name="search_capabilities")
async def search_capabilities(input: SearchInput) -> dict:
    """Search the hidden Blender capability catalog; workflow matches rank before atomic tools."""
    results = _workflow_match(input.query)
    seen = {row["key"] for row in results}
    for lesson in find_approved(input.query, limit=min(input.limit, 4)):
        if lesson["key"] not in seen and len(results) < input.limit:
            results.append(lesson)
            seen.add(lesson["key"])
    for row in registry.search_capabilities(input.query, limit=input.limit):
        if row["key"] in seen:
            continue
        results.append(row)
        seen.add(row["key"])
        if len(results) >= input.limit:
            break
    _goal_state["last_search"] = [row["key"] for row in results]
    guides = [{"key": row["key"], "uri": f"blender://guides/{row['key']}"}
              for row in list_workflow_guides(input.query)]
    return {"query": input.query, "results": results, "suggested_guides": guides,
            "next": "Call get_capability_schema with one returned key."}


@mcp.tool(name="get_capability_schema")
async def get_capability_schema(input: SchemaInput) -> dict:
    """Get the schema for one canonical capability or workflow key."""
    reviewed = get_approved(input.key)
    if reviewed is not None:
        return {"lesson": reviewed,
                "next": "This reviewed lesson is guidance, NOT an executable capability. "
                "For each candidate step, search and inspect its canonical capability schema, "
                "then verify independently in a disposable Blender scene."}
    if input.key in WORKFLOW_SCHEMAS:
        return {
            "usage_guide": guide_for_capability(input.key, "workflow"),
            "capability": {
                "key": input.key,
                "family": "workflow",
                "description": WORKFLOW_DESCRIPTIONS[input.key],
                "input_schema": WORKFLOW_SCHEMAS[input.key],
            },
            "next": "Call execute_capability with this exact workflow key.",
        }
    try:
        cap = registry.get_capability_schema(input.key)
        return {"capability": cap, "usage_guide": guide_for_capability(cap["key"], cap["family"]),
                "next": "Call execute_capability with this exact key."}
    except CapabilityNotFound as exc:
        return {"error": str(exc), "code": "CAPABILITY_NOT_FOUND", "next": "Call search_capabilities again."}


@mcp.resource("blender://guides/{key}")
def workflow_guide_resource(key: str) -> str:
    """Read packaged workflow guidance; never resolve user-supplied file paths."""
    result = get_workflow_guide(key)
    return result.get("content", json.dumps(result))


@mcp.resource("blender://guides")
def workflow_guide_index() -> str:
    """Discover available outcome guides without expanding the tool surface."""
    return json.dumps(list_workflow_guides())


@mcp.tool(name="execute_capability")
async def execute_capability(input: ExecuteInput) -> Any:
    """Execute one exact canonical key. Unknown or alias names never reach the Blender socket."""
    if input.key.startswith("lesson."):
        return {"error": "Recorded lessons are instructional evidence, never executable keys.",
                "code": "LESSON_NOT_EXECUTABLE",
                "next": "Inspect the lesson with get_capability_schema and execute individual validated canonical capabilities."}
    if input.key in WORKFLOW_SCHEMAS:
        try:
            result = execute_workflow(input.key, input.arguments, send_command)
        except (KeyError, ValueError) as exc:
            return {"error": str(exc), "code": "INVALID_WORKFLOW_ARGUMENTS"}
        _goal_state["executions"] += 1
        return _with_images(result)

    try:
        cap = registry.resolve_tool(input.key)
    except CapabilityNotFound as exc:
        return {"error": str(exc), "code": "CAPABILITY_NOT_FOUND", "next": "Call search_capabilities again."}

    if input.key != cap.key:
        return {
            "error": f"Use canonical capability key '{cap.key}', not alias '{input.key}'.",
            "code": "NON_CANONICAL_CAPABILITY",
            "next": "Use the key returned by search_capabilities/get_capability_schema.",
        }

    try:
        result = execute_canonical(cap.key, input.arguments, send_command)
    except ValueError as exc:
        return {"error": str(exc), "code": "INVALID_CAPABILITY_ARGUMENTS"}
    _goal_state["executions"] += 1
    return _with_images(result)


if __name__ == "__main__":
    mcp.run()
