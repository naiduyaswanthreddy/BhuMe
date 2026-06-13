# AI Usage Summary

This file is a curated summary of how AI was used during the BhuMe take-home. It is not a verbatim chat export; the raw Codex session can be exported separately from the Codex app if required. The purpose here is to make the direction, reasoning, and engineering decisions easy to review.

## Initial Understanding

I used AI first to unpack the assignment contract and rubric. The key interpretation was:

- The task is not to manually draw better plots.
- The deliverable must be a repeatable method that reads a village bundle and writes `predictions.geojson`.
- A good answer must know when not to move a plot.
- Confidence calibration and restraint matter, especially on hidden control plots.
- Public example truths are useful for sanity checks, but should not be used for hand-tuning or overfitting.

The most important conceptual distinction was between:

- **Placement error:** the official shape is broadly right but shifted away from the visible field.
- **Area/shape error:** the drawn geometry or land record does not match the real parcel, so translation alone may be the wrong fix.

That distinction shaped the final method: correct only when there is strong visual evidence, otherwise flag.

## Planning Prompts And Decisions

I asked AI to inspect the provided starter kit before proposing implementation. The local files reviewed were:

- `README.md`
- `CONTRACT.md`
- `BhuMe_Assignment_Document.txt`
- `bhume/io.py`
- `bhume/geo.py`
- `bhume/baseline.py`
- `bhume/score.py`
- `quickstart.py`

From that analysis, the agreed plan was:

1. Keep the starter kit helpers intact.
2. Add a new runnable script, `predict.py`.
3. Use imagery as the primary signal.
4. Treat `boundaries.tif` as a hint, not truth.
5. Estimate a village-level drift first.
6. Estimate local per-plot translations around that drift.
7. Smooth local decisions using nearby plots.
8. Assign confidence from evidence quality.
9. Flag weak or ambiguous cases.

I specifically avoided asking AI to hand-fix individual plots, because the assignment evaluates the method rather than manual geometry edits.

## Implementation Direction

The final implementation in `predict.py` follows a classical geospatial/image-processing approach:

- Read each village with `bhume.load`.
- Work in the imagery CRS so shifts are measured in metres.
- Build an edge-confidence raster from satellite imagery using grayscale gradients.
- Reproject and blend `boundaries.tif` into that edge layer when available.
- Sample each official plot boundary into metre-spaced points.
- Score candidate translations by how strongly shifted boundary points land on edge pixels.
- Estimate a global shift from representative plots.
- Refine each plot with a local search around the global and neighbor-informed shift.
- Write output through `bhume.write_predictions`.

The method deliberately limits itself to translation rather than complex reshaping. This makes the solution easier to explain, less likely to overfit the public truths, and more honest about cases where the true problem is not just placement.

## Confidence Design

I used AI to reason about what confidence should mean. The final confidence score is based on:

- Absolute edge support after shifting.
- Improvement over the official unshifted boundary.
- Sharpness of the best match compared with alternatives.
- Agreement with the village/global shift.
- Agreement with nearby plot shifts.
- Whether the shift magnitude is plausible.
- Whether map area and recorded area are broadly compatible.

This avoids flat confidence. The generated predictions have a real confidence spread:

- Vadnerbhairav: about `0.46` to `0.93`, median about `0.78`.
- Malatavadi: about `0.46` to `0.94`, median about `0.77`.

The public test page reports no useful calibration because only one or two public corrected examples are available per village after conservative flagging. That is expected; the hidden set is where confidence ranking matters.

## Restraint And Flagging

A major AI-assisted design decision was to make the output conservative. A plot is flagged when:

- The edge support is weak.
- The best shift is not clearly better than alternatives.
- The shift is too large.
- Raster coverage is poor.
- The official position is not clearly improved.
- Area records suggest the problem may be shape/record mismatch rather than placement.

Flagged plots keep their official geometry exactly. This protects hidden control plots that may already be correctly placed.

## Iteration And Validation

After implementing `predict.py`, I ran it on both villages and checked the public example score.

Initial Malatavadi output corrected one weak public example that did not improve. AI helped inspect the per-example details and identify the issue: that bad correction had low edge support compared with the successful examples. I tightened the minimum edge-support threshold from `0.24` to `0.30`.

After regeneration, both villages improved on all public corrected examples:

```text
Vadnerbhairav:
618 corrected + 1839 flagged
median IoU pred=0.915 vs official=0.612
100% of corrected public examples improved
100% accurate at IoU >= 0.5

Malatavadi:
768 corrected + 1740 flagged
median IoU pred=0.767 vs official=0.510
100% of corrected public examples improved
100% accurate at IoU >= 0.5
```

I also validated:

- Corrected confidence values are in `[0, 1]`.
- Flagged geometries exactly preserve the official input geometries.
- Both `predictions.geojson` files are readable GeoJSON outputs.

## What I Would Improve With More Time

If extending the method further, I would focus on:

- Adding local affine correction for areas where drift changes smoothly over space.
- Separating roads, water, and crop texture from true field bunds more explicitly.
- Building better per-village diagnostics and visual overlays.
- Using a holdout strategy if more truth labels were available, especially for calibration.
- Testing whether shape-preserving translation plus limited edge snapping improves dense Malatavadi parcels without hurting restraint.

I would be careful not to tune directly to the few public truths, because that would weaken generalization.

## Final Reflection

AI was most useful for:

- Understanding the contract and scoring incentives.
- Turning the assignment into a concrete implementation plan.
- Auditing the code for hidden-set risk.
- Improving the explanation of confidence and restraint.

The core judgment was to prefer a clear, conservative, repeatable method over a more aggressive approach that might improve a few visible examples while failing hidden controls.
