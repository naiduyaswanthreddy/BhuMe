# BhuMe Boundary Correction Solution

## What This Does

`predict.py` generates `predictions.geojson` for a downloaded village bundle. It reads:

- `input.geojson`
- `imagery.tif`
- optional `boundaries.tif`
- optional `example_truths.geojson` for local scoring only

The method is intentionally conservative. It corrects plots only when the imagery/boundary evidence is strong enough, and flags uncertain plots while preserving their official geometry.

## Method

The algorithm works in the imagery CRS so translation distances are measured in metres:

1. Build an edge-confidence raster from satellite imagery using grayscale gradients.
2. Reproject and blend `boundaries.tif` as a hint layer when available.
3. Estimate a coarse village-wide shift by testing which translation best aligns sampled official plot boundaries to strong edge pixels.
4. For each plot, search local translations around the global shift.
5. Smooth local decisions with nearby plot shifts, so isolated weak matches do not dominate.
6. Compute confidence from edge support, improvement over the official position, match sharpness, neighborhood/global consistency, shift size, and area sanity.
7. Emit:
   - `corrected` with shifted geometry and confidence when evidence is strong
   - `flagged` with original geometry when evidence is weak, ambiguous, too large, or area records suggest translation may not be enough

The public example truths are not used to fit the method. They are only used for the optional `--score` sanity check.

## Run

From this directory:

```powershell
.\.venv\Scripts\python.exe predict.py data\Vadnerbhairav --score
.\.venv\Scripts\python.exe predict.py data\Malatavadi --score
```

With `uv` installed, the intended portable command is:

```powershell
uv run predict.py data\Vadnerbhairav --score
uv run predict.py data\Malatavadi --score
```

## Current Output

Generated files:

- `data/Vadnerbhairav/predictions.geojson`
- `data/Malatavadi/predictions.geojson`

Latest public-example sanity scores:

```text
Vadnerbhairav:
618 corrected + 1839 flagged
median IoU pred=0.915 vs official=0.612
improved 1.000, accurate 1.000

Malatavadi:
768 corrected + 1740 flagged
median IoU pred=0.767 vs official=0.510
improved 1.000, accurate 1.000
```

The public examples are tiny, so they do not prove final quality. They are used as a smoke test that the method is moving plots in the right direction without hand-tuning to the examples. The hidden set is where calibration and restraint matter more.

## Confidence And Restraint

The output is deliberately not "move everything." Current correction rates are:

- Vadnerbhairav: 618 corrected, 1839 flagged
- Malatavadi: 768 corrected, 1740 flagged

Corrected confidence is non-flat:

- Vadnerbhairav: about 0.46 to 0.93, median about 0.78
- Malatavadi: about 0.46 to 0.94, median about 0.77

This is meant to protect hidden control plots: where the edge peak is ambiguous, weak, too large, or area records suggest a shape problem rather than a placement problem, the script flags the plot and keeps the official geometry.

## Video Talking Points

For the 5-minute walkthrough, emphasize:

- This is a method, not hand-edited geometry.
- The imagery is the primary signal; `boundaries.tif` only boosts likely field edges.
- The code searches translations in metre coordinates and prefers shifts consistent with nearby plots.
- Confidence is based on evidence quality, not a constant score.
- Flagging is an intentional answer when the problem looks like area/shape disagreement or weak visual evidence.
- The public truths were used only to sanity-check output, not to fit parameters plot-by-plot.

## Notes

- `boundaries.tif` is treated as a rough hint, not truth.
- Flat confidence is avoided; corrected plots receive evidence-based confidence values.
- Flagging is deliberate restraint, especially where the official geometry may already be good or where the edge evidence is ambiguous.
- For Malatavadi, the downloaded file was named `input (1).geojson`; it was copied to `input.geojson` so the starter loader can read the bundle.
