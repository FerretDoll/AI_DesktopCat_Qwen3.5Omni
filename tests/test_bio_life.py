import asyncio
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from desktopcat.bio_life import BioLifeEngine, read_system_battery


NOON = datetime(2026, 12, 1, 12)
WEATHER_KEYS = {"city", "latitude", "longitude", "temp_c", "apparent_c", "humidity",
                "condition", "weather_code", "advice", "forecast", "source", "updated_at"}


class BioLifeTests(unittest.TestCase):
    def test_hungry_ears_face_and_voice(self):
        for level, face, status in [(25, 8, "hungry"), (20, 8, "hungry"), (12, 6, "starving")]:
            with self.subTest(level=level):
                engine = BioLifeEngine()
                engine.simulate_weather(temp_c=3)
                self.assertEqual(engine.set_battery(level)["hunger_level"], status)
                self.assertEqual(engine.evaluate_proactive(now=NOON), {
                    "triggered": True, "kind": "hungry", "emotion_event": "idle_decay",
                    "face_id": face, "action_id": 2, "angles": [62, 62, 90, 76],
                    "prompt": f"呜呜，我肚子咕咕叫啦，电量只剩 {level}% 了，快给我充点电喂饱我吧！",
                })

    def test_global_cooldown_and_gradual_charge_recovery(self):
        engine = BioLifeEngine()
        engine.set_battery(12)
        self.assertEqual(engine.evaluate_proactive(now=NOON)["kind"], "hungry")
        self.assertIsNone(engine.evaluate_proactive(now=NOON + timedelta(seconds=29.99)))
        engine.set_battery(20, charging=True)
        self.assertIsNone(engine.evaluate_proactive(now=NOON + timedelta(seconds=30)))
        engine.set_battery(59, charging=True)
        self.assertIsNone(engine.evaluate_proactive(now=NOON + timedelta(seconds=30)))
        engine.set_battery(60, charging=True)
        engine.simulate_weather(temp_c=35)
        event = engine.evaluate_proactive(now=NOON + timedelta(seconds=30))
        self.assertEqual(event, {
            "triggered": True, "kind": "fed_happy", "emotion_event": "praise_correct",
            "face_id": 5, "action_id": 1, "angles": [118, 118, 90, 93],
            "prompt": "哇，吃饱喝足充满能量啦，双耳满血复活，又能陪你一起玩咯！",
        })
        self.assertIsNone(engine.evaluate_proactive(now=NOON + timedelta(seconds=59)))
        self.assertEqual(engine.evaluate_proactive(now=NOON + timedelta(seconds=60))["kind"], "weather_hot")

    def test_feed_during_cooldown_and_bounds(self):
        engine = BioLifeEngine()
        self.assertEqual(engine.set_battery(-1)["battery"], 0)
        engine.set_battery(20)
        engine.evaluate_proactive(now=NOON)
        before = engine.snapshot()
        fed = engine.feed()
        self.assertEqual(fed["battery"], 45)
        self.assertGreater(fed["vitality"], before["vitality"])
        self.assertGreater(fed["affection"], before["affection"])
        self.assertIsNone(engine.evaluate_proactive(now=NOON + timedelta(seconds=1)))
        self.assertEqual(engine.evaluate_proactive(now=NOON + timedelta(seconds=30))["kind"], "fed_happy")
        self.assertIsNone(engine.evaluate_proactive(now=NOON + timedelta(seconds=60)))
        for _ in range(20):
            engine.feed(100)
        self.assertEqual((engine.battery, engine.vitality, engine.affection), (100, 100, 100))

    def test_weather_events_and_priority(self):
        for temp, condition, kind, face, action, words in [
            (3, "雨夹雪", "weather_cold", 2, 14, "厚外套"),
            (35, "晴", "weather_hot", 8, 17, "防暑"),
            (21, "小雨", "weather_rain", 2, 19, "雨伞"),
            (9, "雪", "weather_rain", 2, 19, "雨伞"),
        ]:
            with self.subTest(temp=temp):
                engine = BioLifeEngine()
                weather = engine.simulate_weather(temp_c=temp, condition=condition, city="宜昌", now=NOON)
                self.assertEqual(weather["source"], "simulated")
                event = engine.evaluate_proactive(now=NOON.replace(hour=23))
                self.assertEqual((event["kind"], event["face_id"], event["action_id"]), (kind, face, action))
                self.assertEqual(event["emotion_event"], "posture_alert")
                for word in ("宜昌", words):
                    self.assertIn(word, event["prompt"])

    def test_snapshot_and_daily_rhythm(self):
        engine = BioLifeEngine()
        for hour, phase in [(7, "morning"), (13, "afternoon"), (19, "evening"), (23, "night")]:
            state = engine.snapshot(now=NOON.replace(hour=hour))
            self.assertEqual(state["circadian"], phase)
            self.assertEqual(state["battery"], 82)
            self.assertFalse(state["charging"])
            self.assertEqual(state["hunger_level"], "full")
            self.assertEqual(set(state["weather"]), WEATHER_KEYS)
            self.assertEqual((state["weather"]["latitude"], state["weather"]["longitude"]), (30.5928, 114.3055))
            for word in (state["circadian_label"], "精力", "亲密度", "饱足", "武汉", "82%", "离线默认"):
                self.assertIn(word, state["context_summary"])
            state["weather"]["city"] = "外部修改"
        self.assertIsNone(engine.evaluate_proactive(now=NOON.replace(hour=22, minute=29)))
        event = engine.evaluate_proactive(now=NOON.replace(hour=22, minute=30))
        self.assertEqual(event["kind"], "late_night")
        self.assertIn("眼睛", event["prompt"])
        self.assertIn("早点睡", event["prompt"])


def observation(temp=3.5, code=61):
    return {"current": {"temperature_2m": temp, "apparent_temperature": 1.2,
                        "relative_humidity_2m": 82, "weather_code": code, "wind_speed_10m": 8}}


class WeatherTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_meteo_parse_cache_expiry_and_force(self):
        fetcher = AsyncMock(return_value=observation())
        engine = BioLifeEngine(fetcher=fetcher)
        with patch("desktopcat.bio_life.time", wraps=time) as clock:
            clock.monotonic.return_value = 100
            weather = await engine.fetch_weather()
            url = urlsplit(fetcher.await_args.args[0])
            self.assertEqual((url.scheme, url.netloc, url.path), ("https", "api.open-meteo.com", "/v1/forecast"))
            self.assertEqual(parse_qs(url.query), {
                "latitude": ["30.5928"], "longitude": ["114.3055"], "timezone": ["auto"],
                "current": ["temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m"],
                "daily": ["weather_code,temperature_2m_max,temperature_2m_min"],
                "forecast_days": ["3"],
            })
            self.assertEqual(set(weather), WEATHER_KEYS)
            self.assertEqual([weather[k] for k in ("temp_c", "apparent_c", "humidity", "condition", "source")],
                             [3.5, 1.2, 82, "小雨", "open_meteo"])
            clock.monotonic.return_value = 699.9
            weather["temp_c"] = 0
            self.assertEqual((await engine.fetch_weather())["temp_c"], 3.5)
            fetcher.assert_awaited_once()
            clock.monotonic.return_value = 700
            await engine.fetch_weather()
            self.assertEqual(fetcher.await_count, 2)
            await engine.fetch_weather(force=True)
            self.assertEqual(fetcher.await_count, 3)

    async def test_failed_refresh_preserves_observation_for_its_location(self):
        fetcher = AsyncMock(side_effect=[observation(), OSError("offline"), TimeoutError(), {}])
        engine = BioLifeEngine(fetcher=fetcher)
        first = await engine.fetch_weather()
        self.assertEqual(await engine.fetch_weather(force=True), first)
        other = await engine.fetch_weather(lat=0, lon=0, city="海上")
        self.assertEqual((other["source"], other["city"], other["latitude"]), ("offline_default", "海上", 0))
        self.assertGreater(other["temp_c"], 8)
        self.assertLess(other["temp_c"], 30)
        self.assertEqual(await engine.fetch_weather(force=True), first)
        self.assertEqual(engine.snapshot()["weather"], first)

    async def test_slow_live_request_does_not_replace_newer_demo(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def fetcher(url):
            started.set()
            await release.wait()
            return observation()

        engine = BioLifeEngine(fetcher=fetcher)
        pending = asyncio.create_task(engine.fetch_weather())
        await started.wait()
        simulated = engine.simulate_weather(temp_c=35)
        release.set()
        await pending
        self.assertEqual(engine.snapshot()["weather"], simulated)

    async def test_daily_forecast_appears_in_weather_and_context_summary(self):
        payload = {
            **observation(),
            "daily": {
                "time": ["2026-12-02", "2026-12-03", "2026-12-04"],
                "weather_code": [61, 0, 2],
                "temperature_2m_min": [2.0, 4.0, 5.5],
                "temperature_2m_max": [9.0, 15.0, 14.0],
            },
        }
        engine = BioLifeEngine(fetcher=AsyncMock(return_value=payload))
        weather = await engine.fetch_weather()
        self.assertEqual(len(weather["forecast"]), 3)
        self.assertEqual(weather["forecast"][1]["day"], "明天")
        self.assertEqual(weather["forecast"][1]["condition"], "晴")
        summary = engine.snapshot()["context_summary"]
        self.assertIn("明天晴，4~15°C", summary)
        self.assertIn("后天多云，5.5~14°C", summary)


class SystemBatteryTests(unittest.TestCase):
    def test_macos_charging_and_discharging(self):
        with patch("desktopcat.bio_life.sys.platform", "darwin"), patch("desktopcat.bio_life.subprocess.run") as run:
            for status, charging in [("charging", True), ("discharging", False)]:
                run.return_value = Mock(stdout=f" -InternalBattery-0  42%; {status}; 2:34 remaining")
                self.assertEqual(read_system_battery(), (42, charging))
            run.side_effect = FileNotFoundError()
            self.assertIsNone(read_system_battery())

    def test_linux_power_supply(self):
        with tempfile.TemporaryDirectory() as tmp:
            supply = Path(tmp) / "BAT0"
            supply.mkdir()
            with patch("desktopcat.bio_life.sys.platform", "linux"), patch("desktopcat.bio_life.Path", return_value=Path(tmp)):
                self.assertIsNone(read_system_battery())
                for name, value in [("type", "Battery"), ("capacity", "82"), ("status", "Charging")]:
                    (supply / name).write_text(value + "\n")
                self.assertEqual(read_system_battery(), (82, True))


if __name__ == "__main__":
    unittest.main()
