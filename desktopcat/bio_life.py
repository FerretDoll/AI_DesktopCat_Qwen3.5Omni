"""DesktopCat's battery, daily rhythm and location-aware care prompts."""

import asyncio
from datetime import datetime
import inspect
import math
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlencode

import aiohttp


WUHAN = (30.5928, 114.3055)
LIVE_WEATHER_MAX_AGE_S = 15 * 60
CONDITIONS = {
    0: "晴", 1: "大部晴朗", 2: "多云", 3: "阴", 45: "雾", 48: "冻雾",
    51: "小毛毛雨", 53: "毛毛雨", 55: "浓毛毛雨", 56: "小冻雨", 57: "冻雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "小冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒", 80: "小阵雨",
    81: "阵雨", 82: "强阵雨", 85: "阵雪", 86: "强阵雪",
    95: "雷雨", 96: "雷雨伴冰雹", 99: "强雷雨伴冰雹",
}
HUNGER_LABELS = {"full": "饱足", "normal": "正常", "hungry": "饥饿", "starving": "非常饥饿"}
WEATHER_GUIDANCE = (
    "闲聊和问候里提到当前天气时，必须符合机体状态中对应地点的实况。"
    "阴天不要说阳光明媚或阳光暖和，也不要把明天的预报或旧对话当成当前实况。"
    "不知道用户所在地区时，不要把默认城市的天气说成用户窗外的天气。"
    "用户明确描述窗外天气时，可以按用户的观察回应。演示天气仅用于模拟场景。"
    "天气未知时用不涉及天气的问候；如果用户问天气，就说明暂时没有实况或对应日期的预报。"
)


def read_system_battery() -> tuple[int, bool] | None:
    """Read the host battery percentage and active charging state, if available."""
    try:
        if sys.platform == "darwin":
            result = subprocess.run(["pmset", "-g", "batt"], capture_output=True,
                                    text=True, timeout=1, check=True)
            match = re.search(r"(\d+)%\s*;\s*([^;\n]+)", result.stdout)
            if match and 0 <= int(match[1]) <= 100:
                return int(match[1]), match[2].strip().lower() in {"charging", "finishing charge"}
        elif sys.platform.startswith("linux"):
            for supply in sorted(Path("/sys/class/power_supply").glob("*")):
                try:
                    if (supply / "type").read_text().strip() == "Battery":
                        level = int((supply / "capacity").read_text())
                        charging = (supply / "status").read_text().strip() == "Charging"
                        if 0 <= level <= 100:
                            return level, charging
                except (OSError, ValueError):
                    continue
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def _local_time(now):
    if isinstance(now, datetime):
        return now
    return datetime.now().astimezone() if now is None else datetime.fromtimestamp(now).astimezone()


def _rhythm(hour):
    if 6 <= hour < 12:
        return "morning", "早晨，醒来活动"
    if 12 <= hour < 18:
        return "afternoon", "午后，学习玩耍"
    if 18 <= hour < 22:
        return "evening", "傍晚，放松休息"
    return "night", "夜间，准备安睡"


def _weather(city, lat, lon, temp, feels, humidity, condition, code, source, now=None, forecast=None):
    if temp <= 8:
        advice = "出门记得穿厚外套。"
    elif temp >= 30:
        advice = "记得多喝水，注意防暑。"
    elif "雨" in condition or "雪" in condition:
        advice = "出门记得带伞。"
    else:
        advice = "气温温和，可以适当活动。"
    return dict(city=city, latitude=lat, longitude=lon, temp_c=temp, apparent_c=feels,
                humidity=humidity, condition=condition, weather_code=code, advice=advice,
                forecast=list(forecast or []),
                source=source, updated_at=_local_time(now).isoformat(timespec="seconds"))


def _parse_forecast(daily):
    if not isinstance(daily, dict):
        return []
    dates = daily.get("time") or []
    codes = daily.get("weather_code") or []
    tmax = daily.get("temperature_2m_max") or []
    tmin = daily.get("temperature_2m_min") or []
    labels = ("今天", "明天", "后天")
    items = []
    for idx in range(min(len(dates), len(codes), len(tmax), len(tmin), 3)):
        try:
            hi, lo, code = float(tmax[idx]), float(tmin[idx]), int(codes[idx])
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(hi) and math.isfinite(lo)):
            continue
        items.append(dict(
            day=labels[idx],
            date=str(dates[idx]),
            condition=CONDITIONS.get(code, "未知"),
            weather_code=code,
            temp_min=round(lo, 1),
            temp_max=round(hi, 1),
        ))
    return items


async def _open_meteo(url):
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as response:
            response.raise_for_status()
            return await response.json()


class BioLifeEngine:
    """Use fetcher(url) to supply Open-Meteo JSON. Optional now is local datetime or Unix time."""

    read_system_battery = staticmethod(read_system_battery)

    def __init__(self, *, fetcher=None, cooldown_s=30.0):
        self.battery = 82
        self.charging = False
        self.affection = 50
        self.cooldown_s = cooldown_s
        self._was_hungry = False
        self._fed_pending = False
        self._last_event = None
        self._fetcher = fetcher or _open_meteo
        self._weather_cache = {}
        self._weather_request = 0
        self.weather = _weather("武汉", *WUHAN, 22.0, 22.0, 50, "多云", 2, "offline_default")

    @property
    def vitality(self):
        return self.battery

    @property
    def hunger_level(self):
        if self.battery <= 15:
            return "starving"
        if self.battery <= 25:
            return "hungry"
        return "full" if self.battery >= 80 else "normal"

    def set_battery(self, level: int, *, charging: bool = False, now=None) -> dict:
        self.battery = min(100, max(0, int(level)))
        self.charging = bool(charging)
        if self.battery <= 25:
            self._was_hungry = True
            self._fed_pending = False
        elif self._was_hungry and self.battery >= 60:
            self._fed_pending = True
            self._was_hungry = False
        return self.snapshot(now=now)

    def feed(self, amount: int = 25, now=None) -> dict:
        amount = max(0, int(amount))
        if amount:
            self.set_battery(self.battery + amount, charging=self.charging, now=now)
            self.affection = min(100, self.affection + 5)
            self._fed_pending = True
            if self.battery > 25:
                self._was_hungry = False
        return self.snapshot(now=now)

    async def fetch_weather(self, *, lat=None, lon=None, city=None, force=False) -> dict:
        lat = WUHAN[0] if lat is None else float(lat)
        lon = WUHAN[1] if lon is None else float(lon)
        city = city or ("武汉" if (lat, lon) == WUHAN else f"{lat:g}°, {lon:g}°")
        key = (lat, lon, city)
        self._weather_request += 1
        request = self._weather_request
        cached = self._weather_cache.get(key)
        if cached and not force and time.monotonic() - cached[0] < 600:
            self.weather = cached[1].copy()
            return self.weather.copy()

        query = urlencode(dict(latitude=lat, longitude=lon, timezone="auto",
                               current="temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
                               daily="weather_code,temperature_2m_max,temperature_2m_min",
                               forecast_days=3))
        try:
            async with asyncio.timeout(3):
                payload = self._fetcher("https://api.open-meteo.com/v1/forecast?" + query)
                if inspect.isawaitable(payload):
                    payload = await payload
            current = payload["current"]
            temp = float(current["temperature_2m"])
            feels = float(current["apparent_temperature"])
            humidity = float(current["relative_humidity_2m"])
            if not all(map(math.isfinite, (temp, feels))) or not 0 <= humidity <= 100:
                raise ValueError("Invalid weather reading")
            code = int(current["weather_code"])
            forecast = _parse_forecast(payload.get("daily"))
            weather = _weather(city, lat, lon, temp, feels, humidity, CONDITIONS.get(code, "未知"),
                               code, "open_meteo", forecast=forecast)
            previous = self._weather_cache.get(key)
            if previous is None or request > previous[2]:
                self._weather_cache[key] = time.monotonic(), weather, request
        except Exception:
            # Provider, transport and JSON failures all leave the last observation intact.
            latest = self._weather_cache.get(key)
            weather = latest[1] if latest else _weather(city, lat, lon, 22.0, 22.0, 50,
                                                        "多云", 2, "offline_default")
        if request == self._weather_request:
            self.weather = weather.copy()
        return weather.copy()

    def simulate_weather(self, *, temp_c: float, condition: str = "晴", city: str = "武汉",
                         now=None) -> dict:
        temp = float(temp_c)
        if not math.isfinite(temp):
            raise ValueError("Temperature must be finite")
        coords = (None, None)
        if city == "武汉":
            coords = WUHAN
        elif city == self.weather["city"]:
            coords = self.weather["latitude"], self.weather["longitude"]
        code = next((k for k, label in CONDITIONS.items() if label == condition), None)
        self._weather_request += 1
        self.weather = _weather(city, *coords, temp, temp, None, condition, code, "simulated", now)
        return self.weather.copy()

    def evaluate_proactive(self, *, now=None) -> dict | None:
        local = _local_time(now)
        stamp = local.timestamp()
        if self._last_event is not None and 0 <= stamp - self._last_event < self.cooldown_s:
            return None

        city, temp, condition = (self.weather[k] for k in ("city", "temp_c", "condition"))
        angles = None
        emotion = "posture_alert"
        if self.battery <= 25 and not self.charging:
            kind, emotion, face, action = "hungry", "idle_decay", 6 if self.battery <= 15 else 8, 2
            angles = [62, 62, 90, 76]
            prompt = f"呜呜，我肚子咕咕叫啦，电量只剩 {self.battery}% 了，快给我充点电喂饱我吧！"
        elif self._fed_pending:
            kind, emotion, face, action = "fed_happy", "praise_correct", 5, 1
            angles = [118, 118, 90, 93]
            prompt = "哇，吃饱喝足充满能量啦，双耳满血复活，又能陪你一起玩咯！"
            self._fed_pending = False
        elif temp <= 8:
            kind, face, action = "weather_cold", 2, 14
            prompt = f"外面{city}只有 {temp:.0f} 度好冷呀，小主人出门一定要多穿件厚外套，别着凉啦！"
        elif temp >= 30:
            kind, face, action = "weather_hot", 8, 17
            prompt = f"今天{city}足足 {temp:.0f} 度好热呀，记得多喝温水注意防暑降温哦！"
        elif "雨" in condition or "雪" in condition:
            kind, face, action = "weather_rain", 2, 19
            prompt = f"外面{city}正在下{condition}呢，出门记得带上雨伞哦！"
        elif (local.hour, local.minute) >= (22, 30) or local.hour < 6:
            kind, face, action = "late_night", 2, 2
            prompt = "夜深啦，小主人让眼睛休息一下，早点睡吧，晚安！"
        else:
            return None
        event = dict(triggered=True, kind=kind, prompt=prompt, emotion_event=emotion,
                     face_id=face, action_id=action)
        if angles:
            event["angles"] = angles
        self._last_event = stamp
        return event

    def snapshot(self, *, now=None) -> dict:
        local = _local_time(now)
        phase, label = _rhythm(local.hour)
        weather = self.weather.copy()
        power = "充电中" if self.charging else "未充电"
        origin = {"simulated": "演示", "offline_default": "离线默认", "open_meteo": "实况"}
        age = local.timestamp() - datetime.fromisoformat(weather["updated_at"]).timestamp()
        source = weather["source"]
        weather_brief = f"{weather['city']}天气"
        live = source == "open_meteo" and 0 <= age < LIVE_WEATHER_MAX_AGE_S and weather["condition"] != "未知"
        if live or source == "simulated":
            weather_brief += f"（{origin[source]}）{weather['condition']}，{weather['temp_c']:g}°C。{weather['advice']}"
            forecast_parts = [
                f"{item['day']}{item['condition']}，{item['temp_min']:g}~{item['temp_max']:g}°C"
                for item in weather["forecast"] if item["day"] != "今天" and item["condition"] != "未知"
            ]
            if forecast_parts:
                weather_brief += "未来预报：" + "；".join(forecast_parts) + "。"
        else:
            if source == "offline_default":
                weather_brief += f"（{origin[source]}）"
            weather_brief += "暂无可用实况。"
        summary = (f"{label}。电量 {self.battery}%（{power}），饱食状态{HUNGER_LABELS[self.hunger_level]}，"
                   f"精力 {self.vitality}，亲密度 {self.affection}。{weather_brief}")
        return dict(battery=self.battery, charging=self.charging, hunger_level=self.hunger_level,
                    vitality=self.vitality, affection=self.affection, circadian=phase,
                    circadian_label=label, weather=weather, context_summary=summary)
