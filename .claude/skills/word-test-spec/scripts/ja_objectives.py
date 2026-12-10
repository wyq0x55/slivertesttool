#!/usr/bin/env python3
"""Prepare or check source-grounded Japanese test objectives from a local Word specification."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

# Isolated Python (-I) omits the script directory; load only our bundled siblings.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import word_test_spec as word
from ja_spec_source import initial_draft, inventory, placeholder

FIELDS = ('conditions', 'preconditions', 'stimuli', 'expected', 'constraints', 'interfaces', 'references')
ELIGIBLE = {'body', 'table', 'description', 'purpose', 'conditions', 'preconditions', 'stimuli', 'expected'}
SCHEMA = 'word-test-spec.ja-objectives/1'
STATES = {'DRAFT', 'TEXT_CHECKED', 'AMBIGUOUS'}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def array(value, where):
    require(isinstance(value, list), where + ' must be an array')
    return value


def text(value, where):
    require(isinstance(value, str) and value.strip(), where + ' is missing')
    return value


def keys(value, allowed, where):
    require(isinstance(value, dict), where + ' must be an object')
    extra = value.keys() - set(allowed)
    require(not extra, where + ': unsupported field(s): ' + ', '.join(sorted(extra)))


def fresh(path):
    require(not path.exists() and not path.is_symlink(), f'Output exists: {path}. Choose a fresh location.')


def dump(path, data):
    with path.open('x', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')


def read_json(path):
    def unique(items):
        result = {}
        for key, value in items:
            require(key not in result, 'Duplicate JSON key: ' + key)
            result[key] = value
        return result
    with path.open(encoding='utf-8-sig') as f:
        return json.load(f, object_pairs_hook=unique)


def source_for(path):
    with word.open_docx(path) as (package, digest):
        return inventory(package, {'filename': path.name, 'sha256': digest, 'part': word.PART})


def objective(o, units, incomplete):
    keys(o, ('id', 'requirement_id', 'requirement_id_source', 'source_refs', 'purpose_ja', 'purpose_evidence',
             *FIELDS, 'review_state', 'issues', 'text_findings'), 'objective')
    oid = text(o.get('id'), 'objective.id')
    refs = array(o.get('source_refs'), oid + '.source_refs')
    require(refs and all(isinstance(r, str) and r in units for r in refs) and len(set(refs)) == len(refs),
            oid + ': unknown, empty or duplicate source refs')
    require(any(units[r]['role'] in ELIGIBLE for r in refs), oid + ': missing behavior source')

    def cite(s):
        keys(s, ('ref', 'quote'), oid + '.citation')
        ref, quote = text(s.get('ref'), 'citation.ref'), text(s.get('quote'), 'citation.quote')
        require(ref in refs and quote in units[ref]['text'], oid + ': quote mismatch at ' + ref)
        return ref

    text(o.get('purpose_ja'), oid + '.purpose_ja')
    require(array(o.get('purpose_evidence'), oid + '.purpose_evidence'), oid + ': missing purpose evidence')
    for s in o['purpose_evidence']:
        require(units[cite(s)]['role'] in ELIGIBLE, oid + ': purpose based only on metadata')
    records = {units[r]['record'] for r in refs if units[r]['record']}
    require(len(records) <= 1, oid + ': distinct requirement records; keep separate objectives')
    rids = {units[r]['requirement_id'] for r in refs if units[r]['requirement_id']}
    rid = o.get('requirement_id')
    require('requirement_id' in o and (rid is None or isinstance(rid, str) and rid.strip()),
            oid + ': requirement_id must be text or null')
    require(len(rids) <= 1 and (not rids or rids == {rid}), oid + ': requirement ID conflicts with source')
    if o.get('requirement_id_source') is not None:
        s = o['requirement_id_source']
        cite(s)
        require(s['quote'] == rid, oid + ': requirement ID citation mismatch')
    elif rid and not rids:
        raise ValueError(oid + ': no source for requirement ID')
    for name in FIELDS:
        for s in array(o.get(name), oid + '.' + name):
            cite(s)
    require(o.get('review_state') in STATES, oid + ': invalid text review_state')
    for issue in array(o.get('issues'), oid + '.issues'):
        text(issue, oid + '.issue')
    require(o['review_state'] != 'AMBIGUOUS' or bool(o['issues']), oid + ': ambiguous review needs an issue')
    findings = ['NO_STATED_' + field for key, field in (('stimuli','STIMULUS'), ('preconditions','PRECONDITION'),
                ('expected','EXPECTED_RESULT')) if not o[key]]
    if any(units[r]['gaps'] or units[r]['record'] in incomplete for r in refs):
        findings.append('CHECK_ORIGINAL_OBJECT_OR_LAYOUT')
    if o['review_state'] == 'AMBIGUOUS':
        findings.append('TEXT_INTERPRETATION_UNRESOLVED')
    return {**o, 'text_findings': findings}


def checked(source, draft):
    keys(draft, ('schema', 'language', 'document', 'objectives', 'dispositions', 'coverage'), 'draft')
    require(draft.get('schema') == SCHEMA and draft.get('language') == 'ja'
            and draft.get('document') == source['document'], 'Draft schema, language or source document mismatch')
    units = source['units']
    incomplete = {g['record'] for g in source['gaps'] if g.get('record')}
    objectives = [objective(o, units, incomplete) for o in array(draft.get('objectives'), 'objectives')]
    require(len({o['id'] for o in objectives}) == len(objectives), 'Duplicate objective ID')
    eligible = {ref for ref, u in units.items() if u['role'] in ELIGIBLE and not placeholder(u['text'])}
    cited = {r for o in objectives for r in o['source_refs']}
    disposed = set()
    dispositions = array(draft.get('dispositions'), 'dispositions')
    for d in dispositions:
        keys(d, ('ref', 'kind', 'reason_ja'), 'disposition')
        r = text(d.get('ref'), 'disposition.ref')
        require(r in eligible and r not in cited and r not in disposed, 'Duplicate, conflicting or unknown disposition: '+r)
        require(d.get('kind') in ('CONTEXT_ONLY', 'NOT_A_REQUIREMENT'), 'Invalid disposition: ' + r)
        text(d.get('reason_ja'), 'disposition.reason_ja')
        disposed.add(r)
    represented = {units[r]['record'] for r in cited}
    cov = {'source_units': len(units), 'roles': dict(Counter(u['role'] for u in units.values())),
           'candidate_or_unclassified_units': len(eligible), 'cited_units': len(eligible & cited),
           'dispositioned_units': len(disposed), 'unassigned_refs': sorted(eligible - cited - disposed),
           'field_records_without_candidates': [r for r in source['records'] if r not in represented],
           'source_gaps': source['gaps'],
           'note': 'A paragraph citation does not prove that every clause or visual element was extracted.'}
    return {**draft, 'objectives': objectives, 'coverage': cov}


def summary(report):
    cov = report['coverage']
    return {'objective_rows': len(report['objectives']),
            'text_review_counts': dict(Counter(o['review_state'] for o in report['objectives'])),
            'with_quoted_expectation': sum(bool(o['expected']) for o in report['objectives']),
            'unassigned_units': len(cov['unassigned_refs']), 'source_gap_entries': len(cov['source_gaps']),
            'field_records_without_candidates': len(cov['field_records_without_candidates'])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    prepare = commands.add_parser('prepare', help='Inventory a local DOCX and seed structured objective drafts')
    check = commands.add_parser('check', help='Verify a reviewed objective list against the original DOCX')
    for p in (prepare, check):
        p.add_argument('source', type=Path)
        p.add_argument('--out', required=True, type=Path, help='New directory (prepare) or new JSON file (check)')
    check.add_argument('--draft', required=True, type=Path)
    args = parser.parse_args()
    try:
        fresh(args.out)
        source = source_for(args.source)
        draft = initial_draft(source) if args.command == 'prepare' else read_json(args.draft)
        report = checked(source, draft)
        if args.command == 'prepare':
            args.out.mkdir()
            dump(args.out / 'source.json', source)
            dump(args.out / 'draft.json', {**draft, 'objectives': report['objectives']})
            dump(args.out / 'coverage.json', report['coverage'])
        else:
            dump(args.out, report)
        print(json.dumps(summary(report), ensure_ascii=True))
    except (BadZipFile, ParseError, OSError, RecursionError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, 'ja-objectives: ' + str(exc) + '\n')


if __name__ == '__main__':
    main()
