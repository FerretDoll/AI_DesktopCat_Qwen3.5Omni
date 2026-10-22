"""Interactive local-only API key setup. Never prints or sends the key."""
import getpass
import os
from dotenv import set_key
from local_config import ENV_PATH


def main():
    key = getpass.getpass('请输入你自己的 DashScope API Key（输入不显示）：').strip()
    if not key:
        print('未输入密钥，原配置保持不变。')
        return
    # Restrict permissions before writing the secret, including on first creation.
    fd = os.open(ENV_PATH, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    os.close(fd)
    ENV_PATH.chmod(0o600)
    set_key(str(ENV_PATH), 'DASHSCOPE_API_KEY', key, quote_mode='always')
    ENV_PATH.chmod(0o600)
    print('已保存到本机 server/.env。请重启服务；已有同名环境变量会优先使用。')


if __name__ == '__main__':
    main()
