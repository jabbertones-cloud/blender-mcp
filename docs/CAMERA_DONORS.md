# Where the camera of a video comes from

`workflow.reference_camera_solve` and `workflow.motion_from_video` used hand-written code around Blender's own tracker. That tracker needs a window, so the
step was blocked for the MCP and never built a camera. Since December 28, 2026 [COLMAP](https://github.com/colmap/colmap) finds the camera, through its
Python package `pycolmap`.

Measured in Blender 5.3.1 on three clips of 36 frames, 640 by 360, rendered with a known camera and handed over as MP4 only:

| Clip | Frames found, before to after | Lens found / true | Mean distance from the true path | Path length |
|---|---|---|---|---|
| Dolly | 0 to 36 | 28.03 / 28 mm | 2.6 mm | 4.27 m |
| Orbit | 0 to 36 | 35.02 / 35 mm | 4.7 mm | 6.81 m |
| Handheld | 0 to 36 | 45.02 / 45 mm | 0.9 mm | 3.34 m |

![Filmed and copied](images/camera-from-video.jpg)

What it cannot know: size. A clip looks the same at any scale, so the camera height you give sets it, measured from the floor. When the clip shows a floor with
some detail, the floor becomes height 0 and level: on the live check's clip the camera's height is right to within 5 cm. The three clips above have a dark,
glossy floor that shows no detail. There the horizon was 1.3 to 5.4 degrees off and the size up to 1.6 times too large, and the answer says that no floor was
seen. Paths were scaled to match before measuring. These were rendered clips; filmed ones with blur, rolling shutter or large moving things will be less exact.

- **COLMAP**, BSD-3-Clause, `pycolmap==4.2.1`. Two settings differ from its defaults because they measured better: each frame is matched with 40
  neighbours instead of 10, and a last adjustment with a Cauchy loss pulls single frames back on their path (worst frame of the handheld clip: 27 mm to 7 mm).
- **imageio-ffmpeg**, BSD-2-Clause, `imageio-ffmpeg==0.8.2`, cuts the frames. The ffmpeg program it installs is a separate GPL program that we run and do not
  copy into this repository.
