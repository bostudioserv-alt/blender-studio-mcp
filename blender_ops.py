"""
Dual-Mode Blender Operations Engine for Blender Studio MCP.
Runs identically inside:
  - Live Blender GUI (via TCP socket addon on 127.0.0.1:9876, main-thread safe)
  - Headless Background Blender (blender --background --python ...)
Compatible with Blender 4.2+ / 5.x + Cycles GPU (OPTIX / CUDA / HIP / ONEAPI / METAL / CPU) + AgX + EEVEE.
"""

import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from contextlib import redirect_stdout, redirect_stderr

import bpy
from mathutils import Vector, Euler


def hex_to_rgba(color):
    if isinstance(color, (list, tuple)):
        vals = [float(x) for x in color]
        if len(vals) == 3:
            vals.append(1.0)
        return tuple(vals[:4])
    if isinstance(color, str):
        s = color.strip().lstrip("#")
        if len(s) == 3:
            s = "".join(c * 2 for c in s)
        if len(s) in (6, 8):
            r = int(s[0:2], 16) / 255.0
            g = int(s[2:4], 16) / 255.0
            b = int(s[4:6], 16) / 255.0
            a = int(s[6:8], 16) / 255.0 if len(s) == 8 else 1.0
            # Convert sRGB hex to linear for Blender Principled BSDF
            def srgb_to_lin(c):
                return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            return (srgb_to_lin(r), srgb_to_lin(g), srgb_to_lin(b), a)
    return (0.8, 0.8, 0.8, 1.0)


def configure_cycles_gpu(scene, prefer_optix=True):
    """Enable Cycles GPU backend (OPTIX -> CUDA -> HIP -> ONEAPI -> METAL -> CPU) + OpenImageDenoise."""
    scene.render.engine = "CYCLES"
    used_device = "CPU"
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for backend in (("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL") if prefer_optix else ("CUDA", "OPTIX", "HIP", "ONEAPI", "METAL")):
            try:
                prefs.compute_device_type = backend
                prefs.get_devices()
                gpu_found = False
                for dev in prefs.devices:
                    if dev.type == backend:
                        dev.use = True
                        gpu_found = True
                    else:
                        dev.use = False
                if gpu_found:
                    scene.cycles.device = "GPU"
                    used_device = backend
                    break
            except Exception:
                continue
    except Exception:
        scene.cycles.device = "CPU"
    try:
        scene.cycles.use_denoising = True
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
    except Exception:
        pass
    try:
        scene.cycles.use_adaptive_sampling = True
        scene.cycles.adaptive_threshold = 0.02
    except Exception:
        pass
    return used_device


def configure_color_management(scene, look="AgX - Medium High Contrast"):
    try:
        scene.view_settings.view_transform = "AgX"
    except Exception:
        try:
            scene.view_settings.view_transform = "Filmic"
        except Exception:
            pass
    try:
        scene.view_settings.look = look
    except Exception:
        try:
            scene.view_settings.look = "None"
        except Exception:
            pass


def set_bsdf_input(bsdf, name, value):
    sock = bsdf.inputs.get(name)
    if sock is not None:
        try:
            sock.default_value = value
        except Exception:
            pass


def apply_material_preset(mat, preset="matte", base_color=None, params=None):
    params = params or {}
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    if bsdf is None:
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    presets = {
        "matte": {"Base Color": "#D8D8DC", "Metallic": 0.0, "Roughness": 0.72},
        "glossy": {"Base Color": "#FFFFFF", "Metallic": 0.0, "Roughness": 0.12, "Coat Weight": 0.6, "Coat Roughness": 0.05},
        "plastic": {"Base Color": "#FF2A5F", "Metallic": 0.0, "Roughness": 0.22, "Coat Weight": 0.35},
        "rubber": {"Base Color": "#1A1A1E", "Metallic": 0.0, "Roughness": 0.85, "Specular IOR Level": 0.25},
        "metallic": {"Base Color": "#C8CCD4", "Metallic": 1.0, "Roughness": 0.22},
        "chrome": {"Base Color": "#F2F4F8", "Metallic": 1.0, "Roughness": 0.04},
        "silver": {"Base Color": "#E2E5EA", "Metallic": 1.0, "Roughness": 0.14},
        "gold": {"Base Color": "#F4B942", "Metallic": 1.0, "Roughness": 0.16},
        "copper": {"Base Color": "#D87A4A", "Metallic": 1.0, "Roughness": 0.20},
        "glass": {"Base Color": "#FFFFFF", "Metallic": 0.0, "Roughness": 0.03, "IOR": 1.48, "Transmission Weight": 1.0},
        "frosted_glass": {"Base Color": "#F4F8FF", "Metallic": 0.0, "Roughness": 0.28, "IOR": 1.48, "Transmission Weight": 0.95},
        "velvet": {"Base Color": "#24143A", "Metallic": 0.0, "Roughness": 0.82, "Sheen Weight": 1.0, "Sheen Roughness": 0.4},
        "emission": {"Base Color": "#FFFFFF", "Metallic": 0.0, "Roughness": 0.2, "Emission Color": "#FFFFFF", "Emission Strength": 5.0},
        "clay": {"Base Color": "#C9B9A6", "Metallic": 0.0, "Roughness": 0.78},
    }

    cfg = dict(presets.get(str(preset or "matte").lower(), presets["matte"]))
    if base_color is not None:
        cfg["Base Color"] = base_color
        if str(preset).lower() == "emission" and "emission_color" not in params:
            cfg["Emission Color"] = base_color

    if "Base Color" in cfg:
        set_bsdf_input(bsdf, "Base Color", hex_to_rgba(cfg["Base Color"]))
    if "Emission Color" in cfg:
        set_bsdf_input(bsdf, "Emission Color", hex_to_rgba(cfg["Emission Color"]))

    for k, v in cfg.items():
        if k not in ("Base Color", "Emission Color"):
            set_bsdf_input(bsdf, k, float(v))

    key_map = {
        "metallic": "Metallic",
        "roughness": "Roughness",
        "ior": "IOR",
        "alpha": "Alpha",
        "transmission": "Transmission Weight",
        "coat": "Coat Weight",
        "coat_roughness": "Coat Roughness",
        "sheen": "Sheen Weight",
        "emission_strength": "Emission Strength",
        "specular": "Specular IOR Level",
        "subsurface": "Subsurface Weight",
    }
    for pk, bk in key_map.items():
        if pk in params and params[pk] is not None:
            set_bsdf_input(bsdf, bk, float(params[pk]))
    if params.get("emission_color"):
        set_bsdf_input(bsdf, "Emission Color", hex_to_rgba(params["emission_color"]))

    # Optional image texture map for Base Color
    tex_path = params.get("image_texture_path")
    if tex_path and os.path.isfile(tex_path):
        img = bpy.data.images.load(tex_path, check_existing=True)
        tex_node = nt.nodes.new("ShaderNodeTexImage")
        tex_node.image = img
        tex_node.location = (-400, 300)
        nt.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])

    return mat


def op_ping(args):
    scene = bpy.context.scene
    gpu_info = []
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        prefs.compute_device_type = "OPTIX"
        prefs.get_devices()
        gpu_info = [{"name": d.name, "type": d.type, "use": d.use} for d in prefs.devices]
    except Exception:
        pass
    return {
        "ok": True,
        "blender_version": bpy.app.version_string,
        "mode": "headless" if bpy.app.background else "live_gui",
        "blend_file": bpy.data.filepath or "(unsaved)",
        "render_engine": scene.render.engine,
        "object_count": len(scene.objects),
        "cycles_devices": gpu_info,
    }


def op_get_scene_info(args):
    scene = bpy.context.scene
    objs = []
    for o in scene.objects:
        objs.append({
            "name": o.name,
            "type": o.type,
            "location": [round(v, 4) for v in o.location],
            "rotation_deg": [round(math.degrees(v), 2) for v in o.rotation_euler],
            "scale": [round(v, 4) for v in o.scale],
            "dimensions": [round(v, 4) for v in o.dimensions],
            "materials": [m.name for m in getattr(o.data, "materials", []) if m],
            "visible": o.visible_get(),
        })
    return {
        "ok": True,
        "scene_name": scene.name,
        "blend_file": bpy.data.filepath or "(unsaved)",
        "render_engine": scene.render.engine,
        "resolution": [scene.render.resolution_x, scene.render.resolution_y],
        "fps": scene.render.fps,
        "frame_range": [scene.frame_start, scene.frame_end, scene.frame_current],
        "active_camera": scene.camera.name if scene.camera else None,
        "collections": [c.name for c in bpy.data.collections],
        "materials": [m.name for m in bpy.data.materials],
        "objects": objs,
    }


def op_get_object_info(args):
    name = args.get("name", "")
    obj = bpy.data.objects.get(name)
    if obj is None:
        return {"ok": False, "error": f"Object '{name}' not found. Available: {[o.name for o in bpy.data.objects]}"}
    bbox_world = [list(round(c, 4) for c in (obj.matrix_world @ Vector(corner))) for corner in obj.bound_box]
    info = {
        "ok": True,
        "name": obj.name,
        "type": obj.type,
        "location": [round(v, 4) for v in obj.location],
        "rotation_deg": [round(math.degrees(v), 2) for v in obj.rotation_euler],
        "scale": [round(v, 4) for v in obj.scale],
        "dimensions": [round(v, 4) for v in obj.dimensions],
        "world_bbox": bbox_world,
        "parent": obj.parent.name if obj.parent else None,
        "modifiers": [{"name": m.name, "type": m.type} for m in obj.modifiers],
        "materials": [m.name for m in getattr(obj.data, "materials", []) if m],
    }
    if obj.type == "MESH" and obj.data:
        info["mesh"] = {
            "vertices": len(obj.data.vertices),
            "edges": len(obj.data.edges),
            "polygons": len(obj.data.polygons),
        }
    return info


def op_execute_python(args):
    code = args.get("code", "")
    if not code.strip():
        return {"ok": False, "error": "Empty python code."}
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    ns = {
        "bpy": bpy,
        "math": math,
        "os": os,
        "json": json,
        "Vector": Vector,
        "Euler": Euler,
        "RESULT": None,
        "configure_cycles_gpu": configure_cycles_gpu,
        "apply_material_preset": apply_material_preset,
        "hex_to_rgba": hex_to_rgba,
    }
    try:
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            exec(compile(code, "<antigravity_blender_mcp>", "exec"), ns)
        return {
            "ok": True,
            "stdout": out_buf.getvalue()[-8000:],
            "stderr": err_buf.getvalue()[-4000:],
            "result": ns.get("RESULT"),
        }
    except Exception:
        return {
            "ok": False,
            "stdout": out_buf.getvalue()[-4000:],
            "stderr": err_buf.getvalue()[-4000:],
            "error": traceback.format_exc(),
        }


def op_create_studio_scene(args):
    clear = bool(args.get("clear_scene", True))
    engine = str(args.get("engine", "CYCLES")).upper()
    backdrop = str(args.get("backdrop", "cyclorama")).lower()  # cyclorama | transparent | dark | light
    bg_color = args.get("backdrop_color", "#141418" if backdrop == "dark" else "#F4F1EC")
    samples = int(args.get("samples", 64))
    width = int(args.get("width", 1920))
    height = int(args.get("height", 1080))
    cam_lens = float(args.get("camera_lens", 65.0))
    cam_loc = args.get("camera_location", [0.0, -5.2, 2.2])
    cam_target = args.get("camera_target", [0.0, 0.0, 0.7])

    scene = bpy.context.scene
    if clear:
        bpy.ops.object.select_all(action="SELECT")
        bpy.ops.object.delete(use_global=False)
        for block_col in (bpy.data.meshes, bpy.data.materials, bpy.data.lights, bpy.data.cameras, bpy.data.curves):
            for block in list(block_col):
                if block.users == 0:
                    block_col.remove(block)

    # Render engine + GPU + AgX
    gpu_backend = "EEVEE"
    if engine == "CYCLES":
        gpu_backend = configure_cycles_gpu(scene, prefer_optix=True)
        scene.cycles.samples = samples
    else:
        scene.render.engine = "BLENDER_EEVEE"
    configure_color_management(scene)

    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.film_transparent = backdrop == "transparent"

    # Subtle ambient studio world
    if scene.world is None:
        scene.world = bpy.data.worlds.new("StudioWorld")
    scene.world.use_nodes = True
    w_bg = scene.world.node_tree.nodes.get("Background")
    if w_bg:
        w_bg.inputs["Color"].default_value = hex_to_rgba("#1A1C22" if backdrop == "dark" else "#DCE3EE")
        w_bg.inputs["Strength"].default_value = 0.25 if backdrop == "dark" else 0.45

    # Seamless curved cyclorama backdrop
    if backdrop in ("cyclorama", "dark", "light"):
        bpy.ops.mesh.primitive_plane_add(size=24.0, location=(0.0, 4.0, 0.0))
        cyc = bpy.context.active_object
        cyc.name = "Studio_Backdrop"
        # Extrude rear edge up into seamless infinity curve using bevel
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="DESELECT")
        bpy.ops.object.mode_set(mode="OBJECT")
        for v in cyc.data.vertices:
            if v.co.y > 0:
                v.select = True
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.extrude_region_move(TRANSFORM_OT_translate={"value": (0.0, 0.0, 14.0)})
        bpy.ops.object.mode_set(mode="OBJECT")
        bev = cyc.modifiers.new(name="CurveBevel", type="BEVEL")
        bev.width = 4.0
        bev.segments = 16
        bev.limit_method = "ANGLE"
        bpy.ops.object.shade_smooth()
        mat = bpy.data.materials.new("Studio_Backdrop_Mat")
        apply_material_preset(mat, "matte", base_color=bg_color, params={"roughness": 0.78})
        cyc.data.materials.append(mat)

    # 3-Point Studio Softbox Lighting Rig
    lights_spec = [
        ("Studio_Key_Light", (4.2, -3.6, 4.6), 420.0, (2.6, 2.6), "#FFF6EA"),
        ("Studio_Fill_Light", (-4.8, -2.4, 2.8), 160.0, (3.4, 2.8), "#E4EEFF"),
        ("Studio_Rim_Light", (-1.2, 4.6, 3.8), 320.0, (3.2, 1.4), "#FFF0D8"),
    ]
    target_vec = Vector(cam_target)
    for lname, lloc, power, lsize, lcol in lights_spec:
        ldata = bpy.data.lights.new(name=lname, type="AREA")
        ldata.energy = power
        ldata.shape = "RECTANGLE"
        ldata.size = lsize[0]
        ldata.size_y = lsize[1]
        ldata.color = hex_to_rgba(lcol)[:3]
        lobj = bpy.data.objects.new(name=lname, object_data=ldata)
        scene.collection.objects.link(lobj)
        lobj.location = lloc
        direction = target_vec - lobj.location
        lobj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

    # Studio Camera aimed at target
    cdata = bpy.data.cameras.new(name="Studio_Camera")
    cdata.lens = cam_lens
    cdata.sensor_width = 36.0
    if args.get("use_dof", False):
        cdata.dof.use_dof = True
        cdata.dof.focus_distance = (Vector(cam_loc) - target_vec).length
        cdata.dof.aperture_fstop = float(args.get("fstop", 4.0))
    cobj = bpy.data.objects.new(name="Studio_Camera", object_data=cdata)
    scene.collection.objects.link(cobj)
    cobj.location = cam_loc
    cobj.rotation_euler = (target_vec - cobj.location).to_track_quat("-Z", "Y").to_euler()
    scene.camera = cobj

    return {
        "ok": True,
        "engine": scene.render.engine,
        "gpu_backend": gpu_backend,
        "samples": samples,
        "resolution": [width, height],
        "backdrop": backdrop,
        "camera": cobj.name,
        "lights": [x[0] for x in lights_spec],
    }


def op_create_object(args):
    kind = str(args.get("primitive", "cube")).lower()
    name = args.get("name") or f"AGY_{kind.capitalize()}"
    loc = tuple(float(x) for x in args.get("location", [0.0, 0.0, 0.5]))
    rot = tuple(math.radians(float(x)) for x in args.get("rotation_deg", [0.0, 0.0, 0.0]))
    scale = args.get("scale", [1.0, 1.0, 1.0])
    if isinstance(scale, (int, float)):
        scale = [float(scale)] * 3
    scale = tuple(float(x) for x in scale)

    if kind == "cube":
        bpy.ops.mesh.primitive_cube_add(location=loc, rotation=rot)
    elif kind == "sphere":
        bpy.ops.mesh.primitive_uv_sphere_add(segments=48, ring_count=24, location=loc, rotation=rot)
    elif kind == "ico_sphere":
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=3, location=loc, rotation=rot)
    elif kind == "cylinder":
        bpy.ops.mesh.primitive_cylinder_add(vertices=48, location=loc, rotation=rot)
    elif kind == "cone":
        bpy.ops.mesh.primitive_cone_add(vertices=48, location=loc, rotation=rot)
    elif kind == "torus":
        bpy.ops.mesh.primitive_torus_add(major_segments=48, minor_segments=24, location=loc, rotation=rot)
    elif kind == "plane":
        bpy.ops.mesh.primitive_plane_add(location=loc, rotation=rot)
    elif kind == "monkey":
        bpy.ops.mesh.primitive_monkey_add(location=loc, rotation=rot)
    elif kind == "text_3d":
        bpy.ops.object.text_add(location=loc, rotation=rot)
        obj = bpy.context.active_object
        obj.data.body = str(args.get("text", "ANTIGRAVITY"))
        obj.data.extrude = float(args.get("extrude", 0.12))
        obj.data.bevel_depth = float(args.get("bevel", 0.015))
        obj.data.bevel_resolution = 4
        obj.data.align_x = "CENTER"
        obj.data.align_y = "CENTER"
    else:
        return {"ok": False, "error": f"Unknown primitive '{kind}'."}

    obj = bpy.context.active_object
    obj.name = name
    obj.scale = scale

    if obj.type == "MESH":
        if args.get("bevel", 0) and float(args.get("bevel", 0)) > 0:
            bev = obj.modifiers.new("Bevel", "BEVEL")
            bev.width = float(args["bevel"])
            bev.segments = 4
        if args.get("subsurf", 0) and int(args.get("subsurf", 0)) > 0:
            sub = obj.modifiers.new("Subdivision", "SUBSURF")
            sub.levels = int(args["subsurf"])
            sub.render_levels = int(args["subsurf"])
        if args.get("smooth", True):
            bpy.ops.object.shade_smooth()

    if args.get("material_preset") or args.get("color"):
        mat = bpy.data.materials.new(f"{obj.name}_Mat")
        apply_material_preset(mat, args.get("material_preset", "glossy"), base_color=args.get("color"))
        obj.data.materials.append(mat)

    return {"ok": True, "name": obj.name, "type": obj.type, "location": list(obj.location), "scale": list(obj.scale)}


def op_modify_object(args):
    name = args.get("name", "")
    obj = bpy.data.objects.get(name)
    if obj is None:
        return {"ok": False, "error": f"Object '{name}' not found."}
    action = str(args.get("action", "transform")).lower()

    if action == "delete":
        bpy.data.objects.remove(obj, do_unlink=True)
        return {"ok": True, "deleted": name}

    if action == "duplicate":
        new_obj = obj.copy()
        if obj.data:
            new_obj.data = obj.data.copy()
        bpy.context.collection.objects.link(new_obj)
        if args.get("new_name"):
            new_obj.name = args["new_name"]
        obj = new_obj

    if args.get("new_name") and action != "duplicate":
        obj.name = args["new_name"]
    if args.get("location") is not None:
        obj.location = tuple(float(x) for x in args["location"])
    if args.get("rotation_deg") is not None:
        obj.rotation_euler = tuple(math.radians(float(x)) for x in args["rotation_deg"])
    if args.get("scale") is not None:
        sc = args["scale"]
        obj.scale = tuple([float(sc)] * 3 if isinstance(sc, (int, float)) else [float(x) for x in sc])

    if args.get("smooth") is not None and obj.type == "MESH":
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        if args["smooth"]:
            bpy.ops.object.shade_smooth()
        else:
            bpy.ops.object.shade_flat()

    mod_type = args.get("add_modifier")
    if mod_type:
        m = obj.modifiers.new(name=f"AGY_{mod_type}", type=str(mod_type).upper())
        for k, v in (args.get("modifier_params") or {}).items():
            if hasattr(m, k):
                try:
                    setattr(m, k, v)
                except Exception:
                    pass

    return {"ok": True, "name": obj.name, "location": [round(x, 4) for x in obj.location], "scale": [round(x, 4) for x in obj.scale]}


def op_set_material(args):
    obj_name = args.get("object_name", "")
    obj = bpy.data.objects.get(obj_name)
    if obj is None:
        return {"ok": False, "error": f"Object '{obj_name}' not found."}
    mat_name = args.get("material_name") or f"{obj.name}_Material"
    mat = bpy.data.materials.get(mat_name) or bpy.data.materials.new(mat_name)
    apply_material_preset(
        mat,
        preset=args.get("preset", "glossy"),
        base_color=args.get("color"),
        params=args,
    )
    if len(obj.data.materials) == 0:
        obj.data.materials.append(mat)
    else:
        obj.data.materials[0] = mat
    return {"ok": True, "object": obj.name, "material": mat.name, "preset": args.get("preset", "glossy")}


def op_import_svg_3d(args):
    svg_path = args.get("svg_path", "")
    if not svg_path or not os.path.isfile(svg_path):
        return {"ok": False, "error": f"SVG file not found: {svg_path}"}
    extrude = float(args.get("extrude", 0.08))
    bevel = float(args.get("bevel", 0.012))
    target_width = float(args.get("target_width", 2.6))
    stand_upright = bool(args.get("stand_upright", True))
    override_preset = args.get("material_preset")
    override_color = args.get("color")
    turntable_frames = int(args.get("turntable_frames", 0))

    before = set(bpy.data.objects)
    bpy.ops.import_curve.svg(filepath=svg_path)
    imported = [o for o in bpy.data.objects if o not in before and o.type == "CURVE"]
    if not imported:
        return {"ok": False, "error": "No SVG curves were imported."}

    # Extrude & bevel curves cleanly while preserving original SVG fill colors unless overridden
    for c in imported:
        c.data.dimensions = "2D"
        c.data.fill_mode = "BOTH"
        c.data.extrude = extrude * 0.01  # temporarily in SVG meter scale before normalization
        c.data.bevel_depth = bevel * 0.01
        c.data.bevel_resolution = 4
        if override_preset or override_color:
            mat = bpy.data.materials.new(f"{c.name}_3DMat")
            apply_material_preset(mat, override_preset or "glossy", base_color=override_color)
            c.data.materials.clear()
            c.data.materials.append(mat)
        else:
            # Upgrade imported diffuse SVG material to sleek glossy PBR keeping original SVG Base Color
            for i, m in enumerate(c.data.materials):
                if m and m.use_nodes:
                    bsdf = m.node_tree.nodes.get("Principled BSDF")
                    if bsdf:
                        set_bsdf_input(bsdf, "Roughness", 0.18)
                        set_bsdf_input(bsdf, "Coat Weight", 0.55)
                        set_bsdf_input(bsdf, "Coat Roughness", 0.06)

    # Create parent pivot Empty to normalize size, center X/Y, stand upright, and rest cleanly on Z=0
    bpy.context.view_layer.update()
    min_v = Vector((1e9, 1e9, 1e9))
    max_v = Vector((-1e9, -1e9, -1e9))
    for o in imported:
        for corner in o.bound_box:
            wc = o.matrix_world @ Vector(corner)
            min_v.x, min_v.y, min_v.z = min(min_v.x, wc.x), min(min_v.y, wc.y), min(min_v.z, wc.z)
            max_v.x, max_v.y, max_v.z = max(max_v.x, wc.x), max(max_v.y, wc.y), max(max_v.z, wc.z)

    span_x = max(max_v.x - min_v.x, 1e-5)
    scale_factor = target_width / span_x
    center = (min_v + max_v) * 0.5

    pivot_name = args.get("name") or "SVG_3D_Logo"
    pivot = bpy.data.objects.new(pivot_name, None)
    bpy.context.scene.collection.objects.link(pivot)
    pivot.location = (0.0, 0.0, 0.0)

    # Apply true scale-normalized extrusion, bevel, and micro Z-step per SVG layer to prevent Cycles Z-fighting!
    for idx, o in enumerate(imported):
        o.data.extrude = extrude / scale_factor
        o.data.bevel_depth = bevel / scale_factor
        o.location -= center
        # Tiny physical layer offset (2.5mm per layer in final meters) eliminates overlapping coplanar Z-fighting
        o.location.z += (idx * 0.0025) / scale_factor
        o.parent = pivot

    pivot.scale = (scale_factor, scale_factor, scale_factor)
    if stand_upright:
        pivot.rotation_euler = (math.radians(90.0), 0.0, 0.0)
    bpy.context.view_layer.update()

    # Rest bottom cleanly on Z = floor_z and compute final world bounds
    floor_z = float(args.get("floor_z", 0.02))
    min_w = Vector((1e9, 1e9, 1e9))
    max_w = Vector((-1e9, -1e9, -1e9))
    for o in imported:
        for corner in o.bound_box:
            wc = o.matrix_world @ Vector(corner)
            min_w.x, min_w.y, min_w.z = min(min_w.x, wc.x), min(min_w.y, wc.y), min(min_w.z, wc.z)
            max_w.x, max_w.y, max_w.z = max(max_w.x, wc.x), max(max_w.y, wc.y), max(max_w.z, wc.z)
    dz = floor_z - min_w.z
    pivot.location.z += dz
    min_w.z += dz
    max_w.z += dz

    if args.get("auto_frame_camera", False) and bpy.context.scene.camera:
        cam = bpy.context.scene.camera
        w_center = (min_w + max_w) * 0.5
        span = max(max_w.x - min_w.x, max_w.z - min_w.z, 0.5)
        dist = span * 2.45
        cam.location = (w_center.x + dist * 0.22, w_center.y - dist, w_center.z + span * 0.25)
        cam.rotation_euler = (w_center - cam.location).to_track_quat("-Z", "Y").to_euler()

    if turntable_frames > 0:
        scene = bpy.context.scene
        scene.frame_start = 1
        scene.frame_end = turntable_frames
        pivot.rotation_euler.z = 0.0
        pivot.keyframe_insert(data_path="rotation_euler", index=2, frame=1)
        pivot.rotation_euler.z = math.radians(360.0)
        pivot.keyframe_insert(data_path="rotation_euler", index=2, frame=turntable_frames + 1)
        if pivot.animation_data and pivot.animation_data.action:
            for fc in getattr(pivot.animation_data.action, "fcurves", []):
                for kp in fc.keyframe_points:
                    kp.interpolation = "LINEAR"

    return {
        "ok": True,
        "pivot": pivot.name,
        "curves_count": len(imported),
        "target_width": target_width,
        "location": [round(x, 4) for x in pivot.location],
    }


def op_import_asset(args):
    filepath = args.get("filepath", "")
    if not filepath or not os.path.isfile(filepath):
        return {"ok": False, "error": f"Asset not found: {filepath}"}
    ext = os.path.splitext(filepath)[1].lower()
    before = set(bpy.data.objects)

    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=filepath)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=filepath)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=filepath)
    elif ext == ".stl":
        bpy.ops.wm.stl_import(filepath=filepath)
    elif ext in (".usd", ".usdc", ".usda", ".usdz"):
        bpy.ops.wm.usd_import(filepath=filepath)
    elif ext == ".blend":
        with bpy.data.libraries.load(filepath, link=False) as (data_from, data_to):
            data_to.objects = list(data_from.objects)
        for obj in data_to.objects:
            if obj is not None:
                bpy.context.scene.collection.objects.link(obj)
    else:
        return {"ok": False, "error": f"Unsupported format: {ext}"}

    imported = [o for o in bpy.data.objects if o not in before]
    if args.get("center_on_floor", False) and imported:
        bpy.context.view_layer.update()
        min_v = Vector((1e9, 1e9, 1e9))
        max_v = Vector((-1e9, -1e9, -1e9))
        for o in imported:
            if o.type in ("MESH", "CURVE"):
                for corner in o.bound_box:
                    wc = o.matrix_world @ Vector(corner)
                    min_v.x, min_v.y, min_v.z = min(min_v.x, wc.x), min(min_v.y, wc.y), min(min_v.z, wc.z)
                    max_v.x, max_v.y, max_v.z = max(max_v.x, wc.x), max(max_v.y, wc.y), max(max_v.z, wc.z)
        cx, cy = (min_v.x + max_v.x) * 0.5, (min_v.y + max_v.y) * 0.5
        for o in imported:
            if o.parent is None:
                o.location.x -= cx
                o.location.y -= cy
                o.location.z -= min_v.z

    return {"ok": True, "imported_count": len(imported), "objects": [o.name for o in imported[:30]]}


def op_export_asset(args):
    filepath = args.get("filepath", "")
    if not filepath:
        return {"ok": False, "error": "Missing output filepath."}
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    ext = os.path.splitext(filepath)[1].lower()
    sel_only = bool(args.get("selected_only", False))

    if ext in (".glb", ".gltf"):
        bpy.ops.export_scene.gltf(filepath=filepath, use_selection=sel_only, export_format="GLB" if ext == ".glb" else "GLTF_SEPARATE")
    elif ext == ".fbx":
        bpy.ops.export_scene.fbx(filepath=filepath, use_selection=sel_only)
    elif ext == ".obj":
        bpy.ops.wm.obj_export(filepath=filepath, export_selected_objects=sel_only)
    elif ext == ".stl":
        bpy.ops.wm.stl_export(filepath=filepath, export_selected_objects=sel_only)
    elif ext in (".usd", ".usdc", ".usda"):
        bpy.ops.wm.usd_export(filepath=filepath, selected_objects_only=sel_only)
    elif ext == ".blend":
        bpy.ops.wm.save_as_mainfile(filepath=filepath, copy=True)
    else:
        return {"ok": False, "error": f"Unsupported export format: {ext}"}
    return {"ok": True, "filepath": filepath, "size_bytes": os.path.getsize(filepath) if os.path.isfile(filepath) else 0}


def op_apply_hdri(args):
    hdri_path = args.get("hdri_path", "")
    if not hdri_path or not os.path.isfile(hdri_path):
        return {"ok": False, "error": f"HDRI file not found: {hdri_path}"}
    strength = float(args.get("strength", 1.0))
    rotation_deg = float(args.get("rotation_deg", 0.0))

    scene = bpy.context.scene
    if scene.world is None:
        scene.world = bpy.data.worlds.new("World")
    scene.world.use_nodes = True
    nt = scene.world.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputWorld")
    bg = nt.nodes.new("ShaderNodeBackground")
    env = nt.nodes.new("ShaderNodeTexEnvironment")
    mapping = nt.nodes.new("ShaderNodeMapping")
    texcoord = nt.nodes.new("ShaderNodeTexCoord")

    env.image = bpy.data.images.load(hdri_path, check_existing=True)
    bg.inputs["Strength"].default_value = strength
    mapping.inputs["Rotation"].default_value = (0.0, 0.0, math.radians(rotation_deg))

    nt.links.new(texcoord.outputs["Generated"], mapping.inputs["Vector"])
    nt.links.new(mapping.outputs["Vector"], env.inputs["Vector"])
    nt.links.new(env.outputs["Color"], bg.inputs["Color"])
    nt.links.new(bg.outputs["Background"], out.inputs["Surface"])

    return {"ok": True, "hdri_path": hdri_path, "strength": strength, "rotation_deg": rotation_deg}


def _ensure_camera(scene, cam_loc=None, cam_target=None):
    if scene.camera is None:
        cdata = bpy.data.cameras.new("AutoCamera")
        cdata.lens = 55.0
        cobj = bpy.data.objects.new("AutoCamera", cdata)
        scene.collection.objects.link(cobj)
        cobj.location = cam_loc or (4.0, -4.5, 2.8)
        target = Vector(cam_target or (0.0, 0.0, 0.5))
        cobj.rotation_euler = (target - cobj.location).to_track_quat("-Z", "Y").to_euler()
        scene.camera = cobj
    elif cam_loc is not None:
        scene.camera.location = tuple(float(x) for x in cam_loc)
        if cam_target is not None:
            target = Vector(cam_target)
            scene.camera.rotation_euler = (target - scene.camera.location).to_track_quat("-Z", "Y").to_euler()


def op_render_image(args):
    out_path = args.get("output_path") or os.path.join(tempfile.gettempdir(), "blender_mcp_render.png")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    scene = bpy.context.scene
    _ensure_camera(scene, args.get("camera_location"), args.get("camera_target"))

    engine = args.get("engine")
    gpu_used = None
    if engine:
        if str(engine).upper() == "CYCLES":
            gpu_used = configure_cycles_gpu(scene, prefer_optix=True)
        else:
            scene.render.engine = "BLENDER_EEVEE"
    elif scene.render.engine == "CYCLES":
        gpu_used = configure_cycles_gpu(scene, prefer_optix=True)

    if args.get("width"):
        scene.render.resolution_x = int(args["width"])
    if args.get("height"):
        scene.render.resolution_y = int(args["height"])
    if args.get("samples") and scene.render.engine == "CYCLES":
        scene.cycles.samples = int(args["samples"])
    if args.get("transparent") is not None:
        scene.render.film_transparent = bool(args["transparent"])

    ext = os.path.splitext(out_path)[1].lower()
    scene.render.image_settings.file_format = "JPEG" if ext in (".jpg", ".jpeg") else "PNG"
    scene.render.filepath = out_path
    bpy.ops.render.render(write_still=True)

    return {
        "ok": os.path.isfile(out_path),
        "output_path": out_path,
        "engine": scene.render.engine,
        "gpu_backend": gpu_used,
        "resolution": [scene.render.resolution_x, scene.render.resolution_y],
        "size_bytes": os.path.getsize(out_path) if os.path.isfile(out_path) else 0,
    }


def op_capture_viewport(args):
    out_path = args.get("output_path") or os.path.join(tempfile.gettempdir(), "blender_viewport_preview.png")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    if not bpy.app.background:
        # Try fast OpenGL viewport capture first in live GUI
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == "VIEW_3D":
                    region = next((r for r in area.regions if r.type == "WINDOW"), None)
                    if region:
                        try:
                            with bpy.context.temp_override(window=window, area=area, region=region):
                                bpy.context.scene.render.filepath = out_path
                                bpy.context.scene.render.image_settings.file_format = "PNG"
                                bpy.ops.render.opengl(write_still=True, view_context=True)
                            if os.path.isfile(out_path) and os.path.getsize(out_path) > 1024:
                                return {"ok": True, "output_path": out_path, "method": "viewport_opengl"}
                        except Exception:
                            break
    # Reliable fast preview render fallback (works in headless & live GUI)
    return op_render_image({
        "output_path": out_path,
        "width": int(args.get("width", 960)),
        "height": int(args.get("height", 540)),
        "engine": args.get("engine", "CYCLES"),
        "samples": int(args.get("samples", 24)),
        "camera_location": args.get("camera_location"),
        "camera_target": args.get("camera_target"),
    })


def op_render_animation(args):
    out_mp4 = args.get("output_path") or os.path.join(tempfile.gettempdir(), "blender_mcp_anim.mp4")
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
    scene = bpy.context.scene
    _ensure_camera(scene, args.get("camera_location"), args.get("camera_target"))

    frame_start = int(args.get("frame_start", scene.frame_start))
    frame_end = int(args.get("frame_end", scene.frame_end))
    fps = int(args.get("fps", scene.render.fps or 30))
    scene.frame_start = frame_start
    scene.frame_end = frame_end
    scene.render.fps = fps

    engine = str(args.get("engine", "CYCLES")).upper()
    if engine == "CYCLES":
        configure_cycles_gpu(scene, prefer_optix=True)
        scene.cycles.samples = int(args.get("samples", 32))
    else:
        scene.render.engine = "BLENDER_EEVEE"

    if args.get("width"):
        scene.render.resolution_x = int(args["width"])
    if args.get("height"):
        scene.render.resolution_y = int(args["height"])

    frames_dir = tempfile.mkdtemp(prefix="blender_anim_frames_")
    try:
        scene.render.image_settings.file_format = "PNG"
        scene.render.filepath = os.path.join(frames_dir, "frame_")
        bpy.ops.render.render(animation=True)

        # Encode crisp H.264 yuv420p +faststart MP4 via ffmpeg
        ffmpeg_cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-framerate", str(fps),
            "-start_number", str(frame_start),
            "-i", os.path.join(frames_dir, "frame_%04d.png"),
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-crf", "18", "-movflags", "+faststart",
            out_mp4,
        ]
        subprocess.run(ffmpeg_cmd, check=True, timeout=180)
        return {
            "ok": os.path.isfile(out_mp4),
            "output_path": out_mp4,
            "frames": frame_end - frame_start + 1,
            "fps": fps,
            "resolution": [scene.render.resolution_x, scene.render.resolution_y],
            "size_bytes": os.path.getsize(out_mp4) if os.path.isfile(out_mp4) else 0,
        }
    finally:
        shutil.rmtree(frames_dir, ignore_errors=True)


DISPATCH = {
    "ping": op_ping,
    "get_scene_info": op_get_scene_info,
    "get_object_info": op_get_object_info,
    "execute_python": op_execute_python,
    "create_studio_scene": op_create_studio_scene,
    "create_object": op_create_object,
    "modify_object": op_modify_object,
    "set_material": op_set_material,
    "import_svg_3d": op_import_svg_3d,
    "import_asset": op_import_asset,
    "export_asset": op_export_asset,
    "apply_hdri": op_apply_hdri,
    "render_image": op_render_image,
    "capture_viewport": op_capture_viewport,
    "render_animation": op_render_animation,
}


def dispatch_operation(op_name, args):
    fn = DISPATCH.get(op_name)
    if fn is None:
        return {"ok": False, "error": f"Unknown operation '{op_name}'"}
    try:
        res = fn(args or {})
        save_path = (args or {}).get("save_blend_path")
        if save_path and res.get("ok"):
            os.makedirs(os.path.dirname(os.path.abspath(save_path)), exist_ok=True)
            bpy.ops.wm.save_as_mainfile(filepath=save_path)
            res["saved_blend"] = save_path
        return res
    except Exception:
        return {"ok": False, "error": traceback.format_exc()}


if __name__ == "__main__":
    # Headless CLI entrypoint: blender --background [file.blend] --python blender_ops.py -- <req.json> <res.json>
    argv = sys.argv
    if "--" in argv:
        extra = argv[argv.index("--") + 1 :]
        if len(extra) >= 2:
            req_file, res_file = extra[0], extra[1]
            with open(req_file, "r", encoding="utf-8") as f:
                req = json.load(f)
            result = dispatch_operation(req.get("op"), req.get("args", {}))
            with open(res_file, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False)
