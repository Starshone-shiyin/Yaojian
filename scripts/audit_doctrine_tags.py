"""Audit local tags without copying note text into reports or Git."""
import argparse
import json
from pathlib import Path

from yaojian.doctrine.audit import audit, claim_id_sets
from yaojian.graph.specs import load_claim_specs


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('tags', type=Path)
    parser.add_argument('--vault', required=True, type=Path)
    args = parser.parse_args()
    tags = json.loads(args.tags.read_text(encoding='utf-8'))
    note = (args.vault / tags['source']['note_file']).resolve()
    if not note.is_relative_to(args.vault.resolve()):
        parser.error('source.note_file 必须位于 vault 内')
    findings = audit(note.read_text(encoding='utf-8'), tags, claim_id_sets(load_claim_specs()))
    for finding in findings:
        print(json.dumps(finding, ensure_ascii=False))
    errors = sum(f['level'] == 'error' for f in findings)
    print(f'errors={errors}, warnings={len(findings) - errors}')
    return int(errors > 0)


if __name__ == '__main__':
    raise SystemExit(main())
