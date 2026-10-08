"""隔离运行器的有界、脱敏失败诊断；不改变执行结果或资源授权。"""
import re
import sys
import xml.etree.ElementTree as ET

MAX_DIAGNOSTIC = 16384


def redact(value, secrets=()):
    """覆盖已知秘密和运行器生成的口令/JWT；诊断不回显连接口令。"""
    value = str(value)
    for secret in sorted({item for item in secrets if isinstance(item, str) and item},
                         key=len, reverse=True):
        value = value.replace(secret, '<redacted>')
    value = re.sub(r'(Using generated security password:\s*)[^\s]+',
                   r'\1<redacted>', value)
    value = re.sub(r'\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b',
                   '<redacted-jwt>', value)
    value = re.sub(r'(?<![A-Za-z0-9])[a-fA-F0-9]{32,}(?![A-Za-z0-9])',
                   '<redacted-hex>', value)
    value = re.sub(r'(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{43}=(?![A-Za-z0-9_=])',
                   '<redacted-key>', value)
    value = re.sub(r'\bgAAAA[A-Za-z0-9_-]{60,}={0,2}', '<redacted-ciphertext>', value)
    value = re.sub(r'(postgres(?:ql)?(?:\+[A-Za-z0-9_]+)?://)[^\s/@]+@',
                   r'\1<redacted>@', value)
    return value


def stderr_tail(stream, limit=MAX_DIAGNOSTIC):
    """真正从尾部取有界字节；不能把服务启动日志的前缀当成失败尾部。"""
    if type(limit) is not int or not 0 < limit <= MAX_DIAGNOSTIC:
        raise ValueError('INVALID_DIAGNOSTIC_LIMIT')
    stream.seek(0, 2)
    offset = max(0, stream.tell() - limit)
    stream.seek(offset)
    raw = stream.read(limit)
    if offset:
        # 边界可能切在口令/JWT 中间；丢弃不完整首行，避免输出秘密片段。
        raw = raw.partition(b'\n')[2]
    return redact(raw.decode('utf-8', 'replace'))


def request_secrets(request):
    if not isinstance(request, dict):
        return ()
    credentials = request.get('credentials', {})
    if not isinstance(credentials, dict):
        credentials = {}
    return tuple(credentials.get(key, '') for key in ('password', 'jwt_secret')) + (
        request.get('maintenance_password', ''),)


def pytest_failure(report, code, secrets=()):
    """输出 JUnit 真正的失败用例及原因；拒绝超限/实体 XML，不输出整份捕获日志。"""
    try:
        with report.open('rb') as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024 or b'<!DOCTYPE' in raw or b'<!ENTITY' in raw:
            raise ValueError
        tree = ET.fromstring(raw)
        lines = ['PYTHON_TEST_REPORT rc=%s' % code]
        for suite in tree.iter('testsuite'):
            lines.append('  tests=%s failures=%s errors=%s skipped=%s' % tuple(
                suite.attrib.get(key, '?') for key in ('tests', 'failures', 'errors', 'skipped')))
        count = 0
        for case in tree.iter('testcase'):
            for tag in ('failure', 'error', 'skipped'):
                node = case.find(tag)
                if node is None:
                    continue
                if count >= 12:
                    break
                count += 1
                lines.append('  %s.%s %s: %s' % (
                    case.attrib.get('classname', ''), case.attrib.get('name', ''), tag,
                    node.attrib.get('message', '')[:1200]))
                body = (node.text or '').splitlines()
                details = [line for line in body if line.lstrip().startswith('E ')]
                for line in (details[-5:] if details else body[-5:]):
                    lines.append('    ' + line[:1000])
        output = redact('\n'.join(lines), secrets)
        print(output[-MAX_DIAGNOSTIC:], file=sys.stderr)
    except (OSError, ValueError, ET.ParseError):
        print('PYTHON_TEST_REPORT_UNAVAILABLE rc=%s' % code, file=sys.stderr)


def worker_failure(error, request):
    """没有有效测试报告的启动/授权失败只给有界异常摘要，不打印局部变量。"""
    detail = redact('%s: %s' % (type(error).__name__, error), request_secrets(request))
    print('PYTHON_WORKER_FAILURE ' + detail[:2000], file=sys.stderr)
