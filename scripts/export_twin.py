#!/usr/bin/env python3
"""把仓库根目录的 3Dprint.3mf 烤成 web/twin/printed.glb。

3MF 只有打印排版，没有关节层级。Bambu 的 assemble 平移落在底板坐标
（约 180–300 mm），不能当成装配。各零件网格已被切片软件按自身包围盒居中，
零件 matrix 只剩 1e-6 量级的浮点噪声，这里一律不用。

坐标系与 web/twin.js 的 layout() 一致，节点矩阵保持默认单位阵，
装配都烘焙进顶点：

  +Z 朝前，+X 是猫的左侧，+Y 向上。
  parentJoint=body 的顶点在世界坐标，机身接地 Y=0。
  yaw / pitch 的原点是世界 (0, 36, 0)。pitch 上的头壳用这个局部坐标。
  耳关节是 pitch 再平移 (±18, 46, -2)。耳网格放在耳关节局部，
  舵盘中心在原点，舵轴沿 +Y（耳尖朝上）。

网格节点使用局部毫米坐标；GLB 的父级记录装配树与毫米到米的缩放。

复现：

  python3 scripts/export_twin.py
"""

import math
import struct
import sys
import zipfile
from array import array
from collections import deque
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / '3Dprint.3mf'
TARGET = ROOT / 'web' / 'twin' / 'printed.glb'

# web/twin.js layout()：yaw/pitch 在 (0, 36, 0)，耳根相对 pitch 为 (±18, 46, -2)。
PITCH_Y = 36.0
EAR_X = 18.0
EAR_Y = 46.0
EAR_Z = -2.0
FOOT_X = 6.70

WHITE = (0.96, 0.94, 0.91, 1.0)
BODY_WHITE = (0.95, 0.93, 0.90, 1.0)
EAR_TAN = (0.80, 0.61, 0.40, 1.0)
PAW_TAN = (0.79, 0.60, 0.40, 1.0)
TAIL_TAN = (0.76, 0.56, 0.36, 1.0)
NECK = (0.93, 0.91, 0.88, 1.0)

def local(tag):
    return tag.rsplit('}', 1)[-1]


def bounds(verts):
    xs = [v[0] for v in verts]
    ys = [v[1] for v in verts]
    zs = [v[2] for v in verts]
    return (min(xs), max(xs), min(ys), max(ys), min(zs), max(zs))


def size_of(box):
    return (box[1] - box[0], box[3] - box[2], box[5] - box[4])


def mean(verts):
    n = float(len(verts))
    return (
        sum(v[0] for v in verts) / n,
        sum(v[1] for v in verts) / n,
        sum(v[2] for v in verts) / n,
    )


def translate(verts, dx, dy, dz):
    return [(v[0] + dx, v[1] + dy, v[2] + dz) for v in verts]


def rotate_z(verts, radians, origin):
    c, s = math.cos(radians), math.sin(radians)
    ox, oy, oz = origin
    out = []
    for x, y, z in verts:
        x -= ox
        y -= oy
        out.append((ox + x * c - y * s, oy + x * s + y * c, z))
    return out


def load_named_meshes(path):
    """按 model_settings 里的源文件名取出三角网。排版变换全部丢掉。"""
    with zipfile.ZipFile(path) as package:
        settings = ElementTree.fromstring(package.read('Metadata/model_settings.config'))
        names = {}
        for obj in settings:
            if local(obj.tag) != 'object':
                continue
            for meta in obj:
                if local(meta.tag) == 'metadata' and meta.get('key') == 'name':
                    names[obj.get('id')] = meta.get('value')
                    break
        model = ElementTree.fromstring(package.read('3D/3dmodel.model'))
        meshes = {}
        for obj in model.iter():
            if local(obj.tag) != 'object' or obj.get('id') not in names:
                continue
            component = next(child for child in obj.iter() if local(child.tag) == 'component')
            member = component.get('{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}path')
            member = member.lstrip('/')
            meshes[names[obj.get('id')]] = read_mesh(package.read(member))
    return meshes


def read_mesh(payload):
    root = ElementTree.fromstring(payload)
    verts = []
    tris = []
    for node in root.iter():
        kind = local(node.tag)
        if kind == 'vertex':
            verts.append((float(node.get('x')), float(node.get('y')), float(node.get('z'))))
        elif kind == 'triangle':
            tris.append((int(node.get('v1')), int(node.get('v2')), int(node.get('v3'))))
    return verts, tris


def weld(verts, tris, cell):
    """把落在同一网格里的顶点焊在一起。轮廓误差不超过一个网格。"""
    inverse = 1.0 / cell
    buckets = {}
    remap = [0] * len(verts)
    fresh = []
    for index, (x, y, z) in enumerate(verts):
        key = (int(round(x * inverse)), int(round(y * inverse)), int(round(z * inverse)))
        slot = buckets.get(key)
        if slot is None:
            slot = [0.0, 0.0, 0.0, 0, len(fresh)]
            buckets[key] = slot
            fresh.append(None)
        slot[0] += x
        slot[1] += y
        slot[2] += z
        slot[3] += 1
        remap[index] = slot[4]
    for sx, sy, sz, count, index in buckets.values():
        fresh[index] = (sx / count, sy / count, sz / count)
    seen = set()
    welded = []
    for a, b, c in tris:
        ia, ib, ic = remap[a], remap[b], remap[c]
        if ia == ib or ib == ic or ic == ia:
            continue
        key = (ia, ib, ic) if ia < ib and ia < ic else (
            (ib, ic, ia) if ib < ic else (ic, ia, ib))
        if key in seen:
            continue
        seen.add(key)
        welded.append((ia, ib, ic))
    return fresh, welded


def face_normals(verts, tris):
    accum = [[0.0, 0.0, 0.0] for _ in verts]
    for a, b, c in tris:
        ax, ay, az = verts[a]
        bx, by, bz = verts[b]
        cx, cy, cz = verts[c]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        for index in (a, b, c):
            accum[index][0] += nx
            accum[index][1] += ny
            accum[index][2] += nz
    out = []
    for x, y, z in accum:
        length = math.sqrt(x * x + y * y + z * z) or 1.0
        out.append((x / length, y / length, z / length))
    return out


def enforce_outward(verts, tris, normals, axis, sign):
    """极端端面上的法线必须朝外。反射把绕序翻了的时候在这里改正。"""
    values = [v[axis] for v in verts]
    if sign > 0:
        limit = max(values) - 0.8
        sample = [n[axis] for v, n in zip(verts, normals) if v[axis] >= limit]
    else:
        limit = min(values) + 0.8
        sample = [n[axis] for v, n in zip(verts, normals) if v[axis] <= limit]
    if not sample:
        return tris, normals, 0.0
    score = sum(sample) / len(sample)
    # 端面法线接近切向时不强行翻面，避免把开口的薄边翻反。
    if score * sign >= -0.08:
        return tris, normals, score
    flipped = [(c, b, a) for a, b, c in tris]
    return flipped, face_normals(verts, flipped), -score


def slice_segments(verts, tris, axis, value):
    other = [i for i in range(3) if i != axis]
    u_axis, v_axis = other
    segments = []
    for a, b, c in tris:
        corners = (verts[a], verts[b], verts[c])
        hits = []
        for i in range(3):
            p0, p1 = corners[i], corners[(i + 1) % 3]
            d0 = p0[axis] - value
            d1 = p1[axis] - value
            if d0 == 0 and d1 == 0:
                continue
            if d0 == 0:
                hits.append(p0)
            elif d1 == 0:
                hits.append(p1)
            elif (d0 > 0) != (d1 > 0):
                t = d0 / (d0 - d1)
                hits.append(tuple(p0[k] + t * (p1[k] - p0[k]) for k in range(3)))
        if len(hits) >= 2:
            segments.append((hits[0], hits[1]))
    return segments, u_axis, v_axis


def opening_from_center(verts, tris, axis, value, seed_u=0.0, seed_v=0.0, res=0.2):
    segments, u_axis, v_axis = slice_segments(verts, tris, axis, value)
    if len(segments) < 20:
        return None
    us, vs = [], []
    for a, b in segments:
        us.extend((a[u_axis], b[u_axis]))
        vs.extend((a[v_axis], b[v_axis]))
    u_min, u_max = min(us) - 0.6, max(us) + 0.6
    v_min, v_max = min(vs) - 0.6, max(vs) + 0.6
    width = int((u_max - u_min) / res) + 1
    height = int((v_max - v_min) / res) + 1
    if width < 4 or height < 4 or width * height > 500000:
        return None
    occupied = bytearray(width * height)
    for a, b in segments:
        steps = int(max(abs(a[u_axis] - b[u_axis]), abs(a[v_axis] - b[v_axis])) / (res * 0.35)) + 1
        for i in range(steps + 1):
            t = i / steps
            x = int((a[u_axis] + (b[u_axis] - a[u_axis]) * t - u_min) / res)
            y = int((a[v_axis] + (b[v_axis] - a[v_axis]) * t - v_min) / res)
            if 0 <= x < width and 0 <= y < height:
                occupied[y * width + x] = 1
    sx = int((seed_u - u_min) / res)
    sy = int((seed_v - v_min) / res)
    sx = min(max(sx, 1), width - 2)
    sy = min(max(sy, 1), height - 2)
    if occupied[sy * width + sx]:
        found = None
        for radius in range(1, 40):
            for dy in range(-radius, radius + 1):
                for dx in range(-radius, radius + 1):
                    x, y = sx + dx, sy + dy
                    if 0 <= x < width and 0 <= y < height and not occupied[y * width + x]:
                        found = (x, y)
                        break
                if found:
                    break
            if found:
                break
        if not found:
            return None
        sx, sy = found
    seen = bytearray(width * height)
    queue = deque([(sx, sy)])
    seen[sy * width + sx] = 1
    min_x = max_x = sx
    min_y = max_y = sy
    count = 0
    leaked = False
    while queue:
        x, y = queue.popleft()
        count += 1
        min_x = min(min_x, x)
        max_x = max(max_x, x)
        min_y = min(min_y, y)
        max_y = max(max_y, y)
        if x == 0 or y == 0 or x == width - 1 or y == height - 1:
            leaked = True
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = x + dx, y + dy
            if 0 <= nx < width and 0 <= ny < height:
                bit = ny * width + nx
                if not occupied[bit] and not seen[bit]:
                    seen[bit] = 1
                    queue.append((nx, ny))
    return {
        'leak': leaked,
        'area': count * res * res,
        'u0': u_min + min_x * res,
        'u1': u_min + (max_x + 1) * res,
        'v0': v_min + min_y * res,
        'v1': v_min + (max_y + 1) * res,
        'plane': value,
    }


def visible_screen(verts, tris, seed):
    """前表面向内找第一处封闭的圆角矩形开口，再往里量模块让位。"""
    z_max = max(v[2] for v in verts)
    visible = None
    z = z_max - 0.15
    while z > z_max - 2.2:
        info = opening_from_center(verts, tris, 2, z, seed[0], seed[1])
        if info and not info['leak'] and 700 < info['area'] < 1700 and 28 < (info['u1'] - info['u0']) < 46:
            visible = info
            break
        z -= 0.15
    pocket = None
    z = z_max - 3.2
    while z > z_max - 6.0:
        info = opening_from_center(verts, tris, 2, z, seed[0], seed[1])
        if info and not info['leak'] and info['area'] > 1400 and (info['u1'] - info['u0']) > 42:
            pocket = info
            break
        z -= 0.4
    return visible, pocket, z_max


def ring_center(verts):
    """fv 底部转盘的圆心。低处顶点在 XZ 上绕某个圆心堆成环。"""
    band = [(v[0], v[2]) for v in verts if v[1] < -13.0]
    best = None
    cx0 = sum(p[0] for p in band) / len(band)
    cz0 = sum(p[1] for p in band) / len(band)
    for ix in range(-12, 13):
        cx = cx0 + ix * 0.5
        for iz in range(-12, 13):
            cz = cz0 + iz * 0.5
            ring = inner = 0
            for x, z in band:
                radius = math.hypot(x - cx, z - cz)
                if 6.0 <= radius <= 11.0:
                    ring += 1
                elif radius < 3.2:
                    inner += 1
            score = ring - inner * 4
            if best is None or score > best[0]:
                best = (score, cx, cz)
    ys = [v[1] for v in verts if v[1] < -13.0 and 6.0 <= math.hypot(v[0] - best[1], v[2] - best[2]) <= 11.0]
    return best[1], sum(ys) / len(ys), best[2]


def place_head_front(verts):
    # 1.obj：屏幕在 +Z 蒙皮，宽沿 X，高沿 Y，底部（-Y）是朝向脖子的开口。
    # 顶面抬到耳根高度，使中位时耳舵盘落在头顶。X/Z 已按包围盒居中，与后壳共用。
    box = bounds(verts)
    return translate(verts, 0.0, EAR_Y - box[3], 0.0)


def place_head_back(verts, front_box):
    # At mid-height the exterior walls of 1.obj end at Z=-2.8 mm.
    # Seat the front lip of 3.obj on that seam; its longest tabs overlap the shell.
    box = bounds(verts)
    return translate(verts, 0, EAR_Y - front_box[3], -2.8 - box[5])


def place_body(verts, z_offset):
    # Preserve the original orientation: b.obj has the camera and the paired
    # front-paw sockets on +Z. The tail flange and USB cutout on a.obj face -Z.
    return translate(verts, 0, -bounds(verts)[2], z_offset)


def place_ear(verts):
    # 5.obj / 6.obj 互为 X 镜像。舵盘在 -Y 端，轴沿 Y，耳壳向 +Y 伸出并略偏向 -Z。
    # 5.obj 的耳尖略偏 +X，当作猫的左耳；6.obj 是它的镜像，当作右耳。
    box = bounds(verts)
    base = [v for v in verts if v[1] < box[2] + 1.4]
    center = mean(base)
    return translate(verts, -center[0], -center[1], -center[2])


def place_paw(verts, side, front_z):
    # 9.obj 与 10.obj 互为 X 镜像。趾端在 -Y，趾尖朝 +Z，小腿背面在 -Z。
    # 源对象 X 偏移与机身中心之差为 ±6.70 mm。
    box = bounds(verts)
    return translate(verts, side * FOOT_X, -box[2], front_z - 0.6 - box[4])


def place_tail(verts, rear_z):
    # 4.obj：圆法兰在 +Z 端，管子从法兰沿 XY 弯出去。法兰贴在机身后背，
    # 绕 Z 把管子转到朝上，尖端原本就比法兰更靠 -Z，所以会伸向身后。
    # 机身外壳上没有能唯一对上的尾座孔，这是按法兰和爆炸图摆的。
    z_max = max(v[2] for v in verts)
    disk = [v for v in verts if v[2] > z_max - 2.6]
    center = mean(disk)
    tip = max(verts, key=lambda v: (v[0] - center[0]) ** 2 + (v[1] - center[1]) ** 2 + (v[2] - center[2]) ** 2)
    angle = math.pi / 2 - math.atan2(tip[1] - center[1], tip[0] - center[0])
    spun = rotate_z(verts, angle, center)
    disk = [v for v in spun if v[2] > z_max - 2.6]
    center = mean(disk)
    face = max(v[2] for v in disk)
    # 法兰中心放到后背中线、大约半高。0.4 mm 吃进外壳，避免悬空一条缝。
    return translate(spun, -center[0], 16.0 - center[1], rear_z + 0.4 - face)


def place_neck(verts):
    # fvfvfv.obj：底部是水平转盘，轴沿 Y，上面立着伸进头部的支架。
    # 整件随转头一起动，所以挂在 yaw。圆心落到关节原点。
    cx, cy, cz = ring_center(verts)
    return translate(verts, -cx, -cy, -cz)


def pack_parts(parts):
    blob = bytearray()
    views = []
    accessors = []
    materials = []
    meshes = []
    nodes = []

    def align():
        while len(blob) % 4:
            blob.append(0)

    def add_view(data, target):
        align()
        offset = len(blob)
        blob.extend(data)
        views.append({
            'buffer': 0,
            'byteOffset': offset,
            'byteLength': len(data),
            'target': target,
        })
        return len(views) - 1

    def add_vec3(values):
        raw = array('f')
        for x, y, z in values:
            raw.extend((x, y, z))
        if sys.byteorder != 'little':
            raw.byteswap()
        view = add_view(raw.tobytes(), 34962)
        xs = [v[0] for v in values]
        ys = [v[1] for v in values]
        zs = [v[2] for v in values]
        accessors.append({
            'bufferView': view,
            'componentType': 5126,
            'count': len(values),
            'type': 'VEC3',
            'min': [min(xs), min(ys), min(zs)],
            'max': [max(xs), max(ys), max(zs)],
        })
        return len(accessors) - 1

    def add_indices(indices):
        if max(indices) > 65535:
            raw = array('I', indices)
            kind = 5125
        else:
            raw = array('H', indices)
            kind = 5123
        if sys.byteorder != 'little':
            raw.byteswap()
        view = add_view(raw.tobytes(), 34963)
        accessors.append({
            'bufferView': view,
            'componentType': kind,
            'count': len(indices),
            'type': 'SCALAR',
        })
        return len(accessors) - 1

    for part in parts:
        position = add_vec3(part['positions'])
        normal = add_vec3(part['normals'])
        # 法线不需要 min/max 的包围语义，但上面的 add_vec3 写了也无妨。
        index = add_indices(part['indices'])
        materials.append({
            'name': part['name'],
            'pbrMetallicRoughness': {
                'baseColorFactor': list(part['color']),
                'metallicFactor': 0.0,
                'roughnessFactor': 0.85,
            },
        })
        meshes.append({
            'name': part['name'],
            'primitives': [{
                'attributes': {'POSITION': position, 'NORMAL': normal},
                'indices': index,
                'material': len(materials) - 1,
                'mode': 4,
            }],
        })
        node = {
            'name': part['name'],
            'mesh': len(meshes) - 1,
            'extras': {
                'parentJoint': part['joint'],
                'sourceObject': part['source'],
            },
        }
        if 'screen' in part:
            node['extras']['screenCutout'] = part['screen']
        nodes.append(node)

    # Store the neutral pose for conventional glTF viewers as well as the web rig.
    def add_joint(name, children, offset):
        nodes.append({'name': name, 'children': children, 'translation': list(offset)})
        return len(nodes) - 1

    children = {joint: [i for i, part in enumerate(parts) if part['joint'] == joint]
                for joint in ('body', 'yaw', 'pitch', 'left', 'right')}
    left = add_joint('leftEarPivot', children['left'], (EAR_X, EAR_Y, EAR_Z))
    right = add_joint('rightEarPivot', children['right'], (-EAR_X, EAR_Y, EAR_Z))
    pitch = add_joint('pitchPivot', children['pitch'] + [left, right], (0, 0, 0))
    yaw = add_joint('yawPivot', children['yaw'] + [pitch], (0, PITCH_Y, 0))
    assembly = add_joint('printedAssembly', children['body'] + [yaw], (0, 0, 0))
    nodes[assembly]['scale'] = [0.001, 0.001, 0.001]

    document = {
        'asset': {
            'version': '2.0',
            'generator': 'scripts/export_twin.py',
        },
        'scene': 0,
        'scenes': [{
            'name': 'printed-cat',
            'nodes': [assembly],
            'extras': {
                'units': 'mm',
                'frame': '+Z front, +X cat left, +Y up',
                'pitchOrigin': [0, PITCH_Y, 0],
                'earRootInPitch': [[EAR_X, EAR_Y, EAR_Z], [-EAR_X, EAR_Y, EAR_Z]],
            },
        }],
        'nodes': nodes,
        'meshes': meshes,
        'materials': materials,
        'accessors': accessors,
        'bufferViews': views,
        'buffers': [{'byteLength': len(blob) + (-len(blob) % 4)}],
    }
    return document, bytes(blob)


def glb_bytes(document, blob):
    import json
    text = json.dumps(document, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    text += b' ' * ((4 - len(text) % 4) % 4)
    blob += b'\x00' * ((4 - len(blob) % 4) % 4)
    if document['buffers'][0]['byteLength'] != len(blob):
        raise RuntimeError('GLB 缓冲长度和填充不一致')
    total = 12 + 8 + len(text) + 8 + len(blob)
    header = struct.pack('<III', 0x46546C67, 2, total)
    json_chunk = struct.pack('<II', len(text), 0x4E4F534A) + text
    bin_chunk = struct.pack('<II', len(blob), 0x004E4942) + blob
    return header + json_chunk + bin_chunk


def build(meshes):
    front = place_head_front(meshes['1.obj'][0])
    front_box = bounds(front)
    back = place_head_back(meshes['3.obj'][0], bounds(meshes['1.obj'][0]))
    body = place_body(meshes['b.obj'][0], 12.0)
    body_box = bounds(body)
    body_back = place_body(meshes['a.obj'][0], -6.6)
    left = place_ear(meshes['5.obj'][0])
    right = place_ear(meshes['6.obj'][0])
    foot_l = place_paw(meshes['9.obj'][0], 1.0, body_box[5])
    foot_r = place_paw(meshes['10.obj'][0], -1.0, body_box[5])
    tail = place_tail(meshes['4.obj'][0], bounds(body_back)[4])
    neck = place_neck(meshes['fvfvfv.obj'][0])

    seed = ((front_box[0] + front_box[1]) / 2, (front_box[2] + front_box[3]) / 2)
    visible, pocket, face_z = visible_screen(front, meshes['1.obj'][1], seed)
    screen = None
    if visible:
        screen = {
            'space': 'pitch-local',
            'frontFaceZ': round(face_z, 2),
            'visibleCenter': [
                round((visible['u0'] + visible['u1']) / 2, 2),
                round((visible['v0'] + visible['v1']) / 2, 2),
                round(visible['plane'], 2),
            ],
            'visibleSize': [
                round(visible['u1'] - visible['u0'], 2),
                round(visible['v1'] - visible['v0'], 2),
            ],
            'overlayZ': round(face_z + 0.2, 2),
        }
        if pocket:
            screen['pocketCenter'] = [
                round((pocket['u0'] + pocket['u1']) / 2, 2),
                round((pocket['v0'] + pocket['v1']) / 2, 2),
                round(pocket['plane'], 2),
            ]
            screen['pocketSize'] = [
                round(pocket['u1'] - pocket['u0'], 2),
                round(pocket['v1'] - pocket['v0'], 2),
            ]

    specs = [
        ('bodyFront', 'body', 'b.obj', BODY_WHITE, body, meshes['b.obj'][1], 0.45, 2, 1),
        ('bodyBack', 'body', 'a.obj', BODY_WHITE, body_back, meshes['a.obj'][1], 0.45, 2, -1),
        ('footL', 'body', '9.obj', PAW_TAN, foot_l, meshes['9.obj'][1], 0.28, 2, 1),
        ('footR', 'body', '10.obj', PAW_TAN, foot_r, meshes['10.obj'][1], 0.28, 2, 1),
        ('tail', 'body', '4.obj', TAIL_TAN, tail, meshes['4.obj'][1], 0.32, 2, 1),
        ('neckRing', 'yaw', 'fvfvfv.obj', NECK, neck, meshes['fvfvfv.obj'][1], 0.35, 1, 1),
        ('headFront', 'pitch', '1.obj', WHITE, front, meshes['1.obj'][1], 0.38, 2, 1),
        ('headBack', 'pitch', '3.obj', WHITE, back, meshes['3.obj'][1], 0.42, 2, -1),
        ('leftEar', 'left', '5.obj', EAR_TAN, left, meshes['5.obj'][1], 0.22, 1, 1),
        ('rightEar', 'right', '6.obj', EAR_TAN, right, meshes['6.obj'][1], 0.22, 1, 1),
    ]
    baked = []
    reports = []
    for name, joint, source, color, verts, tris, cell, axis, sign in specs:
        welded, faces = weld(verts, tris, cell)
        normals = face_normals(welded, faces)
        faces, normals, score = enforce_outward(welded, faces, normals, axis, sign)
        indices = [i for tri in faces for i in tri]
        part = {
            'name': name,
            'joint': joint,
            'source': source,
            'color': color,
            'positions': welded,
            'normals': normals,
            'indices': indices,
        }
        if name == 'headFront' and screen:
            part['screen'] = screen
        baked.append(part)
        box = bounds(welded)
        reports.append({
            'name': name,
            'source': source,
            'joint': joint,
            'tris': len(faces),
            'srcTris': len(tris),
            'box': box,
            'outward': round(score, 3),
        })
    return baked, reports, screen, bounds(body), bounds(body_back)


def world_shift(joint):
    if joint == 'body':
        return (0.0, 0.0, 0.0)
    if joint in ('yaw', 'pitch'):
        return (0.0, PITCH_Y, 0.0)
    if joint == 'left':
        return (EAR_X, PITCH_Y + EAR_Y, EAR_Z)
    if joint == 'right':
        return (-EAR_X, PITCH_Y + EAR_Y, EAR_Z)
    raise KeyError(joint)


def print_report(reports, screen, body_box, back_box, bracket):
    bracket_box = bounds(bracket[0])
    print('中位姿态下的包围盒（mm）。局部是节点坐标，世界是关节原点加上局部。')
    print(f'{"name":<12} {"source":<14} {"joint":<6} {"tris":>7} {"local size":<22} {"world min":<24} {"world max"}')
    for item in reports:
        box = item['box']
        dx, dy, dz = size_of(box)
        sx, sy, sz = world_shift(item['joint'])
        print(
            f'{item["name"]:<12} {item["source"]:<14} {item["joint"]:<6} {item["tris"]:7d} '
            f'{dx:6.2f}×{dy:5.2f}×{dz:5.2f}  '
            f'({box[0]+sx:7.2f},{box[2]+sy:6.2f},{box[4]+sz:7.2f}) '
            f'({box[1]+sx:7.2f},{box[3]+sy:6.2f},{box[5]+sz:7.2f}) '
            f'out {item["outward"]:+.2f}'
        )
    bw, bh, bd = size_of(body_box)
    print(f'\n机身前壳外廓 {bw:.2f} × {bh:.2f} × {bd:.2f} mm，底面 Y=0，前端 Z={body_box[5]:.2f}，后端 Z={body_box[4]:.2f}。')
    head = next(item for item in reports if item['name'] == 'headFront')
    print(f'头框宽 {head["box"][1] - head["box"][0]:.2f} mm（1.obj）。机身前壳是上面的 {bw:.2f} mm，没有缩放到 51 mm。')
    print(f'机身后壳高度 {back_box[3]-back_box[2]:.2f} mm，前后壳按底面及周边装配缝对齐。')
    if screen:
        cx, cy, cz = screen['visibleCenter']
        w, h = screen['visibleSize']
        print('\n屏幕镂空（pitch 局部，头壳节点矩阵是单位阵）：')
        print(f'  可见开口 {w:.2f} × {h:.2f} mm，中心 ({cx:.2f}, {cy:.2f}, {cz:.2f})，外表面 Z={screen["frontFaceZ"]:.2f}')
        print(f'  叠画面建议放在中心 ({cx:.2f}, {cy:.2f}, {screen["overlayZ"]:.2f})，法线 +Z，尺寸用可见开口。')
        print(f'  世界坐标中心 ({cx:.2f}, {cy + PITCH_Y:.2f}, {cz:.2f})。开口是圆角矩形，给出的是它的轴对齐包围盒。')
        if 'pocketSize' in screen:
            pw, ph = screen['pocketSize']
            px, py, pz = screen['pocketCenter']
            print(f'  唇后的模块让位约 {pw:.2f} × {ph:.2f} mm，中心 ({px:.2f}, {py:.2f}, {pz:.2f})。')
    cw, ch, cd = size_of(bracket_box)
    print('\n未装进 GLB 的内部件：')
    print(f'  c.obj  {cw:.2f}×{ch:.2f}×{cd:.2f} mm，{len(bracket[1])} 三角。薄支架，上面有长圆孔，')
    print('  对不上舵盘、头壳螺柱或机身螺柱，机械安装不确定，所以没有烘焙。')


def main():
    if not SOURCE.is_file():
        raise SystemExit(f'找不到 {SOURCE}')
    meshes = load_named_meshes(SOURCE)
    expected = {'1.obj', '3.obj', '4.obj', '5.obj', '6.obj', '9.obj', '10.obj', 'a.obj', 'b.obj', 'c.obj', 'fvfvfv.obj'}
    missing = expected - set(meshes)
    if missing:
        raise SystemExit(f'3MF 缺少零件：{sorted(missing)}')
    baked, reports, screen, body_box, back_box = build(meshes)
    document, blob = pack_parts(baked)
    payload = glb_bytes(document, blob)
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_bytes(payload)
    print(f'写入 {TARGET} ，{len(payload)} 字节，未压缩 GLB。')
    print_report(reports, screen, body_box, back_box, meshes['c.obj'])


if __name__ == '__main__':
    main()
