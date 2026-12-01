// This view uses the firmware's logical targets, without claiming the USB port.
export function createClassroomTwin() {
  const canvas = document.querySelector('#classTwin');
  const face = document.querySelector('#twinDisplay');
  const resetView = document.querySelector('#resetCatView');
  const cat = window.CatTwin, motion = window.FirmwareMotion;
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  let key = '', frame = 0, last = 0, version = 0, disposed = false;

  function fallback() {
    canvas.hidden = resetView.hidden = true;
    face.hidden = false;
  }
  cat.enterPreview();
  cat.mount(canvas, {onFallback: fallback}).then(ready => {
    if (!ready && !disposed) fallback();
  }).catch(fallback);
  resetView.addEventListener('click', cat.resetView);

  function animate(now) {
    const delta = last ? Math.min(now - last, 150) : 0;
    last = now;
    const pose = motion.tick(delta);
    cat.previewAll(pose.angles);
    frame = requestAnimationFrame(animate);
  }
  function reset() {
    version++;
    cancelAnimationFrame(frame);
    frame = last = 0;
    key = '';
    cat.previewAll(motion.reset().angles);
    cat.resetDisplay();
  }
  function react(emotion, id, gesture) {
    if (disposed || key === id) return;
    key = id;
    const stamp = ++version;
    const [ear,,yaw,pitch] = cat.angles();
    const origin = {ear, yaw, pitch, random: Math.random};
    const expression = motion.playEmotion(emotion, origin);
    const clip = gesture ? motion.play(gesture, origin) : expression;
    motion.setAutoIdle(!reduced.matches, {random: Math.random});
    cat.playExpression(expression.expression).then(() => {
      if (reduced.matches && version === stamp) cat.stopDisplay();
    }).catch(() => { if (version === stamp) cat.resetDisplay(); });
    if (reduced.matches) {
      cancelAnimationFrame(frame);
      frame = last = 0;
      cat.previewAll(motion.at(Math.floor(clip.duration / 3)).angles);
    } else if (!frame) frame = requestAnimationFrame(animate);
  }
  return {react, reset, destroy() {
    disposed = true;
    reset();
    cat.stopDisplay();
    resetView?.removeEventListener('click', cat.resetView);
  }};
}
