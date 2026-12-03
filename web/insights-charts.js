/* 成长洞察图表。零依赖，挂载 window.InsightsCharts。
   renderHeatmap(container, heatmapArray, { onSelectDay })
   renderRadar6(svgEl, radar6)
   renderHourlyFocus(container, hourlyArray) */
(function (root) {
  "use strict";

  var LEVELS = ["#ebedf0", "#cfeae2", "#7fcbb6", "#2f9b81", "#155e52"];
  var WEEK = ["一", "二", "三", "四", "五", "六", "日"];
  var WEEK_FULL = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
  var SVG_NS = "http://www.w3.org/2000/svg";
  var radarSeq = 0;
  var selectedDates = new WeakMap();

  var CSS = [
    ".ix-heat,.ix-hours{position:relative;color:#1d322c;font-family:\"PingFang SC\",\"Hiragino Sans GB\",\"Microsoft YaHei\",sans-serif;}",
    ".ix-heat-top{display:flex;align-items:flex-start;}",
    ".ix-heat-ylabels{width:16px;margin:18px 6px 0 0;display:grid;grid-template-rows:repeat(7,12px);gap:3px;color:#7d8c86;font-size:10px;line-height:12px;text-align:right;user-select:none;}",
    ".ix-heat-plot{min-width:0;overflow-x:auto;}",
    ".ix-heat-months,.ix-heat-grid{display:grid;grid-auto-flow:column;grid-auto-columns:12px;gap:3px;}",
    ".ix-heat-months{height:14px;margin:0 0 4px;}",
    ".ix-heat-months span{font-size:10px;line-height:14px;color:#7d8c86;white-space:nowrap;}",
    ".ix-heat-grid{grid-template-rows:repeat(7,12px);}",
    ".ix-cell,.ix-col{appearance:none;-webkit-appearance:none;box-sizing:border-box;}",
    ".ix-cell{width:12px;height:12px;padding:0;border:0;border-radius:3px;background:#ebedf0;cursor:pointer;line-height:0;font-size:0;}",
    ".ix-cell.is-demo{border:1px dashed #39483e;}",
    ".ix-cell:hover,.ix-cell:focus-visible{outline:1px solid rgba(29,50,44,.45);outline-offset:1px;}",
    ".ix-cell.is-picked{outline:2px solid #1d322c;outline-offset:1px;}",
    ".ix-cell.is-today{animation:ix-today-pulse 1.7s ease-in-out infinite;}",
    "@keyframes ix-today-pulse{0%,100%{box-shadow:inset 0 0 0 1.5px #e4b34a,0 0 0 0 rgba(226,176,70,.5)}50%{box-shadow:inset 0 0 0 1.5px #f6d78a,0 0 0 3px rgba(226,176,70,0)}}",
    ".ix-heat-foot{display:flex;align-items:center;justify-content:space-between;gap:6px;margin-top:10px;}",
    ".ix-heat-caption,.ix-heat-note{margin:0;font-size:12px;line-height:1.5;color:#5d6e68;}",
    ".ix-heat-caption{white-space:nowrap;}",
    ".ix-heat-note:not([hidden]){margin-top:6px;}",
    ".ix-heat-note strong{color:#155e52;font-weight:650;}",
    ".ix-heat-note.is-live{color:#1d322c;}",
    ".ix-legend{display:flex;align-items:center;gap:4px;margin-left:auto;color:#7d8c86;font-size:11px;white-space:nowrap;user-select:none;}",
    ".ix-legend i{width:11px;height:11px;border-radius:3px;display:block;}",
    ".ix-tip{position:absolute;z-index:6;pointer-events:none;background:#14312c;color:#f6f2ea;border-radius:8px;padding:7px 9px;font-size:12px;line-height:1.45;box-shadow:0 10px 24px rgba(15,26,24,.28);white-space:nowrap;}",
    ".ix-tip[hidden]{display:none;}",
    ".ix-tip b{display:block;color:#f6d48a;font-weight:650;}",
    ".ix-hours-head,.ix-hours-key{display:flex;align-items:baseline;justify-content:space-between;gap:8px;}",
    ".ix-hours-head{margin-bottom:8px;font-size:12px;color:#66756f;}",
    ".ix-hours-peak{color:#a97820;font-weight:650;}",
    ".ix-hours-bars{display:flex;align-items:stretch;gap:5px;height:132px;}",
    ".ix-col{flex:1 1 0;min-width:0;display:flex;flex-direction:column;align-items:center;gap:6px;border:0;padding:0;background:transparent;color:inherit;font:inherit;cursor:pointer;}",
    ".ix-col-track{flex:1;width:100%;max-width:22px;background:#f3eee4;border-radius:7px;display:flex;align-items:flex-end;overflow:hidden;}",
    ".ix-col-fill{width:100%;height:0;border-radius:7px 7px 4px 4px;background:linear-gradient(180deg,#7dcec0 0%,#1f7d6b 100%);}",
    ".ix-col.is-gold .ix-col-fill{background:linear-gradient(180deg,#f8df9a 0%,#d39a32 100%);box-shadow:0 0 12px rgba(211,154,50,.38);}",
    ".ix-col-label{height:12px;font-size:10px;line-height:12px;color:#8a9993;}",
    ".ix-col.is-gold .ix-col-label{color:#a97820;font-weight:650;}",
    ".ix-col:hover .ix-col-track,.ix-col:focus-visible .ix-col-track{outline:1px solid rgba(21,94,82,.4);outline-offset:2px;}",
    ".ix-hours-key{margin-top:8px;color:#7d8c86;font-size:11px;}",
    ".ix-hours-key span{display:inline-flex;align-items:center;gap:4px;}",
    ".ix-swatch{width:10px;height:10px;border-radius:3px;display:block;}",
    ".ix-swatch.teal{background:#1f7d6b;}",
    ".ix-swatch.gold{background:#d39a32;}",
    ".ix-empty{margin:0;padding:28px 8px;text-align:center;color:#7d8c86;font-size:12px;}",
    "@media (prefers-reduced-motion:reduce){.ix-cell.is-today{animation:none;box-shadow:inset 0 0 0 1.5px #e4b34a;}}"
  ].join("");

  function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }

  function ensureStyle() {
    if (!root.document || root.document.getElementById("insights-charts-style")) return;
    var style = root.document.createElement("style");
    style.id = "insights-charts-style";
    style.textContent = CSS;
    (root.document.head || root.document.documentElement).appendChild(style);
  }

  function replaceAll(el, child) {
    while (el.firstChild) el.removeChild(el.firstChild);
    if (child) el.appendChild(child);
  }

  function el(tag, className) {
    var node = root.document.createElement(tag);
    if (className) node.className = className;
    return node;
  }

  function isToday(day) {
    var date = parseDate(day && day.date);
    if (!date) return false;
    var now = new Date();
    return date.getFullYear() === now.getFullYear() && date.getMonth() === now.getMonth() && date.getDate() === now.getDate();
  }

  function parseDate(iso) {
    var parts = String(iso || "").split("-");
    var year = Number(parts[0]);
    var month = Number(parts[1]);
    var day = Number(parts[2]);
    if (!year || !month || !day) return null;
    return new Date(year, month - 1, day);
  }

  function weekdayIndex(day) {
    if (Number.isInteger(day.weekday)) return ((day.weekday % 7) + 7) % 7;
    var date = parseDate(day.date);
    return date ? (date.getDay() + 6) % 7 : 0;
  }

  function levelOf(day) {
    var level = Number(day && day.level);
    if (Number.isFinite(level)) return clamp(Math.round(level), 0, 4);
    var count = Number(day && day.count) || 0;
    return (count >= 1) + (count >= 3) + (count >= 5) + (count >= 8);
  }

  function dayTitle(day) {
    var date = parseDate(day.date);
    var index = weekdayIndex(day);
    if (!date) return String(day.date || "这一天");
    return (date.getMonth() + 1) + "月" + date.getDate() + "日 " + WEEK_FULL[index] + (day.is_demo ? "（演示）" : "");
  }

  function dayStory(day) {
    var highlights = Array.isArray(day.highlights) ? day.highlights.filter(Boolean) : [];
    return dayStats(day).concat(highlights).join(" · ");
  }

  function dayStats(day) {
    return ["互动 " + (Number(day.count) || 0) + " 次", "专注 " + (Number(day.focus_minutes) || 0) + " 分钟"];
  }

  function placeTip(tip, host, clientX, clientY) {
    var rect = host.getBoundingClientRect();
    tip.hidden = false;
    var tipRect = tip.getBoundingClientRect();
    var x = clientX - rect.left + 12;
    var y = clientY - rect.top - tipRect.height - 10;
    if (x + tipRect.width > rect.width - 4) x = clientX - rect.left - tipRect.width - 12;
    if (y < 4) y = clientY - rect.top + 14;
    tip.style.left = Math.max(4, x) + "px";
    tip.style.top = Math.max(4, y) + "px";
  }

  function hideTip(tip) {
    tip.hidden = true;
  }

  function fillTip(tip, title, lines) {
    while (tip.firstChild) tip.removeChild(tip.firstChild);
    var heading = el("b");
    heading.textContent = title;
    tip.appendChild(heading);
    lines.forEach(function (line) {
      tip.appendChild(root.document.createTextNode(line));
      tip.appendChild(root.document.createElement("br"));
    });
    if (tip.lastChild && tip.lastChild.tagName === "BR") tip.removeChild(tip.lastChild);
  }

  function renderHeatmap(container, heatmapArray, options) {
    if (!container) throw new TypeError("renderHeatmap 需要一个容器元素");
    ensureStyle();
    var days = Array.isArray(heatmapArray) ? heatmapArray : [];
    var onSelectDay = options && typeof options.onSelectDay === "function" ? options.onSelectDay : null;
    var rootEl = el("div", "ix-heat");
    var top = el("div", "ix-heat-top");
    var yLabels = el("div", "ix-heat-ylabels");
    var plot = el("div", "ix-heat-plot");
    var months = el("div", "ix-heat-months");
    var grid = el("div", "ix-heat-grid");
    var foot = el("div", "ix-heat-foot");
    var caption = el("span", "ix-heat-caption");
    caption.textContent = days.some(function (day) { return day.count > 0; }) ? "点选查看当天互动" : "暂无互动足迹";
    var note = el("p", "ix-heat-note");
    note.setAttribute("aria-live", "polite");
    var legend = el("div", "ix-legend");
    var tip = el("div", "ix-tip");
    tip.hidden = true;
    var picked = selectedDates.get(container) || "";

    for (var row = 0; row < 7; row++) {
      var label = el("span");
      var sample = days[row];
      if (sample) {
        var weekday = weekdayIndex(sample);
        if (weekday === 0 || weekday === 2 || weekday === 4 || weekday === 6) label.textContent = WEEK[weekday];
      } else if (row === 0 || row === 2 || row === 4 || row === 6) {
        label.textContent = WEEK[row === 6 ? 6 : row];
      }
      yLabels.appendChild(label);
    }

    var lastMonth = -1;
    days.forEach(function (day, index) {
      if (index % 7 === 0) {
        var date = parseDate(day.date);
        var month = date ? date.getMonth() : -1;
        var mark = el("span");
        if (month !== -1 && month !== lastMonth) {
          mark.textContent = (month + 1) + "月";
          lastMonth = month;
        }
        months.appendChild(mark);
      }
      var level = levelOf(day);
      var cell = el("button", "ix-cell");
      cell.type = "button";
      cell.style.background = LEVELS[level];
      var stats = dayStats(day);
      cell.setAttribute("aria-label", dayTitle(day) + "，" + stats.join("，"));
      if (day.is_demo) cell.classList.add("is-demo");
      if (day.is_today || isToday(day)) cell.classList.add("is-today");
      if (day.date && day.date === picked) cell.classList.add("is-picked");
      cell.addEventListener("mouseenter", function (event) {
        fillTip(tip, dayTitle(day), stats);
        placeTip(tip, rootEl, event.clientX, event.clientY);
      });
      cell.addEventListener("mousemove", function (event) {
        placeTip(tip, rootEl, event.clientX, event.clientY);
      });
      cell.addEventListener("mouseleave", function () { hideTip(tip); });
      cell.addEventListener("focus", function () {
        var rect = cell.getBoundingClientRect();
        fillTip(tip, dayTitle(day), stats);
        placeTip(tip, rootEl, rect.left + rect.width / 2, rect.top);
      });
      cell.addEventListener("blur", function () { hideTip(tip); });
      cell.addEventListener("click", function () {
        picked = day.date || "";
        selectedDates.set(container, picked);
        Array.prototype.forEach.call(grid.children, function (item) { item.classList.remove("is-picked"); });
        cell.classList.add("is-picked");
        writeNote(day);
        if (onSelectDay) onSelectDay(day);
      });
      grid.appendChild(cell);
    });

    function writeNote(day) {
      while (note.firstChild) note.removeChild(note.firstChild);
      note.hidden = !day;
      if (!day) return;
      note.classList.add("is-live");
      var strong = el("strong");
      strong.textContent = dayTitle(day);
      note.appendChild(strong);
      note.appendChild(root.document.createTextNode(" · " + dayStory(day)));
    }

    var legendLabel = el("span");
    legendLabel.textContent = "少";
    legend.appendChild(legendLabel);
    LEVELS.forEach(function (color) {
      var swatch = el("i");
      swatch.style.background = color;
      legend.appendChild(swatch);
    });
    var legendMore = el("span");
    legendMore.textContent = "多";
    legend.appendChild(legendMore);

    var restored = days.find(function (day) { return day && day.date === picked; });
    writeNote(restored || null);
    plot.appendChild(months);
    plot.appendChild(grid);
    top.appendChild(yLabels);
    top.appendChild(plot);
    foot.appendChild(caption);
    foot.appendChild(legend);
    rootEl.appendChild(top);
    rootEl.appendChild(foot);
    rootEl.appendChild(note);
    rootEl.appendChild(tip);
    replaceAll(container, rootEl);
  }

  function svg(name, attrs, text) {
    var node = root.document.createElementNS(SVG_NS, name);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        if (attrs[key] != null) node.setAttribute(key, attrs[key]);
      });
    }
    if (text != null) node.textContent = text;
    return node;
  }

  function polar(index, value, radius, cx, cy) {
    var angle = -Math.PI / 2 + index * (Math.PI / 3);
    var span = radius * clamp(Number(value) || 0, 0, 100) / 100;
    return [cx + Math.cos(angle) * span, cy + Math.sin(angle) * span];
  }

  function pointsAttr(values, radius, cx, cy) {
    return values.map(function (value, index) {
      var point = polar(index, value, radius, cx, cy);
      return point[0].toFixed(2) + "," + point[1].toFixed(2);
    }).join(" ");
  }

  function renderRadar6(svgEl, radar6) {
    if (!svgEl) throw new TypeError("renderRadar6 需要一个 SVG 元素");
    var data = radar6 || {};
    var axes = [];
    var current = [];
    var previous = [];
    for (var i = 0; i < 6; i++) {
      axes.push(data.axes && data.axes[i] != null ? String(data.axes[i]) : "");
      current.push(clamp(Number(data.current && data.current[i]) || 0, 0, 100));
      previous.push(clamp(Number(data.previous && data.previous[i]) || 0, 0, 100));
    }
    var uid = "ix-radar-" + (++radarSeq);
    var cx = 220;
    var cy = 168;
    var radius = 104;
    while (svgEl.firstChild) svgEl.removeChild(svgEl.firstChild);
    svgEl.setAttribute("viewBox", "0 0 440 390");
    if (!svgEl.getAttribute("role")) svgEl.setAttribute("role", "img");
    svgEl.setAttribute("aria-label", data.summary ? String(data.summary) : "六维成长对比");

    var defs = svg("defs");
    var gradient = svg("radialGradient", { id: uid + "-fill", cx: "50%", cy: "46%", r: "68%" });
    gradient.appendChild(svg("stop", { offset: "0%", "stop-color": "#b7f3e8", "stop-opacity": "0.78" }));
    gradient.appendChild(svg("stop", { offset: "100%", "stop-color": "#147867", "stop-opacity": "0.3" }));
    var filter = svg("filter", { id: uid + "-glow", x: "-50%", y: "-50%", width: "200%", height: "200%" });
    filter.appendChild(svg("feGaussianBlur", { stdDeviation: "2.2", result: "blur" }));
    var merge = svg("feMerge");
    merge.appendChild(svg("feMergeNode", { "in": "blur" }));
    merge.appendChild(svg("feMergeNode", { "in": "SourceGraphic" }));
    filter.appendChild(merge);
    defs.appendChild(gradient);
    defs.appendChild(filter);
    svgEl.appendChild(defs);

    [100, 66, 33].forEach(function (scale) {
      var ring = [scale, scale, scale, scale, scale, scale];
      svgEl.appendChild(svg("polygon", {
        points: pointsAttr(ring, radius, cx, cy),
        fill: scale === 100 ? "rgba(21,94,82,0.035)" : "none",
        stroke: "rgba(21,94,82,0.22)",
        "stroke-width": scale === 100 ? "1.25" : "1"
      }));
    });

    for (var axis = 0; axis < 6; axis++) {
      var end = polar(axis, 100, radius, cx, cy);
      svgEl.appendChild(svg("line", {
        x1: cx, y1: cy, x2: end[0].toFixed(2), y2: end[1].toFixed(2),
        stroke: "rgba(21,94,82,0.16)", "stroke-width": "1"
      }));
      if (axis === 0) {
        [33, 66, 100].forEach(function (tick) {
          var tickPoint = polar(0, tick, radius, cx, cy);
          svgEl.appendChild(svg("text", {
            x: (tickPoint[0] + 8).toFixed(2),
            y: (tickPoint[1] + 3).toFixed(2),
            fill: "#8aa099",
            "font-size": "9",
            "font-family": "PingFang SC, Hiragino Sans GB, Microsoft YaHei, sans-serif"
          }, String(tick)));
        });
      }
      var namePoint = polar(axis, 100, radius + 36, cx, cy);
      var cos = Math.cos(-Math.PI / 2 + axis * (Math.PI / 3));
      var anchor = cos > 0.35 ? "start" : cos < -0.35 ? "end" : "middle";
      svgEl.appendChild(svg("text", {
        x: namePoint[0].toFixed(2),
        y: namePoint[1].toFixed(2),
        fill: "#1d322c",
        "font-size": "12",
        "font-weight": "650",
        "text-anchor": anchor,
        "dominant-baseline": "middle",
        "font-family": "PingFang SC, Hiragino Sans GB, Microsoft YaHei, sans-serif"
      }, axes[axis]));
    }

    svgEl.appendChild(svg("polygon", {
      points: pointsAttr(previous, radius, cx, cy),
      fill: "rgba(194,136,42,0.06)",
      stroke: "#c2882a",
      "stroke-width": "1.5",
      "stroke-dasharray": "5 4",
      "stroke-linejoin": "round"
    }));
    svgEl.appendChild(svg("polygon", {
      points: pointsAttr(current, radius, cx, cy),
      fill: "url(#" + uid + "-fill)",
      stroke: "#0f766e",
      "stroke-width": "2",
      "stroke-linejoin": "round"
    }));

    current.forEach(function (value, index) {
      var point = polar(index, value, radius, cx, cy);
      svgEl.appendChild(svg("circle", {
        cx: point[0].toFixed(2),
        cy: point[1].toFixed(2),
        r: "4.2",
        fill: "#fffdf8",
        stroke: "#0f766e",
        "stroke-width": "1.6",
        filter: "url(#" + uid + "-glow)"
      }));
      if (value < 1) return;
      var angle = -Math.PI / 2 + index * (Math.PI / 3);
      svgEl.appendChild(svg("text", {
        x: (point[0] + Math.cos(angle) * 15).toFixed(2),
        y: (point[1] + Math.sin(angle) * 15).toFixed(2),
        fill: "#155e52",
        "font-size": "11",
        "font-weight": "700",
        "text-anchor": "middle",
        "dominant-baseline": "middle",
        "font-family": "PingFang SC, Hiragino Sans GB, Microsoft YaHei, sans-serif"
      }, String(Math.round(value))));
    });

    svgEl.appendChild(svg("line", {
      x1: "138", y1: "338", x2: "162", y2: "338",
      stroke: "#0f766e", "stroke-width": "2.4", "stroke-linecap": "round"
    }));
    svgEl.appendChild(svg("text", {
      x: "168", y: "342", fill: "#1d322c", "font-size": "11",
      "font-family": "PingFang SC, Hiragino Sans GB, Microsoft YaHei, sans-serif"
    }, "本周"));
    svgEl.appendChild(svg("line", {
      x1: "214", y1: "338", x2: "238", y2: "338",
      stroke: "#c2882a", "stroke-width": "1.7", "stroke-dasharray": "4 3", "stroke-linecap": "round"
    }));
    svgEl.appendChild(svg("text", {
      x: "244", y: "342", fill: "#8a6424", "font-size": "11",
      "font-family": "PingFang SC, Hiragino Sans GB, Microsoft YaHei, sans-serif"
    }, "上周"));
    if (data.summary) {
      svgEl.appendChild(svg("text", {
        x: "220", y: "370", fill: "#5d6e68", "font-size": "12", "text-anchor": "middle",
        "font-family": "PingFang SC, Hiragino Sans GB, Microsoft YaHei, sans-serif"
      }, String(data.summary)));
    }
  }

  function formatRanges(hours) {
    if (!hours.length) return "";
    var sorted = hours.slice().sort(function (a, b) { return a - b; });
    var ranges = [];
    var start = sorted[0];
    var prev = sorted[0];
    for (var i = 1; i <= sorted.length; i++) {
      var hour = sorted[i];
      if (hour === prev + 1) {
        prev = hour;
        continue;
      }
      ranges.push(start === prev ? start + ":00" : start + ":00–" + prev + ":00");
      start = prev = hour;
    }
    return ranges.join("、");
  }

  function renderHourlyFocus(container, hourlyArray) {
    if (!container) throw new TypeError("renderHourlyFocus 需要一个容器元素");
    ensureStyle();
    var rows = Array.isArray(hourlyArray) ? hourlyArray : [];
    var rootEl = el("div", "ix-hours");
    if (!rows.length) {
      var empty = el("p", "ix-empty");
      empty.textContent = "8:00–22:00 还没有留下专注记录";
      rootEl.appendChild(empty);
      replaceAll(container, rootEl);
      return;
    }

    var minutes = rows.map(function (row) { return Math.max(0, Number(row && row.minutes) || 0); });
    var counts = rows.map(function (row) { return Math.max(0, Number(row && row.count) || 0); });
    var minutePeak = Math.max.apply(null, minutes.concat(0));
    var useCount = minutePeak === 0 && counts.some(function (count) { return count > 0; });
    var values = useCount ? counts : minutes;
    var peak = Math.max.apply(null, values.concat(0));
    var mean = values.reduce(function (sum, value) { return sum + value; }, 0) / values.length;
    var golden = {};
    if (peak > 0 && peak > mean) {
      values.forEach(function (value, index) {
        if (value >= peak * 0.8) golden[index] = true;
      });
    }
    var goldenHours = rows.filter(function (row, index) { return golden[index]; }).map(function (row) {
      return Number(row.hour);
    }).filter(function (hour) { return Number.isFinite(hour); });

    var head = el("div", "ix-hours-head");
    var range = el("span", "ix-hours-range");
    var firstHour = Number(rows[0].hour);
    var lastHour = Number(rows[rows.length - 1].hour);
    range.textContent = (Number.isFinite(firstHour) ? firstHour : 8) + ":00–" + (Number.isFinite(lastHour) ? lastHour : 22) + ":00";
    if (peak > 0) range.textContent += useCount ? " · 峰值 " + peak + " 次" : " · 峰值 " + peak + " 分钟";
    head.appendChild(range);
    var peakText = el("span", "ix-hours-peak");
    peakText.textContent = goldenHours.length ? "黄金专注 " + formatRanges(goldenHours) : "";
    head.appendChild(peakText);

    var bars = el("div", "ix-hours-bars");
    var tip = el("div", "ix-tip");
    tip.hidden = true;
    rows.forEach(function (row, index) {
      var hour = Number(row && row.hour);
      var button = el("button", "ix-col" + (golden[index] ? " is-gold" : ""));
      button.type = "button";
      var track = el("span", "ix-col-track");
      var fill = el("span", "ix-col-fill");
      var ratio = peak > 0 ? values[index] / peak : 0;
      fill.style.height = (ratio > 0 ? Math.max(8, ratio * 100) : 0) + "%";
      track.appendChild(fill);
      var label = el("span", "ix-col-label");
      label.textContent = Number.isFinite(hour) ? String(hour) : "";
      button.appendChild(track);
      button.appendChild(label);
      button.setAttribute("aria-label", (Number.isFinite(hour) ? hour + ":00" : "该小时") + "，互动 " + counts[index] + " 次，专注 " + minutes[index] + " 分钟");
      var show = function (clientX, clientY) {
        var lines = [
          "互动 " + counts[index] + " 次",
          "专注 " + minutes[index] + " 分钟"
        ];
        if (golden[index]) lines.push("黄金专注时段");
        fillTip(tip, (Number.isFinite(hour) ? hour + ":00" : "该小时"), lines);
        placeTip(tip, rootEl, clientX, clientY);
      };
      button.addEventListener("mouseenter", function (event) { show(event.clientX, event.clientY); });
      button.addEventListener("mousemove", function (event) { placeTip(tip, rootEl, event.clientX, event.clientY); });
      button.addEventListener("mouseleave", function () { hideTip(tip); });
      button.addEventListener("focus", function () {
        var rect = button.getBoundingClientRect();
        show(rect.left + rect.width / 2, rect.top);
      });
      button.addEventListener("blur", function () { hideTip(tip); });
      bars.appendChild(button);
    });

    var key = el("div", "ix-hours-key");
    var tealKey = el("span");
    var tealSwatch = el("i", "ix-swatch teal");
    tealKey.appendChild(tealSwatch);
    tealKey.appendChild(root.document.createTextNode(useCount ? "互动次数" : "专注分钟"));
    var goldKey = el("span");
    var goldSwatch = el("i", "ix-swatch gold");
    goldKey.appendChild(goldSwatch);
    goldKey.appendChild(root.document.createTextNode("黄金专注"));
    key.appendChild(tealKey);
    key.appendChild(goldKey);

    rootEl.appendChild(head);
    rootEl.appendChild(bars);
    rootEl.appendChild(key);
    rootEl.appendChild(tip);
    replaceAll(container, rootEl);
  }

  root.InsightsCharts = {
    renderHeatmap: renderHeatmap,
    renderRadar6: renderRadar6,
    renderHourlyFocus: renderHourlyFocus
  };
})(typeof window !== "undefined" ? window : globalThis);
