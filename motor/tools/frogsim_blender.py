"""Blender side of frogsim: renders the rigged frog seen from below through the acrylic, one pose per request.

Runs INSIDE Blender, headless, started by frogsim.FrogRenderer (never by hand, never with a window):
    Blender -b --factory-startup --python tools/frogsim_blender.py -- MODEL.glb BELLY.png LIMB.png

Model: Quaternius "Frog" (CC0, testdata/frog-assets/candidates/quaternius-frog-a/frog.glb), 28 bones with IK foot
bones. glTF drops bone lengths and IK constraints, so this script restores them: each leg bone's tail goes to its
child joint, and IK constraints put the lower leg's end on its foot bone (front legs: 2-bone chain, hind legs:
3-bone chain). The mesh has no UVs; it gets planar UVs from its rest pose seen from below, and the two skin materials
get real photo crops of a tree frog's underside (belly and thigh; see testdata/frog-assets/SOURCES.txt).

Protocol (one JSON object per line on stdin, one reply line on stdout starting with FROGSIM):
  {"cmd": "info"}  -> FROGSIM {"rest": {...}}  rest foot positions, snout-vent length, model units
  {"cmd": "render", "out": PATH, "px_per_unit": P, "half": H, "feet": {"FL": [x, y, lift, yaw], ...},
   "hunker": 0..1, "breath": -1..1, "head": [yaw, pitch], "body": [dx, dy, droll]}
       -> FROGSIM {"ok": true, "out": PATH, "size": [w, h]}   (TGA, RGBA, transparent background)
  {"cmd": "quit"}
Model units: x = the frog's left, y = towards its tail (the nose points to -y), z = away from the glass.
The picture is the view from below: right = the frog's left (+x), up = its nose (-y). The model origin is the
picture centre.
"""
import json
import math
import os
import sys

import bpy
from mathutils import Euler, Matrix, Vector

argv = sys.argv[sys.argv.index("--") + 1:]
MODEL, BELLY, LIMB = argv[0], argv[1], argv[2]

FEET = {"FL": "FrontFoot.L", "FR": "FrontFoot.R", "HL": "BackFoot.L", "HR": "BackFoot.R"}
CHAINS = {  # foot bone: [chain bones from the body outwards]
    "FrontFoot.L": ["FrontUpLeg.L", "FrontLowLeg.L"], "FrontFoot.R": ["FrontUpLeg.R", "FrontLowLeg.R"],
    "BackFoot.L": ["BackLeg.L", "BackUpLeg.L", "BackLowLeg.L"], "BackFoot.R": ["BackLeg.R", "BackUpLeg.R", "BackLowLeg.R"],
}
SHOULDERS = {"FrontUpLeg.L": "FrontLeg.L", "FrontUpLeg.R": "FrontLeg.L.001"}


def say(obj):
    sys.stdout.write("FROGSIM " + json.dumps(obj) + "\n")
    sys.stdout.flush()


def setup():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=MODEL)
    for o in list(bpy.data.objects):
        if o.type == "MESH" and o.name != "Frog":
            bpy.data.objects.remove(o)
    arm = bpy.data.objects["FrogArmature"]
    frog = bpy.data.objects["Frog"]
    if arm.animation_data:
        arm.animation_data_clear()
    # --- bone lengths: tails to the child joint so IK solves the real limb ---
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode="EDIT")
    eb = arm.data.edit_bones
    for foot, chain in CHAINS.items():
        joints = chain + [foot]
        for a, b in zip(joints, joints[1:]):
            eb[a].use_connect = False
            eb[a].tail = eb[b].head.copy()
        if chain[0] in SHOULDERS:
            eb[SHOULDERS[chain[0]]].tail = eb[chain[0]].head.copy()
        eb[foot].tail = eb[foot].head + Vector((0, -0.05, 0))     # short foot bone pointing along the arm's frame
    bpy.ops.object.mode_set(mode="POSE")
    for foot, chain in CHAINS.items():
        pb = arm.pose.bones[chain[-1]]
        for c in list(pb.constraints):
            pb.constraints.remove(c)
        ik = pb.constraints.new("IK")
        ik.target, ik.subtarget = arm, foot
        ik.chain_count = len(chain)
        ik.use_tail = True
        ik.iterations = 200
    bpy.ops.object.mode_set(mode="OBJECT")
    # --- skins: planar UVs of the rest pose seen from below, real photo crops ---
    me = frog.data
    if not me.uv_layers:
        me.uv_layers.new(name="UVMap")
    uv = me.uv_layers.active.data
    mw = frog.matrix_world
    for poly in me.polygons:
        for li in poly.loop_indices:
            co = mw @ me.vertices[me.loops[li].vertex_index].co
            s = 0.9                                                    # model units per texture tile
            uv[li].uv = (0.5 + co.x / s, 0.5 - co.y / s)
    imgs = {"Yellow": bpy.data.images.load(BELLY), "Green": bpy.data.images.load(LIMB)}
    for m in me.materials:
        if m is None:
            continue
        m.use_nodes = True
        nt = m.node_tree
        bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if m.name in imgs:
            tex = nt.nodes.new("ShaderNodeTexImage")
            tex.image = imgs[m.name]
            tex.extension = "MIRROR"
            if bsdf:
                nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
            nt.nodes.active = tex
        else:                                                          # eyes: dark, seen from below
            if bsdf:
                bsdf.inputs["Base Color"].default_value = (0.05, 0.04, 0.03, 1)
    # --- scene: orthographic camera under the glass looking up, Cycles on the CPU, transparent ---
    sc = bpy.context.scene
    # Cycles on the CPU: no GPU context, so a background Blender never registers a window or a Dock icon on macOS
    # (Workbench and EEVEE create a GPU context and show up as a foreground app even with -b).
    sc.render.engine = "CYCLES"
    sc.cycles.device = "CPU"
    sc.cycles.samples = 3
    sc.cycles.use_denoising = False
    sc.cycles.use_adaptive_sampling = False
    sc.cycles.max_bounces = 1
    sc.cycles.diffuse_bounces = 1
    sc.cycles.glossy_bounces = 0
    sc.cycles.transmission_bounces = 0
    sc.cycles.transparent_max_bounces = 1
    sc.render.use_persistent_data = True
    sc.render.threads_mode = "FIXED"
    sc.render.threads = int(os.environ.get("FROGSIM_BLENDER_THREADS", "2"))
    sc.cycles.samples = 4
    world = bpy.data.worlds.new("w")
    sc.world = world
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.9
    world.node_tree.nodes["Background"].inputs["Color"].default_value = (1, 1, 1, 1)
    sun = bpy.data.lights.new("sun", "SUN")
    sun.energy = 2.5
    so = bpy.data.objects.new("sun", sun)
    sc.collection.objects.link(so)
    so.rotation_euler = (math.radians(160), math.radians(15), 0.0)     # from below, through the glass
    sc.render.film_transparent = True
    sc.render.image_settings.file_format = "TARGA_RAW"
    sc.render.image_settings.color_mode = "RGBA"
    sc.display_settings.display_device = "sRGB"
    sc.view_settings.view_transform = "Standard"
    cam = bpy.data.cameras.new("under")
    cam.type = "ORTHO"
    co = bpy.data.objects.new("under", cam)
    sc.collection.objects.link(co)
    sc.camera = co
    co.location = (0.0, 0.0, -10.0)
    co.rotation_euler = (math.pi, 0.0, 0.0)          # looks up (+z); picture right = +x, picture up = -y
    cam.clip_start, cam.clip_end = 0.1, 30.0
    return arm, frog, co, cam


def rest_info(arm, frog):
    mw = arm.matrix_world
    feet = {k: list(mw @ arm.data.bones[b].head_local)[:2] for k, b in FEET.items()}
    ys = [(frog.matrix_world @ v.co).y for v in frog.data.vertices
          if v.groups and frog.vertex_groups[max(v.groups, key=lambda g: g.weight).group].name
          in ("Head", "Neck", "Torso", "Hips", "Back", "Shoulders")]
    return {"feet": feet, "snout_y": min(ys), "vent_y": max(ys), "svl": max(ys) - min(ys)}


def pose(arm, cam, req, rest):
    mw = arm.matrix_world
    mwi = mw.inverted()
    hunker = float(req.get("hunker", 0.0))
    breath = float(req.get("breath", 0.0))
    dx, dy, droll = (list(req.get("body") or []) + [0.0, 0.0, 0.0])[:3]

    def place(bname, world_t, yaw=0.0, roll=0.0):
        wr = mw @ arm.data.bones[bname].matrix_local
        rot = Matrix.Translation(-wr.translation) @ wr
        desired = Matrix.Translation(world_t) @ Matrix.Rotation(yaw, 4, "Z") @ Matrix.Rotation(roll, 4, "Y") @ rot
        arm.pose.bones[bname].matrix = mwi @ desired

    # hunkering presses the body towards the glass (world -z); the body shifts in the glass plane over its feet
    body_rest = (mw @ arm.data.bones["Body"].matrix_local).translation
    place("Body", body_rest + Vector((dx, dy, -0.35 * hunker)), 0.0, droll)
    s = 1.0 + 0.035 * breath
    for b in ("Torso", "Hips"):
        arm.pose.bones[b].scale = (s, s, s)
    for k, bname in FEET.items():
        x, y, lift, yaw = (list(req["feet"].get(k) or (rest["feet"][k] + [0.0, 0.0])) + [0.0, 0.0])[:4]
        z0 = (mw @ arm.data.bones[bname].matrix_local).translation.z
        place(bname, Vector((x, y, z0 + lift)), float(yaw))
    px, half = float(req["px_per_unit"]), float(req["half"])
    n = max(8, int(round(2 * half * px)))
    sc = bpy.context.scene
    sc.render.resolution_x = sc.render.resolution_y = n
    cam.ortho_scale = n / px
    return n


def main():
    arm, frog, co, cam = setup()
    rest = rest_info(arm, frog)
    say({"ready": True, "rest": rest})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            if req.get("cmd") == "quit":
                break
            if req.get("cmd") == "info":
                say({"rest": rest})
                continue
            n = pose(arm, cam, req, rest)
            bpy.context.scene.render.filepath = req["out"]
            bpy.ops.render.render(write_still=True)
            say({"ok": True, "out": req["out"], "size": [n, n]})
        except Exception as e:      # report and keep serving
            say({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


main()
