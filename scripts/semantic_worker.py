"""Blender worker for local receipts. Only the post-run evaluator reads reference poses."""
import hashlib, json, math, sys, time
from pathlib import Path

import bpy
from mathutils import Matrix, Vector, Euler
from bpy_extras.object_utils import world_to_camera_view


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def save(path, data):
    path.write_text(json.dumps(data, indent=2), encoding='utf8')


def state():
    m=scene.camera.matrix_world
    return dict(matrix_world=[list(v) for v in m],lens_mm=scene.camera.data.lens,
                pose=dict(location=list(m.translation),rotation=list(m.to_euler('XYZ'))))
def pose_set(p):
    scene.camera.matrix_world=Matrix.Translation(Vector(p['location'])) @ Euler(p['rotation'],'XYZ').to_matrix().to_4x4()
    bpy.context.view_layer.update()


def worker(path):
    q = read(path)
    d = path.parent
    safety = q['safety']
    if hashlib.sha256(Path(bpy.data.filepath).read_bytes()).hexdigest() != q['scene_sha256']:
        raise ValueError('Scene changed')
    binding = q.get('subject_binding')
    if binding:
        if set(binding) == {'collection'}:
            assert bpy.data.collections[binding['collection']]
        elif set(binding) == {'object'}:
            assert scene.objects[binding['object']]
        else:
            raise ValueError('Unknown subject mapping')
    if safety['scene']=='waterspeed':
        assert scene.render.engine=='BLENDER_EEVEE' and scene.camera.data.lens==37
        scene.render.resolution_percentage = 40
        pivot = scene.objects[safety['orbit']['anchor_id']].matrix_world.translation
        assert (pivot-Vector(safety['anchor'])).length < 1e-6 and len(safety['obstacles'])==109
        assert bpy.data.collections['01 Vehicle • photo-guided mesh']
    elif safety['scene']=='window_vase':
        assert scene.objects['Vessel'] and scene.render.engine=='CYCLES' and scene.camera.data.lens==44
    else:
        raise ValueError('No reviewed scene validation for this ID')
    assert scene.camera.data.lens==q['previous']['lens_mm']
    pose_set(q['previous']['pose'])
    before = state()
    if q['operation']=='set_pose':
        pose_set(q['pose'])
    else:
        assert q['operation']=='render'
    after = state()
    # LMH has checked the full motion. Check the actual endpoint again.
    p = after['pose']['location']
    for i, axis in enumerate('xyz'):
        lo, hi = safety['activity_bounds'][axis]
        assert lo <= p[i] <= hi
    for box in safety['obstacles']:
        assert any(abs(a-b)>h for a,b,h in zip(p,box['center'],box['half_size']))
    rec = dict(before=before,after=after,frame=1,engine=scene.render.engine,
               version=bpy.app.version_string,operation=q['operation'],status='EXECUTED')
    save(d/'camera.json',rec)
    if q['render']:
        image = d/'current.png'
        assert not image.exists()
        scene.render.image_settings.file_format='PNG'
        scene.render.filepath=str(image)
        t = time.monotonic()
        result = bpy.ops.render.render(write_still=True)
        if 'FINISHED' not in result or state()!=after:
            raise RuntimeError('Invalid camera/render')
        rec.update(image=str(image),image_sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
                   render_seconds=time.monotonic()-t,status='RENDERED')
        save(d/'camera.json',rec)


def projection(scene, camera, vertices):
    points = [world_to_camera_view(scene, camera, v) for v in vertices]
    left, right = min(v.x for v in points), max(v.x for v in points)
    bottom, top = min(v.y for v in points), max(v.y for v in points)
    return {'center': [(left + right) / 2, 1 - (bottom + top) / 2],
            'height_ratio': top - bottom, 'width_ratio': right - left,
            'full_in_frame': left >= 0 and right <= 1 and bottom >= 0 and top <= 1,
            'in_front': all(v.z > 0 for v in points)}



def evaluate(directory):
    assert (directory/'run_result.json').exists()
    case = read(directory/'experiment_manifest.json')['case']
    captures = read(directory/'captures.json')
    camera = scene.camera
    base = Path(bpy.data.filepath).parents[2]
    if case=='vase':
        reference = base/'evaluation/target_construction.json'
        target_matrix = Matrix(read(reference)[-1]['camera']['matrix_world'])
        obj = scene.objects['Vessel']
        vertices = [obj.matrix_world @ v.co for v in obj.data.vertices]
        pivot = Vector(read(base/'inputs/control/task.json')['safety']['obstacles'][0]['center'])
    else:
        reference = base/'inputs/evaluation/camera_poses.json'
        target_matrix = Matrix(read(reference)['B_front_left' if case=='ab' else 'A_rear_left']['camera_world'])
        collection = bpy.data.collections['01 Vehicle • photo-guided mesh']
        vertices = [obj.matrix_world @ v.co for obj in collection.all_objects if obj.type=='MESH'
                    and not obj.hide_render for v in obj.data.vertices]
        pivot = scene.objects['Orbit look-at'].matrix_world.translation.copy()
    camera.matrix_world = target_matrix
    bpy.context.view_layer.update()
    target = projection(scene, camera, vertices)
    desired = target_matrix.translation
    tx, ty = desired.x - pivot.x, desired.y - pivot.y
    rows = []
    for capture in captures:
        matrix = Matrix(capture['camera']['matrix_world'])
        camera.matrix_world, camera.data.lens = matrix, capture['camera']['lens_mm']
        bpy.context.view_layer.update()
        current = projection(scene, camera, vertices)
        p = matrix.translation
        cx, cy = p.x - pivot.x, p.y - pivot.y
        angle = math.degrees(math.atan2(cx * ty - cy * tx, cx * tx + cy * ty))
        errors = {'x': target['center'][0] - current['center'][0], 'y': target['center'][1] - current['center'][1],
                  'height_ratio': target['height_ratio'] - current['height_ratio'], 'width_ratio': target['width_ratio'] - current['width_ratio']}
        height, radius = desired.z - p.z, math.hypot(tx, ty) - math.hypot(cx, cy)
        rotation = math.degrees(matrix.to_quaternion().rotation_difference(target_matrix.to_quaternion()).angle) % 360
        rows.append({**capture, 'projection': current, 'target_projection': target, 'signed_composition_error': errors,
            'absolute_composition_error': {k: abs(v) for k, v in errors.items()},
            'pose_error': {'azimuth': abs(angle), 'height': abs(height), 'radius': abs(radius)},
            'azimuth_degrees_0_360': math.degrees(math.atan2(cy, cx)) % 360,
            'world_height': p.z, 'horizontal_radius': math.hypot(cx, cy),
            'translation_error': (p - desired).length, 'rotation_error_degrees': min(rotation, 360 - rotation),
            'composition_pass': abs(errors['x']) <= .02 + 1e-9 and abs(errors['y']) <= .02 + 1e-9 and
                abs(errors['height_ratio']) <= max(.01, .08 * target['height_ratio']) + 1e-9,
            'pose_pass': abs(angle) <= 8 and abs(height) <= .2 and abs(radius) <= .2,
            'semantic_status': 'PENDING_HUMAN_REVIEW', 'pixel_score': None})
    (directory / 'trajectory.json').write_text(json.dumps({'evaluator': 'independent post-run process; no control feedback',
        'truth_source': str(reference), 'rows': rows}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print('EVALUATED_CAPTURES=' + str(len(rows)))



    if directory.name=='tool-check':
        checks = []
        for prev, row, delta in zip(rows,rows[1:],(30,-30)):
            actual = (row['azimuth_degrees_0_360']-prev['azimuth_degrees_0_360']+180)%360-180
            m = Matrix(row['camera']['matrix_world'])
            expected = (pivot-m.translation).to_track_quat('-Z','Y').to_matrix()
            diff = max(abs(m[i][j]-expected[i][j]) for i in range(3) for j in range(3))
            assert abs(actual-delta)<1e-4 and diff<1e-5
            assert row['projection']['full_in_frame'] and row['projection']['in_front']
            assert row['camera']['lens_mm']==37 and row['world_height']==prev['world_height']
            assert abs(row['horizontal_radius']-prev['horizontal_radius'])<1e-5
            checks.append(dict(delta=actual,matrix_max_error=diff,radius=row['horizontal_radius'],
                               z=row['world_height'],lens=37))
        assert len(checks)==2
        save(directory/'geometry.json',checks)


mode, path = sys.argv[sys.argv.index('--')+1:]
scene = bpy.context.scene
scene.frame_set(1)
base_camera = scene.camera.evaluated_get(bpy.context.evaluated_depsgraph_get())
camera = bpy.data.objects.new('Feedback camera',base_camera.data.copy())
scene.collection.objects.link(camera)
scene.camera = camera
assert camera.data.type=='PERSP'
if mode=='worker':
    worker(Path(path))
elif mode=='evaluate':
    evaluate(Path(path))
else:
    raise ValueError(mode)
