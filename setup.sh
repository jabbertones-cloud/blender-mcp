#!/bin/bash
# OpenClaw Blender MCP - Setup Script
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -x "$SCRIPT_DIR/.venv/bin/python3.12" ]; then
    PYTHON_BIN="$SCRIPT_DIR/.venv/bin/python3.12"
elif [ -x "$SCRIPT_DIR/.venv/bin/python3" ]; then
    PYTHON_BIN="$SCRIPT_DIR/.venv/bin/python3"
elif command -v python3 &>/dev/null; then
    PYTHON_BIN="$(command -v python3)"
else
    echo "python3 not found. Install Python first."
    exit 1
fi
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
NC='\033[0m'

echo "==========================================================="
echo "  OpenClaw Blender MCP - Setup"
echo "==========================================================="

echo -e "\n${YELLOW}[1/4] Installing Python dependencies...${NC}"
if ! "$PYTHON_BIN" -m pip --version &>/dev/null && command -v uv &>/dev/null; then
    uv pip install --python "$PYTHON_BIN" -r "$SCRIPT_DIR/requirements.txt"  # environments made by uv have no pip
else
    "$PYTHON_BIN" -m pip install -r "$SCRIPT_DIR/requirements.txt" 2>/dev/null || "$PYTHON_BIN" -m pip install --break-system-packages -r "$SCRIPT_DIR/requirements.txt"
fi

echo -e "\n${YELLOW}[2/4] Locating Blender...${NC}"
BLENDER_APP=""
if [ -d "/Applications/Blender.app" ]; then
    BLENDER_APP="/Applications/Blender.app"
    BLENDER_BIN="/Applications/Blender.app/Contents/MacOS/Blender"
elif command -v blender &>/dev/null; then
    BLENDER_BIN="$(command -v blender)"
    BLENDER_APP="$BLENDER_BIN"
else
    echo -e "${RED}Blender not found! Please install Blender first.${NC}"
    exit 1
fi
echo -e "${GREEN}Found Blender: $BLENDER_APP${NC}"

echo -e "\n${YELLOW}[3/4] Installing Blender addon...${NC}"
ADDON_SRC_DIR="$SCRIPT_DIR/blender_addon"
BLENDER_VERSION=$("$BLENDER_BIN" --version 2>/dev/null | head -1 | grep -oE '[0-9]+\.[0-9]+' | head -1)
if [ -n "$BLENDER_VERSION" ]; then
    ADDON_DIR="$HOME/Library/Application Support/Blender/$BLENDER_VERSION/scripts/addons"
    mkdir -p "$ADDON_DIR"
    cp "$ADDON_SRC_DIR/openclaw_blender_bridge.py" "$ADDON_DIR/openclaw_blender_bridge.py"
    cp "$ADDON_SRC_DIR/new_handlers_phase5.py" "$ADDON_DIR/new_handlers_phase5.py"
    cp "$ADDON_SRC_DIR/quality_handlers.py" "$ADDON_DIR/quality_handlers.py"
    cp "$ADDON_SRC_DIR/compositor_effects.py" "$ADDON_DIR/compositor_effects.py"
    cp "$ADDON_SRC_DIR/product_compositor.py" "$ADDON_DIR/product_compositor.py"
    cp "$ADDON_SRC_DIR/depsgraph_helpers.py" "$ADDON_DIR/depsgraph_helpers.py"
    cp "$ADDON_SRC_DIR/infinigen_materials.blend" "$ADDON_SRC_DIR/infinigen_LICENSE.txt" "$ADDON_DIR/"
    cp "$ADDON_SRC_DIR/human_activity.py" "$ADDON_DIR/human_activity.py"
    echo -e "${GREEN}Addon installed to: $ADDON_DIR${NC}"
else
    echo -e "${YELLOW}Could not detect version. Manual install needed:${NC}"
    echo "  Copy the bridge and sidecar modules from: $ADDON_SRC_DIR"
fi

echo -e "\n${YELLOW}[4/4] Generating Claude MCP config...${NC}"
# Keep installation aligned with the repository architecture: the small guided
# search-first surface is the default; the broad expert server is opt-in.
cat > "$SCRIPT_DIR/claude_mcp_config.json" <<EOF
{
  "mcpServers": {
    "blender": {
      "command": "$PYTHON_BIN",
      "args": ["$SCRIPT_DIR/server/blender_mcp_guided.py"],
      "env": {}
    },
    "blender-power": {
      "command": "$PYTHON_BIN",
      "args": ["$SCRIPT_DIR/server/blender_mcp_server.py"],
      "env": {}
    },
    "blender-2": {
      "command": "$PYTHON_BIN",
      "args": ["$SCRIPT_DIR/server/blender_mcp_guided.py"],
      "env": {
        "BLENDER_PORT": "9877",
        "OPENCLAW_PORT": "9877"
      }
    },
    "blender-3": {
      "command": "$PYTHON_BIN",
      "args": ["$SCRIPT_DIR/server/blender_mcp_guided.py"],
      "env": {
        "BLENDER_PORT": "9878",
        "OPENCLAW_PORT": "9878"
      }
    }
  }
}
EOF
echo -e "${GREEN}Config written to: $SCRIPT_DIR/claude_mcp_config.json${NC}"

echo ""
echo "==========================================================="
echo -e "${GREEN}  Setup complete!${NC}"
echo "==========================================================="
echo ""
echo "Next steps:"
echo "  1. Open Blender"
echo "  2. The addon auto-starts (or: View > Sidebar > OpenClaw tab > Start)"
echo "  3. Add the config to your Claude settings:"
echo "     cat $SCRIPT_DIR/claude_mcp_config.json"
echo ""
echo "Quick test:"
echo "  python3 $SCRIPT_DIR/tests/qa_runner.py"
echo "  python3 $SCRIPT_DIR/scripts/blender_healthcheck.py"
