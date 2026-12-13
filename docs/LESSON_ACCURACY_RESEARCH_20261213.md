# Blender recorded lesson accuracy - research-only fixtures (2026-12-13)

Status: HOLD production code, merge, deployment and lesson approval. Local isolated test branch only.
Baseline main: 7963d014ffb4a8792e9fb778102a73d2c315eb5c. Importer PR #54 merge: 5542ab1cd0b5262e8037b2e1c5ca929961bded5d.
Blender 5.3.0 build 02f0899d78e3. The normal profile, bridge and existing lessons were not modified. No source recordings or private names/geometry in these tests.

## Research lanes
- SMAT Research README reviewed, GitHub code search for Blender returned no matches; existing target docs/ARIEL_TEACH_BY_DEMONSTRATION.md and PR #54 recovered prior evidence. No claim of comprehensive corpus coverage.
- GitHubResearch CLI M1 commit 503e87acdb04ba59c82be017a0f974aa0a1f5954: cards search, library search, TaskMap for replay/selection/checkpoint equivalence. No qualified patterns; admission review_required. Existing blender-progressive-tool-guides card preserves canonical dispatch; no replay-specific donor admission. No production changes authorized by this result.
- Expert MCP charter read, no dedicated Blender expert exposed; reliability/agent-engineering live expert evidence unavailable. Corpus charter is not a live invocation.
- Fabric ea667838-b884-461d-afa5-480a1b0257e4 completed, sufficient=false, 0 relevant of 16 candidates; reason evidence_present_but_not_topically_relevant. No verification or promotion.
- Independent recorder donor: https://github.com/sabetAI/blender-replay/tree/160c840faf74db0c9f7b4dcd3ef5f7726577fcb0 (GPL-3.0-or-later, separate extension, no source port). runtime.py inserts new ops before pending state; emits checkpoints then context; state.py records exact indexed selection and geometry; geometry digest excludes selection, surface and modifiers. playback.py uses native poll and checkpoint repairs. Its airport verification reports 65/65 native operations and zero repairs for a synthetic scene; does not establish MCP equivalence. Alternative Vitexus recorder considered by prior docs (MIT, limited activity history); not suitable for reconstruction.
- Existing bridge: exact current main server/blender_mcp_server.py, server/capability_registry.py, server/recorded_lessons.py and blender_addon/openclaw_blender_bridge.py inspected. Native Blender API is the preferred implementation, not new geometry code. No new runtime dependency.

## Local fixtures and results
- python3 -m pytest -q -rx tests/test_recorded_lessons_large.py tests/test_recorded_lesson_attribution.py : 8 pass, 6 strict expected failures. Expected failures witness actual baseline gaps, not fixes.
- Blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/native_recorded_lesson_differential.py : 19/19 diagnostic assertions, including equivalence, mismatch, and cancellation witnesses. Test-only AST extraction of checked-in bridge functions avoids launching bridge/socket; not full MCP dispatch proof.
- Exact matching on synthetic selected-face extrusion (global Z, preselected), inset, face deletion, object translation, default subsurf name/type, explicit cube size. Geometry/UV/face material/selection/object transform and modifier-name/type checks where applicable; not full shader, modifier parameter or rendered pixel proof.
- Negative controls: default all selection extrudes 16 vs 12 vertices; default face delete removes all faces vs one; X extrusion not representable by scalar Z; edit transforms not object transforms; empty selection no geometry change; same geometry different selection; omitted primitive size mismatch.
- Loopcut poll true but native CANCELLED in headless fixtures; bridge reports 1 cut while geometry unchanged. GUI-context equivalent remains unverified. Current input schema also omits edge_index; slide offset absent.
- Compiler witnesses: edit mode, missing context, unrelated selected object, stale context boundary, omitted cube size, ignored selection-only context. Keep all expected failures until actual correction; do not relabel them as passed production behavior.

## Follow-up: ordered extrusion vs coordinate identity

- Exact-head ae7efe286f61d311ef84accc8f3366517c7387f4: compiler 8 passed / 6 expected failures; native strict assertion failed for selected-face extrusion on the first exact-head run. Five additional native processes yielded four 19/19 and one 18/19 (same extrusion discrepancy). No release pass.
- Ten fresh diagnostic processes: seven 20/20, three 19/20, all three mismatches confined to ordered selected-face extrusion. Coordinate-keyed comparison matched in all three discrepant cases, including oriented face cycles, UV corners, material indices, smooth flags and selection. This diagnostic uses rounded unique coordinates on a synthetic fixture only; coincident vertices are explicitly rejected. It does not prove stable element IDs or admit original recording index reuse. Ordered assertion remains strict.
- Separate installed Blender Replay donor test: exact context capture/apply/capture round trip succeeded on a disposable cube, including active mesh selection. Geometry digest stayed identical after deselection. Native extension blob IDs checked against pinned source. Negative controls exposed that a negative face index selects a face with no warning and an oversized index is silently ignored; therefore donor context restoration is NOT qualified for untrusted raw selection without explicit bounds and topology identity checks.
- Native fixtures refuse interactive/saved scenes; no normal Blender profile or private recording accessed by either test.
- Retain the original operator-coverage gaps. No automatic promotion or production modifications.

## Next candidate contract
1. Preserve exact before/after context and segment/event indices; ambiguous multi-op windows require review. Distinguish operator observation, mapped candidate, native checkpoint equivalence and human approval. Never infer causation from repeated checkpoint adjacency.
2. Restore exact indexed selection on disposable scenes with native Blender APIs; validate mode, topology identity, active element, selection bounds and readback. Do not map pixel-based click/box directly to mesh indices without captured context; reject missing context.
3. Existing mesh_edit only supports scalar global-Z extrusion, default inset fields and delete types; selection default is all, and implicit keep is not documented in canonical schema. Require typed selection contract before admission. Do not promote edit-mode transforms as object transforms.
4. Validate native result and independent geometry/selection/UV/material/modifier postconditions. Never use a native poll or return flag alone as success. Test both 5.3 and supported 5.1.1, then actual five-tool disposable scene journey.
5. Run local original recording again against candidate with separate counters (recognized, representable, verified, needs review). No raw input or draft output leaves M3. Keep approval/manual review unchanged.
6. Obtain qualified research receipt and exact-head Lego/Unloopr/native regression before request for merge. No production change, merge, deploy or lesson approval in this branch. No GitHub Actions invoked.

The private recording re-import and aggregate analysis are stored outside this repo, on M3. The repository fixtures are wholly synthetic. No private capture is committed.
