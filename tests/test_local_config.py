import importlib
import os
from pathlib import Path
from shutil import copyfile
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

SERVER = Path(__file__).resolve().parents[1] / 'upload_facial_expression/integrated/server'
sys.path.insert(0, str(SERVER))
import local_config
import configure_local


class LocalConfigTests(unittest.TestCase):
    def test_fixed_path_and_environment_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / '.env'
            env.write_text('DASHSCOPE_API_KEY=local-test-value\n')
            with patch.object(local_config, 'ENV_PATH', env), patch.dict(os.environ, {}, clear=True):
                self.assertEqual(local_config.get_api_key(), 'local-test-value')
            with patch.object(local_config, 'ENV_PATH', env), patch.dict(os.environ, {'DASHSCOPE_API_KEY': 'shell-test-value'}, clear=True):
                self.assertEqual(local_config.get_api_key(), 'shell-test-value')

    def test_missing_key_stays_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(local_config, 'ENV_PATH', Path(directory)/'.env'), patch.dict(os.environ, {}, clear=True):
                self.assertEqual(local_config.get_api_key(), '')

    def test_dedicated_compat_key_can_disable_a_custom_gateway(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            path.write_text("DASHSCOPE_API_KEY=fixture-general\nQWEN_COMPAT_API_KEY=''\n")
            with patch.object(local_config, 'ENV_PATH', path), patch.dict(os.environ, {}, clear=True):
                self.assertEqual(local_config.get_api_key('QWEN_COMPAT_API_KEY'), '')
                self.assertEqual(local_config.get_api_key('QWEN_REALTIME_API_KEY'), 'fixture-general')

    def test_manual_setup_preserves_other_settings_and_hides_key(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory)/'.env'
            env.write_text('ASR_DEBUG_RAW=0\nDASHSCOPE_API_KEY=old-test-value\n')
            with patch.object(configure_local, 'ENV_PATH', env), patch('getpass.getpass', return_value='new-test-value'), patch('builtins.print') as output:
                configure_local.main()
            self.assertIn('ASR_DEBUG_RAW=0', env.read_text())
            self.assertIn('new-test-value', env.read_text())
            self.assertNotIn('new-test-value', str(output.call_args_list))
            if os.name != 'nt':
                self.assertEqual(env.stat().st_mode & 0o777, 0o600)

    def test_missing_key_does_not_construct_cloud_client(self):
        fake = types.ModuleType('openai')
        fake.OpenAI = Mock()
        with patch.dict(sys.modules, {'openai': fake}), patch.object(local_config, 'get_api_key', return_value=''):
            sys.modules.pop('omni_client', None)
            module = importlib.import_module('omni_client')
            fake.OpenAI.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, 'configure_local'):
                module._get_client()
            fake.OpenAI.assert_not_called()
            sys.modules.pop('omni_client', None)

    def test_private_paths_ignored_but_template_trackable(self):
        root = SERVER.parents[2]
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(['git', 'init', '-q'], cwd=directory, check=True)
            copyfile(root / '.gitignore', Path(directory) / '.gitignore')
            for path in ['upload_facial_expression/integrated/server/.env',
                         'upload_facial_expression/integrated/wifi_config.local.h']:
                self.assertEqual(subprocess.run(['git', 'check-ignore', '-q', path], cwd=directory).returncode, 0)
            template = 'upload_facial_expression/integrated/server/.env.example'
            self.assertEqual(subprocess.run(['git', 'check-ignore', '-q', template], cwd=directory).returncode, 1)


if __name__ == '__main__':
    unittest.main()
