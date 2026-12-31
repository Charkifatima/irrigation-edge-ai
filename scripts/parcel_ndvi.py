"""Summarize small Sentinel-2 L2A windows from an Earth Search STAC response."""

import argparse
import csv
from datetime import date, datetime, time, timedelta, timezone
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from rasterio.windows import Window, from_bounds

CLEAR_LAND = (4, 5)
MAX_PIXELS = 10_000


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Les dates STAC doivent inclure leur fuseau.")
    return parsed


def read_scene(item, bbox):
    props = item["properties"]
    acquired = timestamp(props["datetime"])
    available = max(
        acquired,
        timestamp(props["created"]),
        *(timestamp(props[key]) for key in ("updated", "published") if props.get(key)),
    )
    assets = item["assets"]
    with (
        rasterio.open(assets["red"]["href"]) as red,
        rasterio.open(assets["nir"]["href"]) as nir,
        rasterio.open(assets["scl"]["href"]) as scl,
    ):
        if (red.crs, red.transform, red.shape) != (nir.crs, nir.transform, nir.shape):
            raise ValueError(f"Grilles rouge et proche infrarouge différentes : {item['id']}")
        bounds = transform_bounds("EPSG:4326", red.crs, *bbox)
        grid = from_bounds(*bounds, transform=red.transform)
        left, top = math.floor(grid.col_off), math.floor(grid.row_off)
        right = math.ceil(grid.col_off + grid.width)
        bottom = math.ceil(grid.row_off + grid.height)
        width, height = right - left, bottom - top
        if left < 0 or top < 0 or right > red.width or bottom > red.height:
            raise ValueError(f"La fenêtre doit être couverte par une seule tuile : {item['id']}")
        if not 0 < width * height <= MAX_PIXELS:
            raise ValueError(f"Fenêtre trop grande ou vide : {width} × {height} pixels.")
        window = Window(left, top, width, height)
        reflectance = []
        for key, dataset in (("red", red), ("nir", nir)):
            band = assets[key]["raster:bands"][0]
            values = dataset.read(1, window=window, masked=True).astype("float64")
            values = np.ma.masked_equal(values, band["nodata"]).filled(np.nan)
            reflectance.append(values * band["scale"] + band["offset"])
        red_values, nir_values = reflectance
        with WarpedVRT(
            scl,
            crs=red.crs,
            transform=red.window_transform(window),
            width=width,
            height=height,
            resampling=Resampling.nearest,
        ) as mask:
            scl_values = mask.read(1, masked=True).filled(0)

    denominator = nir_values + red_values
    valid = (
        np.isin(scl_values, CLEAR_LAND)
        & np.isfinite(red_values)
        & np.isfinite(nir_values)
        & (red_values >= 0)
        & (nir_values >= 0)
        & (denominator > 0)
    )
    count = int(np.count_nonzero(valid))
    mean = None
    if count:
        mean = float(np.mean((nir_values[valid] - red_values[valid]) / denominator[valid]))
    return {
        "scene_id": item["id"], "acquired_at": acquired, "available_at": available,
        "ndvi_mean": mean, "valid_pixels": count, "total_pixels": int(valid.size),
        "valid_fraction": count / valid.size,
    }


def daily_rows(scenes, start, end, parcel, max_age, min_coverage):
    local = ZoneInfo("Africa/Casablanca")
    while start <= end:
        cutoff = datetime.combine(start, time(6), tzinfo=local)
        eligible = [
            scene for scene in scenes
            if scene["available_at"] <= cutoff
            and scene["ndvi_mean"] is not None
            and scene["valid_fraction"] >= min_coverage
            and 0 <= (start - scene["acquired_at"].astimezone(local).date()).days <= max_age
        ]
        best = max(
            eligible,
            key=lambda s: (s["acquired_at"], s["valid_fraction"], s["scene_id"]),
            default=None,
        )
        yield {
            "parcel": parcel, "issue_date": start, "target_date": start + timedelta(days=1),
            "issue_at_utc": cutoff.astimezone(timezone.utc).isoformat(),
            "age_days": (start - best["acquired_at"].astimezone(local).date()).days if best else None,
            **(best or {}),
        }
        start += timedelta(days=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--bbox", nargs=4, type=float, required=True)
    parser.add_argument("--parcel", required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--max-age-days", type=int, default=7)
    parser.add_argument("--min-coverage", type=float, default=0.2)
    args = parser.parse_args()
    west, south, east, north = args.bbox
    if (
        not (-180 <= west < east <= 180 and -90 <= south < north <= 90)
        or not 0 <= (args.end - args.start).days < 366
        or args.max_age_days < 0
        or not 0 < args.min_coverage <= 1
    ):
        parser.error("Emprise, dates, âge maximal ou couverture invalides.")
    items = json.loads(args.catalog.read_text(encoding="utf-8"))["features"]
    if len(items) > 30:
        parser.error("Limiter le pilote à 30 scènes.")
    scenes = [read_scene(item, args.bbox) for item in items]
    fields = [
        "parcel", "issue_date", "target_date", "issue_at_utc", "age_days", "ndvi_mean",
        "valid_pixels", "total_pixels", "valid_fraction", "scene_id", "acquired_at",
        "available_at", "provenance", "bbox_wgs84", "resolution_m",
    ]
    with args.output.open("x", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        for row in daily_rows(
            scenes, args.start, args.end, args.parcel, args.max_age_days, args.min_coverage
        ):
            writer.writerow({
                **row,
                "provenance": "Earth Search Sentinel-2 L2A COG",
                "bbox_wgs84": " ".join(map(str, args.bbox)),
                "resolution_m": 10,
            })


if __name__ == "__main__":
    main()
