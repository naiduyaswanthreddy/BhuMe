#!/usr/bin/env python3
"""Conservative boundary correction for a BhuMe village bundle.

The method is intentionally classical and unsupervised:

1. Build an edge-confidence raster from the supplied imagery, optionally boosted by
   the supplied boundary-hint raster.
2. Estimate a coarse village-wide translation by asking which shift makes a sample
   of official plot borders land on strong image edges.
3. For each plot, search local translations around that village shift, then only
   correct plots whose best match is strong, sharp, and plausible. Otherwise flag
   them and keep the official geometry.

Run:
    uv run predict.py data/<village_slug>
"""

from __future__ import annotations

import argparse
import math
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.transform import rowcol
from rasterio.warp import reproject
from scipy.ndimage import gaussian_filter
from shapely.affinity import translate
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon

from bhume import load, score, write_predictions
from bhume.geo import open_imagery


@dataclass(frozen=True)
class ShiftScore:
    dx: float
    dy: float
    edge_score: float
    adjusted_score: float
    coverage: float


@dataclass(frozen=True)
class PlotDecision:
    plot_number: str
    status: str
    dx: float
    dy: float
    confidence: float | None
    method_note: str


def _finite_percentile_scale(values: np.ndarray, lo: float = 5, hi: float = 98) -> np.ndarray:
    arr = values.astype("float32", copy=False)
    finite = arr[np.isfinite(arr)]
    if finite.size == 0:
        return np.zeros(arr.shape, dtype="float32")
    p_lo, p_hi = np.percentile(finite, [lo, hi])
    if p_hi <= p_lo:
        return np.zeros(arr.shape, dtype="float32")
    return np.clip((arr - p_lo) / (p_hi - p_lo), 0, 1).astype("float32")


def build_edge_layer(src: rasterio.io.DatasetReader, boundaries_path: Path | None) -> np.ndarray:
    """Return a 0..1 raster where high values are likely field boundaries."""
    rgb = src.read([1, 2, 3]).astype("float32")
    gray = 0.2989 * rgb[0] + 0.5870 * rgb[1] + 0.1140 * rgb[2]
    gray = _finite_percentile_scale(gray)

    # A small blur suppresses crop texture while retaining bunds and roads.
    smooth = gaussian_filter(gray, sigma=1.0)
    gy, gx = np.gradient(smooth)
    edges = _finite_percentile_scale(np.hypot(gx, gy), lo=50, hi=99)

    if boundaries_path is None:
        return edges

    with rasterio.open(boundaries_path) as bsrc:
        hints = np.zeros((src.height, src.width), dtype="float32")
        reproject(
            source=rasterio.band(bsrc, 1),
            destination=hints,
            src_transform=bsrc.transform,
            src_crs=bsrc.crs,
            dst_transform=src.transform,
            dst_crs=src.crs,
            dst_nodata=0,
            resampling=Resampling.bilinear,
        )
    hints = _finite_percentile_scale(hints, lo=50, hi=99)
    return np.maximum(edges, 0.85 * hints).astype("float32")


def _iter_boundary_lines(geom) -> Iterable[LineString]:
    if geom is None or geom.is_empty:
        return
    if isinstance(geom, Polygon):
        yield LineString(geom.exterior.coords)
        for ring in geom.interiors:
            yield LineString(ring.coords)
    elif isinstance(geom, MultiPolygon):
        for part in geom.geoms:
            yield from _iter_boundary_lines(part)
    elif isinstance(geom, LineString):
        yield geom
    elif isinstance(geom, MultiLineString):
        yield from geom.geoms


def boundary_sample_points(geom, spacing_m: float) -> tuple[np.ndarray, np.ndarray]:
    xs: list[float] = []
    ys: list[float] = []
    for line in _iter_boundary_lines(geom):
        length = line.length
        if length <= 0:
            continue
        n = max(8, int(math.ceil(length / spacing_m)))
        for d in np.linspace(0, length, n, endpoint=False):
            p = line.interpolate(float(d))
            xs.append(float(p.x))
            ys.append(float(p.y))
    if not xs:
        return np.array([], dtype="float32"), np.array([], dtype="float32")
    return np.asarray(xs, dtype="float32"), np.asarray(ys, dtype="float32")


def edge_support(
    edge_layer: np.ndarray,
    transform,
    xs: np.ndarray,
    ys: np.ndarray,
    dx: float,
    dy: float,
) -> tuple[float, float]:
    if xs.size == 0:
        return 0.0, 0.0
    shifted_xs = xs + dx
    shifted_ys = ys + dy
    rows, cols = rowcol(transform, shifted_xs, shifted_ys, op=np.floor)
    rows = np.asarray(rows, dtype="int64")
    cols = np.asarray(cols, dtype="int64")
    valid = (
        (rows >= 0)
        & (rows < edge_layer.shape[0])
        & (cols >= 0)
        & (cols < edge_layer.shape[1])
    )
    if not np.any(valid):
        return 0.0, 0.0

    vals = edge_layer[rows[valid], cols[valid]]
    # Mean catches generally aligned boundaries; upper quartile rewards a few
    # crisp field edges without letting one road dominate the whole plot.
    support = 0.65 * float(vals.mean()) + 0.35 * float(np.percentile(vals, 75))
    return support, float(valid.mean())


def candidate_grid(center_dx: float, center_dy: float, radius_m: float, step_m: float) -> list[tuple[float, float]]:
    offsets = np.arange(-radius_m, radius_m + 0.001, step_m)
    candidates = [(center_dx + float(dx), center_dy + float(dy)) for dx in offsets for dy in offsets]
    candidates.append((0.0, 0.0))
    return candidates


def score_candidates(
    edge_layer: np.ndarray,
    transform,
    xs: np.ndarray,
    ys: np.ndarray,
    candidates: list[tuple[float, float]],
    prior_dx: float,
    prior_dy: float,
    prior_radius_m: float,
    prior_weight: float,
) -> list[ShiftScore]:
    scored: list[ShiftScore] = []
    for dx, dy in candidates:
        edge_score, coverage = edge_support(edge_layer, transform, xs, ys, dx, dy)
        prior_dist = math.hypot(dx - prior_dx, dy - prior_dy)
        prior_penalty = prior_weight * min(1.0, prior_dist / max(prior_radius_m, 1.0))
        scored.append(
            ShiftScore(
                dx=dx,
                dy=dy,
                edge_score=edge_score,
                adjusted_score=edge_score - prior_penalty,
                coverage=coverage,
            )
        )
    return sorted(scored, key=lambda s: s.adjusted_score, reverse=True)


def area_sanity(row) -> tuple[float, str | None]:
    """Return a confidence multiplier and optional flag reason from area records."""
    map_area = row.get("map_area_sqm")
    recorded = row.get("recorded_area_sqm")
    pot_kharaba = row.get("pot_kharaba_ha")

    def is_number(value) -> bool:
        try:
            return value is not None and np.isfinite(float(value))
        except (TypeError, ValueError):
            return False

    if not is_number(recorded) or float(recorded) <= 0:
        return 0.85, None

    total_recorded = float(recorded)
    if is_number(pot_kharaba):
        total_recorded += float(pot_kharaba) * 10_000.0
    if total_recorded <= 0 or not is_number(map_area):
        return 0.85, None

    ratio = float(map_area) / total_recorded
    if 0.65 <= ratio <= 1.55:
        return 1.0, None
    if 0.45 <= ratio <= 2.10:
        return 0.75, None
    return 0.45, f"area mismatch map/record={ratio:.2f}"


def choose_global_shift(
    plots_raster_crs: gpd.GeoDataFrame,
    edge_layer: np.ndarray,
    transform,
    spacing_m: float,
    max_sample: int = 180,
) -> tuple[float, float]:
    """Estimate a village-level translation from a representative plot sample."""
    valid = plots_raster_crs[~plots_raster_crs.geometry.is_empty].copy()
    if len(valid) > max_sample:
        # Evenly spaced sample by area rank gives both small and large parcels a voice.
        valid = valid.assign(_area=valid.geometry.area).sort_values("_area")
        idx = np.linspace(0, len(valid) - 1, max_sample).round().astype(int)
        valid = valid.iloc[idx]

    sampled_boundaries = [
        boundary_sample_points(geom, spacing_m=spacing_m * 2.0)
        for geom in valid.geometry
    ]
    candidates = candidate_grid(0.0, 0.0, radius_m=28.0, step_m=4.0)
    totals: list[tuple[float, float, float]] = []
    for dx, dy in candidates:
        scores = []
        for xs, ys in sampled_boundaries:
            support, coverage = edge_support(edge_layer, transform, xs, ys, dx, dy)
            if coverage > 0.75:
                scores.append(support)
        totals.append((float(statistics.median(scores)) if scores else 0.0, dx, dy))
    _, dx, dy = max(totals, key=lambda t: t[0])
    return dx, dy


def _neighbor_prior(raw: dict[str, ShiftScore], centroids: gpd.GeoSeries, plot_number: str) -> tuple[float, float]:
    target = centroids.loc[plot_number]
    distances = centroids.distance(target)
    nearby = distances[(distances > 0) & (distances <= 450)].sort_values().head(12)
    shifts = [raw[pn] for pn in nearby.index if pn in raw and raw[pn].edge_score >= 0.28]
    if len(shifts) < 3:
        return raw[plot_number].dx, raw[plot_number].dy
    return statistics.median(s.dx for s in shifts), statistics.median(s.dy for s in shifts)


def confidence_from_evidence(
    best: ShiftScore,
    runner_up: ShiftScore,
    official_score: float,
    global_dx: float,
    global_dy: float,
    area_factor: float,
) -> float:
    gain = max(0.0, best.edge_score - official_score)
    sharpness = max(0.0, best.adjusted_score - runner_up.adjusted_score)
    shift_m = math.hypot(best.dx, best.dy)
    global_consistency = math.exp(-math.hypot(best.dx - global_dx, best.dy - global_dy) / 18.0)
    shift_reasonable = math.exp(-max(0.0, shift_m - 35.0) / 15.0)

    raw = (
        0.35 * min(1.0, best.edge_score / 0.55)
        + 0.25 * min(1.0, gain / 0.10)
        + 0.20 * min(1.0, sharpness / 0.035)
        + 0.10 * global_consistency
        + 0.10 * shift_reasonable
    )
    return float(np.clip(0.05 + 0.90 * raw * area_factor, 0.0, 1.0))


def decide_plot(
    plot_number: str,
    row,
    best: ShiftScore,
    runner_up: ShiftScore,
    official_score: float,
    global_dx: float,
    global_dy: float,
) -> PlotDecision:
    area_factor, area_reason = area_sanity(row)
    confidence = confidence_from_evidence(best, runner_up, official_score, global_dx, global_dy, area_factor)
    gain = best.edge_score - official_score
    sharpness = best.adjusted_score - runner_up.adjusted_score
    shift_m = math.hypot(best.dx, best.dy)

    reasons: list[str] = []
    if best.coverage < 0.80:
        reasons.append("low raster coverage")
    if best.edge_score < 0.30:
        reasons.append("weak edge support")
    if gain < 0.025:
        reasons.append("little improvement over official")
    if sharpness < 0.010:
        reasons.append("ambiguous edge peak")
    if shift_m > 45:
        reasons.append(f"large shift {shift_m:.1f}m")
    if area_reason and area_factor < 0.6:
        reasons.append(area_reason)
    if confidence < 0.42:
        reasons.append(f"low confidence {confidence:.2f}")

    if reasons:
        return PlotDecision(
            plot_number=plot_number,
            status="flagged",
            dx=0.0,
            dy=0.0,
            confidence=None,
            method_note="flagged: " + "; ".join(reasons[:3]),
        )

    note = (
        f"local edge match, shift=({best.dx:.1f}m,{best.dy:.1f}m), "
        f"edge={best.edge_score:.2f}, gain={gain:.2f}"
    )
    return PlotDecision(
        plot_number=plot_number,
        status="corrected",
        dx=best.dx,
        dy=best.dy,
        confidence=round(confidence, 3),
        method_note=note,
    )


def predict(village_dir: str | Path) -> gpd.GeoDataFrame:
    village = load(village_dir)
    with open_imagery(village.imagery_path) as src:
        edge_layer = build_edge_layer(src, village.boundaries_path)
        pixel_size = abs(src.transform.a)
        spacing_m = max(2.0, pixel_size * 2.5)
        plots_r = village.plots.to_crs(src.crs)

        print(f"Loaded {village.slug}: {len(plots_r)} plots")
        print(f"  edge layer: {edge_layer.shape[1]}x{edge_layer.shape[0]}, spacing={spacing_m:.1f}m")

        global_dx, global_dy = choose_global_shift(plots_r, edge_layer, src.transform, spacing_m)
        print(f"  global shift estimate: dx={global_dx:.1f}m dy={global_dy:.1f}m")

        raw_best: dict[str, ShiftScore] = {}
        samples: dict[str, tuple[np.ndarray, np.ndarray, float]] = {}
        local_candidates = candidate_grid(global_dx, global_dy, radius_m=14.0, step_m=2.0)

        for pn, row in plots_r.iterrows():
            xs, ys = boundary_sample_points(row.geometry, spacing_m=spacing_m)
            official_score, _ = edge_support(edge_layer, src.transform, xs, ys, 0.0, 0.0)
            samples[pn] = (xs, ys, official_score)
            scored = score_candidates(
                edge_layer,
                src.transform,
                xs,
                ys,
                local_candidates,
                prior_dx=global_dx,
                prior_dy=global_dy,
                prior_radius_m=16.0,
                prior_weight=0.020,
            )
            raw_best[pn] = scored[0]

        centroids = plots_r.geometry.centroid
        decisions: list[PlotDecision] = []
        for pn, row in plots_r.iterrows():
            xs, ys, official_score = samples[pn]
            prior_dx, prior_dy = _neighbor_prior(raw_best, centroids, pn)
            candidates = candidate_grid(prior_dx, prior_dy, radius_m=10.0, step_m=2.0)
            candidates.extend(candidate_grid(global_dx, global_dy, radius_m=6.0, step_m=2.0))
            scored = score_candidates(
                edge_layer,
                src.transform,
                xs,
                ys,
                candidates,
                prior_dx=prior_dx,
                prior_dy=prior_dy,
                prior_radius_m=12.0,
                prior_weight=0.018,
            )
            decision = decide_plot(
                str(pn),
                village.plots.loc[pn],
                scored[0],
                scored[1] if len(scored) > 1 else scored[0],
                official_score,
                global_dx,
                global_dy,
            )
            decisions.append(decision)

    pred_r = plots_r.copy()
    pred_r["status"] = "flagged"
    pred_r["confidence"] = np.nan
    pred_r["method_note"] = ""

    for decision in decisions:
        pred_r.at[decision.plot_number, "status"] = decision.status
        pred_r.at[decision.plot_number, "method_note"] = decision.method_note
        if decision.status == "corrected":
            pred_r.at[decision.plot_number, "geometry"] = translate(
                pred_r.at[decision.plot_number, "geometry"],
                xoff=decision.dx,
                yoff=decision.dy,
            )
            pred_r.at[decision.plot_number, "confidence"] = decision.confidence

    preds = pred_r.to_crs("EPSG:4326")
    return preds[["plot_number", "status", "confidence", "method_note", "geometry"]]


def main() -> None:
    parser = argparse.ArgumentParser(description="Write BhuMe boundary predictions for a village bundle.")
    parser.add_argument("village_dir", help="Path to data/<village_slug>")
    parser.add_argument(
        "--score",
        action="store_true",
        help="Print the public-example score when example_truths.geojson is present.",
    )
    args = parser.parse_args()

    village_dir = Path(args.village_dir)
    preds = predict(village_dir)
    out = write_predictions(village_dir / "predictions.geojson", preds)
    corrected = int((preds["status"] == "corrected").sum())
    flagged = int((preds["status"] == "flagged").sum())
    print(f"  wrote {len(preds)} predictions -> {out}")
    print(f"  coverage: {corrected} corrected + {flagged} flagged")

    if args.score:
        village = load(village_dir)
        if village.example_truths is None:
            print("  no example_truths.geojson found; skipping score")
        else:
            print()
            print(score(preds, village))


if __name__ == "__main__":
    main()
