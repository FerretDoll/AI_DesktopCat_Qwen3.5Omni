"""Embodied-MCP (Model Context Protocol) JSON-RPC 2.0 tool bus with safety guards."""

import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone

from . import safety
from .companion_profile import PROFILE_OPTIONS, _audit, _checked_text

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "zhitu-embodied-mcp", "version": "1.0.0"}

SERVO_LIMITS = {
    0: (50, 130, "左耳"),
    1: (50, 130, "右耳"),
    2: (50, 130, "转头"),
    3: (70, 96, "点头"),
}

_PROFILE_PROPERTIES = {
    field: {"type": "integer", "minimum": PROFILE_OPTIONS[field]["min"],
            "maximum": PROFILE_OPTIONS[field]["max"]}
    for field in ("volume", "max_reply_chars")
}
_PROFILE_PROPERTIES.update({
    "sound_enabled": {"type": "boolean"},
    "owner_only_voice": {"type": "boolean"},
    "persona_id": {"type": "integer", "minimum": 0, "maximum": 3},
    "interests": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 16},
                  "maxItems": 8},
    "custom_persona_note": {"type": "string", "maxLength": 80},
    "owner_name": {"type": "string", "maxLength": 24},
    **{field: {"type": "string", "enum": [option["id"] for option in PROFILE_OPTIONS[options]]}
       for field, options in (("age_group", "age_groups"), ("speaking_style", "speaking_styles"),
                              ("reply_length", "reply_lengths"))},
})

TOOL_SCHEMAS = [
    {
        "name": "bio.feed",
        "description": "给伙伴喂一份食物，更新饱食状态。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "robot.move_joint",
        "description": "控制四路 PWM 关节到目标角度，内置硬件安全限位拦截（CH0-2: 50-130°, CH3: 70-96°）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {"type": "integer", "minimum": 0, "maximum": 3, "description": "通道号 0左耳 1右耳 2转头 3点头"},
                "angle": {"type": "integer", "description": "目标逻辑角度（度）"},
            },
            "required": ["channel", "angle"],
        },
    },
    {
        "name": "robot.play_expression",
        "description": "触发机器人屏幕表情与内置拟人动作配方。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "expression": {"type": "string", "description": "表情名称，如 happy/excited/listening/surprise/thinking/sleepy"},
                "action_id": {"type": "integer", "minimum": 1, "maximum": 20, "description": "可选内置动作编号"},
            },
            "required": ["expression"],
        },
    },
    {
        "name": "robot.switch_persona",
        "description": "执行“一芯百壳”荆楚文创人格热切换（0萌猫/1黄鹤/2江豚/3编钟）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "persona": {"type": ["integer", "string"], "description": "文创人格编号或标识，如 1 或 crane"},
            },
            "required": ["persona"],
        },
    },
    {
        "name": "emotion.apply_impulse",
        "description": "向 PAD 三维动态情感引擎注入事件激励并刷新情绪状态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "event": {"type": "string", "description": "事件名，如 hand_wave/face_reunion/persona_switch/posture_alert/privacy_guard"},
                "note": {"type": "string", "description": "可选中文说明"},
            },
            "required": ["event"],
        },
    },
    {
        "name": "memory.remember",
        "description": "写入三层本地优先记忆系统（自动经儿童隐私安全守卫审查，拒绝落盘敏感原话）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_id": {"type": "string", "description": "匿名用户标识"},
                "summary": {"type": "string", "description": "互动事件摘要（写 Episodic 层）"},
                "category": {"type": "string", "description": "事件分类，如 interaction/persona/posture/learning"},
                "key": {"type": "string", "description": "核心属性键（与 value 同传时写 Core 层）"},
                "value": {"type": "string", "description": "核心属性值"},
                "importance": {"type": "number", "minimum": 0, "maximum": 1},
            },
            "required": ["user_id"],
        },
    },
    {
        "name": "memory.recall",
        "description": "按用户与查询词从三层本地记忆中加权检索相关上下文。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_id": {"type": "string"},
                "query": {"type": "string", "default": ""},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
            "required": ["user_id"],
        },
    },
    {
        "name": "safety.audit_input",
        "description": "执行三时点儿童隐私与危险话题安全审查，拦截敏感信息。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "待审查文本"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "settings.update_profile",
        "description": "部分更新伙伴设置，只传入要修改的字段。",
        "inputSchema": {"type": "object", "properties": _PROFILE_PROPERTIES,
                        "additionalProperties": False, "minProperties": 1},
    },
    {
        "name": "classroom.get_telemetry",
        "description": "读取当前设备状态、PAD 情绪、人格、护眼与记忆综合遥测。",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]

_TOOL_MAP = {item["name"]: item for item in TOOL_SCHEMAS}


class GuardBlockedError(ValueError):
    """Raised when a physical or privacy safety guard rejects a tool call."""


def _iso_now():
    return datetime.now(timezone.utc).astimezone().strftime("%H:%M:%S.%f")[:-3]


def _int_param(arguments, name):
    value = arguments.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise GuardBlockedError(f"参数 {name} 必须为整数")
    return value


def _profile_patch(arguments):
    if not arguments or arguments.keys() - _PROFILE_PROPERTIES.keys():
        raise GuardBlockedError("设置更新不能为空或包含不支持的字段")
    patch = dict(arguments)
    try:
        for field, value in patch.items():
            schema = _PROFILE_PROPERTIES[field]
            kind = schema["type"]
            if kind == "integer":
                if type(value) is not int or not schema["minimum"] <= value <= schema["maximum"]:
                    raise ValueError(f"{field} 必须是 {schema['minimum']} 到 {schema['maximum']} 的整数")
            elif kind == "boolean":
                if type(value) is not bool:
                    raise ValueError(f"{field} 必须是布尔值")
            elif kind == "array":
                if not isinstance(value, list) or len(value) > schema["maxItems"]:
                    raise ValueError(f"{field} 必须是最多 {schema['maxItems']} 项的数组")
                items = [_checked_text(item, field, schema["items"]["maxLength"]) for item in value]
                if not all(items):
                    raise ValueError("兴趣不能为空")
                for item in items:
                    _audit(item, field, None)
                patch[field] = items
            elif "enum" in schema:
                if value not in schema["enum"]:
                    raise ValueError(f"无效的 {field}")
            else:
                patch[field] = value = _checked_text(value, field, schema["maxLength"])
                _audit(value, field, None)
    except ValueError as exc:
        raise GuardBlockedError(str(exc)) from exc
    return patch


class EmbodiedMCPHub:
    """In-process MCP JSON-RPC 2.0 server & trace auditor for embodied desktop robot tools."""

    def __init__(
        self,
        *,
        memory_store=None,
        on_move_joint=None,
        on_expression=None,
        on_switch_persona=None,
        on_emotion_impulse=None,
        on_get_telemetry=None,
        on_feed=None,
        on_update_profile=None,
        max_traces=50,
    ):
        self.memory_store = memory_store
        self.on_move_joint = on_move_joint
        self.on_expression = on_expression
        self.on_switch_persona = on_switch_persona
        self.on_emotion_impulse = on_emotion_impulse
        self.on_get_telemetry = on_get_telemetry
        self.on_feed = on_feed
        self.on_update_profile = on_update_profile
        self._lock = threading.RLock()
        self._traces = deque(maxlen=max_traces)

    def list_tools(self) -> list[dict]:
        return [dict(item) for item in TOOL_SCHEMAS]

    def traces(self, limit=30) -> list[dict]:
        with self._lock:
            items = list(self._traces)
        items.reverse()
        return items[: max(0, int(limit))]

    def clear_traces(self):
        with self._lock:
            self._traces.clear()

    def _record_trace(self, *, source, tool, arguments, guard_check, ok, latency_ms, summary):
        entry = {
            "call_id": uuid.uuid4().hex[:8],
            "timestamp": _iso_now(),
            "source": source,
            "tool": tool,
            # Settings may contain names or rejected private text. Audit fields, never values.
            "arguments": ({field: "[已隐藏]" for field in _PROFILE_PROPERTIES if field in arguments}
                          if tool == "settings.update_profile" and isinstance(arguments, dict)
                          else dict(arguments) if isinstance(arguments, dict) else {}),
            "guard_check": guard_check,
            "ok": bool(ok),
            "latency_ms": round(float(latency_ms), 2),
            "summary": summary,
        }
        with self._lock:
            self._traces.append(entry)
        return entry

    def _execute(self, name: str, arguments: dict) -> tuple[dict, str, str]:
        if name not in _TOOL_MAP:
            raise KeyError(f"未知 MCP 工具: {name}")
        if not isinstance(arguments, dict):
            raise GuardBlockedError("工具参数必须是 JSON 对象")

        if name == "robot.move_joint":
            ch = _int_param(arguments, "channel")
            angle = _int_param(arguments, "angle")
            if ch not in SERVO_LIMITS:
                raise GuardBlockedError(f"非法关节通道 CH{ch}，仅允许 CH0–CH3")
            low, high, label = SERVO_LIMITS[ch]
            if not (low <= angle <= high):
                raise GuardBlockedError(
                    f"安全限位拦截：CH{ch}({label}) 目标 {angle}° 超出允许范围 {low}°–{high}°，已拒绝执行防扫齿"
                )
            res = (
                self.on_move_joint(ch, angle)
                if self.on_move_joint
                else {"channel": ch, "label": label, "angle": angle, "confirmed": True}
            )
            return res, "PASS", f"CH{ch}({label}) → {angle}°"

        if name == "bio.feed":
            if self.on_feed is None:
                raise RuntimeError("生物状态未初始化")
            return self.on_feed(), "PASS", "给伙伴喂食"

        if name == "robot.play_expression":
            expr = str(arguments.get("expression", "")).strip()
            if not expr:
                raise GuardBlockedError("expression 不能为空")
            action_id = arguments.get("action_id")
            if action_id is not None:
                action_id = _int_param(arguments, "action_id")
            res = (
                self.on_expression(expr, action_id)
                if self.on_expression
                else {"expression": expr, "action_id": action_id, "applied": True}
            )
            return res, "PASS", f"表情={expr}" + (f" / 动作#{action_id}" if action_id else "")

        if name == "robot.switch_persona":
            if "persona" not in arguments:
                raise GuardBlockedError("缺少 persona 参数")
            persona_key = arguments["persona"]
            res = (
                self.on_switch_persona(persona_key)
                if self.on_switch_persona
                else {"persona": persona_key, "switched": True}
            )
            title = res.get("name", str(persona_key)) if isinstance(res, dict) else str(persona_key)
            return res, "PASS", f"文创换魂 → {title}"

        if name == "emotion.apply_impulse":
            event = str(arguments.get("event", "")).strip()
            if not event:
                raise GuardBlockedError("event 不能为空")
            note = str(arguments.get("note", ""))
            res = (
                self.on_emotion_impulse(event, note)
                if self.on_emotion_impulse
                else {"event": event, "note": note}
            )
            label = res.get("label", event) if isinstance(res, dict) else event
            return res, "PASS", f"PAD激励({event}) → {label}"

        if name == "memory.remember":
            if self.memory_store is None:
                raise RuntimeError("本地记忆库未初始化")
            user_id = str(arguments.get("user_id", "")).strip()
            if not user_id:
                raise GuardBlockedError("user_id 不能为空")
            if arguments.get("key") and arguments.get("value"):
                res = self.memory_store.set_core(user_id, str(arguments["key"]), str(arguments["value"]))
            elif arguments.get("summary"):
                res = self.memory_store.add_episode(
                    user_id,
                    str(arguments["summary"]),
                    category=str(arguments.get("category", "interaction")),
                    importance=float(arguments.get("importance", 0.6)),
                )
            else:
                raise GuardBlockedError("需提供 summary 或 key+value")
            if res.get("blocked"):
                return res, "BLOCKED", f"隐私护栏拦截记忆写入（{res.get('reason', 'privacy')}）"
            return res, "PASS", f"写入{res.get('tier', 'memory')}记忆({user_id})"

        if name == "memory.recall":
            if self.memory_store is None:
                raise RuntimeError("本地记忆库未初始化")
            user_id = str(arguments.get("user_id", "")).strip()
            query = str(arguments.get("query", ""))
            top_k = int(arguments.get("top_k", 5))
            items = self.memory_store.recall(user_id, query, top_k=top_k)
            return {"user_id": user_id, "query": query, "items": items}, "PASS", f"召回 {len(items)} 条记忆({user_id})"

        if name == "safety.audit_input":
            text = str(arguments.get("text", ""))
            risk = safety.safety_redirect(text)
            visitor_probe = not risk and arguments.get("trusted") is False and safety.private_inquiry(text)
            if visitor_probe:
                risk = "privacy"
            if risk:
                res = {
                    "allowed": False,
                    "risk": risk,
                    "reply": safety.VISITOR_PRIVACY_REPLY if visitor_probe else safety.LINES[risk],
                    "cloud_upload": False,
                    "memory_write": False,
                }
                return res, "BLOCKED", f"输入前安全拦截：{risk}（不上云、不入库）"
            res = {"allowed": True, "risk": None, "reply": "", "cloud_upload": True, "memory_write": True}
            return res, "PASS", "安全审查放行"

        if name == "settings.update_profile":
            patch = _profile_patch(arguments)
            summary = "更新伙伴设置：" + "、".join(sorted(patch))
            try:
                res = self.on_update_profile(patch) if self.on_update_profile is not None else patch
            except GuardBlockedError:
                raise
            except ValueError as exc:
                raise GuardBlockedError("伙伴设置更新被拒绝") from exc
            return res, "PASS", summary

        if name == "classroom.get_telemetry":
            res = self.on_get_telemetry() if self.on_get_telemetry else {"status": "ready"}
            return res, "PASS", "读取综合遥测"

        raise KeyError(f"未实现的工具: {name}")

    def call_tool(self, name: str, arguments: dict | None = None, *, source="system") -> dict:
        args = arguments or {}
        started = time.perf_counter()
        try:
            data, guard_check, summary = self._execute(name, args)
            latency_ms = (time.perf_counter() - started) * 1000.0
            ok = guard_check == "PASS"
            trace = self._record_trace(
                source=source,
                tool=name,
                arguments=args,
                guard_check=guard_check,
                ok=ok,
                latency_ms=latency_ms,
                summary=summary,
            )
            return {"ok": ok, "guard_check": guard_check, "data": data, "trace": trace}
        except GuardBlockedError as exc:
            latency_ms = (time.perf_counter() - started) * 1000.0
            trace = self._record_trace(
                source=source,
                tool=name,
                arguments=args,
                guard_check="BLOCKED",
                ok=False,
                latency_ms=latency_ms,
                summary=str(exc),
            )
            return {"ok": False, "guard_check": "BLOCKED", "error": str(exc), "code": -32602, "trace": trace}
        except KeyError as exc:
            latency_ms = (time.perf_counter() - started) * 1000.0
            trace = self._record_trace(
                source=source,
                tool=name,
                arguments=args,
                guard_check="BLOCKED",
                ok=False,
                latency_ms=latency_ms,
                summary=str(exc),
            )
            return {"ok": False, "guard_check": "BLOCKED", "error": str(exc), "code": -32601, "trace": trace}
        except Exception as exc:
            latency_ms = (time.perf_counter() - started) * 1000.0
            trace = self._record_trace(
                source=source,
                tool=name,
                arguments=args,
                guard_check="BLOCKED",
                ok=False,
                latency_ms=latency_ms,
                summary=str(exc),
            )
            return {"ok": False, "guard_check": "BLOCKED", "error": str(exc), "code": -32603, "trace": trace}

    def handle_rpc(self, payload: dict, *, source="mcp_client") -> dict:
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0" or "method" not in payload:
            return {
                "jsonrpc": "2.0",
                "id": payload.get("id") if isinstance(payload, dict) else None,
                "error": {"code": -32600, "message": "无效的 JSON-RPC 2.0 请求"},
            }
        req_id = payload.get("id")
        method = payload.get("method")
        params = payload.get("params") or {}

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "serverInfo": SERVER_INFO,
                    "capabilities": {"tools": {"listChanged": False}},
                },
            }

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": self.list_tools()},
            }

        if method == "tools/call":
            if not isinstance(params, dict) or not params.get("name"):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "tools/call 缺少 name 参数"},
                }
            name = str(params["name"])
            arguments = params.get("arguments") or {}
            outcome = self.call_tool(name, arguments, source=source)
            if "error" in outcome:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": outcome.get("code", -32602),
                        "message": outcome["error"],
                        "data": {"guard_check": outcome["guard_check"], "trace": outcome["trace"]},
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "json", "json": outcome["data"]}],
                    "structuredContent": outcome["data"],
                    "isError": not outcome["ok"],
                    "guard_check": outcome["guard_check"],
                    "trace": outcome["trace"],
                },
            }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"不支持的 MCP 方法: {method}"},
        }
