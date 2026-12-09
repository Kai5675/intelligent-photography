"""HK-instance render settings only; executed before the unchanged LMH service."""
import bpy
import json

scene = bpy.context.scene
if not bpy.app.background or scene.camera is None or scene.camera.name != 'HK_Stage3_Camera':
    raise RuntimeError('Expected the retained independent HK test scene')
scene.render.engine = 'CYCLES'
scene.cycles.device = 'CPU'
scene.cycles.samples = 8
scene.cycles.use_adaptive_sampling = False
scene.cycles.use_denoising = False
scene.render.resolution_x = scene.render.resolution_y = 512
scene.render.resolution_percentage = 100
scene.render.threads_mode = 'FIXED'
scene.render.threads = 2
print('HK_CPU_SETTINGS ' + json.dumps({
    'engine': scene.render.engine, 'device': scene.cycles.device,
    'samples': scene.cycles.samples, 'threads': scene.render.threads,
    'resolution': [scene.render.resolution_x, scene.render.resolution_y],
    'denoising': scene.cycles.use_denoising}), flush=True)
