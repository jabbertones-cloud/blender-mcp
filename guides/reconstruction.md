# Reconstruction — outcome guide

**Outcome:** Rebuild or correct geometry, lighting and motion from references.

## When to use
Use workflow.reference_attach to register evidence; workflow.reference_score/score_sequence for numeric comparisons; workflow.reference_correct to recommend a typed correction; workflow.image_to_asset/image_to_scene/character_from_image for supported import/reconstruction; workflow.reference_camera_solve to copy the camera of a video.

## When not to use
Do not describe a single still as solved photogrammetry, promise 3D fidelity from an uncalibrated image, or auto-accept aesthetic similarity from PSNR alone. Check availability of optional generators.

## Preconditions
Reference file or plate, role, score tier, supported source, desired output, camera/calibration limits

## Copying the camera of a video
Call workflow.reference_camera_solve with `path` and, when known, `camera_height` in metres (default 1.6). It builds `SolvedCamera`, keyed on every frame, and `SolvedPoints`, which shows where surfaces were and does not render. Put objects on those points. Expect about a minute for a short clip.
- The camera must travel. A camera that only turns, zooms or stands still gives a clear error: match one frame with scene.camera instead.
- Size comes from `camera_height` alone, so scale by a known object when size matters.
- Cut the clip to one shot first. People and cars that move are ignored as long as most of the picture stays put.

## Verification
Compare rendered pixels, framing and geometry against the source; record PSNR/SSIM/LPIPS where possible and mark unresolved subjective differences.

## Failure policy
Stop on unsupported or missing prerequisites, record the exact tool error and preserve existing scene content. Retry only the narrowest approved correction; do not claim a final result without readback.
