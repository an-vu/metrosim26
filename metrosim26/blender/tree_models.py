"""Original procedural trees. Each mesh has its root at zero and is one unit tall."""

import math
import random

from mathutils import Vector

TAU = math.tau


def radial(angle, radius, height):
    return Vector((math.cos(angle) * radius, math.sin(angle) * radius, height))


class Crown:
    def __init__(self, detail, family, variant):
        self.vertices = []
        self.faces = []
        self.slots = []
        self.detail = detail
        self.random = random.Random(f"MetroSim26/{family}/{variant}")
        if family == 2:
            self.palm()
        elif family == 1:
            self.conifer()
        else:
            self.broadleaf()

    def face(self, vertices, slot):
        self.faces.append(tuple(vertices))
        self.slots.append(slot)

    def branch(self, a, b, bottom, top):
        axis = (b - a).normalized()
        u = axis.orthogonal().normalized()
        v = axis.cross(u)
        count = 7 if self.detail == 2 else 5
        start = len(self.vertices)
        for center, radius in ((a, bottom), (b, top)):
            for k in range(count):
                t = TAU * k / count
                self.vertices.append(center + radius * (math.cos(t) * u + math.sin(t) * v))
        for k in range(count):
            i, j = start + k, start + (k + 1) % count
            self.face((i, j, j + count, i + count), 0)
        self.face(reversed(range(start, start + count)), 0)
        self.face(range(start + count, start + 2 * count), 0)

    def cluster(self, center, radius, tall, slot):
        # A smooth oval for the map symbol, faceted irregular lobes at middle distances.
        sides, rings = (10, 6) if not self.detail else (7, 4)
        bottom = len(self.vertices)
        self.vertices.append(center - Vector((0, 0, tall)))
        for j in range(1, rings):
            t = math.pi * j / rings
            for k in range(sides):
                r = radius * math.sin(t)
                if self.detail:
                    r *= self.random.uniform(0.8, 1.18)
                self.vertices.append(
                    center + radial(TAU * (k + 0.5 * (j % 2)) / sides, r, -tall * math.cos(t))
                )
        top = len(self.vertices)
        self.vertices.append(center + Vector((0, 0, tall)))
        for k in range(sides):
            i, j = bottom + 1 + k, bottom + 1 + (k + 1) % sides
            self.face((bottom, j, i), slot)
            for row in range(rings - 2):
                self.face((i, j, j + sides, i + sides), slot)
                i, j = i + sides, j + sides
            self.face((i, j, top), slot)

    def leaf(self, a, b, width, slot):
        tangent = (b - a).cross(Vector((0, 0, 1))).normalized() * width
        mid = a.lerp(b, 0.49)
        start = len(self.vertices)
        self.vertices.extend(
            (a, mid + tangent, b, mid - tangent, mid + Vector((0, 0, width * 0.4)))
        )
        for i in range(4):
            self.face((start + i, start + (i + 1) % 4, start + 4), slot)

    def broadleaf(self):
        self.branch(Vector(), Vector((0, 0, 0.68)), 0.027, 0.011)
        if not self.detail:
            self.cluster(Vector((0, 0, 0.64)), 0.32, 0.36, 1)
            return
        rng = self.random
        for i in range(11):
            angle = i * 2.4
            center = radial(angle, 0.195 * (1 - (i / 11) ** 3), 0.44 + i * 0.042)
            base = Vector((0, 0, 0.24 + i * 0.035))
            self.branch(base, center, 0.013, 0.004)
            if self.detail == 1:
                self.cluster(center, 0.167, 0.165, 1 + i % 3)
                continue
            for j in range(8):
                tip = center + radial(
                    j * 2.4, rng.uniform(0.055, 0.135), rng.uniform(-0.035, 0.105)
                )
                self.branch(center, tip, 0.005, 0.0014)
                for k in range(7):
                    end = tip + radial(k * 2.4, rng.uniform(0.035, 0.085), rng.uniform(-0.06, 0.08))
                    self.branch(tip, end, 0.0017, 0.0006)
                    for m in range(10):
                        root = tip.lerp(end, 0.3 + 0.07 * m)
                        p = root + radial(
                            m * 2.4 + k, rng.uniform(0.025, 0.052), rng.uniform(-0.024, 0.046)
                        )
                        self.leaf(root, p, rng.uniform(0.009, 0.018), 1 + rng.randrange(3))

    def conifer(self):
        self.branch(Vector(), Vector((0, 0, 0.98)), 0.022, 0.003)
        if not self.detail:
            for i in range(3):
                self.cluster(Vector((0, 0, 0.38 + i * 0.195)), 0.24 - i * 0.055, 0.23, 1)
            return
        layers = 7 if self.detail == 1 else 16
        for i in range(layers):
            t = i / layers
            base = Vector((0, 0, 0.22 + 0.76 * t))
            span = 0.25 * (1 - t) + 0.018
            for j in range(7):
                angle = i * 1.7 + j * TAU / 7
                tip = base + radial(angle, span * self.random.uniform(0.79, 1.1), -0.26 * span)
                if self.detail == 1:
                    self.leaf(base + Vector((0, 0, 0.12)), tip, span * 0.46, 1 + i % 3)
                else:
                    self.branch(base, tip, 0.006 * (1 - t) + 0.001, 0.0009)
                    for k in range(18):
                        root = base.lerp(tip, k / 18)
                        for sign in (-1, 1):
                            end = root + radial(
                                angle + sign * 0.88, span * (1 - k / 24) * 0.45, 0.025
                            )
                            self.leaf(
                                root, end, 0.011 * (1 - t) + 0.002, 1 + self.random.randrange(3)
                            )

    def palm(self):
        base = Vector()
        for i in range(8):
            end = Vector((0.055 * (i / 7) ** 2, 0, 0.85 * (i + 1) / 8))
            self.branch(base, end, 0.019, 0.016)
            base = end
        for i in range(13):
            angle = i * 2.4
            length = 0.32 - i * 0.01
            last = base
            steps = (3, 6, 16)[self.detail]
            for j in range(1, steps + 1):
                t = j / steps
                p = base + radial(angle, t * length, (0.28 + i * 0.014) * t - 0.40 * t * t)
                if self.detail < 2:
                    self.leaf(last, p, 0.046 * (1 - 0.55 * t), 1 + i % 3)
                else:
                    self.branch(last, p, 0.003, 0.0016)
                    for sign in (-1, 1):
                        for fraction in (0.2, 0.7):
                            a = last.lerp(p, fraction)
                            b = a + radial(angle + sign * 1.12, 0.065 * (1 - 0.65 * t), -0.03 * t)
                            self.leaf(a, b, 0.007, 1 + self.random.randrange(3))
                last = p

    def build(self, mesh, materials):
        height = max(v.z for v in self.vertices)
        mesh.from_pydata([tuple(v / height) for v in self.vertices], [], self.faces)
        for material in materials:
            mesh.materials.append(material)
        mesh.polygons.foreach_set("material_index", self.slots)
        if self.detail == 0:
            mesh.polygons.foreach_set("use_smooth", [True] * len(self.slots))
        mesh.update()
