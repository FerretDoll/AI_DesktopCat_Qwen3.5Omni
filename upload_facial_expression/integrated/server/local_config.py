"""Load private settings next to this module, independent of working directory."""
import os
from pathlib import Path
from dotenv import load_dotenv

ENV_PATH = Path(__file__).resolve().with_name('.env')


def load_local_env():
    # Explicit shell/deployment environment variables always take precedence.
    load_dotenv(dotenv_path=ENV_PATH, override=False)


def get_api_key():
    load_local_env()
    return os.getenv('DASHSCOPE_API_KEY', '').strip()
