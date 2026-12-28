"""Refresh config/measured-materials.json from the Physically Based database (CC0-1.0, github.com/AntonPalmqvist/physically-based-api).

    git clone https://github.com/AntonPalmqvist/physically-based-api && python scripts/update_measured_materials.py physically-based-api
"""
import json
from pathlib import Path
import subprocess
import sys

source = Path(sys.argv[1])
rows = json.loads((source / "deploy" / "v2" / "materials.json").read_text())
linear = lambda colors: next(c["color"] for c in colors if c["colorSpace"] == "srgb-linear")
out = {}
for row in rows if isinstance(rows, list) else rows["data"]:
    if "transmissionDepth" in row:
        continue  # coloured liquids: the colour belongs to the depth, and Principled would paint the surface with it
    values = {"color": [*[min(1.0, max(0.0, v)) for v in linear(row["color"])], 1.0], "metallic": row["metalness"], "roughness": row["roughness"]}
    if "ior" in row and not row["metalness"]:
        values["ior"] = row["ior"][0] if isinstance(row["ior"], list) else row["ior"]
    if "transmission" in row:
        values["transmission"] = row["transmission"]
    edge = next((c["color"] for c in row.get("specularColor", []) if "F82" in c["format"]), None)
    if row["metalness"] and edge:
        values["specular_tint"] = [*[min(1.0, v) for v in linear(edge)], 1.0]
    out[row["name"]] = values
commit = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
target = Path(__file__).resolve().parents[1] / "config" / "measured-materials.json"
rows = ",\n".join(f"  {json.dumps(k)}: {json.dumps(v)}" for k, v in sorted(out.items()))
target.write_text(f'{{"source": "https://github.com/AntonPalmqvist/physically-based-api/tree/{commit}", "license": "CC0-1.0", "materials": {{\n{rows}\n}}}}\n')
print(len(out), "materials")
