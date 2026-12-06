"""Blender side of frogsim's camera geometry: renders the Froggy CAD model (froggy-cad V12.8 glb, read only) from the
drum camera's lens point, once, into the derived assets frogsim.py composites at run time.

Runs INSIDE Blender, headless, started by frogsim.build_camera_assets() (never by hand, never with a window):
    Blender -b --factory-startup --python tools/frogsim_cadview.py -- JOB.json

JOB.json: {"mode": "static" | "stator" | "calib", "glb": ..., "sheet": ..., "out": PNG, "lens_mm": [x, y, z],
           "forward": [..], "up": [..], "right": [..], "fisheye_fov_deg": F, "size": [w, h], "samples": n,
           "pano_size": [w, h]}
All coordinates are the CAD frame (mm, z up = drum axis, lens on the axis). The glb stores the CAD frame as glTF
"y up", so Blender imports it turned +90 degrees about x; every imported root object is turned back by -90 degrees
so that Blender world coordinates ARE the CAD coordinates.

  static: the parts that turn with the drum (the rotor: everything above the deck that is not the cage), seen
          through the UC-261's equidistant fisheye (Cycles FISHEYE_EQUIDISTANT, fisheye_fov across the picture
          width), upright (picture up = towards the drum top), transparent where nothing of the rotor is hit. The
          acrylic tube and top disc are left out (clear; frogsim adds its own acrylic effects), so are the camera
          board itself (the observer), the two placeholder CAD frogs and the cage.
  stator: the parts fixed in the lab (cage posts, rails, brackets, the black plastic canvas mesh with real see-through
          holes, deck, panels), as a full equirectangular panorama from the lens point: column = azimuth about the
          drum axis, row = polar angle from +z. Because the lens sits ON the drum axis, the lab-fixed scene seen from
          it is a pure function of direction, so this panorama is exact for every drum angle.
  calib:  small emissive balls at known directions, both camera types, to pin down Cycles' panorama conventions
          (frogsim's test compares them with its own projection).

Cycles on the CPU: no GPU context, so a background Blender never registers a window or a Dock icon on macOS.
"""
import json
import math
import os
import sys

import bpy
from mathutils import Matrix, Vector

JOB = json.load(open(sys.argv[sys.argv.index("--") + 1:][0]))


def say(obj):
    sys.stdout.write("FROGCAD " + json.dumps(obj) + "\n")
    sys.stdout.flush()


def lin(h):
    h = h.lstrip("#")
    c = [int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    return [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c] + [1.0]


def cycles(sc, samples):
    sc.render.engine = "CYCLES"
    sc.cycles.device = "CPU"
    sc.cycles.samples = samples
    sc.cycles.use_denoising = False
    sc.cycles.use_adaptive_sampling = False
    sc.cycles.max_bounces = 3
    sc.cycles.diffuse_bounces = 2
    sc.cycles.glossy_bounces = 1
    sc.cycles.transmission_bounces = 0
    sc.cycles.transparent_max_bounces = 8
    sc.render.threads_mode = "FIXED"
    sc.render.threads = int(os.environ.get("FROGSIM_BLENDER_THREADS", "4"))
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA"
    sc.render.image_settings.color_depth = "8"
    sc.display_settings.display_device = "sRGB"
    sc.view_settings.view_transform = "Standard"
    sc.render.resolution_percentage = 100


def basis_matrix(right, up, forward, loc):
    """Blender camera: local +x = picture right, +y = picture up, -z = forward."""
    r, u, f = Vector(right).normalized(), Vector(up).normalized(), Vector(forward).normalized()
    m = Matrix((r, u, -f)).transposed().to_4x4()
    m.translation = Vector(loc)
    return m


def add_camera(sc, kind):
    cd = bpy.data.cameras.new(kind)
    cd.type = "PANO"
    cd.clip_start = 0.3
    cd.clip_end = 100000.0
    co = bpy.data.objects.new(kind, cd)
    sc.collection.objects.link(co)
    sc.camera = co
    if kind == "fisheye":
        cd.panorama_type = "FISHEYE_EQUIDISTANT"
        # fisheye_fov spans the picture WIDTH and Cycles normalises the height separately, so a non-square
        # picture comes out squashed (measured with calib: 0.75 vertical on 4:3). Render square; frogsim crops.
        cd.fisheye_fov = math.radians(JOB["fisheye_fov_deg"])
        co.matrix_world = basis_matrix(JOB["right"], JOB["up"], JOB["forward"], JOB["lens_mm"])
        sc.render.resolution_x, sc.render.resolution_y = JOB["size"]
    else:
        cd.panorama_type = "EQUIRECTANGULAR"
        cd.latitude_min, cd.latitude_max = -math.pi / 2, math.pi / 2
        cd.longitude_min, cd.longitude_max = -math.pi, math.pi
        # Forward +x, up +z. Measured with the calib mode (2026-12-06, Blender 4.4): a direction at azimuth az
        # (atan2(y, x)) and polar angle pol (from +z) lands at column W/2 - az W / (2 pi), row pol H / pi
        # (continuous pixel coordinates, pixel centres at index + 0.5). frogsim.pano_colrow() uses exactly this.
        co.matrix_world = basis_matrix((0, -1, 0), (0, 0, 1), (1, 0, 0), JOB["lens_mm"])
        sc.render.resolution_x, sc.render.resolution_y = JOB["pano_size"]
    return co


def import_model():
    bpy.ops.import_scene.gltf(filepath=JOB["glb"])
    fix = Matrix.Rotation(-math.pi / 2, 4, "X")
    for o in list(bpy.data.objects):
        if o.parent is None:
            o.matrix_world = fix @ o.matrix_world
    bpy.context.view_layer.update()
    sheet = json.load(open(JOB["sheet"]))
    info = {}
    for c in sheet.get("components", []):
        info[c.get("node_name") or c["name"]] = c
        info.setdefault(c["name"], c)
    return info


def world_bounds(o):
    pts = [o.matrix_world @ Vector(c) for c in o.bound_box]
    return [min(p[i] for p in pts) for i in range(3)], [max(p[i] for p in pts) for i in range(3)]


def is_cage(name):
    low = name.lower()
    if "m5 x 18" in low:
        return False
    return any(w in low for w in ("cage", "canvas sheet", "mesh corner track", "top track"))


PITCH, BAR = 4.2, 1.5          # plastic canvas (Amazon B0BB6DBY1L class): 4.2 mm grid, 1.5 mm bars, 2.7 mm holes


def canvas_mat(o, col):
    lo = [min(c[i] for c in o.bound_box) for i in range(3)]
    hi = [max(c[i] for c in o.bound_box) for i in range(3)]
    sc = o.matrix_world.to_scale()
    dims = [(hi[i] - lo[i]) * abs(sc[i]) for i in range(3)]
    thick = dims.index(min(dims))
    axes = [i for i in range(3) if i != thick]
    m = bpy.data.materials.new("canvas_" + o.name[:20])
    m.use_nodes = True
    nt = m.node_tree
    p = nt.nodes["Principled BSDF"]
    p.inputs["Base Color"].default_value = lin(col)
    p.inputs["Roughness"].default_value = 0.4
    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["Object"], sep.inputs[0])
    bars = []
    for i in axes:
        sub = nt.nodes.new("ShaderNodeMath")
        sub.operation = "SUBTRACT"
        nt.links.new(sep.outputs[i], sub.inputs[0])
        sub.inputs[1].default_value = lo[i]
        mul = nt.nodes.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        nt.links.new(sub.outputs[0], mul.inputs[0])
        mul.inputs[1].default_value = abs(sc[i]) / PITCH
        fr = nt.nodes.new("ShaderNodeMath")
        fr.operation = "FRACT"
        nt.links.new(mul.outputs[0], fr.inputs[0])
        lt = nt.nodes.new("ShaderNodeMath")
        lt.operation = "LESS_THAN"
        nt.links.new(fr.outputs[0], lt.inputs[0])
        lt.inputs[1].default_value = BAR / PITCH
        bars.append(lt)
    mx = nt.nodes.new("ShaderNodeMath")
    mx.operation = "MAXIMUM"
    nt.links.new(bars[0].outputs[0], mx.inputs[0])
    nt.links.new(bars[1].outputs[0], mx.inputs[1])
    nt.links.new(mx.outputs[0], p.inputs["Alpha"])
    return m


ROUGH = {"petg": 0.45, "pcb_soldermask": 0.4, "pcb_white": 0.4, "pcb_green": 0.4, "black_plastic": 0.5,
         "steel_black_oxide": 0.35, "steel_zinc": 0.3, "aluminium_6061": 0.35, "rubber": 0.7, "brass": 0.3}
METAL = {"steel_black_oxide": 0.6, "steel_zinc": 0.8, "aluminium_6061": 0.8, "brass": 0.9, "aluminium_hub": 0.8}


def plain_mat(key, col, material):
    m = bpy.data.materials.get(key)
    if m:
        return m
    m = bpy.data.materials.new(key)
    m.use_nodes = True
    p = m.node_tree.nodes["Principled BSDF"]
    p.inputs["Base Color"].default_value = lin(col)
    p.inputs["Roughness"].default_value = ROUGH.get(material, 0.5)
    p.inputs["Metallic"].default_value = METAL.get(material, 0.0)
    return m


def assign(o, m):
    o.data.materials.clear()
    o.data.materials.append(m)
    for poly in o.data.polygons:
        poly.material_index = 0


def setup_model(which):
    info = import_model()
    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    report = {"hidden": [], "shown": 0, "check": {}}
    for o in meshes:
        c = info.get(o.name) or info.get(o.name.rsplit(".", 1)[0]) or {}
        name = c.get("node_name") or o.name
        key = c.get("name", "")
        mat = c.get("material") or ""
        col = c.get("colour") or "#888888"
        if not isinstance(col, str):
            col = "#%02x%02x%02x" % tuple(int(255 * v) for v in col[:3])
        lo, hi = world_bounds(o)
        cage = is_cage(name)
        rotor = lo[2] > 40.0 and not cage
        if key in ("s_drum_tube", "s_top_disc", "v_camera_uc261", "v_frog_wall_body", "v_frog_wall_eyes",
                   "v_frog_disc_body", "v_frog_disc_eyes") or mat == "acrylic_clear":
            keep = False
        elif which == "static":
            keep = rotor
        else:
            keep = not rotor
        if key in ("s_drum_tube", "v_camera_uc261", "s_cage2020_post_pxpy", "fp_drum_top_slotted"):
            report["check"][key] = [[round(v, 1) for v in lo], [round(v, 1) for v in hi]]
        if not keep:
            o.hide_render = True
            report["hidden"].append(name)
            continue
        report["shown"] += 1
        if mat.startswith("canvas"):
            assign(o, canvas_mat(o, col))
        else:
            assign(o, plain_mat("m_%s_%s" % (mat, col), col, mat))
    report["hidden"] = len(report["hidden"])
    return report


def lights(sc, which):
    world = bpy.data.worlds.new("w")
    sc.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes["Background"]
    bg.inputs["Color"].default_value = (1, 1, 1, 1)
    bg.inputs["Strength"].default_value = float(JOB.get("world", 0.6))
    # ceiling light of the lab, overhead
    sun = bpy.data.lights.new("ceiling", "SUN")
    sun.energy = float(JOB.get("sun", 2.0))
    sun.angle = math.radians(25)
    so = bpy.data.objects.new("ceiling", sun)
    sc.collection.objects.link(so)
    so.rotation_euler = (math.radians(15), math.radians(-10), 0.0)
    if which == "static":
        # the LED ring around the lens (uxcell 40 mm, 12 white LEDs): a wide warm spot along the optical axis
        sd = bpy.data.lights.new("ledring", "SPOT")
        sd.energy = float(JOB.get("led_w", 30000.0))
        sd.spot_size = math.radians(150)
        sd.spot_blend = 0.8
        sd.shadow_soft_size = 15
        sd.color = (1.0, 0.95, 0.88)
        lo = bpy.data.objects.new("ledring", sd)
        sc.collection.objects.link(lo)
        f = Vector(JOB["forward"]).normalized()
        lo.location = Vector(JOB["lens_mm"]) + f * 1.0
        lo.rotation_euler = f.to_track_quat("-Z", "Y").to_euler()
    else:
        # the LED ring as seen by the lab-fixed parts: it turns with the drum, so a point light at the lens (on the
        # drum axis) is its average over a turn, the same for every drum angle
        pd = bpy.data.lights.new("ledavg", "POINT")
        pd.energy = float(JOB.get("led_avg_w", 20000.0))
        pd.shadow_soft_size = 15
        pd.color = (1.0, 0.95, 0.88)
        lo = bpy.data.objects.new("ledavg", pd)
        sc.collection.objects.link(lo)
        lo.location = Vector(JOB["lens_mm"])


def calib():
    """Emissive balls at given directions from the lens; one render per camera type."""
    sc = bpy.context.scene
    cycles(sc, 8)
    sc.render.film_transparent = True
    world = bpy.data.worlds.new("w")
    sc.world = world
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.0
    em = bpy.data.materials.new("em")
    em.use_nodes = True
    nt = em.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    e = nt.nodes.new("ShaderNodeEmission")
    e.inputs["Strength"].default_value = 5.0
    o = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(e.outputs[0], o.inputs[0])
    L = Vector(JOB["lens_mm"])
    for i, d in enumerate(JOB["dirs"]):
        bpy.ops.mesh.primitive_uv_sphere_add(radius=JOB.get("ball_mm", 6.0), location=L + Vector(d).normalized() * 400.0)
        ob = bpy.context.active_object
        ob.data.materials.append(em)
    for kind, out in (("fisheye", JOB["out_fisheye"]), ("equirect", JOB["out_equirect"])):
        add_camera(sc, kind)
        sc.render.filepath = out
        bpy.ops.render.render(write_still=True)
    say({"ok": True})


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    mode = JOB["mode"]
    if mode == "calib":
        return calib()
    sc = bpy.context.scene
    cycles(sc, int(JOB.get("samples", 32)))
    rep = setup_model(mode)
    lights(sc, mode)
    sc.render.film_transparent = True
    add_camera(sc, "fisheye" if mode == "static" else "equirect")
    sc.render.filepath = JOB["out"]
    bpy.ops.render.render(write_still=True)
    say(dict(rep, ok=True, out=JOB["out"]))


main()
