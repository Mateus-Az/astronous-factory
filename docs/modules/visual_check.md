# visual_check

Package `astronous.quality.visual_check`. Judges the evidence frames of a batch with numbers, not a model: no token cost, same answer every time.

## How it decides

For every scene in the catalog it reads `log.txt` and one frame, then applies these rules.

1. **Validation summary.** The log must hold the summary line (`validation_pattern`). Errors above zero fail the scene. A missing
   summary is never zero: the scene is `environment`, meaning capture again.
2. **Process exit.** A line matching `exit_pattern` (a non-zero code) fails the scene.
3. **Real frame.** Missing: `environment`. Unreadable, black, blown out or flat: fail.
4. **Reference.** Against the last accepted batch, another resolution fails; otherwise the scene is `same` or `changed` by `noise`.
5. **Stability** (optional). A run of `count` consecutive frames, starting at the judged one, is compared neighbour by
   neighbour: the highest share of points that change by more than `threshold` LSB must stay at or below the scene's
   stored `baseline`. A missing frame of the run is `environment`; an unreadable one fails.
6. **Presence.** `region`: the box holds lit, contrasted content. `must_differ`: differs from another scene (or the reference).
   `must_match`: an option that is off leaves the frame within noise.
7. **Mode.** `block` scenes decide the verdict; `report` scenes only warn, so a new rule can start by reporting.

Verdict: a blocking failure gives `FAIL` (exit 1); else a blocking gap `ENVIRONMENT` (2); else `PASS` (0). Exit 3: bad configuration.

## Configuration

Packaged default: `default_catalog.yaml`. Your file, `$ASTRONOUS_HOME/config/visual_check.yaml` or `--catalog`, replaces the keys it
sets; an unknown key or a value of the wrong type is refused. A scene `id` names its capture folder, so it must be one
plain folder name (no slashes, not `.` or `..`).

```yaml
scenes:
  - id: dashboard
    settings: {APP_PANEL_MODEL: v2}
    presences:
      - {name: panel is drawn, kind: region, box: [0.6, 0.55, 1.0, 1.0], min_percent: 5, min_contrast: 0.02}
```

`frames` and `log` are path patterns under the captures folder. The catalog sets them for every scene and a scene may
override either. Placeholders: `{id}`, `{frame}`, and `{ext}` for a frame that may be `.png` or `.ppm`. The default is
`<id>/frames/frame-<n>.{ext}` and `<id>/log.txt`; a project with one flat file per scene sets them once:

```yaml
frames: '{id}.png'
log: '{id}.log'
scenes: [{id: dashboard}]
```

`stability` is off unless a scene sets it. `count` frames are read, starting at the judged frame, so the frames pattern
must hold `{frame}`; the scene's capture script has to write `count` consecutive frames.

```yaml
scenes:
  - id: fast-pan
    stability: {count: 4, threshold: 8, baseline: 12.5}
```

`baseline` is the highest share (in percent) of points that changed between neighbouring frames of an accepted run, and
`threshold` is the channel change in LSB that counts as a change. Run the check once, read `stability=<share>%` in the
report, and store that value with a margin for the scene. A noisy capture, or flicker and shimmer, changes more points
than the baseline and fails.

## In the running factory

Put the catalog under `rules.visual_check` in `astronous.yaml`; without it nothing is judged. When the `evidence` gate of a project
passed, the worker judges the scenes in the folder `captures` of the project (default `captures`) and adds `visual_check.md` and
`visual_check.json` to the evidence that a person sees.

```yaml
gates:
  shop-frames: {steps: {capture: [tools/capture, --out, shots]}, files: "shots/**/*"}
rules:
  visual_check:
    captures: shots
    scenes: [{id: cart}, {id: checkout, mode: report}]
```

`FAIL` fails the evidence with the report as the reason. `ENVIRONMENT`, or a capture that came with the repository, is no answer, so the
job runs again. A project that leaves no such folder is not judged. There is one catalog for all projects, and no reference frames yet.

## Use and API

```sh
python3 -m astronous.quality.visual_check plan --batch 12 --all-on-file features.env [--out plan.json]
python3 -m astronous.quality.visual_check check --batch 12 --captures DIR [--reference DIR] [--out DIR]
```

With the bundled catalog `--all-on-file` is required, because the scene `all-features` asks for `all_on`; without it `plan` exits 3.

Per scene: `<DIR>/<id>/log.txt` and `<DIR>/<id>/frames/frame-<n>.png` (or `.ppm`), or the `frames` and `log` patterns the
catalog sets. `check` writes `visual_check.json` and `visual_check.md` (up to 25 lines: failed scenes first, then missing
data, warnings and passed; the last line counts the scenes that did not fit). The JSON gives each scene a `stability`
object (`share`, `baseline`, `pairs`) when the check ran. Library: `catalog.load_catalog`, `plan.plan`,
`facts.read_facts`, `evaluate.evaluate` (pure), `report.to_dict`, `report.to_markdown`.

## Limits

- Pure-Python reader for 8-bit PNG (not interlaced) and binary PPM: about one second per 1080p frame. A frame whose
  pixels exceed 256 MiB, or whose data is longer than its header says, is refused as unreadable.
- Only the last 8 MiB of a log is read; a summary printed earlier is not seen.
- Frames are sampled to 480x270; a defect smaller than one sample is not seen.
- A stability run is judged on its worst pair and on all points, so one changed pixel out of many is diluted; a
  defect that covers a tiny part of the frame needs a `count` long enough to reach it, or a presence rule of its own.
- No contact sheet: drawing one needs an imaging library, which is not a dependency.
- Defaults are uncalibrated: tune `box` and `min_*` on real batches; start new rules in `report` mode.
