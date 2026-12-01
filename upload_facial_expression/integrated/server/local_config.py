"""Load private settings next to this module, independent of working directory."""
import os
from pathlib import Path
from dotenv import load_dotenv

ENV_PATH = Path(__file__).resolve().with_name('.env')


def load_local_env():
    # Explicit shell/deployment environment variables always take precedence.
    load_dotenv(dotenv_path=ENV_PATH, override=False)


def get_api_key(service_key='DASHSCOPE_API_KEY'):
    load_local_env()
    if service_key == 'QWEN_COMPAT_API_KEY' and service_key in os.environ:
        return os.environ[service_key].strip()
    return os.getenv(service_key, '').strip() or os.getenv('DASHSCOPE_API_KEY', '').strip()
