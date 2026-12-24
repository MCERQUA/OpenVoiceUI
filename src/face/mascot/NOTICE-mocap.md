# Motion-capture credit

**Retired:** he no longer does these three dances (`dances.js`, `RETIRED`): the engine does not load them. The recordings are still in
the shipped file, so the credit and the terms below still apply.

The three full-body dances in `jambot-mascot.glb` (`dance_hiphop`, `dance_groove`, `dance_goofy`) are baked from
motion-capture recordings of the CMU Graphics Lab Motion Capture Database (subject 15, trial 4). The shipped file carries only
baked joint rotations on the JamBot skeleton; the original recordings are not included.

> The data used in this project was obtained from mocap.cs.cmu.edu. The database was created with funding from NSF EIA-0196217.

Terms of use, from the database home page (http://mocap.cs.cmu.edu/): "This data is free for use in research projects. You may
include this data in commercially-sold products, but you may not resell this data directly, even in converted form." The dances are
part of this application and are not offered separately; do not extract the clips from the GLB and redistribute them as a data set.

Source takes (seconds into trial 4 of subject 15, 120 Hz, retargeted to the character at 30 Hz):

| clip | takes |
|------|-------|
| `dance_groove` | 109.0-110.6, 112.2-115.0, 134.4-139.3 |
| `dance_hiphop` | 98.5-103.5, 105.0-109.0 |
| `dance_goofy`  | 116.0-125.5, 98.5-103.0 |

The pieces are joined by 12-frame cross-fades at neutral stances, the feet are pinned to the floor while they are down with a
two-bone leg solve, hands are kept out of the monitor and the jacket, and the loop is solved as a ring so the legs do not snap at
the loop point.
