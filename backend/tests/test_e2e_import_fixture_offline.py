"""Real synthetic materials under fresh closed settings, never an owned E2E run."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[2]
PRELUDE = r'''
import importlib
import io
import json
import os
from pathlib import Path
import sys
sys.path[:0] = [str(ROOT / 'backend'), str(ROOT / 'scripts')]

def deny_side_effects(event, args):
    if event in {'socket.connect', 'socket.bind', 'socket.getaddrinfo', 'subprocess.Popen',
                 'os.system', 'os.fork', 'os.mkdir', 'os.remove', 'os.rename', 'os.rmdir'}:
        raise AssertionError('unexpected_fixture_side_effect')
    if event == 'open':
        mode, flags = args[1], args[2]
        write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        if (isinstance(mode, str) and any(char in mode for char in 'wax+')) or (isinstance(flags, int) and flags & write_flags):
            raise AssertionError('unexpected_fixture_write')
sys.addaudithook(deny_side_effects)

def sealed_settings():
    from app._isolated_settings import arm
    authority = 'unused:unit-only-value@127.0.0.1:1/questionbank'
    values = {
        'POSTGRES_USER': 'unused', 'POSTGRES_PASSWORD': 'unit-only-value', 'POSTGRES_DB': 'questionbank',
        'DATABASE_URL_ASYNC': 'postgresql+asyncpg://' + authority,
        'DATABASE_URL_SYNC': 'postgresql+psycopg2://' + authority,
        'REDIS_URL': 'redis://127.0.0.1:1/15', 'STORAGE_ROOT': str(Path.cwd() / 'forbidden-storage'),
        'JWT_SECRET': 'unit-only-secret-not-for-any-application-session', 'AUTH_BYPASS_FOR_TEST': '0', 'ENV': 'test',
        'MODEL_HUB_SPLIT_REDIS_URL': 'redis://127.0.0.1:1/15', 'MODEL_HUB_SPLIT_REDIS_PREFIX': 'unit:fixture:',
    }
    arm(values)
    return values
'''
SUMMARY = r'''
from dataclasses import asdict
import hashlib
import e2e_import_fixture as material
from e2e_fake_model_app import FixtureSeed
values = sealed_settings()
fixture = material.build_import_fixture()
assert isinstance(fixture.model_seed, FixtureSeed)
from app.config import Settings, settings
assert settings.STORAGE_ROOT == Path(values['STORAGE_ROOT'])
assert Settings().DATABASE_URL_SYNC == values['DATABASE_URL_SYNC']
assert not Path(settings.STORAGE_ROOT).exists()
def sha(value):
    return hashlib.sha256(value).hexdigest()
from app.services.imports.layout_config import mineru_layout_config
from app.services.imports.layout_labels_v6 import V6_SOURCE_COMPLETE_INSTRUCTION
layout_config = json.loads(fixture.layout_config_json)
assert layout_config == mineru_layout_config()
assert layout_config['label_schema_version'] == 'question-block-labels-v6'
assert layout_config['label_contract_version'] == 'source-complete-v3'
assert fixture.model_seed.current_layout_instruction_sha256 == sha(V6_SOURCE_COMPLETE_INSTRUCTION.encode())
summary = {'pdf': sha(fixture.pdf_bytes), 'archive': sha(fixture.archive_bytes), 'page': sha(fixture.page_png),
           'questions': [sha(value) for value in fixture.question_pngs], 'parts': sha(fixture.question_parts_json),
           'seed': asdict(fixture.model_seed), 'profile': fixture.crop_profile, 'dpi': fixture.crop_dpi,
           'layout_config': layout_config}
'''


class ImportMaterialTests(unittest.TestCase):
    def _child(self, body: str) -> dict:
        with tempfile.TemporaryDirectory(prefix='mathagent-import-material-unit-') as directory:
            root = Path(directory)
            # Closed Settings must ignore both poisoned dotenv and environment values.
            (root / '.env').write_text('STORAGE_ROOT=STUB_PRIVATE_VALUE\nDATABASE_URL_SYNC=STUB_PRIVATE_VALUE\n')
            before = sorted(path.name for path in root.iterdir())
            environment = {'PATH': os.defpath, 'HOME': directory, 'TMPDIR': directory, 'LANG': 'en_US.UTF-8',
                           'PYTHONDONTWRITEBYTECODE': '1', 'STORAGE_ROOT': 'STUB_PRIVATE_VALUE',
                           'DATABASE_URL_SYNC': 'STUB_PRIVATE_VALUE'}
            source = 'from pathlib import Path\nROOT = Path(' + repr(str(ROOT)) + ')\n' + PRELUDE + textwrap.dedent(body)
            result = subprocess.run([sys.executable, '-I', '-B', '-c', source], cwd=directory, env=environment,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(sorted(path.name for path in root.iterdir()), before)
            self.assertNotIn('STUB_PRIVATE_VALUE', result.stdout)
            return json.loads(result.stdout)

    def test_cold_module_import_uses_canonical_bootstrap_paths_without_configuration_or_writes(self):
        result = self._child('''
            import e2e_import_fixture as material
            assert 'app.config' not in sys.modules and 'app.database' not in sys.modules
            assert callable(material.build_import_fixture)
            print(json.dumps({'cold_import': True}))
        ''')
        self.assertTrue(result['cold_import'])

    def test_repeated_materials_are_real_chinese_pdf_pngs_and_fixed_zip(self):
        result = self._child(SUMMARY + r'''
from dataclasses import FrozenInstanceError
import zipfile
import pymupdf
from e2e_fake_model_app import FIXTURE_PAGE_SIZE, FIXTURE_TEXT_BLOCKS
second = material.build_import_fixture()
assert fixture == second
with pymupdf.open(stream=fixture.pdf_bytes, filetype='pdf') as document:
    assert len(document) == 1 and tuple(document[0].rect)[2:] == FIXTURE_PAGE_SIZE
    text = ''.join(document[0].get_text().split())
    assert all(''.join(value.split()) in text for _, value in FIXTURE_TEXT_BLOCKS)
for value in (fixture.page_png, *fixture.question_pngs):
    assert value.startswith(b'\x89PNG\r\n\x1a\n')
    image = pymupdf.Pixmap(value)
    assert image.width > 0 and image.height > 0 and image.n in (3, 4)
assert len(fixture.question_pngs) == 2 and fixture.question_pngs[0] != fixture.question_pngs[1]
assert summary['seed']['page_sha256'] == summary['page']
assert summary['seed']['question1_sha256'] == summary['questions'][0]
assert summary['seed']['question2_sha256'] == summary['questions'][1]
with zipfile.ZipFile(io.BytesIO(fixture.archive_bytes)) as archive:
    assert archive.namelist() == ['full.md', 'content_list.json', 'model.json', 'layout.json']
    assert all(item.date_time == (1980, 1, 1, 0, 0, 0) and item.external_attr >> 16 == 0o100644 for item in archive.infolist())
    layout = json.loads(archive.read('layout.json'))
    assert layout['pdf_info'][0]['page_size'] == list(FIXTURE_PAGE_SIZE)
    assert len(json.loads(archive.read('content_list.json'))) == 1
parts = json.loads(fixture.question_parts_json)
assert len(parts) == 2 and all(len(question) == 1 for question in parts)
try:
    fixture.crop_dpi = 1
except FrozenInstanceError:
    pass
else:
    raise AssertionError('fixture_not_frozen')
print(json.dumps(summary))
''')
        self.assertEqual(len(result['questions']), 2)

    def test_fresh_processes_produce_identical_public_material_hashes(self):
        first = self._child(SUMMARY + "\nprint(json.dumps(summary))\n")
        second = self._child(SUMMARY + "\nprint(json.dumps(summary))\n")
        self.assertEqual(first, second)

    def test_real_gateway_and_current_v6_recompute_parts_from_the_produced_archive_and_page(self):
        result = self._child(SUMMARY + r'''
import ast
import asyncio
import base64
import zipfile
import httpx
from e2e_fake_model_app import CHAT_MODEL, make_model_app
from app.services.imports.layout_labels import manifest_from_block_labels
from app.services.imports.layout_text_semantics import binding_text
from app.services.settings.model_providers import ModelProviderHttpGateway
from app.services.imports.mineru_layout_adapter import adapt_mineru_layout, label_leaves
from app.services.imports.layout_evidence import recompute_effective_regions
with zipfile.ZipFile(io.BytesIO(fixture.archive_bytes)) as archive:
    layout = json.loads(archive.read('layout.json'))
leaves = label_leaves(adapt_mineru_layout(layout, fixture.pdf_bytes))
layout_source = ROOT / 'backend/app/services/imports/stages/layout.py'
selected = [node for node in ast.parse(layout_source.read_text()).body if isinstance(node, ast.FunctionDef)
            and node.name in {'_label_blocks_payload', '_layout_content'}]
assert len(selected) == 2
scope = {'json': json, 'base64': base64, 'binding_text': binding_text}
exec(compile(ast.Module(body=selected, type_ignores=[]), str(layout_source), 'exec'), scope)
app = make_model_app('unit-model-key', seed=fixture.model_seed, review_scenario='second_needs_review')
async def exercise():
    messages = [{'role': 'system', 'content': V6_SOURCE_COMPLETE_INSTRUCTION}, {'role': 'user', 'content': [
        {'type': 'text', 'text': scope['_label_blocks_payload'](leaves, max_chars=100000, text_bindings=True)},
        *scope['_layout_content']([fixture.page_png])]}]
    gateway = ModelProviderHttpGateway(transport=httpx.ASGITransport(app=app))
    response = await gateway.chat(api_url='http://127.0.0.1:1/v1', api_key='unit-model-key', model=CHAT_MODEL,
                                  messages=messages, timeout_seconds=2)
    labelled = json.loads(response['choices'][0]['message']['content'])
    assert labelled['schema_version'] == layout_config['label_schema_version']
    manifest, extras = manifest_from_block_labels(labelled, leaves,
        label_schema_version=layout_config['label_schema_version'],
        label_contract_version=layout_config['label_contract_version'])
    assert manifest is not None
    reviewed = recompute_effective_regions(manifest, leaves, extras['labels'], page_count=1)
    assert not reviewed['hard_errors']
    assert [question['parts'] for question in reviewed['manifest']['questions']] == json.loads(fixture.question_parts_json)
asyncio.run(exercise())
print(json.dumps({'model_layout_and_parts': True, 'fixture': summary}))
''')
        self.assertTrue(result['model_layout_and_parts'])


if __name__ == '__main__':
    unittest.main()
