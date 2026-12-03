from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import build_deployment as deployment


class DeploymentTests(unittest.TestCase):
    def test_packages_runtime_code_and_assets_without_local_files(self):
        public = [deployment.ENV_SAMPLE, 'desktopcat/local_media.py', 'web/materials/kite-story.png',
                  'desktopcat/assets/learning-audio/mandarin.zip', 'miniprogram/pages/index/index.wxml']
        private = ['output/embodied_memory.db', '.models/model.onnx', 'miniprogram/project.private.config.json',
                   'miniprogram/services/credentials.json', 'miniprogram/node_modules/package/index.js',
                   'upload_facial_expression/integrated/server/.env',
                   'upload_facial_expression/integrated/wifi_config.local.h']
        for filename in public:
            with self.subTest(filename=filename):
                self.assertTrue(deployment.include(Path(filename), tracked=False))
        for filename in private:
            with self.subTest(filename=filename):
                self.assertFalse(deployment.include(Path(filename), tracked=True))

    def test_refuses_filled_templates(self):
        fixtures = {
            deployment.ENV_SAMPLE: ('DASHSCOPE_API_KEY=\nASR_DEBUG_RAW=0\n', 'DASHSCOPE_API_KEY=testing\n'),
            deployment.WIFI_SAMPLE: ('#define CAT_WIFI_SSID ""\n#define CAT_WIFI_PASS ""\n'
                                     '#define CAT_SERVER_HOST ""\n', '#define CAT_WIFI_PASS "testing"\n'),
            deployment.WECHAT_PROJECT: ('{"appid":"touristappid"}', '{"appid":"registered-app"}'),
        }
        with TemporaryDirectory() as directory, patch.object(deployment, 'ROOT', Path(directory)):
            for path, (blank, _) in fixtures.items():
                source = deployment.ROOT / path
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text(blank, encoding='utf-8')
            deployment.validate_templates()
            for path, (blank, filled) in fixtures.items():
                with self.subTest(path=path):
                    source = deployment.ROOT / path
                    source.write_text(filled, encoding='utf-8')
                    with self.assertRaises(ValueError):
                        deployment.validate_templates()
                    source.write_text(blank, encoding='utf-8')
