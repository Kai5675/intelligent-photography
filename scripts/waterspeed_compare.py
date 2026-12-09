"""Run inside Blender. The scene, Coach Python package and evidence stay local."""

import argparse
from dataclasses import asdict
import json
from math import degrees
from pathlib import Path
import sys
from time import monotonic

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Euler, Matrix, Vector


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ROUTES = (
    ("A_to_B", "A_rear_left", "B_front_left", "waterspeed-qwen-verified"),
    ("B_to_A", "B_front_left", "A_rear_left", "waterspeed-qwen-reverse-check"),
)
METHODS = ("coach_replay", "lmh_basic", "fusion_pose")

from hk_agent.core import Composition, Config
from hk_agent.waterspeed_fusion import (
    accepts_motion, basic_motion, composition_error, composition_passes,
    difference, geometry_candidates, within_pose_tolerance,
)
from lmh.agent_tools import apply_action as lmh_motion


def pose(camera):
    transform = camera.matrix_world.copy()
    return {
        "location": list(transform.translation),
        "rotation": list(transform.to_euler("XYZ")),
    }


def project(scene, camera, vertices):
    points = [world_to_camera_view(scene, camera, vertex) for vertex in vertices]
    if any(p.z <= 0 for p in points):
        raise ValueError("A vehicle projection crosses the camera plane")
    left, right = min(v.x for v in points), max(v.x for v in points)
    bottom, top = min(v.y for v in points), max(v.y for v in points)
    if left < 0 or right > 1 or bottom < 0 or top > 1:
        raise ValueError("The full vehicle is outside the frame")
    return Composition.parse({
        "subject": "waterspeed", "center": [(left + right) / 2, 1 - (bottom + top) / 2],
        "height_ratio": top - bottom,
    })


def camera_aim(location, pivot):
    return Matrix.Translation(location) @ (pivot - location).to_track_quat("-Z", "Y").to_matrix().to_4x4()


def move(camera, action, scene, pivot, coach_motion):
    name, value = action["name"], action["value"]
    if name in {"orbit", "elevate", "radial"}:
        if name == "orbit":
            coach_motion(camera, {"operation": "orbit", "amount": value}, scene, "Orbit look-at")
        else:
            location = camera.matrix_world.translation.copy()
            if name == "elevate":
                location.z += value
            else:
                radial = Vector((location.x - pivot.x, location.y - pivot.y, 0))
                if radial.length + value <= .01:
                    raise ValueError("Proposed move crosses the orbit center")
                location += radial.normalized() * value
            camera.matrix_world = camera_aim(location, pivot)
    else:
        location, rotation = lmh_motion(pose(camera), action)
        camera.matrix_world = Matrix.Translation(location) @ Euler(rotation, "XYZ").to_matrix().to_4x4()
    bpy.context.view_layer.update()


def replay_actions(path):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return [
        {"name": row["camera_action"]["operation"], "value": row["camera_action"]["amount"],
         "unit": "degree" if row["camera_action"]["operation"] == "orbit" else "scene_unit"}
        for row in rows if row["event"] == "render"
    ]


def metrics(camera, target_matrix, pivot, current, target, config):
    position = camera.matrix_world.translation
    desired = target_matrix.translation
    residual = difference(position, desired, pivot)
    orientation_delta = degrees(
        camera.matrix_world.to_quaternion().rotation_difference(target_matrix.to_quaternion()).angle
    ) % 360
    return {
        "pose_error": {key: abs(value) for key, value in asdict(residual).items()},
        "translation_error": (position - desired).length,
        "rotation_error_degrees": min(orientation_delta, 360 - orientation_delta),
        "composition_error": composition_error(current, target),
        "pose_pass": within_pose_tolerance(residual),
        "composition_pass": composition_passes(current, target, config),
    }


def select_motion(method, candidates, camera, target_matrix, before, residual, scene, pivot, vertices, coach_motion):
    rejected = []
    for action in candidates:
        try:
            move(camera, action, scene, pivot, coach_motion)
            project(scene, camera, vertices)
            after_error = difference(camera.matrix_world.translation, target_matrix.translation, pivot)
            if method == "fusion_pose":
                if action["name"] in {"orbit", "elevate", "radial"}:
                    if not accepts_motion(residual, after_error, action["name"]):
                        raise ValueError("Candidate increased an independent pose residual")
                elif not within_pose_tolerance(after_error):
                    raise ValueError("Composition adjustment left the pose acceptance region")
        except ValueError as error:
            camera.matrix_world = before
            bpy.context.view_layer.update()
            rejected.append({"action": action, "reason": str(error)})
        else:
            return action, rejected
    return None, rejected


def run_method(args, method, route, scene, camera, pivot, vertices, initial, goal, archived, coach_motion):
    config = Config(max_iterations=args.max_steps)
    started = monotonic()
    target_matrix = Matrix(goal["camera_world"])
    camera.matrix_world = target_matrix
    camera.data.lens = goal["lens_mm"]
    bpy.context.view_layer.update()
    target = project(scene, camera, vertices)
    camera.matrix_world = Matrix(initial["camera_world"])
    camera.data.lens = initial["lens_mm"]
    bpy.context.view_layer.update()
    steps, actions, blocked = [], 0, 0
    stop = "step_budget"
    while True:
        current = project(scene, camera, vertices)
        scores = metrics(camera, target_matrix, pivot, current, target, config)
        steps.append({"index": actions, "pose": pose(camera), "composition": asdict(current), **scores})
        if method == "coach_replay" and actions == len(archived):
            stop = "recorded_run_ended"
            break
        if method == "lmh_basic" and scores["composition_pass"]:
            stop = "basic_composition_satisfied"
            break
        if method == "fusion_pose" and scores["pose_pass"] and scores["composition_pass"]:
            stop = "pose_and_composition_satisfied"
            break
        if actions == args.max_steps:
            break
        before = camera.matrix_world.copy()
        residual = difference(before.translation, target_matrix.translation, pivot)
        if method == "coach_replay":
            candidates = [archived[actions]]
        elif method == "lmh_basic":
            candidates = [basic_motion(current, target, config)]
        else:
            candidates = list(geometry_candidates(residual)) or [basic_motion(current, target, config)]
        action, rejected = select_motion(
            method, [item for item in candidates if item is not None], camera, target_matrix,
            before, residual, scene, pivot, vertices, coach_motion,
        )
        if rejected:
            steps[-1]["rejected_candidates"] = rejected
            blocked += len(rejected)
        if action is None:
            stop = "no_valid_candidate" if rejected else "no_remaining_action"
            break
        steps[-1]["action"] = action
        actions += 1
    directory = args.output / route / method
    directory.mkdir(parents=True, exist_ok=False)
    scene.render.filepath = str(directory / "final.png")
    if "FINISHED" not in bpy.ops.render.render(write_still=True):
        raise RuntimeError("Blender failed to render the final frame")
    result = {
        "method": method, "route": route, "stop": stop, "actions": actions,
        "blocked_actions": blocked, "steps": steps, "final_frame": str(directory / "final.png"),
        "seconds_including_final_render": round(monotonic() - started, 3),
    }
    (directory / "trajectory.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"{route} {method}: {result['stop']} {steps[-1]['pose_error']}", flush=True)
    return result


def offline_review(coach_root, records, pivot):
    refs = json.loads((coach_root / "coach/samples/waterspeed/camera_poses.json").read_text(encoding="utf-8"))
    reviewed = []
    for label, target_key, folder in records:
        desired = Matrix(refs[target_key]["camera_world"]).translation
        rows = [json.loads(line) for line in (coach_root / folder / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
        active = None
        for row in rows:
            if row["event"] == "render":
                b, a = [Matrix(row[key]["matrix_world"]).translation for key in ("before", "after")]
                old, new = difference(b, desired, pivot), difference(a, desired, pivot)
                active = {"case": label, "attempt": row["attempt"], "model_pass": None,
                          "angle_before": abs(old.azimuth), "angle_after": abs(new.azimuth),
                          "height_error": abs(new.height), "geometry_pass": within_pose_tolerance(new)}
                reviewed.append(active)
            if row["event"] == "verification":
                active["model_pass"] = row["is_achieved"]
    return reviewed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--coach-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-steps", type=int, default=8)
    parser.add_argument("--resolution", type=int, default=40)
    parser.add_argument("--method", choices=("compare", *METHODS), default="compare")
    parser.add_argument("--route", choices=("both", *(route[0] for route in ROUTES)), default="both")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    args.coach_root, args.output = args.coach_root.resolve(), args.output.resolve()
    if args.max_steps < 1 or not 1 <= args.resolution <= 100:
        parser.error("max-steps and resolution must be positive and resolution at most 100")
    sys.path.insert(0, str(args.coach_root))
    from coach.blender_worker import apply_action as coach_motion

    args.output.mkdir(parents=True, exist_ok=False)
    sample = args.coach_root / "coach/samples/waterspeed"
    refs = json.loads((sample / "camera_poses.json").read_text(encoding="utf-8"))
    scene = bpy.context.scene
    scene.frame_set(1)
    base = scene.camera.evaluated_get(bpy.context.evaluated_depsgraph_get())
    camera = bpy.data.objects.new("Waterspeed comparison", base.data.copy())
    scene.collection.objects.link(camera)
    scene.camera = camera
    pivot = scene.objects["Orbit look-at"].matrix_world.translation.copy()
    subject = bpy.data.collections["01 Vehicle • photo-guided mesh"]
    vertices = [obj.matrix_world @ vertex.co for obj in subject.all_objects
                if obj.type == "MESH" and not obj.hide_render for vertex in obj.data.vertices]
    if not vertices:
        raise ValueError("No vehicle geometry to measure")
    scene.render.resolution_percentage = args.resolution
    scene.render.image_settings.file_format = "PNG"
    routes = [route for route in ROUTES if args.route in ("both", route[0])]
    methods = METHODS if args.method == "compare" else (args.method,)
    if args.method == "compare":
        review = offline_review(args.coach_root, [
            ("historical_wrong_turn", "B_front_left", "waterspeed-qwen-auto"),
            *[(route, goal, folder) for route, _, goal, folder in routes],
        ], pivot)
        (args.output / "offline_review.json").write_text(json.dumps(review, indent=2), encoding="utf-8")
    results = []
    for route, initial, goal, folder in routes:
        stored = (
            replay_actions(args.coach_root / folder / "trace.jsonl")
            if "coach_replay" in methods else []
        )
        for method in methods:
            results.append(run_method(
                args, method, route, scene, camera, pivot, vertices,
                refs[initial], refs[goal], stored, coach_motion,
            ))
    (args.output / "comparison.json").write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
