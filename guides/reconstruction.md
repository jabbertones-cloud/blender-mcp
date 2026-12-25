# Reconstruction — outcome guide

**Outcome:** Rebuild or correct geometry, lighting and motion from references.

## When to use
Use workflow.reference_attach to register evidence; workflow.reference_score/score_sequence for numeric comparisons; workflow.reference_correct to recommend a typed correction; workflow.image_to_asset/image_to_scene/character_from_image for supported import/reconstruction; workflow.reference_camera_solve only on video.

## When not to use
Do not describe a single still as solved photogrammetry, promise 3D fidelity from an uncalibrated image, or auto-accept aesthetic similarity from PSNR alone. Check availability of optional generators.

## Preconditions
Reference file or plate, role, score tier, supported source, desired output, camera/calibration limits

## Verification
Compare rendered pixels, framing and geometry against the source; record PSNR/SSIM/LPIPS where possible and mark unresolved subjective differences.

## Failure policy
Stop on unsupported or missing prerequisites, record the exact tool error and preserve existing scene content. Retry only the narrowest approved correction; do not claim a final result without readback.

## Copy a picture or an animation closely
Judge shapes by eye and leave numbers to the search. Do not tune a camera, lamp or colour by hand against a reference.

1. **Attach** the reference with `workflow.reference_attach`. For a video, cut it with `workflow.reference_frames` first and look at the strip.
2. **Block in** every main shape with the right kind of primitive or mesh: roughly the right place, side of the camera, number of lamps, and one material per separate colour. Being off by a third of an object's size is fine. A missing shape is not.
3. **Fit** with `workflow.reference_fit`. It changes camera, lamps, world, colours, roughness, object places and the view transform, and returns scores before and after with a side-by-side picture. If `finished` is false, call it again with `resume`.
4. **Look** at the difference picture. What stays bright there is something the scene lacks: a shape, a texture, a bevel, another lamp. Add it and fit again. Repeating the fit without adding anything does not help.
5. **Animate** with `workflow.reference_fit_motion`: name what moves (`animate`: objects, `camera`, lights, `Rig:Bone`, or a data path) and pass the frames or the video. Match the first frame before this step.
6. `undo` on either workflow puts back what it changed.

What the search cannot do: add shapes, invent textures, follow cloth, hair, smoke or a face, or see the back of anything. Shapes that look the same from two sides can settle on the wrong side.
Set one lamp by hand with `scene.light`, and the view transform or exposure with `scene.color_management`.
