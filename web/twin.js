'use strict';
// 离线数字孪生。渲染是本文件里的 WebGL，不加载外网脚本。
// 外壳直接取自本项目的 3MF。打印网格和四路固件逻辑角在装配时绑定。
// 逻辑角减 90° 后绕关节本地轴转动。面对小猫时，小猫的左是观众的右。
// 大于 90°：双耳绕各自舵盘旋转，转头转向小猫自己的左侧，点头改为轻微仰头。
// 小于 90° 的点头幅度更大，预演里表现为低头。装机后仍要用 +2° 核对机械方向。
// 屏幕只贴 #twinDisplay 上的表情帧。姿态仍然只消费四路已确认角度。
(function (root) {
    const LIMITS = [[50, 130], [50, 130], [50, 130], [70, 96]];
    const YAW_SIGN = 1;
    const PITCH_SIGN = -1;
    const EAR_SIGN = 1;
    const HOME_CAMERA = {yaw: 0.36, pitch: 0.18, dist: 249};
    const BODY_YAW_DEG = 38;

    function id() {
        return new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
    }

    function mul(a, b) {
        const o = new Float32Array(16);
        for (let c = 0; c < 4; c++) {
            for (let r = 0; r < 4; r++) {
                o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
            }
        }
        return o;
    }

    function T(x, y, z) {
        const m = id();
        m[12] = x;
        m[13] = y;
        m[14] = z;
        return m;
    }

    function Rx(deg) {
        const a = deg * Math.PI / 180, c = Math.cos(a), s = Math.sin(a);
        return new Float32Array([1, 0, 0, 0, 0, c, s, 0, 0, -s, c, 0, 0, 0, 0, 1]);
    }

    function Ry(deg) {
        const a = deg * Math.PI / 180, c = Math.cos(a), s = Math.sin(a);
        return new Float32Array([c, 0, -s, 0, 0, 1, 0, 0, s, 0, c, 0, 0, 0, 0, 1]);
    }

    function Rz(deg) {
        const a = deg * Math.PI / 180, c = Math.cos(a), s = Math.sin(a);
        return new Float32Array([c, s, 0, 0, -s, c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
    }

    function transformPoint(m, x, y, z) {
        return [
            m[0] * x + m[4] * y + m[8] * z + m[12],
            m[1] * x + m[5] * y + m[9] * z + m[13],
            m[2] * x + m[6] * y + m[10] * z + m[14]
        ];
    }

    function transformDir(m, x, y, z) {
        return [
            m[0] * x + m[4] * y + m[8] * z,
            m[1] * x + m[5] * y + m[9] * z,
            m[2] * x + m[6] * y + m[10] * z
        ];
    }

    function invert4(cm) {
        const m = new Array(16), inv = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
        for (let r = 0; r < 4; r++) for (let c = 0; c < 4; c++) m[r * 4 + c] = cm[c * 4 + r];
        for (let i = 0; i < 4; i++) {
            let pivot = i;
            for (let r = i + 1; r < 4; r++) if (Math.abs(m[r * 4 + i]) > Math.abs(m[pivot * 4 + i])) pivot = r;
            if (Math.abs(m[pivot * 4 + i]) < 1e-10) return id();
            for (let c = 0; c < 4; c++) {
                const tm = m[i * 4 + c];
                m[i * 4 + c] = m[pivot * 4 + c];
                m[pivot * 4 + c] = tm;
                const ti = inv[i * 4 + c];
                inv[i * 4 + c] = inv[pivot * 4 + c];
                inv[pivot * 4 + c] = ti;
            }
            const div = m[i * 4 + i];
            for (let c = 0; c < 4; c++) {
                m[i * 4 + c] /= div;
                inv[i * 4 + c] /= div;
            }
            for (let r = 0; r < 4; r++) if (r !== i) {
                const f = m[r * 4 + i];
                for (let c = 0; c < 4; c++) {
                    m[r * 4 + c] -= f * m[i * 4 + c];
                    inv[r * 4 + c] -= f * inv[i * 4 + c];
                }
            }
        }
        const out = new Float32Array(16);
        for (let r = 0; r < 4; r++) for (let c = 0; c < 4; c++) out[c * 4 + r] = inv[r * 4 + c];
        return out;
    }

    // 机身固定。转头带动点头，点头带动头壳、屏幕和双耳，单耳只动自己。
    function layout(angles) {
        const a = [0, 1, 2, 3].map(i => Number(angles[i]));
        const body = Ry(BODY_YAW_DEG);
        const yaw = mul(body, mul(T(0, 36, 0), Ry((a[2] - 90) * YAW_SIGN)));
        const pitch = mul(yaw, Rx((a[3] - 90) * PITCH_SIGN));
        const left = mul(mul(pitch, T(18, 46, -2)), Ry((a[0] - 90) * EAR_SIGN));
        const right = mul(mul(pitch, T(-18, 46, -2)), Ry((a[1] - 90) * EAR_SIGN));
        return {body, yaw, pitch, left, right};
    }

    function sample(angles) {
        const m = layout(angles);
        return {
            body: transformPoint(m.body, 0, 18, 10),
            head: transformPoint(m.pitch, 0, 30, 16),
            left: transformPoint(m.left, 2.11, 14.85, -4.51),
            right: transformPoint(m.right, -2.11, 14.85, -4.51),
            yawAxis: transformDir(m.yaw, 0, 1, 0),
            pitchAxis: transformDir(m.pitch, 1, 0, 0)
        };
    }

    function createSession() {
        let mode = 'preview';
        let preview = [90, 90, 90, 90];
        let shown = [90, 90, 90, 90];
        let confirmed = null;
        let openGen = null;
        let expectHandshake = false;
        let lastAck = null;
        let alert = false;
        let selected = null;

        function clamp(i, value) {
            const n = Math.round(Number(value));
            return Math.max(LIMITS[i][0], Math.min(LIMITS[i][1], n));
        }

        function valid(angles) {
            if (!Array.isArray(angles) || angles.length !== 4) return false;
            return angles.every((value, i) => {
                const n = Number(value);
                return Number.isFinite(n) && n >= LIMITS[i][0] && n <= LIMITS[i][1];
            });
        }

        return {
            mode: () => mode,
            previewing: () => mode === 'preview',
            angles: () => shown.slice(),
            confirmed: () => confirmed ? confirmed.slice() : null,
            selected: () => selected,
            alert: () => alert,
            lastAck: () => lastAck,
            select(index) { selected = index; },
            preview(index, value) {
                preview[index] = clamp(index, value);
                shown = preview.slice();
                mode = 'preview';
            },
            previewAll(values) {
                preview = [0, 1, 2, 3].map(i => clamp(i, values[i]));
                shown = preview.slice();
                mode = 'preview';
            },
            enterPreview() {
                if (confirmed) preview = confirmed.slice();
                shown = preview.slice();
                mode = 'preview';
            },
            exitPreview() {
                if (!confirmed) return false;
                shown = confirmed.slice();
                preview = confirmed.slice();
                mode = openGen == null ? 'disconnected' : 'confirmed';
                return true;
            },
            bind(gen, opts) {
                openGen = gen;
                if (opts && opts.handshake) expectHandshake = true;
            },
            noteConnectFailed() {
                expectHandshake = false;
                openGen = null;
                if (confirmed && mode !== 'preview') {
                    shown = confirmed.slice();
                    mode = 'disconnected';
                }
            },
            confirm(angles, gen, time) {
                if (gen == null || gen !== openGen) return false;
                if (!valid(angles)) {
                    if (expectHandshake || mode !== 'preview') mode = 'waiting';
                    expectHandshake = false;
                    return false;
                }
                confirmed = angles.map(Number);
                lastAck = time == null ? Date.now() : time;
                alert = false;
                if (expectHandshake || mode !== 'preview') {
                    shown = confirmed.slice();
                    preview = confirmed.slice();
                    mode = 'confirmed';
                }
                expectHandshake = false;
                return true;
            },
            rejectCommand() {
                alert = true;
                if (mode !== 'preview' && confirmed) {
                    shown = confirmed.slice();
                    preview = confirmed.slice();
                    if (openGen == null) mode = 'disconnected';
                    else if (mode !== 'waiting') mode = 'confirmed';
                }
            },
            close() {
                openGen = null;
                expectHandshake = false;
                if (confirmed) {
                    shown = confirmed.slice();
                    preview = confirmed.slice();
                    mode = 'disconnected';
                }
            },
            sourceLabel() {
                if (mode === 'preview') return '本地预演';
                if (mode === 'waiting') return '等待设备状态';
                if (mode === 'disconnected') return '已断开 · 最后确认目标';
                return 'USB 已确认目标';
            }
        };
    }

    function pushTri(pos, nor, a, b, c) {
        pos.push(a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2]);
        nor.push(a[3], a[4], a[5], b[3], b[4], b[5], c[3], c[4], c[5]);
    }

    function pushQuad(pos, nor, a, b, c, d) {
        pushTri(pos, nor, a, b, c);
        pushTri(pos, nor, a, c, d);
    }

    function cylinderY(radius, height, seg) {
        const pos = [], nor = [], top = height / 2, bot = -height / 2;
        for (let i = 0; i < seg; i++) {
            const a0 = i / seg * Math.PI * 2, a1 = (i + 1) / seg * Math.PI * 2;
            const c0 = Math.cos(a0), s0 = Math.sin(a0), c1 = Math.cos(a1), s1 = Math.sin(a1);
            pushQuad(pos, nor,
                [c0 * radius, bot, s0 * radius, c0, 0, s0],
                [c1 * radius, bot, s1 * radius, c1, 0, s1],
                [c1 * radius, top, s1 * radius, c1, 0, s1],
                [c0 * radius, top, s0 * radius, c0, 0, s0]);
            pushTri(pos, nor, [0, top, 0, 0, 1, 0], [c0 * radius, top, s0 * radius, 0, 1, 0], [c1 * radius, top, s1 * radius, 0, 1, 0]);
            pushTri(pos, nor, [0, bot, 0, 0, -1, 0], [c1 * radius, bot, s1 * radius, 0, -1, 0], [c0 * radius, bot, s0 * radius, 0, -1, 0]);
        }
        return {positions: pos, normals: nor};
    }

    function sphere(radius, seg) {
        const pos = [], nor = [];
        for (let i = 0; i < seg; i++) {
            const v0 = i / seg * Math.PI, v1 = (i + 1) / seg * Math.PI;
            for (let j = 0; j < seg * 2; j++) {
                const u0 = j / (seg * 2) * Math.PI * 2, u1 = (j + 1) / (seg * 2) * Math.PI * 2;
                const p = (v, u) => {
                    const nx = Math.sin(v) * Math.cos(u), ny = Math.cos(v), nz = Math.sin(v) * Math.sin(u);
                    return [nx * radius, ny * radius, nz * radius, nx, ny, nz];
                };
                pushQuad(pos, nor, p(v0, u0), p(v0, u1), p(v1, u1), p(v1, u0));
            }
        }
        return {positions: pos, normals: nor};
    }

    function ellipsoid(rx, ry, rz, seg) {
        const base = sphere(1, seg), pos = [], nor = [];
        for (let i = 0; i < base.positions.length; i += 3) {
            pos.push(base.positions[i] * rx, base.positions[i + 1] * ry, base.positions[i + 2] * rz);
            let nx = base.normals[i] / rx, ny = base.normals[i + 1] / ry, nz = base.normals[i + 2] / rz;
            const len = Math.hypot(nx, ny, nz) || 1;
            nor.push(nx / len, ny / len, nz / len);
        }
        return {positions: pos, normals: nor};
    }

    function screenPlane(w, h, uvs) {
        const x = w / 2, y = h / 2;
        return {
            positions: [-x, -y, 0, x, -y, 0, x, y, 0, -x, -y, 0, x, y, 0, -x, y, 0],
            normals: [0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1],
            uvs: uvs || [0, 0, 1, 0, 1, 1, 0, 0, 1, 1, 0, 1]
        };
    }

    // Electronic parts, floor shadow and the selected rotation axis accompany
    // the original print meshes. Only the screen carries a dynamic texture.
    function sceneParts(printed, screenUvs) {
        const opening = printed.find(part => part.cutout).cutout;
        const [x, y] = opening.visibleCenter;
        const [width, height] = opening.visibleSize;
        return [
            ...printed,
            {name: 'shadow', parent: 'body', local: T(0, -1.4, 1), geo: ellipsoid(32, .7, 25, 16), color: [.84, .79, .70], lit: 0},
            {name: 'cameraLens', parent: 'body', local: mul(T(0, 27.5, 21.2), Rx(85)), geo: cylinderY(3.35, 1.65, 40), color: [.08, .10, .12]},
            {name: 'displayRim', parent: 'pitch', local: T(x, y, opening.frontFaceZ - .45), geo: screenPlane(width + 1, height + 1), color: [.09, .09, .10], joint: 3},
            {name: 'screen', parent: 'pitch', local: T(x, y, opening.frontFaceZ - .35), geo: screenPlane(width - 1.4, height - 1.4, screenUvs), color: [1, 1, 1], joint: 3, tex: true, lit: 0},
            {name: 'axisYaw', parent: 'yaw', local: id(), geo: cylinderY(1.15, 46, 10), color: [0.83, 0.29, 0.18], lit: 0, gizmo: 2},
            {name: 'axisPitch', parent: 'pitch', local: Rz(90), geo: cylinderY(1.15, 54, 10), color: [0.83, 0.29, 0.18], lit: 0, gizmo: 3},
            {name: 'axisLeft', parent: 'left', local: id(), geo: cylinderY(1.05, 28, 10), color: [0.83, 0.29, 0.18], lit: 0, gizmo: 0},
            {name: 'axisRight', parent: 'right', local: id(), geo: cylinderY(1.05, 28, 10), color: [0.83, 0.29, 0.18], lit: 0, gizmo: 1}
        ];
    }

    function orbit(camera, dx, dy, wheel) {
        return {
            yaw: camera.yaw - dx * 0.008,
            pitch: Math.max(-0.25, Math.min(1.2, camera.pitch - dy * 0.008)),
            dist: wheel ? Math.max(160, Math.min(640, camera.dist * wheel)) : camera.dist
        };
    }

    const session = createSession();
    let view = null;
    let uploadTexture = null;
    let displayRev = 0;
    let transparentBg = false;
    let sceneId = null;
    let screenUvs = null;
    let playerPromise = null;
    const facePlayerUrl = (typeof document !== 'undefined' && document.currentScript?.src)
        ? new URL('./twin/face-player.js', document.currentScript.src).href
        : './twin/face-player.js';

    function noteScreen() {
        if (uploadTexture) {
            try {
                uploadTexture();
            } catch (error) {
                uploadTexture = null;
            }
        }
        displayRev++;
    }

    function ensurePlayer() {
        if (!playerPromise) {
            playerPromise = import(facePlayerUrl).then(mod => {
                screenUvs = mod.SCREEN_UVS;
                return mod.createFacePlayer({onPaint: noteScreen});
            });
        }
        return playerPromise;
    }

    if (typeof document !== 'undefined') ensurePlayer().catch(() => {});

    function attach(canvas, hooks, printed, face, faceUvs) {
        hooks = hooks || {};
        const glAttribs = {antialias: true, alpha: true, premultipliedAlpha: true};
        const gl = canvas.getContext && (canvas.getContext('webgl', glAttribs) || canvas.getContext('experimental-webgl', glAttribs));
        if (!gl) return false;
        let cam = {yaw: HOME_CAMERA.yaw, pitch: HOME_CAMERA.pitch, dist: HOME_CAMERA.dist};
        const target = [0, 52, 0];
        const parts = sceneParts(printed, faceUvs);
        let clearBg = [0.957, 0.937, 0.902];
        function hexToRgb01(hex) {
            if (typeof hex !== 'string') return null;
            const m = hex.trim().match(/^#?([0-9a-f]{6})$/i);
            if (!m) return null;
            const n = parseInt(m[1], 16);
            return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
        }
        function applyTheme(theme) {
            if (!theme) return;
            const ear = hexToRgb01(theme.ear);
            const paw = hexToRgb01(theme.paw);
            const bg = hexToRgb01(theme.bg);
            if (bg) clearBg = bg;
            for (const part of parts) {
                if (part.tex || part.gizmo != null || part.name === 'shadow' || part.name === 'cameraLens' || part.name === 'displayRim') continue;
                if ((part.parent === 'left' || part.parent === 'right') && ear) {
                    part.color = ear;
                } else if (part.parent === 'body' && paw && /paw|foot|tail|2\.obj|4\.obj|7\.obj|8\.obj|9\.obj/i.test(String(part.name || ''))) {
                    part.color = paw;
                }
            }
            displayRev++;
        }
        let compiled = null;
        try {
            compiled = compile(gl);
        } catch (error) {
            return false;
        }
        let environment = null;
        function applyScene(id) {
            if (id === null) {
                environment?.destroy();
                environment = null;
            } else if (!environment) environment = root.TwinScenes.createRenderer(gl, link, id);
            else environment.setScene(id);
        }
        if (sceneId) applyScene(sceneId);
        const texture = makeFace(gl, face);
        uploadTexture = () => {
            if (gl.isContextLost()) return;
            gl.bindTexture(gl.TEXTURE_2D, texture);
            gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
            gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, gl.RGBA, gl.UNSIGNED_BYTE, face);
        };
        for (const part of parts) upload(gl, part);
        const pickable = parts.filter(part => part.joint != null && part.gizmo == null);
        let drag = null;
        let lastFrame;
        const loop = now => {
            if (canvas.isConnected === false || gl.isContextLost()) {
                environment?.destroy();
                environment = null;
                return;
            }
            const frame = [cam.yaw, cam.pitch, cam.dist, canvas.clientWidth, canvas.clientHeight,
                           window.devicePixelRatio, session.selected(), displayRev, ...session.angles()].join('/');
            if (frame !== lastFrame || environment?.moving()) {
                draw(now);
                lastFrame = frame;
            }
            requestAnimationFrame(loop);
        };

        function resize() {
            const dpr = Math.min(root.devicePixelRatio || 1, 2);
            const w = Math.max(1, canvas.clientWidth || canvas.width || 1);
            const h = Math.max(1, canvas.clientHeight || canvas.height || 1);
            const W = Math.round(w * dpr), H = Math.round(h * dpr);
            if (canvas.width !== W || canvas.height !== H) {
                canvas.width = W;
                canvas.height = H;
            }
            gl.viewport(0, 0, canvas.width, canvas.height);
        }

        function eyeOf() {
            return [
                target[0] + cam.dist * Math.cos(cam.pitch) * Math.sin(cam.yaw),
                target[1] + cam.dist * Math.sin(cam.pitch),
                target[2] + cam.dist * Math.cos(cam.pitch) * Math.cos(cam.yaw)
            ];
        }

        function draw(now) {
            resize();
            const eye = eyeOf();
            const viewM = lookAt(eye, target, [0, 1, 0]);
            const proj = perspective(30, canvas.width / Math.max(1, canvas.height), 20, 2000);
            const angles = session.angles();
            const joints = layout(angles);
            for (const part of parts) part.world = mul(joints[part.parent], part.local);
            const vp = mul(proj, viewM);
            function drawCat(lighting) {
                gl.useProgram(compiled.program);
                gl.uniform1f(compiled.scene, lighting ? 1 : 0);
                if (lighting) {
                    for (const key of ['dir', 'key', 'fill', 'bounce', 'rim', 'lamp', 'lampColor']) {
                        gl.uniform3fv(compiled[key], lighting[key]);
                    }
                }
                const selected = session.selected();
                for (const part of parts) {
                    if (environment && part.name === 'shadow') continue;
                    if (part.gizmo != null && part.gizmo !== selected) continue;
                    gl.depthMask(part.gizmo == null);
                    if (part.gizmo != null) gl.disable(gl.DEPTH_TEST);
                    paint(gl, compiled, part, mul(vp, part.world), eye, texture,
                        selected != null && part.gizmo == null && !part.tex && part.joint === selected);
                    if (part.gizmo != null) gl.enable(gl.DEPTH_TEST);
                }
                gl.depthMask(true);
            }
            if (environment) {
                function castShadow(model) {
                    for (const part of parts) {
                        if (part.name === 'shadow' || part.gizmo != null || part.tex) continue;
                        gl.uniformMatrix4fv(model, false, part.world);
                        bindAttr(gl, 0, part.buffers.pos, 3);
                        gl.drawArrays(gl.TRIANGLES, 0, part.buffers.count);
                    }
                }
                environment.draw({now, view: viewM, proj, vp, eye, pose: angles.join('/'), castShadow}, drawCat);
            } else {
                gl.enable(gl.DEPTH_TEST);
                if (transparentBg) gl.clearColor(0, 0, 0, 0);
                else gl.clearColor(clearBg[0], clearBg[1], clearBg[2], 1);
                gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
                drawCat(null);
            }
        }

        function pick(event) {
            const rect = canvas.getBoundingClientRect();
            const ndcX = ((event.clientX - rect.left) / rect.width) * 2 - 1;
            const ndcY = 1 - ((event.clientY - rect.top) / rect.height) * 2;
            const eye = eyeOf();
            const viewM = lookAt(eye, target, [0, 1, 0]);
            const proj = perspective(30, canvas.width / Math.max(1, canvas.height), 20, 2000);
            const near = projectBack(invert4(mul(proj, viewM)), ndcX, ndcY, -1);
            const dir = norm(sub(near, eye));
            let best = null, bestT = 1e9;
            for (const part of pickable) {
                if (!part.world) continue;
                const hit = rayMesh(eye, dir, part.world, part.geo.positions);
                if (hit != null && hit < bestT) {
                    bestT = hit;
                    best = part.joint;
                }
            }
            if (best != null && hooks.onSelect) hooks.onSelect(best);
        }

        function orbitView(start, dx, dy, wheel) {
            const next = orbit(start, dx, dy, wheel);
            // Keep the lens above the tallest local snowdrift at every zoom.
            if (environment) next.pitch = Math.max(next.pitch, Math.asin((16 - target[1]) / next.dist));
            return next;
        }

        canvas.addEventListener('pointerdown', event => {
            drag = {x: event.clientX, y: event.clientY, yaw: cam.yaw, pitch: cam.pitch, moved: false, id: event.pointerId};
            if (canvas.setPointerCapture) canvas.setPointerCapture(event.pointerId);
            canvas.style.cursor = 'grabbing';
        });
        canvas.addEventListener('pointermove', event => {
            if (!drag || event.pointerId !== drag.id) return;
            const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
            if (dx * dx + dy * dy > 16) drag.moved = true;
            cam = orbitView({yaw: drag.yaw, pitch: drag.pitch, dist: cam.dist}, dx, dy);
        });
        canvas.addEventListener('pointerup', event => {
            if (!drag || event.pointerId !== drag.id) return;
            const moved = drag.moved;
            drag = null;
            canvas.style.cursor = 'grab';
            if (!moved) pick(event);
        });
        canvas.addEventListener('pointercancel', () => { drag = null; });
        canvas.addEventListener('wheel', event => {
            event.preventDefault();
            cam = orbitView(cam, 0, 0, event.deltaY > 0 ? 1.08 : 0.92);
        }, {passive: false});
        canvas.addEventListener('webglcontextlost', event => {
            event.preventDefault();
            uploadTexture = null;
            if (hooks.onFallback) hooks.onFallback();
        });
        canvas.style.cursor = 'grab';
        requestAnimationFrame(loop);
        view = {
            ok: true,
            reset() { cam = {yaw: HOME_CAMERA.yaw, pitch: HOME_CAMERA.pitch, dist: HOME_CAMERA.dist}; },
            camera: () => ({yaw: cam.yaw, pitch: cam.pitch, dist: cam.dist}),
            setScene: applyScene,
            setTheme: applyTheme
        };
        return true;
    }

    function compile(gl) {
        const vs = `
            attribute vec3 aPos;
            attribute vec3 aNormal;
            attribute vec2 aUv;
            uniform mat4 uMvp;
            uniform mat4 uWorld;
            varying vec3 vN;
            varying vec3 vW;
            varying vec2 vUv;
            void main() {
                vN = vec3(
                    uWorld[0].x * aNormal.x + uWorld[1].x * aNormal.y + uWorld[2].x * aNormal.z,
                    uWorld[0].y * aNormal.x + uWorld[1].y * aNormal.y + uWorld[2].y * aNormal.z,
                    uWorld[0].z * aNormal.x + uWorld[1].z * aNormal.y + uWorld[2].z * aNormal.z);
                vec4 world = uWorld * vec4(aPos, 1.0);
                vW = world.xyz;
                vUv = aUv;
                gl_Position = uMvp * vec4(aPos, 1.0);
            }`;
        const fs = `
            precision mediump float;
            varying vec3 vN;
            varying vec3 vW;
            varying vec2 vUv;
            uniform vec3 uColor;
            uniform vec3 uEye;
            uniform float uLit;
            uniform float uScene;
            uniform vec3 uDir, uKey, uFill, uBounce, uRim, uLamp, uLampColor;
            uniform float uHighlight;
            uniform float uTex;
            uniform sampler2D uMap;
            void main() {
                vec3 n = normalize(vN);
                vec3 light = normalize(vec3(0.32, 0.86, 0.42));
                float lambert = max(dot(n, light), 0.0);
                float fill = max(n.y, 0.0) * 0.12 + 0.34;
                vec3 albedo = mix(uColor, texture2D(uMap, vUv).rgb, uTex);
                vec3 lit = albedo * (fill + lambert * 0.72);
                vec3 halfv = normalize(light + normalize(uEye - vW));
                lit += pow(max(dot(n, halfv), 0.0), 28.0) * 0.22;
                if (uScene > 0.5) {
                    vec3 v = normalize(uEye - vW);
                    vec3 l = normalize(uDir);
                    vec3 hemi = mix(uBounce, uFill, n.y * .5 + .5);
                    lit = albedo * (hemi * .66 + uKey * max(dot(n, l), 0.) * .57);
                    lit += uKey * pow(max(dot(n, normalize(l + v)), 0.), 36.) * .16;
                    vec3 toLamp = (uLamp - vW) * .018;
                    float pool = .25 / (1. + dot(toLamp, toLamp));
                    lit += albedo * uLampColor * pool * (.24 + max(dot(n, normalize(toLamp)), 0.));
                    lit = mix(lit, sqrt(max(lit, vec3(0.))), .29);
                    lit += uRim * pow(1. - max(dot(n, v), 0.), 3.) * .11;
                }
                vec3 color = mix(albedo, lit, uLit);
                color = mix(color, vec3(0.93, 0.58, 0.18), uHighlight * 0.62);
                gl_FragColor = vec4(color, 1.0);
            }`;
        const program = link(gl, vs, fs);
        return {
            program,
            mvp: gl.getUniformLocation(program, 'uMvp'),
            world: gl.getUniformLocation(program, 'uWorld'),
            color: gl.getUniformLocation(program, 'uColor'),
            eye: gl.getUniformLocation(program, 'uEye'),
            scene: gl.getUniformLocation(program, 'uScene'),
            dir: gl.getUniformLocation(program, 'uDir'),
            key: gl.getUniformLocation(program, 'uKey'),
            fill: gl.getUniformLocation(program, 'uFill'),
            bounce: gl.getUniformLocation(program, 'uBounce'),
            rim: gl.getUniformLocation(program, 'uRim'),
            lamp: gl.getUniformLocation(program, 'uLamp'),
            lampColor: gl.getUniformLocation(program, 'uLampColor'),
            lit: gl.getUniformLocation(program, 'uLit'),
            highlight: gl.getUniformLocation(program, 'uHighlight'),
            tex: gl.getUniformLocation(program, 'uTex')
        };
    }

    function link(gl, vs, fs) {
        function shader(type, source) {
            const item = gl.createShader(type);
            gl.shaderSource(item, source);
            gl.compileShader(item);
            if (!gl.getShaderParameter(item, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(item) || 'shader');
            return item;
        }
        const program = gl.createProgram();
        for (const [type, source] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
            const item = shader(type, source);
            gl.attachShader(program, item);
            gl.deleteShader(item);
        }
        gl.bindAttribLocation(program, 0, 'aPos');
        gl.bindAttribLocation(program, 1, 'aNormal');
        gl.bindAttribLocation(program, 2, 'aUv');
        gl.linkProgram(program);
        if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program) || 'link');
        return program;
    }

    function upload(gl, part) {
        const pos = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, pos);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(part.geo.positions), gl.STATIC_DRAW);
        const nor = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, nor);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(part.geo.normals), gl.STATIC_DRAW);
        const uv = gl.createBuffer();
        const uvs = part.geo.uvs || new Float32Array(part.geo.positions.length / 3 * 2);
        gl.bindBuffer(gl.ARRAY_BUFFER, uv);
        gl.bufferData(gl.ARRAY_BUFFER, uvs instanceof Float32Array ? uvs : new Float32Array(uvs), gl.STATIC_DRAW);
        part.buffers = {pos, nor, uv, count: part.geo.positions.length / 3};
        part.lit = part.lit == null ? 1 : part.lit;
    }

    function paint(gl, loc, part, mvp, eye, texture, highlight) {
        gl.useProgram(loc.program);
        gl.uniformMatrix4fv(loc.mvp, false, mvp);
        gl.uniformMatrix4fv(loc.world, false, part.world);
        gl.uniform3fv(loc.color, part.color);
        gl.uniform3fv(loc.eye, eye);
        gl.uniform1f(loc.lit, part.lit);
        gl.uniform1f(loc.highlight, highlight ? 1 : 0);
        gl.uniform1f(loc.tex, part.tex ? 1 : 0);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, texture);
        bindAttr(gl, 0, part.buffers.pos, 3);
        bindAttr(gl, 1, part.buffers.nor, 3);
        bindAttr(gl, 2, part.buffers.uv, 2);
        gl.drawArrays(gl.TRIANGLES, 0, part.buffers.count);
    }

    function bindAttr(gl, index, buffer, size) {
        gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
        gl.enableVertexAttribArray(index);
        gl.vertexAttribPointer(index, size, gl.FLOAT, false, 0, 0);
    }

    function makeFace(gl, face) {
        const texture = gl.createTexture();
        gl.bindTexture(gl.TEXTURE_2D, texture);
        gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, face);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        return texture;
    }

    function lookAt(eye, at, up) {
        let zx = eye[0] - at[0], zy = eye[1] - at[1], zz = eye[2] - at[2];
        const zl = Math.hypot(zx, zy, zz) || 1;
        zx /= zl; zy /= zl; zz /= zl;
        let xx = up[1] * zz - up[2] * zy, xy = up[2] * zx - up[0] * zz, xz = up[0] * zy - up[1] * zx;
        const xl = Math.hypot(xx, xy, xz) || 1;
        xx /= xl; xy /= xl; xz /= xl;
        const yx = zy * xz - zz * xy, yy = zz * xx - zx * xz, yz = zx * xy - zy * xx;
        return new Float32Array([
            xx, yx, zx, 0,
            xy, yy, zy, 0,
            xz, yz, zz, 0,
            -(xx * eye[0] + xy * eye[1] + xz * eye[2]),
            -(yx * eye[0] + yy * eye[1] + yz * eye[2]),
            -(zx * eye[0] + zy * eye[1] + zz * eye[2]),
            1
        ]);
    }

    function perspective(fov, aspect, near, far) {
        const f = 1 / Math.tan(fov * Math.PI / 360), nf = 1 / (near - far);
        return new Float32Array([
            f / aspect, 0, 0, 0,
            0, f, 0, 0,
            0, 0, (far + near) * nf, -1,
            0, 0, 2 * far * near * nf, 0
        ]);
    }

    function projectBack(inv, x, y, z) {
        const w = inv[3] * x + inv[7] * y + inv[11] * z + inv[15];
        return [
            (inv[0] * x + inv[4] * y + inv[8] * z + inv[12]) / w,
            (inv[1] * x + inv[5] * y + inv[9] * z + inv[13]) / w,
            (inv[2] * x + inv[6] * y + inv[10] * z + inv[14]) / w
        ];
    }

    function sub(a, b) { return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]; }
    function norm(v) {
        const len = Math.hypot(v[0], v[1], v[2]) || 1;
        return [v[0] / len, v[1] / len, v[2] / len];
    }

    function rayMesh(origin, dir, world, positions) {
        const inv = invert4(world);
        const o = transformPoint(inv, origin[0], origin[1], origin[2]);
        const d = transformDir(inv, dir[0], dir[1], dir[2]);
        let best = null;
        for (let i = 0; i < positions.length; i += 9) {
            const t = rayTri(o, d, positions, i);
            if (t != null && t > 0 && (best == null || t < best)) best = t;
        }
        return best;
    }

    function rayTri(o, d, p, i) {
        const ax = p[i], ay = p[i + 1], az = p[i + 2];
        const bx = p[i + 3], by = p[i + 4], bz = p[i + 5];
        const cx = p[i + 6], cy = p[i + 7], cz = p[i + 8];
        const e1x = bx - ax, e1y = by - ay, e1z = bz - az;
        const e2x = cx - ax, e2y = cy - ay, e2z = cz - az;
        const px = d[1] * e2z - d[2] * e2y, py = d[2] * e2x - d[0] * e2z, pz = d[0] * e2y - d[1] * e2x;
        const det = e1x * px + e1y * py + e1z * pz;
        if (Math.abs(det) < 1e-8) return null;
        const invDet = 1 / det;
        const tx = o[0] - ax, ty = o[1] - ay, tz = o[2] - az;
        const u = (tx * px + ty * py + tz * pz) * invDet;
        if (u < 0 || u > 1) return null;
        const qx = ty * e1z - tz * e1y, qy = tz * e1x - tx * e1z, qz = tx * e1y - ty * e1x;
        const v = (d[0] * qx + d[1] * qy + d[2] * qz) * invDet;
        if (v < 0 || u + v > 1) return null;
        const t = (e2x * qx + e2y * qy + e2z * qz) * invDet;
        return t >= 0 ? t : null;
    }

    const api = {
        createSession,
        sample,
        homeCamera: () => ({yaw: HOME_CAMERA.yaw, pitch: HOME_CAMERA.pitch, dist: HOME_CAMERA.dist}),
        orbit,
        async mount(canvas, hooks) {
            try {
                const [{loadPrintedParts}, player] = await Promise.all([
                    import('./twin/print-model.js'),
                    ensurePlayer()
                ]);
                const printed = await loadPrintedParts();
                await player.ready();
                const ready = attach(canvas, hooks, printed, player.canvas(), screenUvs);
                if (ready) canvas.dataset.printedParts = String(printed.length);
                return ready;
            } catch (error) {
                return false;
            }
        },
        playExpression(id, availableIds) { return ensurePlayer().then(player => player.play(id, availableIds)); },
        setCalmIdle(flag) { return ensurePlayer().then(p => p.setCalmIdle(flag)); },
        showColor(color) { return ensurePlayer().then(player => player.showColor(color)); },
        showText(text) { return ensurePlayer().then(player => player.showText(text)); },
        setCallDisplay(level) { return ensurePlayer().then(player => player.setCallDisplay(level)); },
        setFocusDisplay(seconds) { return ensurePlayer().then(player => player.setFocusDisplay(seconds)); },
        stopDisplay() { return ensurePlayer().then(player => player.stop()); },
        resetDisplay() { return ensurePlayer().then(player => player.reset()); },
        resetView() { if (view) view.reset(); },
        setTheme(theme) { if (view && view.setTheme) view.setTheme(theme); },
        scene: () => sceneId,
        setScene(id) {
            if ((id === null || root.TwinScenes?.valid(id)) && id !== sceneId) {
                sceneId = id;
                if (view) view.setScene(id);
                displayRev++;
            }
            return sceneId;
        },
        setTransparent(flag) {
            const next = !!flag;
            if (next === transparentBg) return;
            transparentBg = next;
            displayRev++;
        },
        camera: () => view && view.camera ? view.camera() : null,
        mode: () => session.mode(),
        previewing: () => session.previewing(),
        angles: () => session.angles(),
        confirmed: () => session.confirmed(),
        selected: () => session.selected(),
        alert: () => session.alert(),
        lastAck: () => session.lastAck(),
        sourceLabel: () => session.sourceLabel(),
        select: index => session.select(index),
        preview: (index, value) => session.preview(index, value),
        previewAll: values => session.previewAll(values),
        enterPreview: () => session.enterPreview(),
        exitPreview: () => session.exitPreview(),
        bind: (gen, opts) => session.bind(gen, opts),
        noteConnectFailed: () => session.noteConnectFailed(),
        confirm: (angles, gen, time) => session.confirm(angles, gen, time),
        rejectCommand: () => session.rejectCommand(),
        close: () => session.close()
    };
    root.CatTwin = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
