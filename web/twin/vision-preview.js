// MediaPipe hand topology. Coordinates stay in source-image space for both
// the camera frame and its landmarks. The preview mirrors the composite in CSS.
const chains = [
    [0, 1, 2, 3, 4], [0, 5, 6, 7, 8], [5, 9, 10, 11, 12],
    [9, 13, 14, 15, 16], [13, 17, 18, 19, 20], [0, 17]
];

export function drawTrackedFrame(canvas, frame, points) {
    const width = frame.naturalWidth || frame.width;
    const height = frame.naturalHeight || frame.height;
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    const ctx = canvas.getContext('2d');
    ctx.drawImage(frame, 0, 0, width, height);
    const unit = Math.max(1, Math.min(width, height) / 240);
    ctx.lineWidth = 1.8 * unit;
    ctx.strokeStyle = '#245644';
    ctx.lineJoin = ctx.lineCap = 'round';
    ctx.beginPath();
    for (const chain of chains) {
        for (const [i, index] of chain.entries()) {
            const point = points[index];
            if (!point) break;
            if (i === 0) ctx.moveTo(point[0] * width, point[1] * height);
            else ctx.lineTo(point[0] * width, point[1] * height);
        }
    }
    ctx.stroke();
    ctx.fillStyle = '#d5ed9a';
    for (const [x, y] of points) {
        ctx.beginPath();
        ctx.arc(x * width, y * height, 2.4 * unit, 0, Math.PI * 2);
        ctx.fill();
    }
    canvas.hidden = false;
}
