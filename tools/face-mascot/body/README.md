# The suited body, step by step

The monitor head, the skeleton and all clips stay those of the shipped `jambot-mascot.glb`; only body, hands and clothes are made here.
Source: Microsoft Rocketbox `Business_Male_03` (MIT, see `src/face/mascot/NOTICE-body.md`). Use one work folder `W` for everything.

1. `node unpack.mjs <jambot-mascot.glb> W/character-raw.glb`  (cwd = folder with the pinned deps of `add-pbr-ao.mjs`)
2. `blender -b -P extract.py -- Business_Male_03.fbx W/body.npz`
3. `python3 texture.py <the scan's Textures folder> W`  (colours, normal map)
4. `python3 fit.py W`  (JamBot's bone lengths and rest pose, weights by bone, smoother outline)
5. `node build-body.mjs W/character-raw.glb W/body.json W/color.webp W/normal.webp out.glb`

`fit.py` keeps the hands at a natural size, so the finger joints get new lengths; every other joint is untouched. Step 1 needs a file that
still has the joints under their own names (any version so far does).
