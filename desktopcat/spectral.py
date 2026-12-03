"""Local RGB/NIR alignment and transfer of measured NIR edges to the RGB plane."""

import asyncio
import io
import math
from base64 import b64encode

import cv2
import numpy as np
from aiohttp import web
from PIL import Image, UnidentifiedImageError

from .spectral_scene import SceneRecognition


FILE_LIMIT = 6 * 1024 * 1024
LONG_EDGE = 800


def _decode(raw):
    try:
        with Image.open(io.BytesIO(raw)) as header:
            w, h = header.size
            if (header.format not in ('JPEG', 'PNG', 'TIFF') or min(w, h) < 160
                    or max(w, h) > 5000 or w * h > 12_000_000 or getattr(header, 'n_frames', 1) != 1):
                raise ValueError('请选择至少 160 像素的单帧 JPEG、PNG 或 TIFF 图像')
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError('无法读取图像，请检查文件格式') from exc
    try:
        image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    except cv2.error as exc:
        raise ValueError('无法解码图像，请检查文件格式') from exc
    if (image is None or image.dtype not in (np.uint8, np.uint16)
            or image.ndim == 3 and image.shape[2] not in (3, 4)):
        raise ValueError('请使用 8 位或 16 位灰度或彩色图像')
    return image


def _display(image):
    if image.dtype == np.uint8:
        return image
    low, high = np.percentile(image, [1, 99])
    return np.round(255 * np.clip((image.astype(np.float32) - low) / max(1., high - low), 0, 1)).astype(np.uint8)


def _gray(image):
    return image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def _structure(image):
    light = cv2.GaussianBlur(image, (5, 5), .8).astype(np.float32) / 255.0
    x, y = (cv2.Sobel(light, cv2.CV_32F, dx, dy, ksize=3) for dx, dy in ((1, 0), (0, 1)))
    strength = cv2.GaussianBlur(cv2.magnitude(x, y), (0, 0), 1.4)
    # A camera crop or an earlier warp may contain hard black padding connected to the border.
    # Exclude its artificial transition from cross-spectral matching.
    _, regions = cv2.connectedComponents(np.uint8(image <= 3))
    border = np.concatenate((regions[0], regions[-1], regions[:, 0], regions[:, -1]))
    padding = np.unique(border[border != 0])
    if len(padding):
        masked = cv2.dilate(np.uint8(np.isin(regions, padding)), np.ones((11, 11), np.uint8))
        strength[masked != 0] = 0
    scale = np.percentile(strength, 97)
    if scale < .025:
        return None
    return np.clip(strength / scale, 0, 1).astype(np.float32)


def _plausible(matrix, width, height):
    a, b, shift_x = matrix[0]
    c, d, shift_y = matrix[1]
    return (np.isfinite(matrix).all() and .78 <= math.hypot(a, c) <= 1.24
            and abs(a - d) < .04 and abs(b + c) < .04 and abs(math.atan2(c, a)) < math.radians(18)
            and abs(shift_x) <= .30 * width and abs(shift_y) <= .30 * height)


def _sift(reference, moving):
    detector = cv2.SIFT_create(nfeatures=1400, contrastThreshold=.025)
    near, features_near = detector.detectAndCompute(np.uint8(255 * moving), None)
    color, features_color = detector.detectAndCompute(np.uint8(255 * reference), None)
    if features_near is None or features_color is None or min(len(near), len(color)) < 8:
        return None
    matcher = cv2.BFMatcher(cv2.NORM_L2)

    def matches(source, target):
        return {first.queryIdx: first.trainIdx for first, second in matcher.knnMatch(source, target, k=2)
                if first.distance < .78 * second.distance}

    backward = matches(features_color, features_near)
    pairs = [(n, c) for n, c in matches(features_near, features_color).items() if backward.get(c) == n]
    if len(pairs) < 7:
        return None
    original = np.float32([near[n].pt for n, _ in pairs])
    expected = np.float32([color[c].pt for _, c in pairs])
    transform, inliers = cv2.estimateAffinePartial2D(original, expected, method=cv2.RANSAC,
                                                      ransacReprojThreshold=3., confidence=.995)
    if transform is None or inliers.sum() < 6:
        return None
    spread = cv2.contourArea(cv2.convexHull(expected[inliers.reshape(-1) == 1]))
    return transform if spread >= .018 * reference.size else None


def _phase_candidates(reference, moving):
    """Search a few small rotations before estimating translation with phase correlation."""
    h, w = reference.shape
    factor = min(1., 420 / max(w, h))
    size = round(w * factor), round(h * factor)
    ref = cv2.resize(reference, size, interpolation=cv2.INTER_AREA)
    near = cv2.resize(moving, size, interpolation=cv2.INTER_AREA)
    window = cv2.createHanningWindow(size, cv2.CV_32F)
    for angle in (0, -4, 4, -8, 8, -12, 12):
        rotate = cv2.getRotationMatrix2D((size[0] / 2, size[1] / 2), angle, 1.)
        rotated = cv2.warpAffine(near, rotate, size) if angle else near.copy()
        (dx, dy), strength = cv2.phaseCorrelate(ref.copy(), rotated, window)
        if strength > .10:
            rotate[:, 2] = (rotate[:, 2] - [dx, dy]) / factor
            yield rotate


def _correlation(first, second):
    if len(first) < 60:
        return 0.
    a, b = first - first.mean(), second - second.mean()
    divisor = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(np.dot(a, b) / divisor) if divisor > .5 else 0.


def _score(reference, moving, transform):
    h, w = reference.shape
    warped = cv2.warpAffine(moving, transform, (w, h))
    mask = cv2.warpAffine(np.ones_like(moving, dtype=np.uint8), transform, (w, h), flags=cv2.INTER_NEAREST)
    mask = cv2.erode(mask, np.ones((7, 7), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(bool)
    overlap = float(np.mean(mask))
    tiles = 0
    for y in (slice(0, h // 2), slice(h // 2, h)):
        for x in (slice(0, w // 2), slice(w // 2, w)):
            chosen = mask[y, x]
            if _correlation(reference[y, x][chosen], warped[y, x][chosen]) >= .16:
                tiles += 1
    return _correlation(reference[mask], warped[mask]), overlap, tiles, mask


def _jpeg(image):
    ok, data = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 87])
    if not ok:
        raise ValueError('处理结果无法编码')
    return 'data:image/jpeg;base64,' + b64encode(data).decode('ascii')


def align(rgb, nir, *, scene_model=None):
    original_h, original_w = rgb.shape[:2]
    nh, nw = nir.shape[:2]
    if abs((nw / nh) / (original_w / original_h) - 1.) > .06:
        raise ValueError('两张图像的宽高比相差较大，请先裁为相同取景范围')
    factor = min(1., LONG_EDGE / max(original_h, original_w))
    w, h = round(original_w * factor), round(original_h * factor)
    rgb = _display(cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA))
    nir = _display(cv2.resize(nir, (w, h), interpolation=cv2.INTER_AREA))
    contrast_color, contrast_near = _structure(_gray(rgb)), _structure(_gray(nir))
    if contrast_color is None or contrast_near is None:
        return {'status': 'low_texture'}
    candidates = [np.array([[1, 0, 0], [0, 1, 0]], dtype=np.float32)]
    candidates.extend(_phase_candidates(contrast_color, contrast_near))
    sift = _sift(contrast_color, contrast_near)
    if sift is not None:
        candidates.append(sift)

    def rank(transform):
        score, overlap, tiles, _ = _score(contrast_color, contrast_near, transform)
        return score * math.sqrt(overlap) if tiles >= 2 else -1

    plausible = [candidate for candidate in candidates if _plausible(candidate, w, h)]
    best = max(plausible, key=rank)
    inverse = cv2.invertAffineTransform(best.astype(np.float32))
    try:
        _, warp = cv2.findTransformECC(contrast_color, contrast_near, inverse, cv2.MOTION_AFFINE,
                                       (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 40, .0001), None, 3)
    except cv2.error:
        pass
    else:
        refined = cv2.invertAffineTransform(warp)
        if _plausible(refined, w, h) and rank(refined) >= rank(best):
            best = refined
    score, overlap, tiles, mask = _score(contrast_color, contrast_near, best)
    metrics = dict(similarity=round(score, 3), overlap=round(overlap, 3), matching_zones=tiles)
    if score < .29 or overlap < .66 or tiles < 3:
        return {'status': 'unreliable', **metrics}

    near_gray = _gray(nir)
    near = cv2.warpAffine(near_gray, best, (w, h))
    edges = cv2.Canny(cv2.GaussianBlur(near, (3, 3), .8), 35, 85) > 0
    outlines = cv2.dilate(edges.astype(np.uint8), np.ones((2, 2), np.uint8)).astype(bool) & mask
    if rgb.ndim == 2:
        rgb = cv2.cvtColor(rgb, cv2.COLOR_GRAY2BGR)
    elif rgb.shape[2] == 4:
        rgb = cv2.cvtColor(rgb, cv2.COLOR_BGRA2BGR)
    preview = rgb.copy()
    preview[outlines] = (.42 * rgb[outlines] + .58 * np.array([40, 167, 255])).astype(np.uint8)
    result = {'status': 'aligned', 'size': [w, h], 'transform': best.tolist(), **metrics,
              'rgb': _jpeg(rgb), 'nir': _jpeg(near), 'overlay': _jpeg(preview)}
    if scene_model is not None:
        result['scene'] = scene_model.describe(rgb, near_gray)
    return result


def register(app):
    job = None
    scene_model = SceneRecognition()

    async def analyze(request):
        nonlocal job
        if not request.content_type.startswith('multipart/'):
            raise ValueError('请选择两张图像')
        parts = await request.multipart()
        images = {}
        async for part in parts:
            name = getattr(part, 'name', None)
            if name not in ('rgb', 'nir') or name in images:
                raise ValueError('请各上传一张可见光图像和近红外图像')
            data = bytearray()
            while chunk := await part.read_chunk(64 * 1024):
                data.extend(chunk)
                if len(data) > FILE_LIMIT:
                    raise ValueError('每张图像最大 6 MB')
            images[name] = bytes(data)
        if set(images) != {'rgb', 'nir'}:
            raise ValueError('请各上传一张可见光图像和近红外图像')
        if job and not job.done():
            raise web.HTTPTooManyRequests(text='正在处理另一组光谱图像')
        job = asyncio.create_task(asyncio.to_thread(lambda: align(_decode(images['rgb']), _decode(images['nir']),
                                                                scene_model=scene_model)))
        job.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
        return web.json_response(await asyncio.shield(job), headers={'Cache-Control': 'no-store'})

    app.router.add_post('/api/desktop-spectral/compare', analyze)
