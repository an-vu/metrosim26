"""Geometry Nodes tree instancing and live view-dependent detail."""

import math

import numpy as np

from .presentation import _new_material

try:
    import bpy
except ModuleNotFoundError:
    bpy = None


def _value(group, name, value):
    socket = group.nodes[name].outputs[0]
    if not math.isclose(socket.default_value, value, abs_tol=1e-6):
        socket.default_value = value


def settings_changed(settings, context):
    scene = settings.id_data
    group = scene.get("metrosim26_trees")
    if not group:
        return
    mode = {"ADAPTIVE": -1, "BASIC": 0, "LOW_POLY": 1, "REALISTIC": 2}[settings.tree_style]
    _value(group, "Style", mode)
    _value(group, "Scale", settings.tree_scale)
    _value(group, "Density", settings.tree_density / 100 if settings.include_trees else 0)
    _value(group, "Variation", settings.tree_variation / 100)
    _value(group, "Regional", float(settings.tree_regional))


def watch_view():
    """Free navigation does not move Blender's render camera. Track the largest 3D view."""
    if not hasattr(bpy.types.Scene, "metrosim26_setup"):
        return None
    if bpy.app.is_job_running("RENDER"):
        return 0.4
    for window in bpy.context.window_manager.windows:
        scene = window.scene
        group = scene.get("metrosim26_trees")
        if not group or scene.metrosim26_setup.tree_style != "ADAPTIVE":
            continue
        areas = [a for a in window.screen.areas if a.type == "VIEW_3D"]
        if not areas:
            continue
        view = max(areas, key=lambda a: a.width * a.height).spaces.active.region_3d
        if view is None:
            continue
        free = view.view_perspective != "CAMERA"
        _value(group, "Free view", float(free))
        if free:
            eye = view.view_matrix.inverted().translation
            for name, component in zip(("Eye X", "Eye Y", "Eye Z"), eye):
                _value(group, name, component)
            _value(group, "Perspective", float(view.is_perspective))
            _value(group, "View width", 2 / max(abs(view.window_matrix[0][0]), 1e-6))
    return 0.22


def _node_tree(group, library):
    """One point = one instance. Camera nodes remain live in a saved .blend and animation."""
    nodes, links = group.nodes, group.links
    for direction in ("INPUT", "OUTPUT"):
        group.interface.new_socket(
            name="Geometry", in_out=direction, socket_type="NodeSocketGeometry"
        )
    columns = {}

    def node(kind, column, label=None):
        n = nodes.new(kind)
        n.location = (column * 215, -columns.get(column, 0) * 240)
        columns[column] = columns.get(column, 0) + 1
        if label:
            n.name = n.label = label
        return n

    def plug(n, slot, value):
        if isinstance(value, (int, float, bool)):
            n.inputs[slot].default_value = value
        else:
            links.new(value, n.inputs[slot])

    def constant(name, default=0):
        n = node("ShaderNodeValue", 0, name)
        n.outputs[0].default_value = default
        return n.outputs[0]

    def attr(name):
        n = node("GeometryNodeInputNamedAttribute", 1, name)
        n.data_type = "FLOAT"
        n.inputs["Name"].default_value = name
        return n.outputs["Attribute"]

    def calc(op, a, b, col):
        n = node("ShaderNodeMath", col)
        n.operation = op
        plug(n, 0, a)
        plug(n, 1, b)
        return n.outputs[0]

    def choose(condition, a, b, col):
        n = node("GeometryNodeSwitch", col)
        n.input_type = "FLOAT"
        plug(n, "Switch", condition)
        plug(n, "False", a)
        plug(n, "True", b)
        return n.outputs[0]

    def vector(x, y, z):
        n = node("ShaderNodeCombineXYZ", 2)
        for k, v in enumerate((x, y, z)):
            plug(n, k, v)
        return n.outputs[0]

    position = node("GeometryNodeInputPosition", 1).outputs[0]

    def distance(eye):
        n = node("ShaderNodeVectorMath", 3)
        n.operation = "DISTANCE"
        plug(n, 0, position)
        plug(n, 1, eye)
        return n.outputs["Value"]

    camera = node("GeometryNodeInputActiveCamera", 1).outputs[0]
    info = node("GeometryNodeCameraInfo", 2)
    plug(info, "Camera", camera)
    transform = node("GeometryNodeObjectInfo", 2)
    plug(transform, "Object", camera)
    sensor = node("ShaderNodeSeparateXYZ", 3)
    plug(sensor, 0, info.outputs["Sensor"])
    width = calc("DIVIDE", sensor.outputs["X"], info.outputs["Focal Length"], 4)
    projected = calc("MULTIPLY", distance(transform.outputs["Location"]), width, 5)
    frame = choose(
        info.outputs["Is Orthographic"], projected, info.outputs["Orthographic Scale"], 6
    )

    eye = vector(constant("Eye X"), constant("Eye Y"), constant("Eye Z"))
    view_width = constant("View width", 1)
    free_span = choose(
        constant("Perspective"), view_width, calc("MULTIPLY", view_width, distance(eye), 4), 5
    )
    free = calc("MULTIPLY", node("GeometryNodeIsViewport", 1).outputs[0], constant("Free view"), 3)
    span = choose(free, frame, free_span, 7)
    size = calc("MULTIPLY", attr("tree_height"), constant("Scale", 1), 3)
    fraction = calc("DIVIDE", size, calc("MAXIMUM", span, 0.0001, 8), 9)
    low = calc("GREATER_THAN", fraction, 0.009, 10)
    high = calc("GREATER_THAN", fraction, 0.06, 10)
    automatic = calc("ADD", low, high, 11)
    style = constant("Style", -1)
    level = choose(calc("LESS_THAN", style, 0, 4), style, automatic, 12)
    family = calc("MULTIPLY", attr("tree_family"), constant("Regional", 1), 4)
    variant = choose(
        calc("LESS_THAN", attr("tree_random"), constant("Variation", 0.3), 4),
        0,
        attr("tree_variant"),
        5,
    )
    index = calc(
        "ADD",
        calc("MULTIPLY", level, 12, 13),
        calc("ADD", calc("MULTIPLY", family, 4, 6), variant, 7),
        14,
    )

    assets = node("GeometryNodeCollectionInfo", 14)
    assets.inputs["Collection"].default_value = library
    assets.inputs["Separate Children"].default_value = True
    points = node("GeometryNodeInstanceOnPoints", 15)
    plug(points, "Points", node("NodeGroupInput", 14).outputs["Geometry"])
    plug(points, "Instance", assets.outputs[0])
    plug(points, "Pick Instance", True)
    plug(points, "Instance Index", index)
    plug(points, "Scale", size)
    rotation = vector(0, 0, calc("MULTIPLY", attr("tree_random"), math.tau, 2))
    plug(points, "Rotation", rotation)
    visible = calc("LESS_THAN", attr("tree_rank"), constant("Density", 1), 4)
    xy = node("ShaderNodeVectorMath", 2)
    xy.operation = "MULTIPLY"
    plug(xy, 0, position)
    xy.inputs[1].default_value = (1, 1, 0)
    radius = node("ShaderNodeVectorMath", 3)
    radius.operation = "LENGTH"
    plug(radius, 0, xy.outputs[0])
    reveal = calc("LESS_THAN", radius.outputs["Value"], constant("Reveal radius", 1000), 4)
    plug(points, "Selection", calc("MULTIPLY", visible, reveal, 5))
    plug(node("NodeGroupOutput", 16), "Geometry", points.outputs[0])


def _library(own, collection):
    from .tree_models import Crown

    bark = own(bpy.data.materials, _new_material("MetroSim26_Bark", (0.155, 0.077, 0.033)))
    # Object coordinates keep the bark texture in proportion on every instance.
    nodes, links = bark.node_tree.nodes, bark.node_tree.links
    tex = nodes.new("ShaderNodeTexNoise")
    tex.inputs["Scale"].default_value = 8
    coord = nodes.new("ShaderNodeTexCoord")
    stretch = nodes.new("ShaderNodeVectorMath")
    stretch.operation = "MULTIPLY"
    stretch.inputs[1].default_value = (6, 6, 1)
    links.new(coord.outputs["Generated"], stretch.inputs[0])
    links.new(stretch.outputs[0], tex.inputs["Vector"])
    bump = nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.35
    bump.inputs["Distance"].default_value = 0.00002
    links.new(tex.outputs["Fac"], bump.inputs["Height"])
    links.new(bump.outputs[0], nodes["Principled BSDF"].inputs["Normal"])
    greens = [
        (0.105, 0.29, 0.066),
        (0.048, 0.203, 0.085),
        (0.208, 0.345, 0.067),
        (0.073, 0.252, 0.136),
    ]
    palettes = []
    for variant, rgb in enumerate(greens):
        palettes.append(
            [bark]
            + [
                own(
                    bpy.data.materials,
                    _new_material(
                        f"MetroSim26_Leaves_{variant}_{i}", tuple(c * brightness for c in rgb)
                    ),
                )
                for i, brightness in enumerate((1, 0.72, 1.28))
            ]
        )
    for level, style in enumerate(("Basic", "Low Poly", "Realistic")):
        for family, form in enumerate(("Broadleaf", "Conifer", "Palm")):
            for variant, palette in enumerate(palettes):
                # Collection Info orders children by name. Numeric prefixes bind each
                # level, family and color to the same stable instance index.
                name = f"{level * 12 + family * 4 + variant:02d} {style} {form}"
                mesh = own(bpy.data.meshes, bpy.data.meshes.new(name))
                Crown(level, family, variant).build(mesh, palette)
                obj = own(bpy.data.objects, bpy.data.objects.new(name, mesh))
                collection.objects.link(obj)
                yield


def import_trees(importer, scene, layer, source):
    """Import buffers in chunks, with a scene-local library and independent style controls."""

    def own(database, item):
        item["metrosim26_generated_visualization"] = True
        return importer.own(database, item)

    data = np.load(importer.directory / layer["file"], allow_pickle=False, mmap_mode="r")
    if data.shape != (layer["count"], 9) or data.dtype != np.float32:
        raise ValueError("Invalid tree point buffer")
    previous = []
    if importer.cfg.get("tree_inner_radius_km"):
        if source is None:
            raise ValueError("The inner tree layer is unavailable. Choose Rebuild.")
        previous = [o.data for o in source.objects if o.get("metrosim26_tree_points")]
    total = len(data) + sum(len(m.vertices) for m in previous)
    counts = dict(layer["counts"])
    if previous:
        for key, value in source.get("metrosim26_tree_counts", {}).items():
            counts[key] = counts.get(key, 0) + value
    scene["metrosim26_tree_counts"] = counts
    labels = {
        "mapped": "mapped",
        "rows": "along rows",
        "canopy": "from CHMv2",
        "worldcover": "from WorldCover",
        "woodland": "in mapped woods",
    }
    details = [f"{counts[k]:,} {label}" for k, label in labels.items() if counts.get(k)]
    scene["metrosim26_tree_source"] = " · ".join([f"{total:,} tree sites", *details])
    if not total:
        return
    importer.message = "Preparing tree models"
    vegetation = own(bpy.data.collections, bpy.data.collections.new("Vegetation"))
    scene.collection.children.link(vegetation)
    library = own(bpy.data.collections, bpy.data.collections.new("MetroSim26 Tree Library"))
    yield from _library(own, library)
    group = own(
        bpy.data.node_groups, bpy.data.node_groups.new("MetroSim26 Trees", "GeometryNodeTree")
    )
    _node_tree(group, library)
    scene["metrosim26_trees"] = group
    settings_changed(scene.metrosim26_setup, None)

    def attach(mesh):
        obj = own(bpy.data.objects, bpy.data.objects.new("Tree sites", mesh))
        obj["metrosim26_tree_points"] = True
        vegetation.objects.link(obj)
        obj.modifiers.new("Tree detail", "NODES").node_group = group

    for mesh in previous:
        attach(mesh)
        yield
    for start in range(0, len(data), 32000):
        batch = data[start : start + 32000]
        mesh = own(bpy.data.meshes, bpy.data.meshes.new("MetroSim26 Tree sites"))
        mesh.vertices.add(len(batch))
        mesh.vertices.foreach_set("co", np.ascontiguousarray(batch[:, :3]).ravel())
        for col, name in enumerate(("height", "family", "variant", "rank", "random", "source"), 3):
            attr = mesh.attributes.new("tree_" + name, "FLOAT", "POINT")
            attr.data.foreach_set("value", np.ascontiguousarray(batch[:, col]))
        mesh.update()
        attach(mesh)
        importer.message = f"Placing trees · {min(len(data), start + len(batch)):,}/{len(data):,}"
        yield
