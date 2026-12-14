"""Offline world-grid, source priority, collision and stability checks."""

import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

import numpy as np

from metrosim26.config import circle_config, make_config
from metrosim26.datasets.canopy import COVER, HEIGHT, prefetch_canopy
from metrosim26.datasets.inputs import osm_inputs
from metrosim26.datasets.osm import parse_osm, parse_osm_elements
from metrosim26.geography import Geography
from metrosim26.geometry.vegetation import export_trees
from metrosim26.workers import Grid


class VegetationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cfg = circle_config(
            dict(make_config(), view_mode="MAP", include_trees=True, cache_dir=folder.name),
            -33.864,
            151.2167,
            0.13,
        )
        self.grid = Grid(self.cfg["bounds"], self.cfg["cell_km"])
        self.geo = Geography(self.cfg, self.grid)
        self.baseline = parse_osm([], self.grid)

    def export(self):
        layer = export_trees(self.cfg, self.grid, self.baseline, self.geo, self.root)
        points = np.load(self.root / layer["file"], allow_pickle=False)
        self.assertEqual(layer["count"], len(points))
        return points

    def fill(self, raster, value):
        for key in raster.blocks(self.cfg):
            path = raster.path(self.cfg, *key)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(zlib.compress(bytes([value]) * raster.block**2))

    def test_sources_cache_and_determinism(self):
        self.assertIn("S36E150", COVER.url(110, 41))
        self.assertIn("0213323330.tif", HEIGHT.url(238, 382))
        self.assertIn("tree_row", osm_inputs(self.cfg)[0].query)
        self.fill(COVER, 10)
        self.assertTrue((self.export()[:, 8] == 3).all())
        self.fill(HEIGHT, 0)
        self.assertEqual(len(self.export()), 0)
        self.fill(HEIGHT, 17)
        with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            self.assertEqual(prefetch_canopy(self.cfg), "CHMv2")
            before = self.export()
        self.assertGreater(len(before), 100)
        self.assertTrue(np.allclose(before[:, 3], 0.017))
        self.assertTrue(np.all(np.hypot(before[:, 0], before[:, 1]) <= 0.13))
        self.cfg.update(tree_style="BASIC", tree_scale=2, tree_density=10)
        np.testing.assert_array_equal(self.export(), before)
        self.cfg["tree_inner_radius_km"] = 0.08
        outer = self.export()
        self.assertGreater(len(outer), 0)
        self.assertLess(len(outer), len(before))
        self.assertGreater(np.min(np.hypot(outer[:, 0], outer[:, 1])), 0.0799)

    def test_unavailable_satellite_and_corrupted_cache(self):
        self.fill(COVER, 10)
        key = next(HEIGHT.blocks(self.cfg))
        path = HEIGHT.path(self.cfg, *key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"broken")
        with patch("metrosim26.datasets.canopy._range", side_effect=OSError("offline")):
            self.assertEqual(prefetch_canopy(self.cfg), COVER.name)
        points = self.export()
        self.assertGreater(len(points), 0)
        self.assertTrue((points[:, 8] == 3).all())

    def test_woodland_isolated_from_growth(self):
        features = [
            {"type": "node", "id": i, "lon": 151.2167 + x, "lat": -33.864 + y}
            for i, (x, y) in enumerate(((0, 0), (0.001, 0), (0.001, 0.001), (0, 0.001)), 1)
        ]
        features.append(
            {"type": "way", "id": 10, "nodes": [1, 2, 3, 4, 1], "tags": {"landuse": "forest"}}
        )
        self.baseline = parse_osm_elements(features, self.cfg, self.grid)
        self.assertGreater(len(self.export()), 0)
        growth = parse_osm_elements(features, dict(self.cfg, view_mode="GROWTH"), self.grid)
        self.assertFalse(growth["land"])
        self.assertNotIn("trees", growth)

    def test_osm_point_row_and_terrain(self):
        self.baseline = parse_osm(
            [
                {
                    "type": "node",
                    "id": 1,
                    "lon": 151.2167,
                    "lat": -33.864,
                    "tags": {"natural": "tree", "height": "40 ft", "genus": "Pinus"},
                },
                {"type": "node", "id": 2, "lon": 151.2175, "lat": -33.864},
                {"type": "way", "id": 3, "nodes": [1, 2], "tags": {"natural": "tree_row"}},
            ],
            self.grid,
        )
        self.geo.surface_height = lambda x, y: 0.04 + x * 0.1
        points = self.export()
        self.assertEqual(sum(points[:, 8] == 0), 1)
        self.assertGreater(sum(points[:, 8] == 1), 2)
        self.assertAlmostEqual(points[0, 3], 0.012192)
        self.assertEqual(points[0, 4], 1)
        self.assertTrue(np.allclose(points[:, 2], 0.04 + points[:, 0] * 0.1))
        self.assertTrue(np.all(points[1:, 0] > 0.004))

    def test_woodland_holes_roads_buildings_water_and_lawns(self):
        def box(left, right):
            return [(left, -0.15), (right, -0.15), (right, 0.15), (left, 0.15)]

        self.baseline["land"] = [
            {"kind": "park", "polygons": [{"outer": box(-0.15, 0.15)}]},
            {"kind": "water", "polygons": [{"outer": box(0.06, 0.09)}]},
        ]
        self.assertEqual(len(self.export()), 0)
        self.baseline["land"].append(
            {
                "kind": "wood",
                "polygons": [{"outer": box(-0.14, 0.14), "holes": [box(-0.09, -0.07)]}],
            }
        )
        self.baseline["buildings"] = [{"polygons": [{"outer": box(-0.04, -0.02)}]}]
        self.baseline["roads"] = [{"points": [(0.02, -0.14), (0.02, 0.14)], "width_km": 0.02}]
        points = self.export()
        self.assertGreater(len(points), 40)
        for low, high in [(-0.09, -0.07), (-0.04, -0.02), (0.01, 0.03), (0.06, 0.09)]:
            self.assertFalse(np.any((points[:, 0] >= low) & (points[:, 0] <= high)))
        self.assertTrue(np.all(points[:, 8] == 4))
