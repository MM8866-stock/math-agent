"""模型提供方出站目标校验的黄金向量生成器。

用法：`backend/.venv/bin/python tools/migration_parity/fixtures/build_provider_targets.py > \
backend-java/src/test/resources/provider-targets.json`

覆盖三块纯逻辑：地址准入（`_public_address`）、主机名规范化（`normalize_hostname`）、
公网 URL 规范化（`normalize_public_url`）。这三块是 SSRF 守卫的实际判据，边界多且都在
标准库语义里，必须逐值对齐而不是"看着像"。
"""

import json
import sys

sys.path.insert(0, 'backend')

from app.clients.provider_targets import (  # noqa: E402
    _public_address, normalize_base_path, normalize_hostname, normalize_public_url,
)

# 每个地址都从字面量构造，覆盖各类保留段与转换机制。
ADDRESSES = [
    '8.8.8.8', '1.1.1.1', '93.184.216.34', '2606:4700:4700::1111',
    '10.0.0.1', '172.16.0.1', '172.32.0.1', '192.168.1.1', '100.64.0.1',
    '127.0.0.1', '0.0.0.0', '169.254.169.254', '224.0.0.1', '240.0.0.1',
    '192.0.0.1', '192.0.2.1', '198.18.0.1', '198.51.100.1', '203.0.113.1',
    '::1', '::', 'fe80::1', 'fc00::1', 'fd00:ec2::254', 'ff02::1',
    '2002::1', '2001::1', '64:ff9b::1', '::ffff:8.8.8.8', '::ffff:10.0.0.1',
    '2001:db8::1', '100::1', '2001:4860:4860::8888', '64:ff9b:1::1',
    '::ffff:0:0', '2001:2::1', '3fff::1',
]

HOSTNAMES = [
    'example.com', 'API.Example.COM.', 'sub.domain.example.com',
    'a-b.example.com', 'xn--fiqs8s.example', '8.8.8.8', '::1',
    'localhost', 'bad_label.example.com', '-lead.example.com',
    'trail-.example.com', 'under_score.example.com', 'a' * 64 + '.com',
    'example..com', '', 'has space.com', 'exa%20mple.com',
    '::ffff:8.8.8.8', '::ffff:10.0.0.1', '0:0:0:0:0:0:0:1',
]

URLS = [
    'https://api.example.com', 'https://api.example.com/', 'https://api.example.com/v1',
    'https://api.example.com/v1/', 'https://API.Example.com/v1',
    'https://8.8.8.8/v1', 'https://[2606:4700:4700::1111]/v1',
    'http://api.example.com', 'https://api.example.com:8443',
    'https://user:pw@api.example.com', 'https://api.example.com/a/../b',
    'https://api.example.com/a//b', 'https://api.example.com/a%2Fb',
    'https://api.example.com/v1?x=1', 'https://api.example.com/v1#frag',
    'https://localhost/v1', 'https://sub.localhost/v1', 'https://10.0.0.1/v1',
    'https://api.example.com\\path', '',
]

BASE_PATHS = ['', '/', '/v1', '/v1/', '/a/b', '/a//b', '/a/../b', 'v1', '/a?b', '/a#b', '/a%b']


def outcome(call):
    """跑一次并返回 {'ok': 结果} 或 {'error': True}，不区分具体异常类型。"""
    try:
        return {'ok': call()}
    except Exception:
        return {'error': True}


vectors = {
    'addresses': [dict(input=value, **outcome(lambda v=value: _public_address(v)))
                  for value in ADDRESSES],
    'hostnames': [dict(input=value, **outcome(lambda v=value: normalize_hostname(v)))
                  for value in HOSTNAMES],
    'urls': [dict(input=value, **outcome(lambda v=value: normalize_public_url(v)))
             for value in URLS],
    'base_paths': [dict(input=value, **outcome(lambda v=value: normalize_base_path(v)))
                   for value in BASE_PATHS],
}
json.dump(vectors, sys.stdout, ensure_ascii=False, indent=2, sort_keys=False)
sys.stdout.write('\n')
