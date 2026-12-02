import itertools
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from desktopcat.companion_profile import (
    PROFILE_OPTIONS, CompanionProfileStore, build_style_guidance, parse_setting_command,
)
from desktopcat.memory_store import LocalMemoryStore, audit_input


class CompanionProfileStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = CompanionProfileStore()
        self.addCleanup(self.store.close)

    def test_defaults_and_options_are_independent_snapshots(self):
        result = self.store.snapshot()
        self.assertIsInstance(result.pop("updated_at"), float)
        options = result.pop("options")
        self.assertEqual(result, dict(owner_name="", age_group="6-8", persona_id=0,
                                      speaking_style="warm", reply_length="balanced", interests=[],
                                      custom_persona_note="", configured=False, volume=80,
                                      max_reply_chars=240, sound_enabled=True, owner_only_voice=True))
        self.assertEqual(options, PROFILE_OPTIONS)
        self.assertEqual([item["id"] for item in options["age_groups"]],
                         ["3-5", "6-8", "9-12", "13-17", "18+"])
        self.assertEqual(options["volume"], {"min": 0, "max": 100, "step": 5, "default": 80})
        self.assertEqual(options["max_reply_chars"], {
            "min": 40, "max": 800, "step": 20, "default": 240,
            "presets": {"short": 80, "balanced": 240, "detailed": 500},
        })
        options["age_groups"][0]["label"] = "changed"
        result["interests"].append("changed")
        self.assertEqual(self.store.snapshot()["options"]["age_groups"][0]["label"], "3–5 岁")
        self.assertEqual(self.store.snapshot(include_options=False), self.store.get())
        self.assertEqual(self.store.get()["interests"], [])

    def test_persistence_and_reset_in_shared_memory_database(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.sqlite3"
            with closing(LocalMemoryStore(path)) as memory:
                self.assertTrue(memory.set_core("owner", "hobby", "画画")["stored"])
                with closing(CompanionProfileStore(path)) as profile:
                    saved = profile.update(dict(owner_name=" 小禾 ", age_group="18+", persona_id=3,
                                                speaking_style="concise", reply_length="detailed",
                                                interests=["自然科学", "观星"], custom_persona_note="少用感叹号",
                                                volume=0, max_reply_chars=317, sound_enabled=False,
                                                owner_only_voice=False),
                                           mark_configured=True)
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual(db.execute("SELECT id, interests FROM companion_profile").fetchall(),
                                     [(1, '["自然科学", "观星"]')])
                with closing(CompanionProfileStore(path)) as profile:
                    self.assertEqual(profile.get(), saved)
                    self.assertEqual(saved["owner_name"], "小禾")
                    self.assertIs(saved["configured"], True)
                    reset = profile.reset()
                    self.assertGreaterEqual(reset.pop("updated_at"), saved["updated_at"])
                    defaults = self.store.get()
                    defaults.pop("updated_at")
                    self.assertEqual(reset, defaults)
                with closing(CompanionProfileStore(path)) as profile:
                    self.assertIs(profile.get()["configured"], False)
                    self.assertEqual(profile.get()["interests"], [])
                    self.assertEqual(memory.snapshot("owner")["core"][0]["value"], "画画")

    def test_migrates_legacy_table_once_and_preserves_existing_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("""CREATE TABLE companion_profile (
                    id INTEGER PRIMARY KEY CHECK (id = 1), owner_name TEXT NOT NULL,
                    age_group TEXT NOT NULL, persona_id INTEGER NOT NULL,
                    speaking_style TEXT NOT NULL, reply_length TEXT NOT NULL,
                    interests TEXT NOT NULL, custom_persona_note TEXT NOT NULL,
                    configured INTEGER NOT NULL, updated_at REAL NOT NULL)""")
                db.execute("INSERT INTO companion_profile VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           ("小禾", "13-17", 2, "scholarly", "detailed", '["观星"]', "少用感叹号", 1, 123.5))
            with closing(CompanionProfileStore(path)) as profile:
                self.assertEqual(profile.get(), dict(owner_name="小禾", age_group="13-17", persona_id=2,
                                                     speaking_style="scholarly", reply_length="detailed",
                                                     interests=["观星"], custom_persona_note="少用感叹号",
                                                     configured=True, updated_at=123.5, volume=80,
                                                     max_reply_chars=240, sound_enabled=True, owner_only_voice=True))
                saved = profile.update({"volume": 37, "max_reply_chars": 123, "sound_enabled": False,
                                        "owner_only_voice": False})
            with closing(sqlite3.connect(path)) as legacy, legacy:
                legacy.execute("UPDATE companion_profile SET owner_name = ? WHERE id = 1", ("小宇",))
            with closing(CompanionProfileStore(path)) as profile:
                self.assertEqual(profile.get(), {**saved, "owner_name": "小宇"})

    def test_threads_can_patch_different_fields_without_losing_updates(self):
        patches = [{"age_group": "9-12"}, {"speaking_style": "concise"}, {"reply_length": "short"}]
        with ThreadPoolExecutor(max_workers=3) as executor:
            for patch, result in zip(patches, executor.map(self.store.update, patches)):
                self.assertEqual({field: result[field] for field in patch}, patch)
        saved = self.store.get()
        for patch in patches:
            self.assertEqual({field: saved[field] for field in patch}, patch)

    def test_invalid_updates_are_atomic(self):
        original = self.store.get()
        invalid = {
            "age_group": ("adult", [], None), "speaking_style": ("formal", 1),
            "reply_length": ("long", {}), "persona_id": (-1, 4, "1", 1.0, True),
            "owner_name": ("名" * 25, None), "custom_persona_note": ("字" * 81, None),
            "interests": ("观星", ("观星",), ["观星"] * 9, ["字" * 17], [1], ["  "]),
            "volume": (-1, 101, "60", 50.0, True, None),
            "max_reply_chars": (39, 801, "120", 120.0, True, None),
            "sound_enabled": (1, "true", None), "owner_only_voice": (0, "false", None),
            "configured": (True,), "updated_at": (123.0,), "unexpected": ("value",),
        }
        for field, bad_values in invalid.items():
            for value in bad_values:
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError):
                        self.store.update({"age_group": "9-12", field: value}, mark_configured=True)
                    self.assertEqual(self.store.get(), original)
        with self.assertRaises(ValueError):
            self.store.update({}, mark_configured=1)

    def test_limits_and_configured_flag(self):
        result = self.store.update(dict(owner_name="名" * 24, custom_persona_note="字" * 80,
                                        interests=["兴趣" * 8] + [str(i) for i in range(7)]),
                                   mark_configured=True)
        self.assertEqual(len(result["interests"]), 8)
        self.assertEqual(len(result["owner_name"]), 24)
        self.assertEqual(len(result["custom_persona_note"]), 80)
        self.assertIs(self.store.update({"persona_id": 2})["configured"], True)
        self.assertIs(self.store.update({}, mark_configured=False)["configured"], False)
        for volume, limit in ((0, 40), (100, 800)):
            updated = self.store.update({"volume": volume, "max_reply_chars": limit})
            self.assertEqual((updated["volume"], updated["max_reply_chars"]), (volume, limit))

    def test_owner_name_is_audited_without_rejecting_short_nicknames(self):
        updated = self.store.update({"owner_name": "小明"})
        self.assertEqual(updated["owner_name"], "小明")
        for name in ("13800138000", "password=abc", "我家住在武昌区解放路88号"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.store.update({"owner_name": name})
        self.assertEqual(self.store.get(), updated)

    def test_sensitive_notes_and_custom_interests_never_write(self):
        original = self.store.get()
        for field, value in (
            ("custom_persona_note", "电话 13800138000"),
            ("custom_persona_note", "号码 138-0013-8000"),
            ("custom_persona_note", "我的密码是abc"),
            ("custom_persona_note", "password=abc"),
            ("custom_persona_note", "我家住在武昌区解放路88号"),
            ("custom_persona_note", "我想玩打火机"),
            ("interests", ["自然科学", "13800138000"]),
        ):
            with self.subTest(field=field, value=value):
                with self.assertRaisesRegex(ValueError, f"{field} 含敏感"):
                    self.store.update({field: value}, mark_configured=True)
                self.assertEqual(self.store.get(), original)

    def test_optional_audit_extends_builtin_guard(self):
        self.assertEqual(self.store.update({"custom_persona_note": "少用感叹号"},
                                           audit_fn=audit_input)["custom_persona_note"], "少用感叹号")
        with self.assertRaises(ValueError):
            self.store.update({"custom_persona_note": "13800138000"}, audit_fn=lambda _: True)
        seen = []

        def audit(text):
            seen.append(text)
            return {"allowed": text != "露营"}

        with self.assertRaises(ValueError):
            self.store.update({"interests": ["自然科学", "观星", "露营"]}, audit_fn=audit)
        self.assertEqual(seen, ["观星", "露营"])
        self.assertEqual(self.store.get()["interests"], [])


class StyleGuidanceTests(unittest.TestCase):
    def test_each_age_has_an_actionable_rule_for_text_and_voice(self):
        for age, audience, action in (
            ("3-5", "学龄前儿童", "熟悉物品"), ("6-8", "小学低段儿童", "生活小故事"),
            ("9-12", "独立思考", "预测"), ("13-17", "平等伙伴", "证据"),
            ("18+", "自然成熟", "结论先行"),
        ):
            for live in (False, True):
                with self.subTest(age=age, live=live):
                    guidance = build_style_guidance({"age_group": age}, live=live)
                    self.assertIn(audience, guidance["audience_line"])
                    self.assertIn(action, guidance["style_rules"])
                    if age in ("13-17", "18+"):
                        for unwanted in ("低幼", "哄小孩", "适合儿童", "面向儿童"):
                            self.assertNotIn(unwanted, guidance["audience_line"] + guidance["style_rules"])

    def test_style_and_length_combinations_change_rules_and_summary(self):
        all_rules = set()
        for style, length in itertools.product(PROFILE_OPTIONS["speaking_styles"],
                                               PROFILE_OPTIONS["reply_lengths"]):
            profile = dict(age_group="18+", speaking_style=style["id"], reply_length=length["id"])
            normal = build_style_guidance(profile)
            live = build_style_guidance(profile, live=True)
            self.assertEqual(normal["summary"], f"18 岁以上 · {style['label']} · {length['label']}")
            self.assertEqual(live["summary"], normal["summary"])
            self.assertIn("语音", live["style_rules"])
            self.assertLess(len(live["style_rules"]), len(normal["style_rules"]))
            all_rules.add(normal["style_rules"])
        self.assertEqual(len(all_rules), 12)

    def test_interests_and_note_inform_examples_and_tone_in_both_modes(self):
        for live in (False, True):
            baseline = build_style_guidance({}, live=live)
            tailored = build_style_guidance({"interests": ["自然科学", "观星"],
                                             "custom_persona_note": "少用感叹号"}, live=live)
            self.assertEqual(tailored["audience_line"], baseline["audience_line"])
            self.assertEqual(tailored["summary"], baseline["summary"])
            for item in ("自然科学", "观星", "少用感叹号", "仅参考语气偏好"):
                self.assertIn(item, tailored["style_rules"])

    def test_daily_character_limit_explicitly_allows_full_recitations(self):
        for live in (False, True):
            default = build_style_guidance({}, live=live)["style_rules"]
            self.assertIn("240 字", default)
            custom = build_style_guidance({"max_reply_chars": 120}, live=live)["style_rules"]
            self.assertIn("120 字", custom)
            self.assertIn("明确要求完整背诵长古文时可超出", custom)


class SettingCommandTests(unittest.TestCase):
    def test_volume_adjustments_and_mute(self):
        for text, current, expected in (
            ("把音量调到 60", {}, {"volume": 60}),
            ("音量设为 30%", {}, {"volume": 30}),
            ("请帮我把声音调到百分之三十。", {}, {"volume": 30}),
            ("声音调大一点", {"volume": 50}, {"volume": 65}),
            ("音量大点", {"volume": 95}, {"volume": 100}),
            ("声音调小一点", {"volume": 45}, {"volume": 30}),
            ("音量小点", {"volume": 5}, {"volume": 0}),
            ("音量大点", None, {"volume": 95}),
            ("静音", {}, {"sound_enabled": False}),
            ("关闭声音", {}, {"sound_enabled": False}),
            ("取消静音", {"volume": 0}, {"sound_enabled": True, "volume": 60}),
            ("打开声音", {"volume": 44}, {"sound_enabled": True}),
            ("开启语音播报", {"volume": 0}, {"sound_enabled": True, "volume": 60}),
        ):
            with self.subTest(text=text):
                before = current.copy() if current is not None else None
                patch, confirmation = parse_setting_command(text, current)
                self.assertEqual(patch, expected)
                self.assertTrue(confirmation.endswith("。"))
                self.assertEqual(current, before)

    def test_reply_length_independent_numbers_and_linked_presets(self):
        for text, expected in (
            ("把输出长度设成 120 字", {"max_reply_chars": 120}),
            ("回复长度改成 300", {"max_reply_chars": 300}),
            ("设置回复字数为两百四十字", {"max_reply_chars": 240}),
            ("输出文本长度设为一百零二字", {"max_reply_chars": 102}),
            ("回复简短一点", {"reply_length": "short", "max_reply_chars": 80}),
            ("短一点", {"reply_length": "short", "max_reply_chars": 80}),
            ("回复详细一点", {"reply_length": "detailed", "max_reply_chars": 500}),
            ("长一点", {"reply_length": "detailed", "max_reply_chars": 500}),
            ("回复适中", {"reply_length": "balanced", "max_reply_chars": 240}),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_setting_command(text)[0], expected)

    def test_age_style_owner_only_and_name(self):
        for text, field, value in (
            ("把年龄设成 18 岁以上", "age_group", "18+"),
            ("成年人模式", "age_group", "18+"),
            ("青少年模式", "age_group", "13-17"),
            ("3到5岁", "age_group", "3-5"),
            ("6到8岁", "age_group", "6-8"),
            ("9到12岁", "age_group", "9-12"),
            ("设置年龄段为十三至十七岁", "age_group", "13-17"),
            ("说话风格改成活泼幽默", "speaking_style", "playful"),
            ("说话风格改成温柔鼓励", "speaking_style", "warm"),
            ("说话风格改成博学严谨", "speaking_style", "scholarly"),
            ("说话风格改成简洁高效", "speaking_style", "concise"),
            ("开启只听主人", "owner_only_voice", True),
            ("只听我说话", "owner_only_voice", True),
            ("关闭只听主人", "owner_only_voice", False),
            ("听所有人说话", "owner_only_voice", False),
            ("把主人名字改成小明", "owner_name", "小明"),
            ("设置主人名字为小宇", "owner_name", "小宇"),
            ("请把主人昵称改成 Amy Lee。", "owner_name", "Amy Lee"),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_setting_command(text)[0], {field: value})

    def test_does_not_trigger_on_chat_negation_or_invalid_values(self):
        for text in (
            "", "今天声音很好听", "书很长", "回复长度是多少", "音量有点大", "数字3到5",
            "我喜欢活泼幽默的说话风格", "这本书适合3到5岁的小朋友", "你会开启静音吗",
            "不要关闭声音", "想知道怎么把音量调到60", "开启只听主人是什么意思",
            "音量设为101%", "音量设为-1", "音量调到1.5", "回复长度改成39字", "回复长度改成801字",
            "年龄设为5到9岁", "说话风格改成不认识的风格", "把主人名字改成13800138000",
            "设置主人名字为我的密码是abc", "设置主人名字为小明，顺便给我讲个故事", "主人叫小禾",
            "把主人名字改成小明？", "把主人名字改成小明怎么样", "设置主人名字为" + "名" * 25,
        ):
            with self.subTest(text=text):
                self.assertIsNone(parse_setting_command(text))


if __name__ == "__main__":
    unittest.main()
