import json
import runpy
from pathlib import Path

import pytest


audit_library = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                                  'scripts/audit_doctrine_library.py'))['audit_library']


def test_cross_chapter_core_limit_and_duplicate_ids(tmp_path):
    vault = tmp_path / 'vault'
    tags_dir = tmp_path / 'tags'
    vault.mkdir()
    tags_dir.mkdir()
    (vault / 'note.md').write_text('# 标题\n手写测试段落\n', encoding='utf-8')
    for chapter in range(2):
        blocks = [{'id': 'shared' if n == 0 else f'{chapter}-{n}', 'anchor': '标题 > 第1段',
                   'pages': [], 'role': '判断标准', 'concepts': ['测试要件'], 'articles': [],
                   'elements': ['element'], 'claims': ['claim'], 'card': '测试规则。',
                   'relations': [], 'source_type': '教材', 'stance': '教材观点', 'core': True}
                  for n in range(3)]
        (tags_dir / f'{chapter}.json').write_text(json.dumps({
            'source': {'book': '手写', 'chapter': '测试', 'note_file': 'note.md'},
            'blocks': blocks}), encoding='utf-8')
    result = audit_library(tags_dir, vault, {'claim': {'element'}})
    assert result['core_counts'] == {'element': 6}
    assert result['errors'] == 2
    assert {f['code'] for f in result['findings'] if f['level'] == 'error'} == {
        'library_duplicate_id', 'library_core_limit'}


def test_library_rejects_paths_outside_vault(tmp_path):
    (tmp_path / 'tag.json').write_text(json.dumps({
        'source': {'note_file': '../outside.md'}}), encoding='utf-8')
    with pytest.raises(ValueError, match='inside vault'):
        audit_library(tmp_path, tmp_path, {})


def test_empty_library_is_error(tmp_path):
    assert audit_library(tmp_path, tmp_path, {})['findings'][0]['code'] == 'library_empty'
