import {cameraJpeg} from './media.js';
import {DepthMapPanel} from './depth-map.js';
import {usbCameraPreview} from './usb-media.js';

const MESSAGES = {
  need_calibration: '采集至少 8 个不同角度的棋盘画面，或导入已有标定。',
  no_board: '未找到完整棋盘。将整个棋盘放入画面并保持清晰。',
  small_board: '棋盘在画面里太小，请把相机移近。',
  board_clipped: '棋盘太靠近画面边缘，请完整露出四周。',
  duplicate_view: '角度和位置与已有画面接近。换一个距离、倾角或画面位置。',
  sample_limit: '已达到采样上限。请计算标定或撤销一张画面。',
  different_camera: '相机来源或画面分辨率已改变。请选择原相机，或重设标定。',
  need_origin: '请先让 30 号原点进入画面。',
  lost: '定位已丢失。将相机转回任意已建图的地标。',
  duplicate_markers: '画面里同一编号出现多次，请移走重复地标。',
  inconsistent: '地标位置不一致。确认它们仍固定在原平面和位置。',
  tracking: '正在定位。让新地标与任一已建图地标同时出现，可扩展地图。',
  visual_idle: '开始后先对准有纹理的静止场景，再缓慢横移相机。',
  visual_texture: '画面特征不足。请对准光线充足、纹理清楚的静止物体。',
  visual_baseline: '等待建立初始地图。保持部分画面重叠，缓慢横移相机。',
  visual_tracking: '正在用画面特征定位。缓慢移动相机并保持取景重叠。',
  visual_lost: '无标记定位已丢失。将相机转回已建图的视野，或清除地图重新开始。',
  visual_scale_marker: '请将固定的 30 号地标完整放入画面，确认打印黑边外侧为 60 毫米。',
  visual_scale_anchor: '已记录第一个位置。保持 30 号地标固定，横移相机后采集第二个位置。',
  visual_scale_move: '两次取景的视差或画面质量不足。请再横移相机，同时让地标完整入镜。',
  visual_scale_inconsistent: '两次测量不一致。已重新记录第一个位置，请确认地标固定后再横移采集。',
  visual_scale_ready: '米制校准已完成，轨迹和稀疏点按米显示与导出。',
};

export function DesktopMapPanel({api, usbMedia, beforeCamera}) {
  const el = id => document.getElementById(id);
  const video = el('mapVideo');
  const preview = usbCameraPreview(video, el('mapRobotVideo'));
  const capture = document.createElement('canvas');
  const ctx = capture.getContext('2d');
  const mode = el('mapMode');
  const isVisual = () => mode.value === 'visual';
  let camera, stream, robotFrame, session, state, visual;
  let source = '', frameTimer = 0, tracking = false, busy = false;
  let restart = true, lastFrameAt = 0, consumed;
  const depth = DepthMapPanel({
    async upload(body, units) {
      pause();
      await ensure();
      return api('/api/desktop-map/depth?' + new URLSearchParams({units_per_m: units}),
        {method: 'POST', body, headers: {'X-Desktopcat-Map': session}});
    },
    plan: fields => command('depth_route', fields),
    clear: () => command('clear_depth'),
  });

  function message(text) {
    const line = el('mapStatus');
    if (line.textContent !== text) line.textContent = text;
  }

  function controls() {
    const ready = camera && (source === 'robot' ? robotFrame : video.readyState >= 2);
    const calibrated = Boolean(state?.calibration);
    el('mapCamera').setAttribute('aria-pressed', String(Boolean(camera)));
    el('mapCamera').textContent = camera ? '关闭定位相机' : '开启定位相机';
    el('mapCalibrationControls').hidden = calibrated;
    el('mapTrackControls').hidden = !calibrated;
    el('mapSample').disabled = !ready || busy;
    el('mapDiscard').disabled = !state?.samples || busy;
    el('mapCalibrate').disabled = !state || state.samples < state.minimum || busy;
    el('mapTrack').disabled = !ready || (busy && !tracking);
    el('mapTrack').setAttribute('aria-pressed', String(tracking));
    el('mapTrack').textContent = tracking ? '暂停定位' : '开始定位';
    mode.disabled = busy || tracking;
    el('mapExport').disabled = !calibrated || busy;
    el('mapVisualExport').hidden = !isVisual();
    el('mapVisualExport').disabled = !visual?.trail.length || busy;
    el('mapScale').hidden = !isVisual();
    el('mapScale').disabled = !ready || busy || tracking || !visual?.trail.length;
    el('mapScale').textContent = visual?.scale_sampled ? '采集第二个位置'
      : visual?.unit === 'm' ? '重新校准米制' : '用 30 号地标校准米制';
    el('mapFile').disabled = busy;
    el('mapClear').disabled = busy || (isVisual() ? !visual : !state?.landmarks?.length);
    el('mapRecalibrate').disabled = busy;
    el('mapTargetControls').hidden = isVisual();
    el('mapProjectionControl').hidden = !isVisual();
  }

  function paint() {
    if (!el('desktopMap').open) return;
    const canvas = el('mapPlot'), draw = canvas.getContext('2d');
    const {width, height} = canvas;
    draw.fillStyle = '#f6f8f4';
    draw.fillRect(0, 0, width, height);
    const natural = isVisual();
    const axis = el('mapProjection').value;
    const projected = item => ({...item, y: item[axis]});
    const landmarks = natural ? [] : state?.landmarks || [];
    const pose = natural ? visual?.pose && projected(visual.pose) : state?.pose;
    const trail = natural ? (visual?.trail || []).map(projected) : state?.trail || [];
    const cloud = natural ? (visual?.points || []).map(([x, y, z]) => ({x, y: axis === 'y' ? y : z})) : [];
    const target = landmarks.find(item => String(item.id) === el('mapTarget').value);
    const points = [...landmarks, ...cloud, ...trail, ...(pose ? [pose] : [])];
    const bounds = axis => [Math.min(-.12, ...points.map(item => item[axis])),
      Math.max(.12, ...points.map(item => item[axis]))];
    const [left, right] = bounds('x'), [top, bottom] = bounds('y');
    const scale = Math.min((width - 76) / (right - left), (height - 64) / (bottom - top));
    const xy = ({x, y}) => [width / 2 + (x - (left + right) / 2) * scale,
      height / 2 + (y - (top + bottom) / 2) * scale];
    const [zeroX, zeroY] = xy({x: 0, y: 0});
    draw.strokeStyle = '#cbd8d1';
    draw.lineWidth = 1;
    draw.beginPath();
    draw.moveTo(14, zeroY); draw.lineTo(width - 14, zeroY);
    draw.moveTo(zeroX, 12); draw.lineTo(zeroX, height - 12);
    draw.stroke();
    draw.fillStyle = '#658679';
    for (const point of cloud) {
      const [x, y] = xy(point);
      draw.fillRect(x - 1, y - 1, 2, 2);
    }
    draw.strokeStyle = '#6098bf';
    draw.lineWidth = 3;
    draw.beginPath();
    trail.forEach((item, index) => item.start || index === 0 ? draw.moveTo(...xy(item)) : draw.lineTo(...xy(item)));
    draw.stroke();
    draw.font = '16px system-ui';
    for (const item of landmarks) {
      const [x, y] = xy(item);
      draw.fillStyle = item === target ? '#95652d' : '#285d4c';
      draw.fillRect(x - 5, y - 5, 10, 10);
      draw.fillText(String(item.id), x + 9, y - 8);
    }
    if (pose) {
      const [x, y] = xy(pose);
      if (target) {
        draw.setLineDash([7, 5]);
        draw.strokeStyle = '#95652d';
        draw.beginPath(); draw.moveTo(x, y); draw.lineTo(...xy(target)); draw.stroke();
        draw.setLineDash([]);
      }
      draw.fillStyle = '#20577b';
      if (natural) {
        draw.beginPath(); draw.arc(x, y, 5, 0, 2 * Math.PI); draw.fill();
      } else {
        draw.save(); draw.translate(x, y); draw.rotate(pose.heading);
        draw.beginPath(); draw.moveTo(13, 0); draw.lineTo(-8, -7); draw.lineTo(-8, 7); draw.closePath(); draw.fill();
        draw.restore();
      }
    }
    el('mapDistance').textContent = pose && target ? `直线距离 ${(100 * Math.hypot(pose.x - target.x, pose.y - target.y)).toFixed(1)} cm` : '';
    if (natural) {
      const coordinates = visual?.pose && ['x', 'y', 'z'].map(key => `${key.toUpperCase()} ${visual.pose[key].toFixed(2)}`).join('，');
      const units = visual?.unit === 'm' ? '米制（m）' : '相对坐标';
      el('mapPose').textContent = visual?.keyframes
        ? `${visual.keyframes} 个关键帧 · ${units}${coordinates ? ` ${coordinates} · ${visual.inliers} 个匹配点` : ''}`
        : '初始地图建立后显示轨迹和稀疏特征点。';
      return;
    }
    el('mapPose').textContent = pose
      ? `相机平面坐标 X ${(pose.x * 100).toFixed(1)} cm，Y ${(pose.y * 100).toFixed(1)} cm · 高 ${(pose.height * 100).toFixed(1)} cm`
      : landmarks.length ? `已建图 ${landmarks.length} 个地标` : '尚无地图地标';
  }

  function apply(next) {
    state = next;
    depth.setCalibration(Boolean(next.calibration), next.status === 'calibrated' || next.status === 'need_calibration');
    if (next.visual) visual = next.visual;
    else if (['need_calibration', 'calibrated', 'visual_idle'].includes(next.status)) visual = undefined;
    else if (isVisual() && next.status === 'different_camera' && visual) visual = {...visual, pose: null};
    const select = el('mapTarget');
    const key = next.landmarks.map(item => item.id).join(',');
    if (select.dataset.landmarks !== key) {
      const selected = select.value;
      select.replaceChildren(new Option('未选择', ''), ...next.landmarks.map(item => new Option(`${item.id} 号`, String(item.id))));
      select.value = next.landmarks.some(item => String(item.id) === selected) ? selected : '';
      select.dataset.landmarks = key;
      select.disabled = !key;
    }
    const calibratedText = next.calibration && `已标定 ${next.calibration.size.join(' × ')}，重投影误差 ${next.calibration.error_px} px。`;
    const sampleText = next.samples ? `已采集 ${next.samples}/${next.minimum} 张。` : '';
    message(MESSAGES[next.status] ? [MESSAGES[next.status], next.calibration ? '' : sampleText].filter(Boolean).join(' ')
      : [calibratedText || sampleText || MESSAGES.need_calibration, next.status === 'sampled' ? '换一个不同角度后继续。' : ''].filter(Boolean).join(' '));
    controls();
    paint();
  }

  async function ensure() {
    if (!session) {
      const data = await api('/api/desktop-map/session', {method: 'POST'});
      session = data.session;
      apply(data);
    }
  }

  async function command(action, data = {}) {
    await ensure();
    return api('/api/desktop-map/action', {method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Desktopcat-Map': session}, body: JSON.stringify({action, ...data})});
  }

  async function frame(mode) {
    const controller = camera;
    if (!controller) return;
    await ensure();
    let jpeg = robotFrame;
    if (source === 'laptop') {
      if (video.readyState < 2 || !video.videoWidth) return;
      const scale = Math.min(1, 960 / Math.max(video.videoWidth, video.videoHeight));
      capture.width = Math.round(video.videoWidth * scale);
      capture.height = Math.round(video.videoHeight * scale);
      ctx.drawImage(video, 0, 0, capture.width, capture.height);
      jpeg = await cameraJpeg(capture);
    }
    if (!jpeg || controller !== camera) return;
    const query = new URLSearchParams({mode: mode === 'track' ? el('mapMode').value : mode, source});
    if (mode === 'track' && source === 'robot' && jpeg === consumed) {
      if (performance.now() - lastFrameAt > 2500) stop('定位相机画面已中断。');
      return;
    }
    if ((mode === 'track' || mode === 'visual_scale') && restart) query.set('restart', '1');
    const next = await api(`/api/desktop-map/frame?${query}`, {method: 'POST', body: jpeg, signal: controller.signal,
      headers: {'Content-Type': 'image/jpeg', 'X-Desktopcat-Map': session}});
    if (controller === camera && (mode !== 'track' || tracking)) {
      if (mode === 'track' || mode === 'visual_scale') {
        consumed = jpeg;
        lastFrameAt = performance.now();
        restart = false;
      }
      apply(next);
    }
  }

  async function run(work) {
    if (busy) return;
    busy = true;
    controls();
    try { await work(); }
    catch (error) {
      if (error.name === 'AbortError') return;
      if (error.status === 404) {
        session = undefined;
        pause();
        apply({landmarks: [], samples: 0, status: 'need_calibration'});
        message('定位会话已过期。请重新标定或导入已保存的地图。');
      } else if (error.status !== 429) {
        if (tracking) pause();
        message(error.message);
      }
    } finally { busy = false; controls(); }
  }

  function schedule() {
    clearTimeout(frameTimer);
    if (tracking && camera) frameTimer = setTimeout(async () => {
      await run(() => frame('track'));
      schedule();
    }, 180);
  }

  function pause() {
    tracking = false;
    restart = true;
    consumed = undefined;
    clearTimeout(frameTimer);
    if (state?.pose) state = {...state, pose: null};
    if (visual?.pose) visual = {...visual, pose: null};
    controls();
    paint();
  }

  function stop(reason = '定位相机已关闭。') {
    if (!camera) return;
    camera.abort();
    camera = undefined;
    stream?.getTracks().forEach(track => track.stop());
    stream = robotFrame = undefined;
    video.srcObject = null;
    preview.clear();
    el('mapMedia').hidden = true;
    pause();
    message(reason);
  }

  el('mapCamera').onclick = async () => {
    if (camera) { stop(); return; }
    if (usbMedia.mode === 'unavailable') { message('机器人 USB 已被其他页面占用。'); return; }
    beforeCamera();
    const controller = camera = new AbortController();
    source = usbMedia.mode === 'robot' ? 'robot' : 'laptop';
    controls();
    try {
      el('mapMedia').hidden = false;
      if (source === 'robot') {
        void usbMedia.camera(controller.signal, async blob => {
          await preview.show(blob);
          if (controller === camera) { robotFrame = blob; controls(); }
        }).catch(error => { if (controller === camera) stop(error.message); });
      } else {
        const current = await navigator.mediaDevices.getUserMedia({video: {width: {ideal: 640}, height: {ideal: 480}}, audio: false});
        if (controller !== camera) { current.getTracks().forEach(track => track.stop()); return; }
        stream = current;
        video.srcObject = stream;
        stream.getVideoTracks()[0]?.addEventListener('ended', () => { if (controller === camera) stop('定位相机已断开。'); });
        await video.play();
      }
      if (controller === camera) message(state?.calibration ? '相机已就绪，可以开始定位。' : '将棋盘放入画面，依次采集不同角度。');
    } catch (error) { if (controller === camera) stop(error.message); }
    finally { controls(); }
  };

  el('mapSample').onclick = () => run(() => frame('sample'));
  el('mapScale').onclick = () => run(() => frame('visual_scale'));
  el('mapDiscard').onclick = () => run(async () => apply(await command('discard_sample')));
  el('mapCalibrate').onclick = () => run(async () => apply(await command('calibrate')));
  el('mapTrack').onclick = () => {
    if (tracking) { pause(); message('定位已暂停。'); return; }
    tracking = true;
    controls();
    schedule();
  };
  function reset(action, prompt) {
    if (!confirm(prompt)) return;
    pause();
    run(async () => apply(await command(action)));
  }
  el('mapClear').onclick = () => reset(isVisual() ? 'clear_visual' : 'clear_map', '清除当前地图和轨迹，保留相机标定？');
  el('mapRecalibrate').onclick = () => reset('clear_calibration', '重设标定会清除地图和棋盘采样。继续吗？');
  function download(data, filename) {
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: 'application/json'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  el('mapExport').onclick = () => run(async () => download(await command('export'), 'desktopcat-map.json'));
  el('mapVisualExport').onclick = () => {
    if (!visual?.trail.length) return;
    const metric = visual.unit === 'm';
    download({version: 1, coordinates: metric ? 'metric-camera' : 'relative-camera', unit: visual.unit || 'relative',
      trail: visual.trail, points: visual.points},
      'desktopcat-visual-trajectory.json');
  };
  el('mapFile').onchange = () => {
    const [file] = el('mapFile').files;
    el('mapFile').value = '';
    if (!file) return;
    pause();
    run(async () => {
      if (file.size > 16 * 1024) throw new Error('地图文件超过 16 KB。');
      let data;
      try { data = JSON.parse(await file.text()); }
      catch { throw new Error('请选择有效的地图 JSON 文件。'); }
      apply(await command('restore', {map: data}));
    });
  };
  mode.onchange = () => {
    pause();
    message(MESSAGES[isVisual() ? 'visual_idle' : 'need_origin']);
  };
  el('mapTarget').onchange = paint;
  el('mapProjection').onchange = paint;
  el('desktopMap').addEventListener('toggle', () => { if (el('desktopMap').open) paint(); else stop(); });
  document.addEventListener('visibilitychange', () => { if (document.hidden) stop(); });
  controls();
  return {stop};
}
