import re
import struct

from test_app import client  # noqa: F401

MANIFEST_PATH = '/shelly/manifest.webmanifest'
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'


def test_main_page_declares_pwa_icons(client):
    page = client.get('/shelly/').text
    for needle in (f'rel="manifest" href="{MANIFEST_PATH}"', 'rel="apple-touch-icon"',
                   'name="apple-mobile-web-app-capable"', 'name="apple-mobile-web-app-title"'):
        assert needle in page, needle
    for path in re.findall(r'(?:src|href)="(/shelly/(?:static|icons)/[^"]+)"', page):
        assert client.get(path).status_code == 200, path


def test_main_manifest_scope_and_png_icons(client):
    response = client.get(MANIFEST_PATH)
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('application/manifest+json')
    manifest = response.json()
    assert manifest['start_url'] == '/shelly/' and manifest['scope'] == '/shelly/'
    icons = manifest['icons']
    assert {(icon['sizes'], icon['purpose']) for icon in icons} == {('192x192', 'any'), ('512x512', 'any'), ('512x512', 'maskable')}
    for icon in icons:
        image = client.get(icon['src'])
        assert image.status_code == 200 and image.headers['content-type'] == 'image/png', icon['src']
        assert image.content[:8] == PNG_SIGNATURE
        width, height = struct.unpack('>II', image.content[16:24])
        assert f'{width}x{height}' == icon['sizes'], icon['src']


def test_unknown_main_icon_is_not_found(client):
    assert client.get('/shelly/icons/unknown.png').status_code == 404
