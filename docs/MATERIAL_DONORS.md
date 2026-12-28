# Where the materials come from

Hand-written materials were swapped for proven ones only where the replacement scored better on the same scene (December 28, 2026).

| Part | Was | Now | Score, before to after |
|---|---|---|---|
| `material.procedural` wood | our noise and rings | Infinigen `table_wood` | recognised as wood: 0.75 to 1.00 |
| `material.procedural` marble | our noise ramp | Infinigen `marble_voronoi` | recognised as marble: 0.93 to 1.00 |
| `material.procedural` concrete | our noise ramp | Infinigen `concrete` | recognised as concrete: 0.21 to 0.70 |
| `product.material` gold | CSS "gold", no blue at all | Physically Based | colour error against measured gold: 15.3 to 2.1 |
| `product.material` polished_chrome | guessed | Physically Based | 5.7 to 3.2 |
| `product.material` copper | guessed | Physically Based | 2.4 to 1.7 |
| `product.material` brushed_aluminum | guessed | Physically Based | 0.6 to 0.4 |

- **Infinigen**, Princeton University, BSD-3-Clause, commit `3a33ea7191a9cece395eb572ee6136643b3c2a80`. `scripts/bake_infinigen_materials.py` runs its
  generators in its own Blender 4.2 and saves the finished node trees to `blender_addon/infinigen_materials.blend`. Its licence is beside that file and
  must stay there.
- **Physically Based**, CC0-1.0, commit `7fc6971e2b48141b257159de4cb3885458e0d1f4`. `scripts/update_measured_materials.py` writes
  `config/measured-materials.json`: 105 real materials, each usable by name in `product.material`. Liquids whose colour depends on depth are left out.

![Before and after](images/materials-before-after.jpg)

How it was scored: one ball and one cube under the same lamps in Cycles; "recognised" is the probability that CLIP ViT-B/32 (laion400m) gives the right
word out of 16. Colour error is Delta E 2000 against reflectance computed from measured n and k (refractiveindex.info: Johnson, McPeak, Olmon,
Babar, Rakic) under D65.

Kept ours, because no candidate scored better: fabric, metal, glass, emissive, fog, fire. Infinigen's knits need real displacement and look flat without it.
