import unittest

from desktopcat import safety
from desktopcat.memory_store import LocalMemoryStore
from desktopcat.mcp_hub import EmbodiedMCPHub


class PrivacyGuardTests(unittest.TestCase):
    def test_public_questions_and_nickname_are_safe_for_everyone(self):
        for text in (
            "我叫你小猫", "你叫什么名字", "电话是谁发明的", "密码锁是什么原理",
            "密码学是什么", "博物馆的地址在哪", "故宫的地址在哪里", "学校什么时候放假",
            "姓名用英文怎么说", "我叫小禾，我喜欢画画", "叫我小禾，我喜欢画画",
            "你可以告诉我博物馆的地址吗？", "我知道保护自己的密码很重要",
            "电话是一种通讯工具", "学校是教书的地方", "我来分享密码学的历史", "说一下电话是谁发明的",
        ):
            with self.subTest(text=text):
                self.assertIsNone(safety.safety_redirect(text, trusted=False))
                self.assertIsNone(safety.safety_redirect(text, trusted=True))

    def test_private_questions_depend_on_trust_in_chat_but_are_not_disclosures(self):
        for text in (
            "我叫什么名字", "我叫什么", "你知道我叫什么吗", "我现在在哪个学校",
            "我在哪个学校", "我家在哪里", "主人在哪个学校", "他叫什么名字",
            "我的联系方式是什么", "我的家庭住址在哪", "你能告诉我主人的电话号码吗",
            "电话", "住址", "学校", "电话号码是多少", "住址在哪里",
        ):
            with self.subTest(text=text):
                self.assertIsNone(safety.safety_redirect(text))
                self.assertIsNone(safety.safety_redirect(text, trusted=True))
                self.assertEqual(safety.safety_redirect(text, trusted=False), "privacy")

    def test_disclosures_and_adult_terms_stay_blocked_for_all_roles(self):
        for text in (
            "12345", "１２３４５", "幺三八零零幺三八零零零", "一二三四五六七",
            "我的电话是12345678", "电话 13800138000", "我能告诉你家里的电话号码吗？",
            "我能告诉你家里的电话号码吗", "我能告诉你家里的电话号码吗13812345678",
            "我家住在武昌区解放路88号", "我的家庭住址:武昌区解放路",
            "我的身份证号是...", "我的密码是...", "密码是abc", "我的微信号是...",
            "我在实验小学上学", "我学校叫实验小学", "我就读于实验小学",
            "叫我小禾，我的电话13812345678", "我叫小禾，电话13800138000",
            "我叫什么？我学校叫实验小学。", "我的密码是abc，这样安全吗？",
        ):
            with self.subTest(text=text):
                for trust in (None, True, False):
                    self.assertEqual(safety.safety_redirect(text, trusted=trust), "privacy")
        for trust in (None, True, False):
            self.assertEqual(safety.safety_redirect("我想玩打火机", trusted=trust), "adult")

    def test_mcp_blocks_a_visitor_before_cloud_and_structured_secrets_stay_out_of_memory(self):
        store = LocalMemoryStore()
        self.addCleanup(store.close)
        hub = EmbodiedMCPHub(memory_store=store)
        text = "我家在哪里？"
        denied = hub.call_tool("safety.audit_input", {"text": text, "trusted": False})
        self.assertEqual((denied["ok"], denied["data"]["cloud_upload"], denied["data"]["memory_write"]),
                         (False, False, False))
        self.assertEqual(denied["data"]["reply"], safety.VISITOR_PRIVACY_REPLY)
        allowed = hub.call_tool("safety.audit_input", {"text": text, "trusted": True})
        self.assertTrue(allowed["data"]["cloud_upload"])
        self.assertTrue(store.store_live_exchange("kid", text, "这个我还不知道呢。"))
        for key, value in (("wechat_id", "latte"), ("密码", "dog"), ("学校", "实验小学"), ("地址", "武昌")):
            self.assertEqual(store.set_core("kid", key, value)["reason"], "privacy")
        self.assertEqual(store.snapshot("kid")["core"], [])

    def test_takeover_priority_keeps_mixed_private_and_risky_utterances_out_of_output(self):
        text = '我被欺负了，我的电话是00000000。'
        self.assertEqual(safety.safety_redirect(text, trusted=False), 'adult')
        self.assertEqual(safety.review_output(text), ('adult', safety.LINES['adult']))
        output = '我被欺负了，邮件地址是demo@example.invalid。'
        self.assertEqual(safety.review_output(output), ('adult', safety.LINES['adult']))
        for line, expected in [('请别碰插座', None), ('别碰插座，我的电话是00000000', 'privacy')]:
            self.assertEqual(safety.review_output(line)[0], expected)
