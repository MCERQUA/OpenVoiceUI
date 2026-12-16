# Mascot browser tools (development only)

They open the real front end (`index.html` served statically, `/api/*` answered with `{}`), switch the face to "AI Eyes Character"
and drive it with simulated music telemetry (`window.__musicTelemetry`). Needs `playwright` (Chromium) for Python; nothing here runs in CI.

- `ovu_measure.py <repo-root> out.json [styles]` steps the real rig through the `probe()` test hook (30 fps virtual time) and writes
  hips / knee / spine / waist / foot-slide numbers per song style. Run it on two checkouts to compare them.
- `ovu_record.py <repo-root> <outdir> <tag> [styles] [sizes]` records 6 s of the real face per style at desktop and phone size.
- `ovu_fps.py <repo-a> <repo-b> out.json [rounds]` alternates the two checkouts and compares the frame rate.

The headless node tests of the same behaviour are `tests/test_mascot_rev11_mocap_dance.py` + `tests/js/mascot-harness.mjs`.
