"""Render a recorded motion in a separate Blender process. Never save the scene."""
import hashlib
import json
import math
from pathlib import Path
import sys

import bpy
from mathutils import Euler, Matrix, Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'lmh'))
from agent_tools import apply_action


def matrix(pose):
    return Matrix.Translation(Vector(pose['location'])) @ Euler(pose['rotation'], 'XYZ').to_matrix().to_4x4()


def point(segment, t, anchor):
    a, start = segment['action'], segment['start']
    if a['name'] == 'orbit':
        # Same pivot rotation used for the original Waterspeed continuous video.
        pivot = Matrix.Translation(Vector(anchor))
        return pivot @ Matrix.Rotation(math.radians(a['value']*t), 4, 'Z') @ pivot.inverted() @ matrix(start)
    loc, rot = apply_action(start, dict(a, value=a['value']*t))
    return matrix(dict(location=loc, rotation=rot))


def prepare(recipe):
    plan = json.loads(recipe.read_text(encoding='utf8'))
    scene = bpy.context.scene
    if hashlib.sha256(Path(bpy.data.filepath).read_bytes()).hexdigest() != plan['sha256']:
        raise ValueError('Scene identity mismatch')
    scene.frame_set(1)
    camera = bpy.data.objects.new('Recorded camera', scene.camera.data.copy())
    scene.collection.objects.link(camera)
    scene.camera = camera
    camera.data.lens = plan['lens']
    camera.rotation_mode = 'QUATERNION'
    index = 0
    previous = None
    for segment in plan['segments']:
        last = point(segment, 1, plan['anchor'])
        end = matrix(segment['end'])
        if max(abs(last[r][c]-end[r][c]) for r in range(4) for c in range(4)) > 1e-5:
            raise ValueError('Reconstruction does not match recorded camera')
        for i in range(0 if index == 0 else 1, 49):
            t = i/48
            transform = point(segment, t*t*(3-2*t), plan['anchor'])
            rotation = transform.to_quaternion()
            if previous:
                rotation.make_compatible(previous)
            previous = rotation
            index += 1
            camera.location = transform.translation
            camera.rotation_quaternion = rotation
            camera.keyframe_insert(data_path='location',frame=index)
            camera.keyframe_insert(data_path='rotation_quaternion',frame=index)
    scene.frame_start, scene.frame_end = 1, index
    scene.render.resolution_x, scene.render.resolution_y = plan['size']
    scene.render.resolution_percentage = 100
    scene.render.fps = 24
    scene.render.image_settings.media_type = 'VIDEO'
    scene.render.image_settings.file_format = 'FFMPEG'
    scene.render.ffmpeg.format = 'MPEG4'
    scene.render.ffmpeg.codec = 'H264'
    scene.render.filepath = str(recipe.with_name('motion.mp4'))
    scene.render.use_sequencer = False
    for marker in scene.timeline_markers:
        marker.camera = None
    return scene


args = sys.argv[sys.argv.index('--')+1:]
prepare(Path(args[0]))
if '--check-only' not in args:
    bpy.ops.render.render(animation=True)
