export function SpectralWorkbench({api}) {
  const el = id => document.getElementById(id);
  const rgb = el('spectralRgb'), nir = el('spectralNir'), button = el('spectralApply');
  const result = el('spectralResult'), status = el('spectralStatus');
  const scene = el('spectralScene');
  const download = el('spectralDownload');
  const displays = {rgb: el('spectralShowRgb'), nir: el('spectralShowNir'), overlay: el('spectralShowOverlay')};
  let request;

  function clear() {
    result.hidden = true;
    scene.hidden = true;
    scene.textContent = '';
    for (const display of Object.values(displays)) display.removeAttribute('src');
    download.removeAttribute('href');
  }

  function stop() {
    if (!request) return;
    request.abort();
    request = undefined;
    button.disabled = rgb.disabled = nir.disabled = false;
    status.textContent = '图像处理已取消。';
  }

  rgb.onchange = nir.onchange = () => { clear(); status.textContent = ''; };
  el('spectralWorkbench').addEventListener('toggle', () => { if (!el('spectralWorkbench').open) stop(); });
  el('spectralForm').onsubmit = async event => {
    event.preventDefault();
    if (request || !rgb.files[0] || !nir.files[0]) return;
    clear();
    const body = new FormData();
    for (const [name, file] of [['rgb', rgb.files[0]], ['nir', nir.files[0]]]) {
      if (file.size > 6 * 1024 * 1024) { status.textContent = '每张图像最大 6 MB。'; return; }
      body.set(name, file);
    }
    const current = request = new AbortController();
    button.disabled = rgb.disabled = nir.disabled = true;
    status.textContent = '正在本机匹配两张图的结构…';
    try {
      const data = await api('/api/desktop-spectral/compare', {method: 'POST', body, signal: current.signal});
      if (current !== request) return;
      if (data.status === 'low_texture') { status.textContent = '其中一张图缺少清晰结构。请增加光照或改用边缘更清楚的画面。'; return; }
      if (data.status !== 'aligned') { status.textContent = '两张图的结构对应不够一致。请检查是否为同一场景，并缩小取景差异。'; return; }
      for (const key in displays) displays[key].src = data[key];
      download.href = data.overlay;
      result.hidden = false;
      status.textContent = `已对齐 · 结构相关 ${data.similarity.toFixed(2)} · 重叠区域 ${Math.round(100 * data.overlap)}%`;
      if (data.scene?.status === 'recognized') {
        scene.textContent = `场景 · ${data.scene.label} · 模型评分 ${Math.round(data.scene.score * 100)}%`;
      } else if (data.scene?.status === 'unavailable') {
        scene.textContent = '本机场景模型未就绪。';
      } else {
        scene.textContent = '两波段的场景证据不足，暂不判断。';
      }
      scene.hidden = false;
    } catch (error) {
      if (current === request) status.textContent = error.status === 429 ? '正在处理另一组图像，请稍后重试。' : error.message;
    } finally {
      if (current === request) {
        request = undefined;
        button.disabled = rgb.disabled = nir.disabled = false;
      }
    }
  };
  return {stop};
}
