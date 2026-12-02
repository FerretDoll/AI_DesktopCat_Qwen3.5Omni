/* 记忆网络力导向图谱。零依赖，挂载 window.MemoryGraphCanvas。
   createMemoryGraph(canvas, { onSelect }) → { setData, resize, resetView, destroy } */
(function (root) {
  "use strict";

  var GROUPS = {
    owner: { color: "#f5b942", glow: [245, 185, 66], ring: true },
    robot: { color: "#2dd4bf", glow: [45, 212, 191], ring: true },
    core: { color: "#fb923c", glow: [251, 146, 60], ring: false },
    persona: { color: "#c084fc", glow: [192, 132, 252], ring: false },
    episodic: { color: "#38bdf8", glow: [56, 189, 248], ring: false },
    tag: { color: "#86efac", glow: [134, 239, 172], ring: false }
  };
  var RING = { owner: 0, robot: 48, core: 118, persona: 176, episodic: 236, tag: 300 };
  var LABEL_FONT = '12px "PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif';

  function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }

  function hash(text) {
    var h = 2166136261;
    var s = String(text);
    for (var i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0) / 4294967296;
  }

  function rgba(rgb, alpha) {
    return "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + "," + alpha + ")";
  }

  function shorten(text, max) {
    var s = String(text || "");
    return s.length > max ? s.slice(0, max) + "…" : s;
  }

  function endId(value) {
    if (value && typeof value === "object") return String(value.id);
    return String(value);
  }

  function roundRect(ctx, x, y, w, h, r) {
    var radius = Math.max(0, Math.min(r, w / 2, h / 2));
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.arcTo(x + w, y, x + w, y + h, radius);
    ctx.arcTo(x + w, y + h, x, y + h, radius);
    ctx.arcTo(x, y + h, x, y, radius);
    ctx.arcTo(x, y, x + w, y, radius);
    ctx.closePath();
  }

  function publicNode(node) {
    return {
      id: node.id,
      label: node.label,
      group: node.group,
      radius: node.radius,
      opacity: node.opacity,
      detail: {
        text: node.detail.text,
        layer: node.detail.layer,
        time: node.detail.time,
        tags: node.detail.tags.slice()
      }
    };
  }

  function createMemoryGraph(canvas, options) {
    if (!canvas || typeof canvas.getContext !== "function") {
      throw new TypeError("createMemoryGraph 需要一个 canvas 元素");
    }
    var context = canvas.getContext("2d");
    if (!context) throw new Error("无法取得 canvas 2d 上下文");

    var onSelect = options && typeof options.onSelect === "function" ? options.onSelect : null;
    var nodes = [];
    var edges = [];
    var neighborMap = new Map();
    var stars = buildStars();
    var width = 0;
    var height = 0;
    var dpr = 1;
    var zoom = 1;
    var panX = 0;
    var panY = 0;
    var hoverId = null;
    var selectedId = null;
    var drag = null;
    var userMoved = false;
    var framed = false;
    var running = true;
    var reducedMotion = root.matchMedia && root.matchMedia("(prefers-reduced-motion: reduce)");
    var simHot = true;
    var raf = 0;
    var lastTick = 0;
    var observer = null;
    var previousTouchAction = canvas.style.touchAction;
    var previousWidthStyle = canvas.style.width;
    var previousHeightStyle = canvas.style.height;
    canvas.style.touchAction = "none";
    if (!previousWidthStyle) canvas.style.width = "100%";
    if (!previousHeightStyle) canvas.style.height = "100%";

    function buildStars() {
      var list = [];
      for (var i = 0; i < 56; i++) {
        var seed = hash("star-" + i);
        list.push({
          x: (hash("sx-" + i) - 0.5) * 1800,
          y: (hash("sy-" + i) - 0.5) * 1100,
          r: seed > 0.9 ? 1.5 : 0.7,
          a: 0.12 + seed * 0.28
        });
      }
      return list;
    }

    function resize() {
      if (!running) return;
      var rect = canvas.getBoundingClientRect();
      var nextW = Math.round(rect.width);
      var nextH = Math.round(rect.height);
      if (nextW < 2) nextW = width || 640;
      if (nextH < 2) nextH = height || 420;
      var nextDpr = Math.min((root.devicePixelRatio || 1), 2);
      var bufferW = Math.max(1, Math.round(nextW * nextDpr));
      var bufferH = Math.max(1, Math.round(nextH * nextDpr));
      if (canvas.width !== bufferW || canvas.height !== bufferH) {
        canvas.width = bufferW;
        canvas.height = bufferH;
      }
      if (!width || !height) {
        panX = nextW / 2;
        panY = nextH / 2;
        zoom = clamp(Math.min(nextW, nextH) / 560, 0.55, 1.15);
      } else {
        var worldX = (width / 2 - panX) / zoom;
        var worldY = (height / 2 - panY) / zoom;
        panX = nextW / 2 - worldX * zoom;
        panY = nextH / 2 - worldY * zoom;
      }
      width = nextW;
      height = nextH;
      dpr = nextDpr;
    }

    function placeNew(node, indexInGroup, groupSize, anchor) {
      var angle = groupSize <= 1 ? hash(node.id) * Math.PI * 2 : (indexInGroup / groupSize) * Math.PI * 2 - Math.PI / 2;
      var radius = (RING[node.group] || 180) * 0.2 + 10;
      var originX = anchor ? anchor.x : 0;
      var originY = anchor ? anchor.y : 0;
      node.x = originX + Math.cos(angle) * radius;
      node.y = originY + Math.sin(angle) * radius;
      node.vx = Math.cos(angle) * (node.group === "owner" ? 0 : 1.15);
      node.vy = Math.sin(angle) * (node.group === "owner" ? 0 : 1.15);
    }

    function detailOf(raw, group) {
      var detail = raw && raw.detail && typeof raw.detail === "object" ? raw.detail : {};
      return {
        text: detail.text == null ? "" : String(detail.text),
        layer: detail.layer == null ? group : detail.layer,
        time: detail.time == null ? null : detail.time,
        tags: Array.isArray(detail.tags) ? detail.tags.slice() : []
      };
    }

    function setData(graphData) {
      if (!running) return;
      var incoming = graphData && Array.isArray(graphData.nodes) ? graphData.nodes : [];
      var incomingEdges = graphData && Array.isArray(graphData.edges) ? graphData.edges : [];
      var previous = new Map(nodes.map(function (node) { return [node.id, node]; }));
      var grouped = {};
      incoming.forEach(function (raw) {
        var group = GROUPS[raw && raw.group] ? raw.group : "tag";
        (grouped[group] || (grouped[group] = [])).push(raw);
      });
      var next = [];
      var seen = new Set();
      Object.keys(grouped).forEach(function (group) {
        grouped[group].forEach(function (raw, index) {
          var id = String(raw.id);
          if (seen.has(id)) return;
          seen.add(id);
          var old = previous.get(id);
          var radius = clamp(Number(raw.radius) || 12, 6, 42);
          var opacity = clamp(raw.opacity == null ? 1 : Number(raw.opacity), 0.2, 1);
          if (old) {
            old.label = raw.label == null ? id : String(raw.label);
            old.group = group;
            old.radius = radius;
            old.opacity = opacity;
            old.detail = detailOf(raw, group);
            next.push(old);
            return;
          }
          var node = {
            id: id,
            label: raw.label == null ? id : String(raw.label),
            group: group,
            radius: radius,
            opacity: opacity,
            detail: detailOf(raw, group),
            x: 0,
            y: 0,
            vx: 0,
            vy: 0
          };
          placeNew(node, index, grouped[group].length, null);
          next.push(node);
        });
      });
      nodes = next;
      var byId = new Map(nodes.map(function (node) { return [node.id, node]; }));
      var edgeSeen = new Set();
      var nextEdges = [];
      incomingEdges.forEach(function (raw) {
        if (!raw) return;
        var source = byId.get(endId(raw.source));
        var target = byId.get(endId(raw.target));
        if (!source || !target || source === target) return;
        var key = source.id < target.id ? source.id + "\0" + target.id : target.id + "\0" + source.id;
        if (edgeSeen.has(key)) return;
        edgeSeen.add(key);
        var old = edges.find(function (edge) { return edge.key === key; });
        nextEdges.push(old || {
          key: key,
          source: source,
          target: target,
          phase: hash(key),
          speed: 0.55 + hash(key + ":s") * 0.7
        });
        if (old) {
          old.source = source;
          old.target = target;
        } else if (previous.size) {
          if (!previous.has(source.id) && !source.settled) {
            placeNew(source, hash(source.id) * 6, 6, target);
            source.settled = true;
          }
          if (!previous.has(target.id) && !target.settled) {
            placeNew(target, hash(target.id) * 6, 6, source);
            target.settled = true;
          }
        }
      });
      edges = nextEdges;
      neighborMap = new Map();
      nodes.forEach(function (node) { neighborMap.set(node.id, new Set()); });
      edges.forEach(function (edge) {
        neighborMap.get(edge.source.id).add(edge.target.id);
        neighborMap.get(edge.target.id).add(edge.source.id);
      });
      if (hoverId && !byId.has(hoverId)) hoverId = null;
      if (selectedId && !byId.has(selectedId)) selectedId = null;
      if (drag && drag.nodeId && !byId.has(drag.nodeId)) drag = null;
      simHot = true;
    }

    function step(dt) {
      if (!simHot || nodes.length === 0) return;
      var i, j, node, other, dx, dy, dist, dist2, force, ux, uy, edge, rest, stretch, speed, hottest;
      for (i = 0; i < nodes.length; i++) nodes[i].fx = nodes[i].fy = 0;

      for (i = 0; i < nodes.length; i++) {
        node = nodes[i];
        for (j = i + 1; j < nodes.length; j++) {
          other = nodes[j];
          dx = node.x - other.x;
          dy = node.y - other.y;
          dist2 = dx * dx + dy * dy;
          if (dist2 < 0.01) {
            dx = (hash(node.id) - 0.5) * 2;
            dy = (hash(other.id) - 0.5) * 2;
            dist2 = dx * dx + dy * dy;
          }
          if (nodes.length > 48 && dist2 > 176400) continue;
          dist = Math.sqrt(dist2);
          ux = dx / dist;
          uy = dy / dist;
          force = 2400 / (dist2 + 70);
          var minDist = node.radius + other.radius + 22;
          if (dist < minDist) force += (minDist - dist) * 0.16;
          node.fx += ux * force;
          node.fy += uy * force;
          other.fx -= ux * force;
          other.fy -= uy * force;
        }
      }

      for (i = 0; i < edges.length; i++) {
        edge = edges[i];
        dx = edge.target.x - edge.source.x;
        dy = edge.target.y - edge.source.y;
        dist = Math.hypot(dx, dy) || 0.01;
        rest = 78 + (edge.source.radius + edge.target.radius) * 0.35;
        stretch = dist - rest;
        force = stretch * 0.012;
        ux = dx / dist * force;
        uy = dy / dist * force;
        edge.source.fx += ux;
        edge.source.fy += uy;
        edge.target.fx -= ux;
        edge.target.fy -= uy;
      }

      hottest = 0;
      for (i = 0; i < nodes.length; i++) {
        node = nodes[i];
        node.fx += -node.x * 0.0045;
        node.fy += -node.y * 0.0045;
        if (drag && drag.nodeId === node.id) {
          node.vx = 0;
          node.vy = 0;
          continue;
        }
        var mass = 1 + node.radius / 18;
        node.vx = (node.vx + node.fx / mass * dt) * Math.pow(0.84, dt);
        node.vy = (node.vy + node.fy / mass * dt) * Math.pow(0.84, dt);
        speed = Math.hypot(node.vx, node.vy);
        if (speed > 7) {
          node.vx = node.vx / speed * 7;
          node.vy = node.vy / speed * 7;
          speed = 7;
        }
        node.x += node.vx * dt;
        node.y += node.vy * dt;
        if (speed > hottest) hottest = speed;
      }
      if (!drag && hottest < 0.035) simHot = false;
    }

    function related(id) {
      if (!hoverId) return false;
      if (id === hoverId) return true;
      var neighbors = neighborMap.get(hoverId);
      return !!neighbors && neighbors.has(id);
    }

    function drawBackground() {
      context.setTransform(dpr, 0, 0, dpr, 0, 0);
      context.fillStyle = "#0f1a18";
      context.fillRect(0, 0, width, height);
      var wash = context.createRadialGradient(width * 0.5, height * 0.46, 0, width * 0.5, height * 0.46, Math.max(width, height) * 0.62);
      wash.addColorStop(0, "rgba(36, 92, 82, 0.22)");
      wash.addColorStop(0.55, "rgba(18, 42, 38, 0.05)");
      wash.addColorStop(1, "rgba(15, 26, 24, 0)");
      context.fillStyle = wash;
      context.fillRect(0, 0, width, height);

      var step = 26 * zoom;
      if (step >= 8) {
        var ox = ((panX % step) + step) % step;
        var oy = ((panY % step) + step) % step;
        context.fillStyle = "rgba(176, 206, 196, 0.16)";
        for (var x = ox; x < width; x += step) {
          for (var y = oy; y < height; y += step) {
            context.beginPath();
            context.arc(x, y, 0.7, 0, Math.PI * 2);
            context.fill();
          }
        }
      }
    }

    function drawStars() {
      context.save();
      context.setTransform(dpr * zoom, 0, 0, dpr * zoom, dpr * panX, dpr * panY);
      for (var i = 0; i < stars.length; i++) {
        var star = stars[i];
        context.fillStyle = "rgba(214, 232, 224," + star.a + ")";
        context.beginPath();
        context.arc(star.x, star.y, star.r, 0, Math.PI * 2);
        context.fill();
      }
      context.restore();
    }

    function rimPoint(from, to) {
      var dx = to.x - from.x;
      var dy = to.y - from.y;
      var dist = Math.hypot(dx, dy) || 1;
      var gap = Math.min(from.radius + 1, dist * 0.45);
      return { x: from.x + dx / dist * gap, y: from.y + dy / dist * gap };
    }

    function drawEdges(now) {
      context.setTransform(dpr * zoom, 0, 0, dpr * zoom, dpr * panX, dpr * panY);
      context.lineCap = "round";
      edges.forEach(function (edge) {
        var hot = !hoverId || related(edge.source.id) && related(edge.target.id);
        var alpha = hot ? (hoverId ? 0.72 : 0.28) : 0.05;
        var a = rimPoint(edge.source, edge.target);
        var b = rimPoint(edge.target, edge.source);
        var gradient = context.createLinearGradient(edge.source.x, edge.source.y, edge.target.x, edge.target.y);
        var sourceColor = GROUPS[edge.source.group].glow;
        var targetColor = GROUPS[edge.target.group].glow;
        gradient.addColorStop(0, rgba(sourceColor, alpha));
        gradient.addColorStop(1, rgba(targetColor, alpha));
        context.strokeStyle = gradient;
        context.lineWidth = (hot && hoverId ? 1.6 : 1) / zoom;
        context.beginPath();
        context.moveTo(a.x, a.y);
        context.lineTo(b.x, b.y);
        context.stroke();
        drawFlow(edge, a, b, now, hot ? alpha : alpha * 0.4);
      });
    }

    function drawFlow(edge, a, b, now, alpha) {
      var dx = b.x - a.x;
      var dy = b.y - a.y;
      if (dx * dx + dy * dy < 36 || alpha < 0.04) return;
      var travel = ((now * 0.00008 * edge.speed) + edge.phase) % 1;
      var rgb = GROUPS[edge.target.group].glow;
      for (var k = 0; k < 3; k++) {
        var t = (travel - k * 0.045 + 1) % 1;
        var x = a.x + dx * t;
        var y = a.y + dy * t;
        var dot = (0.42 - k * 0.12) * Math.min(1, alpha * 1.6);
        context.fillStyle = rgba(rgb, dot);
        context.beginPath();
        context.arc(x, y, (2.3 - k * 0.45) / zoom, 0, Math.PI * 2);
        context.fill();
      }
    }

    function drawNodes(now) {
      var ordered = nodes.slice().sort(function (a, b) {
        return (related(a.id) ? 1 : 0) - (related(b.id) ? 1 : 0) || a.radius - b.radius;
      });
      ordered.forEach(function (node) { drawNode(node, now); });
    }

    function drawNode(node, now) {
      var style = GROUPS[node.group] || GROUPS.tag;
      var emphasis = !hoverId || related(node.id);
      var alpha = emphasis
        ? (hoverId ? Math.max(node.opacity, 0.9) : node.opacity)
        : Math.max(0.12, node.opacity * 0.28);
      var pulse = style.ring ? 1 + Math.sin(now / 720 + hash(node.id) * 6) * 0.06 : 1;
      var halo = node.radius * (style.ring ? 3.5 : 2.7) * pulse;
      var glow = context.createRadialGradient(node.x, node.y, node.radius * 0.2, node.x, node.y, halo);
      glow.addColorStop(0, rgba(style.glow, 0.55 * alpha));
      glow.addColorStop(0.45, rgba(style.glow, 0.16 * alpha));
      glow.addColorStop(1, rgba(style.glow, 0));
      context.fillStyle = glow;
      context.beginPath();
      context.arc(node.x, node.y, halo, 0, Math.PI * 2);
      context.fill();

      context.fillStyle = rgba(style.glow, alpha);
      context.beginPath();
      context.arc(node.x, node.y, node.radius, 0, Math.PI * 2);
      context.fill();

      var gloss = context.createRadialGradient(
        node.x - node.radius * 0.34, node.y - node.radius * 0.38, 0,
        node.x, node.y, node.radius
      );
      gloss.addColorStop(0, "rgba(255,255,255," + (0.48 * alpha) + ")");
      gloss.addColorStop(0.42, "rgba(255,255,255," + (0.05 * alpha) + ")");
      gloss.addColorStop(1, "rgba(255,255,255,0)");
      context.fillStyle = gloss;
      context.beginPath();
      context.arc(node.x, node.y, node.radius, 0, Math.PI * 2);
      context.fill();

      if (style.ring || node.id === selectedId || node.id === hoverId) {
        context.strokeStyle = rgba(style.glow, (node.id === hoverId ? 0.95 : 0.7) * alpha);
        context.lineWidth = (node.id === selectedId ? 2 : 1.2) / zoom;
        context.beginPath();
        context.arc(node.x, node.y, node.radius + (style.ring ? 6 : 4) + (node.id === selectedId ? 2 : 0), 0, Math.PI * 2);
        context.stroke();
      }
    }

    function drawLabels() {
      context.setTransform(dpr, 0, 0, dpr, 0, 0);
      context.font = LABEL_FONT;
      context.textAlign = "center";
      context.textBaseline = "top";
      nodes.forEach(function (node) {
        var show = node.id === hoverId || node.id === selectedId || node.group === "owner" || node.group === "robot" || zoom >= 1.35;
        if (!show) return;
        if (hoverId && !related(node.id) && node.id !== selectedId) return;
        var style = GROUPS[node.group] || GROUPS.tag;
        var text = shorten(node.label, 12);
        var x = panX + node.x * zoom;
        var y = panY + (node.y + node.radius) * zoom + 8;
        var metrics = context.measureText(text);
        var w = metrics.width + 12;
        var h = 18;
        roundRect(context, x - w / 2, y, w, h, 9);
        context.fillStyle = node.id === hoverId ? "rgba(10, 22, 20, 0.88)" : "rgba(15, 26, 24, 0.62)";
        context.fill();
        context.fillStyle = node.group === "owner" ? "#f6d48a" : node.group === "robot" ? "#b6fff3" : "#f4efe6";
        if (node.id === hoverId) context.fillStyle = style.color;
        context.fillText(text, x, y + 3);
      });
    }

    function drawVignette() {
      context.setTransform(dpr, 0, 0, dpr, 0, 0);
      var vignette = context.createRadialGradient(width / 2, height / 2, Math.min(width, height) * 0.42, width / 2, height / 2, Math.max(width, height) * 0.72);
      vignette.addColorStop(0, "rgba(8, 14, 13, 0)");
      vignette.addColorStop(1, "rgba(8, 14, 13, 0.5)");
      context.fillStyle = vignette;
      context.fillRect(0, 0, width, height);
      if (!nodes.length) {
        context.fillStyle = "rgba(214, 226, 220, 0.72)";
        context.font = '13px "PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif';
        context.textAlign = "center";
        context.textBaseline = "middle";
        context.fillText("记忆网络会从下一次互动开始生长", width / 2, height / 2);
      }
    }

    function draw(now) {
      if (!width || !height) return;
      context.setTransform(1, 0, 0, 1, 0, 0);
      context.clearRect(0, 0, canvas.width, canvas.height);
      drawBackground();
      drawStars();
      drawEdges(now);
      context.setTransform(dpr * zoom, 0, 0, dpr * zoom, dpr * panX, dpr * panY);
      drawNodes(now);
      drawLabels();
      drawVignette();
    }

    function frame(now) {
      if (!running) return;
      if (!lastTick) lastTick = now;
      var dt = clamp((now - lastTick) / 16.6667, 0.2, 1.8);
      lastTick = now;
      var wasHot = simHot;
      if (reducedMotion && reducedMotion.matches) {
        // Settle the initial layout offscreen before presenting a static graph.
        if (wasHot && !framed && !userMoved && nodes.length) {
          for (var i = 0; i < 30 && simHot; i++) step(1);
        }
        simHot = false;
        now = 0;
      } else {
        step(dt);
      }
      if (wasHot && !simHot && !userMoved && !framed && width > 20 && nodes.length) {
        framed = true;
        resetView();
      }
      draw(now);
      raf = root.requestAnimationFrame(frame);
    }

    function worldPoint(event) {
      var rect = canvas.getBoundingClientRect();
      var sx = event.clientX - rect.left;
      var sy = event.clientY - rect.top;
      return { sx: sx, sy: sy, x: (sx - panX) / zoom, y: (sy - panY) / zoom };
    }

    function pick(x, y) {
      var hit = null;
      var best = Infinity;
      for (var i = 0; i < nodes.length; i++) {
        var node = nodes[i];
        var reach = node.radius + 6 / zoom;
        var dist = Math.hypot(node.x - x, node.y - y);
        if (dist <= reach && dist < best) {
          hit = node;
          best = dist;
        }
      }
      return hit;
    }

    function onPointerDown(event) {
      if (!running || event.button != null && event.button !== 0) return;
      var point = worldPoint(event);
      var node = pick(point.x, point.y);
      drag = {
        pointerId: event.pointerId,
        nodeId: node ? node.id : null,
        dx: node ? node.x - point.x : 0,
        dy: node ? node.y - point.y : 0,
        originSx: point.sx,
        originSy: point.sy,
        lastX: point.sx,
        lastY: point.sy,
        moved: false
      };
      if (node) {
        node.vx = node.vy = 0;
        simHot = true;
        hoverId = node.id;
      }
      canvas.style.cursor = "grabbing";
      if (canvas.setPointerCapture) {
        try { canvas.setPointerCapture(event.pointerId); } catch (error) { /* 指针可能已释放 */ }
      }
    }

    function onPointerMove(event) {
      if (!running) return;
      var point = worldPoint(event);
      if (drag && drag.pointerId === event.pointerId) {
        if (Math.hypot(point.sx - drag.originSx, point.sy - drag.originSy) > 4) drag.moved = true;
        if (drag.moved) userMoved = true;
        if (drag.nodeId) {
          var node = nodes.find(function (item) { return item.id === drag.nodeId; });
          if (node) {
            node.x = point.x + drag.dx;
            node.y = point.y + drag.dy;
            node.vx = node.vy = 0;
            simHot = true;
          }
        } else {
          panX += point.sx - drag.lastX;
          panY += point.sy - drag.lastY;
          userMoved = true;
        }
        drag.lastX = point.sx;
        drag.lastY = point.sy;
        return;
      }
      var node = pick(point.x, point.y);
      hoverId = node ? node.id : null;
      canvas.style.cursor = node ? "pointer" : "grab";
    }

    function onPointerUp(event) {
      if (!drag || drag.pointerId !== event.pointerId) return;
      var clicked = event.type !== "pointercancel" && drag.nodeId && !drag.moved;
      var nodeId = drag.nodeId;
      drag = null;
      if (canvas.releasePointerCapture) {
        try { canvas.releasePointerCapture(event.pointerId); } catch (error) { /* 已释放 */ }
      }
      if (clicked) {
        var node = nodes.find(function (item) { return item.id === nodeId; });
        selectedId = nodeId;
        canvas.style.cursor = "pointer";
        if (node && onSelect) onSelect(publicNode(node));
        return;
      }
      var point = worldPoint(event);
      var node = pick(point.x, point.y);
      hoverId = node ? node.id : null;
      canvas.style.cursor = node ? "pointer" : "grab";
    }

    function onPointerLeave() {
      if (!drag) {
        hoverId = null;
        canvas.style.cursor = "grab";
      }
    }

    function onWheel(event) {
      if (!running) return;
      event.preventDefault();
      var point = worldPoint(event);
      var delta = event.deltaY;
      if (event.deltaMode === 1) delta *= 16;
      if (event.deltaMode === 2) delta *= width;
      var factor = Math.exp(-delta * 0.00115);
      var nextZoom = clamp(zoom * factor, 0.32, 2.8);
      panX = point.sx - point.x * nextZoom;
      panY = point.sy - point.y * nextZoom;
      zoom = nextZoom;
      userMoved = true;
    }

    function resetView() {
      if (!running || !width || !height) return;
      if (!nodes.length) {
        zoom = 1;
        panX = width / 2;
        panY = height / 2;
        return;
      }
      var minX = Infinity;
      var minY = Infinity;
      var maxX = -Infinity;
      var maxY = -Infinity;
      nodes.forEach(function (node) {
        minX = Math.min(minX, node.x - node.radius - 28);
        minY = Math.min(minY, node.y - node.radius - 28);
        maxX = Math.max(maxX, node.x + node.radius + 28);
        maxY = Math.max(maxY, node.y + node.radius + 36);
      });
      var boundsW = Math.max(40, maxX - minX);
      var boundsH = Math.max(40, maxY - minY);
      zoom = clamp(Math.min((width - 36) / boundsW, (height - 36) / boundsH), 0.32, 1.6);
      panX = width / 2 - (minX + maxX) / 2 * zoom;
      panY = height / 2 - (minY + maxY) / 2 * zoom;
      userMoved = false;
    }

    function destroy() {
      if (!running) return;
      running = false;
      if (raf) root.cancelAnimationFrame(raf);
      if (observer) observer.disconnect();
      canvas.removeEventListener("pointerdown", onPointerDown);
      canvas.removeEventListener("pointermove", onPointerMove);
      canvas.removeEventListener("pointerup", onPointerUp);
      canvas.removeEventListener("pointercancel", onPointerUp);
      canvas.removeEventListener("pointerleave", onPointerLeave);
      canvas.removeEventListener("wheel", onWheel);
      if (!observer) root.removeEventListener("resize", resize);
      canvas.style.touchAction = previousTouchAction;
      canvas.style.width = previousWidthStyle;
      canvas.style.height = previousHeightStyle;
      canvas.style.cursor = "";
      nodes = [];
      edges = [];
    }

    canvas.addEventListener("pointerdown", onPointerDown);
    canvas.addEventListener("pointermove", onPointerMove);
    canvas.addEventListener("pointerup", onPointerUp);
    canvas.addEventListener("pointercancel", onPointerUp);
    canvas.addEventListener("pointerleave", onPointerLeave);
    canvas.addEventListener("wheel", onWheel, { passive: false });
    canvas.style.cursor = "grab";
    resize();
    if (typeof root.ResizeObserver === "function") {
      observer = new root.ResizeObserver(resize);
      observer.observe(canvas);
    } else {
      root.addEventListener("resize", resize);
    }
    raf = root.requestAnimationFrame(frame);

    return {
      setData: setData,
      resize: resize,
      resetView: resetView,
      destroy: destroy
    };
  }

  root.MemoryGraphCanvas = { createMemoryGraph: createMemoryGraph };
})(typeof window !== "undefined" ? window : globalThis);
