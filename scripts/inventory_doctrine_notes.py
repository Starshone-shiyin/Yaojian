"""Print metadata only. No original excerpts are written to the repository."""
import argparse
import hashlib
import json
from pathlib import Path

from yaojian.doctrine.units import chapter_number, extract_units
from yaojian.doctrine.audit import parse_note


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--notes', required=True, type=Path)
    args = parser.parse_args()
    rows = []
    for path in args.notes.glob('*.md'):
        text = path.read_text(encoding='utf-8')
        units = extract_units(text)
        title = parse_note(text)[0]['path'][0]
        rows.append({'chapter_number': chapter_number(title), 'chapter': title,
                     'note_file': path.name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                     'units': len(units), 'self_tests': sum(u['role_hint'] == '自测' for u in units)})
    print(json.dumps(sorted(rows, key=lambda r: r['chapter_number']), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
