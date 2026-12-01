import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def builder(monkeypatch, tmp_path):
    path = Path(__file__).resolve().parents[1] / 'scripts/build_doctrine_tags.py'
    spec = importlib.util.spec_from_file_location('doctrine_builder_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.chdir(tmp_path)
    notes = tmp_path / 'vault' / 'notes'
    notes.mkdir(parents=True)
    (notes / '履行.md').write_text('# 第四章 履行\n## 方式\n手写原始段落一\n手写原始段落二\n', encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', ['builder', '--vault', str(tmp_path / 'vault'),
                                    '--notes', str(notes), '--workers', '1'])
    monkeypatch.setattr(module, 'load_claim_specs', lambda: {})
    return module


class FakeLLM:
    settings = SimpleNamespace(llm_model='offline-test', llm_temperature=0)

    def __init__(self, fail_batch=False):
        self.calls = 0
        self.fail_batch = fail_batch

    def complete(self, messages):
        self.calls += 1
        units = json.loads(messages[1]['content'])['units']
        if self.fail_batch and len(units) > 1:
            return '{"blocks":[]}'
        return json.dumps({'blocks': [
            {'id': u['id'], 'role': '判断标准', 'concepts': ['履行地点', '给付方式'],
             'articles': [], 'elements': [], 'claims': [], 'card': '给付的地点先依约定确定。',
             'relations': [], 'source_type': '教材', 'stance': '教材观点', 'core': False}
            for u in units]})


def test_builder_requires_source_authorization_before_client(builder, monkeypatch):
    monkeypatch.setattr(builder, 'get_llm_client', lambda: pytest.fail('must not create client'))
    with pytest.raises(SystemExit) as exc:
        builder.main()
    assert exc.value.code == 2


@pytest.mark.parametrize('fail_batch', [False, True])
def test_builder_publishes_only_complete_validated_chapter(builder, monkeypatch, tmp_path, fail_batch):
    sys.argv.append('--allow-external-source')
    client = FakeLLM(fail_batch)
    monkeypatch.setattr(builder, 'get_llm_client', lambda: client)
    assert builder.main() == 0
    assert client.calls == (5 if fail_batch else 1)
    target = tmp_path / 'data/doctrine_tags/履行.json'
    tags = json.loads(target.read_text(encoding='utf-8'))
    assert len(tags['blocks']) == 2
    assert tags['review']['status'] == 'agent_generated_pending_human_review'
    assert all('original' not in b for b in tags['blocks'])
    original = target.read_bytes()
    assert builder.main() == 0  # Existing tags are never overwritten or regenerated.
    assert target.read_bytes() == original
    assert client.calls == (5 if fail_batch else 1)


def test_builder_repairs_stale_semantic_cache(builder, monkeypatch, tmp_path):
    sys.argv.append('--allow-external-source')
    client = FakeLLM()
    monkeypatch.setattr(builder, 'get_llm_client', lambda: client)
    assert builder.main() == 0
    cache = next((tmp_path / '.cache/doctrine_author_v1').glob('*.json'))
    cache.write_text(json.dumps({'raw': '{"blocks":[]}'}), encoding='utf-8')
    target = tmp_path / 'data/doctrine_tags/履行.json'
    target.unlink()  # Simulate interruption before the chapter was published.
    assert builder.main() == 0
    assert len(json.loads(target.read_text(encoding='utf-8'))['blocks']) == 2
    assert client.calls == 2
