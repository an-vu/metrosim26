"""Deterministic tree placement in map coordinates (kilometres)."""

import math
from collections import defaultdict

import numpy as np

from metrosim26.datasets.baseline import _points_in_ring_array
from metrosim26.datasets.canopy import HEIGHT, read_block, sources
from metrosim26.datasets.osm import _tag_number
from metrosim26.runtime import report_progress
from metrosim26.workers import (
    _bbox,
    _point_in_polygon,
    _point_segment_distance2,
    prepare_spatial_index,
)


def _sample(raster, cfg, grid, xs, ys):
    """Group the samples by TIFF block so only one decoded block is resident."""
    lon = grid.center_lon + xs / (111.320 * grid.cos_lat)
    lat = grid.center_lat + ys / 110.574
    px, py = (np.floor(v).astype(np.int64) for v in raster.pixels(lon, lat))
    tx, u = np.divmod(px, raster.width)
    ty, v = np.divmod(py, raster.width)
    block = (v // raster.block) * raster.across + u // raster.block
    keys = (ty * 1024 + tx) * raster.across**2 + block
    order = np.argsort(keys)
    values = np.full(len(xs), -1, dtype=np.int16)
    for take in np.split(order, np.flatnonzero(np.diff(keys[order])) + 1):
        if not len(take):
            continue
        i = take[0]
        data = read_block(raster, cfg, (tx[i], ty[i], block[i]))
        if data is not None:
            values[take] = data[v[take] % raster.block, u[take] % raster.block]
    return values


def _woods(woods, xs, ys):
    selected = np.zeros(len(xs), dtype=bool)
    for polygon in woods:
        a, b, c, d = _bbox(polygon["outer"])
        take = np.flatnonzero((xs >= a) & (xs <= c) & (ys >= b) & (ys <= d))
        if not len(take):
            continue
        inside = _points_in_ring_array(xs[take], ys[take], polygon["outer"])
        for hole in polygon.get("holes", []):
            inside &= ~_points_in_ring_array(xs[take], ys[take], hole)
        selected[take[inside]] = True
    return selected


def _family(tags):
    name = " ".join(
        str(tags.get(k, "")) for k in ("genus", "species", "taxon", "leaf_type")
    ).lower()
    if any(t in name for t in ("palm", "phoenix", "cocos", "arecaceae", "syagrus", "washingtonia")):
        return 2
    if any(t in name for t in ("needleleaved", "pinus", "picea", "abies", "cedrus", "larix")):
        return 1
    return 0 if "broadleaved" in name else -1


def _mapped(baseline, radius):
    for feature in baseline.get("trees", []):
        yield *feature["point"], feature["tags"], 0
    for row in baseline.get("tree_rows", []):
        points = row["points"]
        spacing = max(0.003, min(0.05, _tag_number(row["tags"].get("spacing"), 8) / 1000))
        offset = 0.0
        for a, b in zip(points, points[1:]):
            length = math.dist(a, b)
            if length == 0:
                continue
            # Do not iterate over distant portions of long, partially visible ways.
            if _point_segment_distance2((0, 0), a, b) <= radius**2:
                for t in np.arange(offset, length, spacing) / length:
                    yield a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]), row["tags"], 1
            offset = (offset - length) % spacing


def _inferred(cfg, grid, baseline, used):
    """Use a jittered, center-anchored lattice. Never fill parks just because they are parks."""
    radius = cfg["study_radius_km"]
    step = max(0.0075, radius / 600)
    extent = math.ceil(radius / step)
    woods = [p for f in baseline["land"] if f["kind"] == "wood" for p in f["polygons"]]
    for start in range(-extent, extent, 160):
        iy, ix = np.mgrid[start : min(start + 160, extent), -extent:extent]
        # Hash lattice indices rather than consuming a radius-dependent random stream.
        key = ((ix * 73856093) ^ (iy * 19349663) ^ int(cfg["seed"])) & 0xFFFFFFFF
        key = ((key ^ (key >> 16)) * 0x45D9F3B) & 0xFFFFFFFF
        key ^= key >> 16
        xs = (ix + 0.18 + 0.64 * (key & 65535) / 65536) * step
        ys = (iy + 0.18 + 0.64 * (key >> 16) / 65536) * step
        inside = xs**2 + ys**2 <= radius**2
        xs, ys = xs[inside], ys[inside]
        height = np.zeros(len(xs), dtype=float)
        source = np.full(len(xs), -1, dtype=np.int8)
        for raster in sources(cfg):
            take = np.flatnonzero(source == -1)
            if not len(take):
                break
            values = _sample(raster, cfg, grid, xs[take], ys[take])
            valid = (values >= 0) & (values < 255)
            if raster != HEIGHT:
                valid &= values != 0
            if valid.any():
                used.add(raster.name)
            source[take[valid]] = 0
            if raster == HEIGHT:
                trees = valid & (values >= 3) & (values <= 100)
                source[take[trees]] = 2
                height[take[trees]] = values[trees]
            else:
                source[take[values == 10]] = 3
        missing = np.flatnonzero(source == -1)
        if len(missing) and woods:
            source[missing[_woods(woods, xs[missing], ys[missing])]] = 4
        for i in np.flatnonzero(source > 0):
            yield float(xs[i]), float(ys[i]), float(height[i]), int(source[i])


def export_trees(cfg, grid, baseline, geography, directory):
    """Return one compact point buffer, independent of materials and camera style."""
    radius = cfg["study_radius_km"]
    # Preserve normal growth exclusions elsewhere. A tree is allowed inside a park.
    exclusions = {
        "buildings": baseline["buildings"],
        "roads": baseline["roads"],
        "land": [f for f in baseline["land"] if f["kind"] == "water"],
    }
    index = prepare_spatial_index(exclusions, grid)
    occupied = defaultdict(list)
    records = []
    used = set()
    counts = [0] * 5
    inner = cfg.get("tree_inner_radius_km", 0)
    edge = math.cos(math.pi / 96)
    latitude = abs(grid.center_lat)

    def place(x, y, height, family, source):
        distance = math.hypot(x, y)
        if distance > radius or distance < inner * edge:
            return
        angle = math.atan2(y, x) % (math.pi / 48)
        radial = distance * math.cos(min(angle, math.pi / 48 - angle))
        if radial > radius * edge or (inner and radial <= inner * edge):
            return
        bucket = index["cells"].get(grid.index(x, y))
        if bucket:
            for n in bucket["polygons"]:
                a, b, c, d = index["polygon_bounds"][n]
                if a <= x <= c and b <= y <= d and _point_in_polygon(x, y, index["polygons"][n]):
                    return
            for n in bucket["segments"]:
                a, b, width = index["segments"][n]
                if _point_segment_distance2((x, y), a, b) <= width**2:
                    return
        if geography.segments:
            cell = (math.floor(x / geography.spacing), math.floor(y / geography.spacing))
            for poly in geography.sea_cells.get(cell, ()):
                if _point_in_polygon(x, y, poly):
                    return
        ix, iy = math.floor(x / 0.005), math.floor(y / 0.005)
        # Explicit OSM points win over row interpolation and canopy estimates.
        clearance = 0.0004 if source == 0 else 0.003 if source == 1 else 0.005
        for i in range(ix - 1, ix + 2):
            for j in range(iy - 1, iy + 2):
                if any(
                    (x - u) ** 2 + (y - v) ** 2 < clearance**2 for u, v in occupied.get((i, j), ())
                ):
                    return
        if source < 2:
            occupied[ix, iy].append((x, y))
        key = (
            round(x * 1e6) * 73856093 ^ round(y * 1e6) * 19349663 ^ int(cfg["seed"])
        ) & 0xFFFFFFFF
        rng = ((key ^ (key >> 16)) * 2654435761) & 0xFFFFFFFF
        if family < 0:
            mix = (rng & 1023) / 1024
            if latitude < 26:
                family = 2 if mix < 0.22 else 0
            else:
                family = int(mix < min(0.85, 0.10 + max(0, latitude - 38) * 0.032))
        if height <= 0:
            height = (7 + ((rng >> 10) & 255) / 23) * (1.25 if family == 1 else 1)
        height = min(100, max(1, height)) * 0.001
        z = geography.surface_height(x, y)
        records.append(
            (x, y, z, height, family, ((rng >> 18) & 3), key / 2**32, rng / 2**32, source)
        )
        counts[source] += 1
        if len(records) % 10000 == 0:
            report_progress("preparing_scene", f"Placing {len(records):,} trees")

    for x, y, tags, source in _mapped(baseline, radius):
        place(x, y, _tag_number(tags.get("height"), 0), _family(tags), source)
    for x, y, height, source in _inferred(cfg, grid, baseline, used):
        place(x, y, height, -1, source)
    points = np.asarray(records, dtype=np.float32).reshape(-1, 9)
    np.save(directory / "trees.npy", points, allow_pickle=False)
    return {
        "file": "trees.npy",
        "count": len(points),
        "sources": sorted(used),
        "counts": dict(zip(("mapped", "rows", "canopy", "worldcover", "woodland"), counts)),
        "max_z": float(np.max(points[:, 2] + points[:, 3])) if len(points) else 0.0,
    }
