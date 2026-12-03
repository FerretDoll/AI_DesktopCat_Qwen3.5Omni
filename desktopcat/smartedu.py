"""Read-only regional directory client for the Smart Education hub v1.3."""

import asyncio
import hmac
import json
import os
import re
import ssl
import stat
import time
from pathlib import Path

import aiohttp

from .remote_protocol import https_origin

URL = 'DESKTOPCAT_SMARTEDU_URL'
APP_ID = 'DESKTOPCAT_SMARTEDU_APP_ID'
KEY_FILE = 'DESKTOPCAT_SMARTEDU_KEY_FILE'
SYS_CODE = 'DESKTOPCAT_SMARTEDU_SYS_CODE'
CA_FILE = 'DESKTOPCAT_SMARTEDU_CA_FILE'
SETTINGS = (URL, APP_ID, KEY_FILE, SYS_CODE, CA_FILE)
AREA_CODE = re.compile(r'0|[0-9]{6}')
PAGE_SIZE = 25
UNAVAILABLE = '暂时无法查询智慧教育枢纽，请稍后重试。'


class HubError(Exception):
    def __init__(self, message=UNAVAILABLE, *, code=None):
        super().__init__(message)
        self.code = code


def _read_key(path):
    with Path(path).expanduser().open('rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or (os.name == 'posix'
                and (info.st_uid != os.geteuid() or info.st_mode & 0o077)):
            raise ValueError('密钥文件必须仅允许当前用户访问')
        key = source.read(2049).strip()
    if not re.fullmatch(rb'[!-~]{1,2048}', key):
        raise ValueError('密钥格式有误')
    return key


class SmartEducationHub:
    def __init__(self, settings):
        self.origin = None
        self.message = '区域查询待机构授权配置。'
        self._access = None
        self._valid_until = 0
        self._token_lock = asyncio.Lock()
        if not any(settings.get(name) for name in SETTINGS):
            return
        try:
            origin = https_origin(settings.get(URL) or '')
            self.app_id = settings.get(APP_ID) or ''
            self.sys_code = settings.get(SYS_CODE) or ''
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', self.app_id) or not AREA_CODE.fullmatch(self.sys_code):
                raise ValueError('应用 ID 或区域编码有误')
            self._key = _read_key(settings.get(KEY_FILE) or '')
            ca = settings.get(CA_FILE)
            self._tls = ssl.create_default_context(cafile=str(Path(ca).expanduser()) if ca else None)
            self._tls.minimum_version = ssl.TLSVersion.TLSv1_2
        except (OSError, ValueError):
            self.message = '区域查询配置有误，请联系设备管理员核对。'
            return
        self.origin = origin
        self.message = '已配置区域查询。首次查询时连接枢纽。'

    def status(self):
        return {'configured': self.origin is not None, 'message': self.message}

    async def _post(self, session, path, body, params=None):
        try:
            async with session.post(self.origin + path, json=body, params=params, ssl=self._tls,
                                    allow_redirects=False) as response:
                if response.status != 200:
                    raise HubError()
                try:
                    await response.content.readexactly(256 * 1024)
                except asyncio.IncompleteReadError as end:
                    data = json.loads(end.partial)
                else:
                    raise HubError()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            raise HubError() from None
        if not isinstance(data, dict):
            raise HubError()
        code = data.get('retCode')
        if code != '000000':
            messages = {'100006': '枢纽拒绝了服务端 IP，请核对接入白名单。',
                        '100007': '枢纽拒绝了服务端 IP，请核对接入白名单。',
                        '100008': '该机构尚未获授区域查询权限。',
                        '100009': '枢纽查询频率达到上限，请稍后重试。'}
            code = code if isinstance(code, str) else None
            raise HubError(messages.get(code, UNAVAILABLE), code=code)
        result = data.get('data')
        if not isinstance(result, dict):
            raise HubError()
        return result

    async def _token(self, session, rejected=None):
        async with self._token_lock:
            now = time.time()
            if self._access and self._access != rejected and self._valid_until > now + 30:
                return self._access
            stamp = str(int(now * 1000))
            signed = self.app_id.encode() + self._key + stamp.encode()
            result = await self._post(session, '/apigateway/getAccessToken', {
                'appId': self.app_id, 'sysCode': self.sys_code, 'timeStamp': stamp,
                'keyInfo': hmac.digest(self._key, signed, 'sha1').hex(),
            })
            token, valid = result.get('accessToken'), result.get('validTime')
            if not isinstance(token, str) or not re.fullmatch(r'[!-~]{1,2048}', token):
                raise HubError()
            if type(valid) is str and re.fullmatch(r'[0-9]{10,13}', valid):
                valid = int(valid)
            if type(valid) is not int or valid > 9_999_999_999_999:
                raise HubError()
            until = valid / 1000 if valid > 99_999_999_999 else valid
            if until <= now:
                raise HubError()
            self._access, self._valid_until = token, until
            return token

    async def areas(self, parent, page):
        if not isinstance(parent, str) or not AREA_CODE.fullmatch(parent):
            raise ValueError('请输入 0（最高级区域）或六位区域编码')
        if type(page) is not int or not 1 <= page <= 9999:
            raise ValueError('页码必须为 1 至 9999 的整数')
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            token = await self._token(session)
            body = {'parentCode': parent, 'pageNo': page, 'pageSize': PAGE_SIZE}
            try:
                result = await self._post(session, '/baseInfo/getAreaList', body, {'accessToken': token})
            except HubError as exc:
                if exc.code != '300006':
                    raise
                token = await self._token(session, rejected=token)
                result = await self._post(session, '/baseInfo/getAreaList', body, {'accessToken': token})
        count, rows = result.get('count'), result.get('dataList')
        if (type(count) is not int or count < 0 or not isinstance(rows, list)
                or len(rows) > min(PAGE_SIZE, count)):
            raise HubError()
        areas = []
        for row in rows:
            code, name = (row.get('areaCode'), row.get('areaName')) if isinstance(row, dict) else (None, None)
            if (not isinstance(code, str) or not AREA_CODE.fullmatch(code) or code == '0'
                    or not isinstance(name, str) or not name.strip() or len(name) > 100 or not name.isprintable()):
                raise HubError()
            areas.append({'code': code, 'name': name.strip()})
        return {'areas': areas, 'count': count, 'page': page, 'page_size': PAGE_SIZE}
