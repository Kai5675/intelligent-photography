"""Join finished run receipts, model audit and independent projections. Never starts Blender/API."""
from pathlib import Path
import json
from PIL import Image, ImageDraw, ImageFont, ImageChops, ImageStat

ROOT = Path(__file__).resolve().parents[1]/'test-results/semantic-lite'


def read(p):
    return json.loads(p.read_text(encoding='utf8'))


def label(a):
    if not a:
        return 'Start'
    unit = '°' if a['unit']=='degree' else 'u'
    return f"{a['name']} {a['value']:+g}{unit}"


def compare(d):
    meta = read(d/'experiment_manifest.json')
    result = read(d/'run_result.json')
    native = read(d/'native/result.json')
    rows = read(d/'trajectory.json')['rows']
    target = ROOT/'cases'/meta['case']/'inputs/control/target.png'
    events = d/'model_requests.jsonl'
    log = [json.loads(x) for x in events.read_text(encoding='utf8').splitlines()] if events.exists() else []
    sends = [x for x in log if x['event']=='request']
    responses = {x['request_id']:x for x in log if x['event']=='response'}
    decisions = {r['capture_id']:r for r in native.get('decisions',[])}
    snapshots = [a['before'] for a in native['actions']]+[native['current']]
    ref = Image.open(target).convert('RGB')
    mode = 'Qwen4-Max  /  Blender' if meta['live'] else 'SIMULATED DECISIONS  /  REAL BLENDER'
    count = len(rows)+1
    width, height = ref.size
    cols = min(3,count) if count!=4 else 2
    bands = (count+cols-1)//cols
    page = Image.new('RGB',(cols*(width+16)+16,bands*(height+78)+74),'#101d27')
    draw = ImageDraw.Draw(page)
    def write(x,y,t,size=17,color='#f4f8fa'):
        try:
            font = ImageFont.truetype('arial.ttf',size)
        except OSError:
            font = ImageFont.load_default()
        draw.text((x,y),t,fill=color,font=font)
    write(16,18,mode+'     |     '+meta['case'].upper()+'     /     '+d.name,20,'#92dfce')
    lines = ['# '+d.name, '', '真实模型与Blender' if meta['live'] else
        '**模拟响应，真实Blender。模拟停止状态仅用于测试，不能证明自主判断。**',
        '', '![过程](sequence.png)', '', '|图|进入本图的动作|相机XYZ|网格误差X / Y / H|方位差|二维 / 三维|像素分|',
        '|---|---|---|---|---|---|---|']
    notes = []
    for i in range(count):
        x = 16+(i%cols)*(width+16)
        y = 60+(i//cols)*(height+78)
        if i==len(rows):
            page.paste(ref,(x,y))
            write(x,y+height+9,'Reference only',18,'#92dfce')
            continue
        row = rows[i]
        image = Path(row['image'])
        frame = Image.open(image).convert('RGB')
        page.paste(frame,(x,y))
        score = round(1-sum(ImageStat.Stat(ImageChops.difference(frame,ref)).mean)/765,4)
        snap = snapshots[i]
        assert snap['image']['sha256']==row['sha256'] and abs(snap['score']-score)<.00011
        action = native['actions'][i-1]['action'] if i else None
        dec = decisions.get(snap['capture_id'])
        row.update(pixel_score=score,executed=action,decision=dec)
        if i<len(sends):
            request = sends[i]
            assert [a['sha256'] for a in request['actual_images']]==[row['sha256'],meta['target']]
            reply = responses.get(request['request_id'],{})
            row.update(usage=reply.get('usage'),request_id=request['request_id'],seconds_api=reply.get('elapsed_seconds'))
        angles = row['pose_error']['azimuth']
        e = row['absolute_composition_error']
        values = ' / '.join(f'{e[k]:.4f}' for k in ('x','y','height_ratio'))
        xyz = ', '.join(f'{v:.3f}' for v in row['camera']['pose']['location'])
        write(x,y+height+9,f"{i:02}   {label(action)}     |     azimuth error {angles:.2f}°")
        write(x,y+height+35,'X / Y / H     '+values,15,'#adbeca')
        checks = ' / '.join('通过' if row[k] else '未过' for k in ('composition_pass','pose_pass'))
        lines.append(f"|[{i}]({image.relative_to(d).as_posix()})|{label(action)}|{xyz}|{values}|{angles:.3f}°|{checks}|{score}|")
        if dec and meta['live']:
            o = dec['observation']
            notes.extend([f"### 图{i}的反馈", '',
                f"{o['current']['view_angle']} → {o['target']['view_angle']}，{o['view_match']}。{o['evidence']}",
                '', f"前次效果为{o['effect']}。建议环绕{o['orbit']}，二维测量误差为{dec['errors']}。",''])
    page.save(d/'sequence.png')
    used = result['budget']['used']
    tokens = sum((x.get('usage') or {}).get('total_tokens',0) for x in responses.values())
    summary = dict(**result,live=meta['live'],rows=rows,reported_tokens=tokens,
                   render_seconds=sum(r['seconds'] for r in rows))
    (d/'comparison.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf8')
    lines.extend(['',f"停止码为 `{result['reason']}`。渲染{used['renders']}次，实际发送{used['actual_network_sends']}次，"
        f"已报告用量{tokens} Token，执行耗时{result['elapsed']:.2f}秒。",'',
        '[逐轮明细](comparison.json) · [执行日志](decision_trace.jsonl) · [原生状态](native/result.json)','',*notes])
    (d/'comparison.md').write_text('\n'.join(lines),encoding='utf8')
    print(d.name, result['reason'],used['actual_network_sends'],tokens,summary['render_seconds'])


if __name__=='__main__':
    for path in sorted(ROOT.glob('*/trajectory.json')):
        compare(path.parent)
