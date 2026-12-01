"""Offline whole-library audit, including cross-chapter IDs and core limits."""
import argparse
import json
from collections import Counter
from pathlib import Path

from yaojian.doctrine.audit import audit, claim_id_sets
from yaojian.graph.specs import load_claim_specs


def audit_library(directory, vault, claim_ids):
    findings, chapters = [], []
    all_ids, core_counts = Counter(), Counter()
    for path in sorted(directory.glob('*.json')):
        tags = json.loads(path.read_text(encoding='utf-8'))
        note = (vault / tags['source']['note_file']).resolve()
        if not note.is_relative_to(vault.resolve()):
            raise ValueError('source.note_file must stay inside vault')
        chapter_findings = audit(note.read_text(encoding='utf-8'), tags, claim_ids)
        findings.extend({'file': path.name, **f} for f in chapter_findings)
        blocks = tags['blocks']
        all_ids.update(b['id'] for b in blocks)
        for block in blocks:
            if block['core']:
                core_counts.update(set(block['elements']))
        chapters.append({'file': path.name, 'blocks': len(blocks),
                         'core': sum(b['core'] for b in blocks),
                         'self_tests': sum(b['role'] == '自测' for b in blocks),
                         'errors': sum(f['level'] == 'error' for f in chapter_findings),
                         'warnings': sum(f['level'] == 'warn' for f in chapter_findings)})
    for block_id, count in sorted(all_ids.items()):
        if count > 1:
            findings.append({'level': 'error', 'code': 'library_duplicate_id',
                             'block_id': block_id, 'msg': f'count={count}'})
    for element, count in sorted(core_counts.items()):
        if count > 5:
            findings.append({'level': 'error', 'code': 'library_core_limit',
                             'block_id': '', 'msg': f'{element}: count={count}'})
    if not chapters:
        findings.append({'level': 'error', 'code': 'library_empty', 'block_id': '',
                         'msg': 'No tag files found'})
    return {'chapters': chapters, 'core_counts': dict(core_counts), 'findings': findings,
            'errors': sum(f['level'] == 'error' for f in findings),
            'warnings': sum(f['level'] == 'warn' for f in findings)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path)
    parser.add_argument('--vault', required=True, type=Path)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    result = audit_library(args.directory, args.vault, claim_id_sets(load_claim_specs()))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    for chapter in result['chapters']:
        print(json.dumps(chapter, ensure_ascii=False))
    print(f"errors={result['errors']}, warnings={result['warnings']}")
    return int(result['errors'] > 0)


if __name__ == '__main__':
    raise SystemExit(main())
