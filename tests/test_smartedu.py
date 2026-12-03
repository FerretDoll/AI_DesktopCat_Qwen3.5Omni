import hashlib
import hmac
import shutil
import ssl
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, skipUnless

from aiohttp import CookieJar, web
from aiohttp.test_utils import TestClient, TestServer

from desktopcat.smartedu import APP_ID, CA_FILE, KEY_FILE, SYS_CODE, URL, SmartEducationHub
from usb_test_server import create_app


PREFIX = '/api/embodied/learning/'
HUB_KEY = 'fixture-key-for-regional-directory'


@skipUnless(shutil.which('openssl'), 'HTTPS 测试需要 openssl')
class SmartEducationTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.traces = []
        self.expired = False
        self.mode = None
        self.issued = 0
        cert, private = self.root / 'ca.crt', self.root / 'tls.key'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-keyout', str(private), '-out', str(cert), '-subj', '/CN=127.0.0.1',
                        '-addext', 'subjectAltName=IP:127.0.0.1'], capture_output=True, check=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, private)
        hub = web.Application()
        hub.router.add_post('/apigateway/getAccessToken', self.token)
        hub.router.add_post('/baseInfo/getAreaList', self.directory)
        hub.router.add_get('/redirected', self.unexpected_redirect)
        upstream = TestServer(hub)
        await upstream.start_server(ssl=tls)
        self.addAsyncCleanup(upstream.close)
        self.key = self.root / 'hub-key'
        self.key.write_text(HUB_KEY + '\n')
        self.key.chmod(0o600)
        self.settings = {URL: str(upstream.make_url('/')), APP_ID: 'fixture-app', KEY_FILE: str(self.key),
                         SYS_CODE: '0', CA_FILE: str(cert)}

    async def token(self, request):
        body = await request.json()
        stamp = body['timeStamp']
        payload = ('fixture-app' + HUB_KEY + stamp).encode()
        self.assertEqual(body, {'appId': 'fixture-app', 'sysCode': '0', 'timeStamp': stamp,
                                'keyInfo': hmac.new(HUB_KEY.encode(), payload, hashlib.sha1).hexdigest()})
        self.assertLess(abs(int(stamp) - int(time.time() * 1000)), 30_000)
        self.issued += 1
        self.traces.append('token')
        expiry = time.time() + 7200
        valid_time = str(int(expiry * 1000)) if self.issued == 1 else int(expiry)
        return web.json_response({'retCode': '000000', 'data': {
            'accessToken': f'fixture+token/{self.issued}=', 'validTime': valid_time, 'userId': 'hidden-operator'}})

    async def directory(self, request):
        credentials = {'accessToken': f'fixture+token/{self.issued}='}
        self.assertEqual(dict(request.query), credentials)
        body = await request.json()
        self.traces.append(body)
        if self.expired:
            self.expired = False
            return web.json_response({'retCode': '300006', 'retDesc': self.key.name})
        if self.mode == 'redirect':
            raise web.HTTPFound(location='/redirected')
        if self.mode == 'unauthorized':
            return web.json_response({'retCode': '100008', 'retDesc': HUB_KEY})
        if self.mode == 'too-large':
            return web.Response(body=b'x' * (256 * 1024))
        code, name = ('110101', '东城区') if body['parentCode'] == '110100' else ('110100', '北京市')
        rows = [{'areaCode': code, 'areaName': name, 'private': HUB_KEY}]
        count = 'invalid' if self.mode == 'invalid' else 1
        return web.json_response({'retCode': '000000', 'data': {'count': count, 'dataList': rows}})

    async def unexpected_redirect(self, request):
        self.traces.append('redirected')
        return web.Response()

    async def browser(self, settings):
        config = self.root / '.env'
        config.write_text('DESKTOPCAT_PARENT_PIN=012345\n' + ''.join(f'{k}={v}\n' for k, v in settings.items()))
        app = create_app(settings_file=config, memory_db=self.root / 'local.db')
        client = TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True), headers={'Host': '127.0.0.1:8081'})
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def call(self, client, route, *, body=None, status=200):
        if body is None:
            response = await client.get(PREFIX + route)
        else:
            response = await client.post(PREFIX + route, json=body)
        self.assertEqual(response.status, status, await response.text())
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertNotIn(HUB_KEY, await response.text())
        self.assertNotIn('fixture+token', await response.text())
        return await response.json()

    async def test_https_lookup_requires_management_and_renews_rejected_token_once(self):
        client = await self.browser(self.settings)
        path = 'smartedu/areas'
        await self.call(client, path, body={}, status=401)
        await self.call(client, 'session', body={'action': 'unlock', 'pin': '012345'})
        roster = await self.call(client, 'roster')
        self.assertTrue(roster['smartedu']['configured'])
        await self.call(client, path, body={'parent': 'invalid'}, status=400)
        await self.call(client, path, body={'page': True}, status=400)
        self.assertEqual(self.traces, [])
        data = await self.call(client, path, body={'learner_id': 'do-not-transmit'})
        self.assertEqual(data, {'areas': [{'code': '110100', 'name': '北京市'}], 'count': 1, 'page': 1,
                                'page_size': 25})
        request = {'parentCode': '0', 'pageNo': 1, 'pageSize': 25}
        self.assertEqual(self.traces, ['token', request])
        self.expired = True
        district = await self.call(client, path, body={'parent': '110100', 'page': 2})
        self.assertEqual(district['areas'], [{'code': '110101', 'name': '东城区'}])
        child_request = {'parentCode': '110100', 'pageNo': 2, 'pageSize': 25}
        self.assertEqual(self.traces, ['token', request, child_request, 'token', child_request])
        for mode in ('invalid', 'redirect', 'too-large'):
            self.mode = mode
            result = await self.call(client, path, body={}, status=502)
            self.assertEqual(result['error'], '暂时无法查询智慧教育枢纽，请稍后重试。')
        self.mode = 'unauthorized'
        result = await self.call(client, path, body={}, status=502)
        self.assertIn('尚未获授', result['error'])
        self.assertNotIn('redirected', self.traces)
        self.assertEqual(self.issued, 2)
        await self.call(client, 'session', body={'action': 'logout'})
        await self.call(client, path, body={}, status=401)

    async def test_disabled_lookup_does_not_connect_or_accept_public_key_file(self):
        client = await self.browser({})
        await self.call(client, 'session', body={'action': 'unlock', 'pin': '012345'})
        self.assertFalse((await self.call(client, 'roster'))['smartedu']['configured'])
        await self.call(client, 'smartedu/areas', body={}, status=503)
        self.key.chmod(0o644)
        self.assertFalse(SmartEducationHub(self.settings).status()['configured'])
        self.key.chmod(0o600)
        self.assertFalse(SmartEducationHub({**self.settings, URL: 'http://127.0.0.1'}).status()['configured'])
        self.assertEqual(self.traces, [])
