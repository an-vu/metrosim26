"""Read only intersecting blocks of the public CHMv2 and ESA WorldCover COGs.

Both products ship fixed grids of single-band, DEFLATE-compressed byte tiles.
This small reader deliberately accepts only those layouts. Each block is independently
validated and atomically cached so a cancelled download can resume offline.
"""

import http.client
import math
import os
import struct
import tempfile
import urllib.request
import zlib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from metrosim26.datasets.download import ssl_context
from metrosim26.runtime import report_progress

CHM = "https://dataforgood-fb-data.s3.amazonaws.com/forests/v2/global/dinov3_global_chm_v2_ml3/chm"
ESA = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map"
ERRORS = (OSError, ValueError, struct.error, zlib.error, http.client.HTTPException)


@dataclass(frozen=True)
class Raster:
    name: str
    width: int
    block: int

    def pixels(self, lon, lat):
        if self.name == "CHMv2":
            size = self.width * 1024
            y = np.arcsinh(np.tan(np.radians(lat))) / np.pi
            return (lon + 180) / 360 * size, (1 - y) * 0.5 * size
        return (lon + 180) * 12000, (90 - lat) * 12000

    def url(self, x, y):
        if self.name == "CHMv2":
            key = "".join(str(((x >> i) & 1) + 2 * ((y >> i) & 1)) for i in reversed(range(10)))
            return f"{CHM}/{key}.tif"
        lat, lon = 87 - 3 * y, 3 * x - 180
        tile = f"{'N' if lat >= 0 else 'S'}{abs(lat):02}{'E' if lon >= 0 else 'W'}{abs(lon):03}"
        return f"{ESA}/ESA_WorldCover_10m_2021_v200_{tile}_Map.tif"

    def blocks(self, cfg):
        lon, lat = cfg["study_center"]
        radius = cfg["study_radius_km"]
        dx = radius / (111.320 * math.cos(math.radians(lat)))
        dy = radius / 110.574
        left, top = self.pixels(lon - dx, lat + dy)
        right, bottom = self.pixels(lon + dx, lat - dy)
        for ty in range(math.floor(top / self.width), math.floor(bottom / self.width) + 1):
            for tx in range(math.floor(left / self.width), math.floor(right / self.width) + 1):
                first = max(0, math.floor((left - tx * self.width) / self.block))
                last = min(self.across - 1, math.floor((right - tx * self.width) / self.block))
                start = max(0, math.floor((top - ty * self.width) / self.block))
                end = min(self.across - 1, math.floor((bottom - ty * self.width) / self.block))
                for j in range(start, end + 1):
                    for i in range(first, last + 1):
                        yield tx, ty, j * self.across + i

    @property
    def across(self):
        return math.ceil(self.width / self.block)

    def path(self, cfg, tx, ty, index):
        return Path(cfg["cache_dir"]) / "Vegetation" / self.name / f"{tx}_{ty}" / f"{index}.z"

    def decode(self, data):
        decoder = zlib.decompressobj()
        pixels = decoder.decompress(data, self.block**2 + 1)
        if not decoder.eof or len(pixels) != self.block**2 or decoder.unused_data:
            raise ValueError("Damaged canopy block")
        return np.frombuffer(pixels, dtype=np.uint8).reshape(self.block, self.block)

    def directory(self, header):
        if header[:4] != b"II*\0":
            raise ValueError("Unsupported canopy TIFF byte order or version")
        offset = struct.unpack_from("<I", header, 4)[0]
        count = struct.unpack_from("<H", header, offset)[0]
        tags = {}
        for i in range(count):
            tag, kind, size, value = struct.unpack_from("<HHII", header, offset + 2 + 12 * i)
            tags[tag] = (kind, size, value)
        expected = {
            256: self.width,
            257: self.width,
            258: 8,
            259: 8,
            277: 1,
            322: self.block,
            323: self.block,
        }
        if any(tags.get(k, (0, 0, 0))[2] != v for k, v in expected.items()) or (
            317 in tags and tags[317][2] != 1
        ):
            raise ValueError("Unexpected canopy grid or compression")
        arrays = []
        for key in (324, 325):
            kind, size, pos = tags.get(key, (0, 0, 0))
            if kind != 4 or size != self.across**2:
                raise ValueError("Unexpected canopy block table")
            arrays.append(struct.unpack_from(f"<{size}I", header, pos))
        return list(zip(*arrays))


HEIGHT = Raster("CHMv2", 32768, 512)
COVER = Raster("WorldCover2021", 36000, 1024)


def sources(cfg):
    # Limit requests on continental-scale or high-latitude maps. WorldCover is 10 m.
    lat = cfg["study_center"][1]
    if cfg["study_radius_km"] <= 12 * math.cos(math.radians(lat)):
        yield HEIGHT
    yield COVER


def _range(url, start, size):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "MetroSim26/3 (local research visualization)",
            "Range": f"bytes={start}-{start + size - 1}",
        },
    )
    with urllib.request.urlopen(request, timeout=15, context=ssl_context()) as response:
        if response.status != 206 or not response.headers.get("Content-Range", "").startswith(
            f"bytes {start}-"
        ):
            raise ValueError("Server did not return the requested canopy range")
        data = response.read(size + 1)
    if len(data) != size:
        raise ValueError("Incomplete canopy range")
    return data


def _save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    f = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(f.name)
    try:
        with f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read_block(raster, cfg, key):
    path = raster.path(cfg, *key)
    try:
        return raster.decode(path.read_bytes())
    except ERRORS:
        return None


def prefetch_canopy(cfg, check_only=False):
    """Optional satellite inputs never block an otherwise usable OSM build."""
    for raster in sources(cfg):
        missing = defaultdict(list)
        for tx, ty, i in raster.blocks(cfg):
            key = (tx, ty, i)
            if read_block(raster, cfg, key) is not None:
                continue
            reuse = cfg.get("reuse_cache_dir")
            if reuse and not check_only:
                old = dict(cfg, cache_dir=reuse)
                block = read_block(raster, old, key)
                if block is not None:
                    _save(raster.path(cfg, *key), zlib.compress(block.tobytes()))
                    continue
            missing[tx, ty].append(i)
        if not missing:
            return raster.name
        if check_only:
            continue
        failures = 0
        total = sum(map(len, missing.values()))
        done = 0
        for (tx, ty), indices in missing.items():
            try:
                url = raster.url(tx, ty)
                table = raster.directory(_range(url, 0, 65536))
                # Adjacent blocks are contiguous within each COG row.
                while indices:
                    report_progress("downloading", f"Trees · {raster.name} · {done}/{total} blocks")
                    first = indices[0]
                    start = table[first][0]
                    count = 1
                    while count < len(indices) and indices[count] == first + count and count < 24:
                        count += 1
                    end = sum(table[indices[count - 1]])
                    if not 0 < end - start <= 32 * 1024**2:
                        raise ValueError("Invalid canopy tile range")
                    payload = _range(url, start, end - start)
                    for i in indices[:count]:
                        offset, length = table[i]
                        chunk = payload[offset - start : offset - start + length]
                        raster.decode(chunk)
                        _save(raster.path(cfg, tx, ty, i), chunk)
                        done += 1
                    del indices[:count]
            except ERRORS as exc:
                print(f"{raster.name} {tx}/{ty} unavailable: {exc}", flush=True)
                failures += 1
                if failures >= 3:
                    break
        if not failures:
            return raster.name
    return "OpenStreetMap"
