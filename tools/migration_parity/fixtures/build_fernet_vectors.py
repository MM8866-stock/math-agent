"""确定性 Fernet 黄金向量生成器（Java 侧互通基准）。

用法：`backend/.venv/bin/python tools/migration_parity/fixtures/build_fernet_vectors.py > \
backend-java/src/test/resources/fernet-vectors.json`

密钥、IV 与时间戳全部固定，因此输出逐字节可复现；改动本脚本必须同步重生成并复核
`FernetTokenTest` 的断言。向量分四组：

- `encrypt`：`_encrypt_from_parts` 的确定输出，Java 的 `encryptAtTime` 必须逐字节相同。
- `decrypt`：用当前/历史密钥写出的密文，解出的明文必须一致。
- `invalid`：各类畸形令牌，Java 必须同样判为解不开。
- `headers`：`decrypt_provider_headers` 的容错投影，含非对象与非字符串值两类应被丢弃的输入。
"""

import base64
import json
import sys

sys.path.insert(0, 'backend')

from cryptography.fernet import Fernet, InvalidToken  # noqa: E402

from app.config import settings  # noqa: E402
from app.services.settings.model_providers import decrypt_provider_headers  # noqa: E402

KEY_CURRENT = base64.urlsafe_b64encode(bytes(range(32))).decode()
KEY_PREVIOUS = base64.urlsafe_b64encode(bytes(range(32, 64))).decode()
FIXED_IV = bytes(range(16))
FIXED_TIMESTAMP = 1700000000
CURRENT = Fernet(KEY_CURRENT.encode())
PREVIOUS = Fernet(KEY_PREVIOUS.encode())


def at_fixed_time(key: Fernet, plaintext: str) -> str:
    return key._encrypt_from_parts(plaintext.encode(), FIXED_TIMESTAMP, FIXED_IV).decode()


def encrypt_vectors():
    """确定加密：固定 IV 与时间戳，Java 必须产出同样的令牌串。"""
    plaintexts = [
        ('empty', ''),
        ('headers_empty', '{}'),
        ('headers_sorted', json.dumps({'X-Api-Version': '2024-01-01', 'Authorization': 'Bearer abc'},
                                      ensure_ascii=False, sort_keys=True)),
        ('api_key', 'sk-test-0123456789abcdef'),
        ('block_multiple', 'a' * 16),
        ('unicode', '中文值 🙂'),
    ]
    return [dict(name=name, plaintext=text, token=at_fixed_time(CURRENT, text))
            for name, text in plaintexts]


def decrypt_vectors():
    """随机 IV 的真实密文：解出的明文必须一致。"""
    cases = [
        ('current_empty', '', CURRENT, 'current'),
        ('current_headers', json.dumps({'X-Legacy': 'v1'}, sort_keys=True), CURRENT, 'current'),
        ('previous_headers', json.dumps({'X-Legacy': 'v1'}, sort_keys=True), PREVIOUS, 'previous'),
        ('previous_api_key', 'sk-legacy-0001', PREVIOUS, 'previous'),
        ('unicode_plaintext', '中文与 🙂', CURRENT, 'current'),
    ]
    return [dict(name=name, plaintext=text, token=key.encrypt(text.encode()).decode(), key=which)
            for name, text, key, which in cases]


def invalid_vectors():
    """畸形令牌：Python 判定解不开，Java 必须一致。"""
    good = CURRENT.encrypt(b'x')
    raw = bytearray(base64.urlsafe_b64decode(good))
    bad_version = bytearray(raw)
    bad_version[0] = 0x81
    bad_mac = bytearray(raw)
    bad_mac[-1] ^= 0xFF
    cases = [
        ('bad_version', base64.urlsafe_b64encode(bytes(bad_version)).decode(), 'current'),
        ('bad_mac', base64.urlsafe_b64encode(bytes(bad_mac)).decode(), 'current'),
        ('too_short', base64.urlsafe_b64encode(bytes(raw[:8])).decode(), 'current'),
        ('truncated', base64.urlsafe_b64encode(bytes(raw[:60])).decode(), 'current'),
        ('not_base64', '!!!not base64!!!', 'current'),
        ('empty', '', 'current'),
        ('wrong_key', good.decode(), 'previous'),
    ]
    for name, token, which in cases:
        key = CURRENT if which == 'current' else PREVIOUS
        try:
            key.decrypt(token.encode())
        except (InvalidToken, ValueError, TypeError):
            pass
        else:
            raise AssertionError('向量自检失败，期望解不开：' + name)
    return [dict(name=name, token=token, key=which) for name, token, which in cases]


def header_vectors():
    """`decrypt_provider_headers` 的容错投影，密文一律用当前密钥的固定向量写出。"""
    # decrypt_provider_headers 从 settings 读当前密钥；这里注入本脚本的固定密钥，
    # 否则它会一律走进「配置缺失」分支、全部返回空表，向量就失去了区分度。
    settings.MODEL_SECRET_ENCRYPTION_KEY = KEY_CURRENT
    payloads = [
        ('sorted_pair', {'X-Api-Version': '2024-01-01', 'Authorization': 'Bearer abc'}),
        ('single', {'X-Legacy': 'v1'}),
        ('unicode_name', {'X-备注': '中文值'}),
        ('not_an_object', [1, 2, 3]),
        ('mixed_value_types', {'X-Text': 'ok', 'X-Number': 7, 'X-Null': None}),
    ]
    cases = []
    for name, payload in payloads:
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        token = at_fixed_time(CURRENT, text)
        cases.append(dict(name=name, plaintext=text, token=token,
                          expected=decrypt_provider_headers(token.encode())))
    # 空密文与解不开的密文都返回空表。
    cases.append(dict(name='empty_ciphertext', plaintext=None, token='', expected={}))
    broken = base64.urlsafe_b64encode(bytes(bytearray(CURRENT.encrypt(b'{}'))[:70])).decode()
    assert decrypt_provider_headers(broken.encode()) == {}
    cases.append(dict(name='undecryptable', plaintext=None, token=broken, expected={}))
    # 合法令牌但明文不是 UTF-8：Python 的 decode 抛 UnicodeDecodeError，同样收敛成空表。
    invalid_utf8 = CURRENT.encrypt(b'\xff\xfe\x80').decode()
    assert decrypt_provider_headers(invalid_utf8.encode()) == {}
    cases.append(dict(name='plaintext_not_utf8', plaintext=None, token=invalid_utf8, expected={}))
    # 历史密钥写出的密文：配置了 previous 之后仍要能读出内容（轮换路径）。
    settings.MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS = [KEY_PREVIOUS]
    legacy_text = json.dumps({'X-Legacy': 'v1'}, ensure_ascii=False, sort_keys=True)
    legacy = at_fixed_time(PREVIOUS, legacy_text)
    expected = decrypt_provider_headers(legacy.encode())
    assert expected == {'X-Legacy': 'v1'}, expected
    cases.append(dict(name='from_previous_key', plaintext=legacy_text, token=legacy,
                      expected=expected))
    return cases


def mask_vectors():
    """`mask_secret` 的取值，含短于四位与多码点两类边界。"""
    from app.services.secrets import mask_secret  # noqa: E402
    secrets = ['sk-test-0123456789abcdef', 'abc', '', 'abcd', 'abcde', '中文与🙂', '🙂🙂🙂🙂🙂']
    return [dict(secret=value, masked=mask_secret(value)) for value in secrets]


document = {
    'key_current': KEY_CURRENT,
    'key_previous': KEY_PREVIOUS,
    'fixed_iv': base64.urlsafe_b64encode(FIXED_IV).decode(),
    'fixed_timestamp': FIXED_TIMESTAMP,
    'encrypt': encrypt_vectors(),
    'decrypt': decrypt_vectors(),
    'invalid': invalid_vectors(),
    'headers': header_vectors(),
    'mask': mask_vectors(),
}
json.dump(document, sys.stdout, ensure_ascii=False, indent=2, sort_keys=False)
sys.stdout.write('\n')
