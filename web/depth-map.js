const CELL_COLORS = ['#dbe2de', '#f7fcf7', '#ab563d'];

export function DepthMapPanel({upload, plan, clear}) {
  const el = id => document.getElementById(id);
  const canvas = el('depthCanvas');
  const draw = canvas.getContext('2d');
  let calibrated = false, busy = false, revision = 0, grid, start, goal, cursor, path = [];
  const message = text => { el('depthStatus').textContent = text; };

  function paint() {
    el('depthUpload').disabled = !calibrated || busy || !el('depthColor').files.length || !el('depthInput').files.length;
    el('depthClear').disabled = !grid || busy;
    el('depthPlan').disabled = !start || !goal || busy;
    el('depthClearance').disabled = busy;
    canvas.hidden = !grid;
    if (!grid) return;
    const count = grid.cells.length, width = canvas.width / count, height = canvas.height / count;
    for (const [y, row] of grid.cells.entries()) {
      for (const [x, cell] of row.entries()) {
        draw.fillStyle = CELL_COLORS[cell];
        draw.fillRect(x * width, y * height, width, height);
      }
    }
    if (path.length) {
      draw.strokeStyle = '#237575';
      draw.lineWidth = 3;
      draw.beginPath();
      for (const [index, [x, y]] of path.entries()) {
        if (index === 0) draw.moveTo((x + .5) * width, (y + .5) * height);
        else draw.lineTo((x + .5) * width, (y + .5) * height);
      }
      draw.stroke();
    }
    for (const [point, color] of [[start, '#30568d'], [goal, '#6d438b'], [cursor, '#141d18']]) {
      if (!point) continue;
      draw.strokeStyle = color;
      draw.lineWidth = 2;
      draw.strokeRect(point[0] * width + 1, point[1] * height + 1, width - 2, height - 2);
    }
  }

  async function run(work) {
    if (busy) return;
    const ticket = ++revision;
    busy = true;
    paint();
    try { await work(() => ticket === revision); }
    catch (error) { if (ticket === revision) message(error.message); }
    finally { if (ticket === revision) { busy = false; paint(); } }
  }

  function reset() {
    revision++;
    busy = false;
    grid = start = goal = cursor = null;
    path = [];
    message(calibrated ? '请选择同一取景的彩色 JPEG 和已配准的深度 PNG。' : '请先完成或导入相机标定。');
    paint();
  }

  function select(point) {
    if (busy || !grid) return;
    path = [];
    if (!start || goal) {
      start = point;
      goal = null;
      message('已选起点，请选择终点。');
    } else {
      goal = point;
      message('已选终点，可以预演路线。');
    }
    paint();
  }

  canvas.onclick = event => {
    if (!grid) return;
    const {left, top, width, height} = canvas.getBoundingClientRect();
    const count = grid.cells.length;
    const cell = (value, size) => Math.max(0, Math.min(count - 1, Math.floor(value * count / size)));
    select([cell(event.clientX - left, width), cell(event.clientY - top, height)]);
  };
  canvas.onkeydown = event => {
    if (!grid || busy) return;
    const arrows = {ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0]};
    if (!arrows[event.key] && event.key !== 'Enter') return;
    event.preventDefault();
    cursor ??= [grid.cells.length / 2, grid.cells.length / 2];
    if (event.key === 'Enter') return select([...cursor]);
    cursor = cursor.map((value, index) => Math.max(0, Math.min(grid.cells.length - 1, value + arrows[event.key][index])));
    paint();
  };

  el('depthColor').onchange = el('depthInput').onchange = paint;
  el('depthClearance').oninput = () => { path = []; if (goal) message('净距已更新，请重新预演。'); paint(); };
  el('depthForm').onsubmit = event => {
    event.preventDefault();
    run(async current => {
      const form = new FormData();
      form.append('color', el('depthColor').files[0]);
      form.append('depth', el('depthInput').files[0]);
      message('正在读取深度并更新地图…');
      const next = await upload(form, el('depthUnits').value);
      if (!current()) return;
      grid = next;
      start = goal = cursor = null;
      path = [];
      message('地图已更新。在网格上依次选择起点和终点。');
    });
  };
  el('depthPlan').onclick = () => {
    if (!el('depthClearance').reportValidity()) return;
    run(async current => {
      const result = await plan({start, goal, clearance_cm: Number(el('depthClearance').value)});
      if (!current()) return;
      path = result.path;
      message(path.length ? '预演路线长 ' + ((path.length - 1) * grid.cell_m).toFixed(2) + ' 米。'
        : '当前地图和净距下没有可验证的路线。');
    });
  };
  el('depthClear').onclick = () => run(async current => { await clear(); if (current()) reset(); });
  return {setCalibration(value, replaced) {
    if (calibrated === value && !replaced) return;
    calibrated = value;
    reset();
  }};
}
