#!/usr/bin/env python3
"""Create bounded, offline Japanese objective-review packets and apply sparse proposals."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ja_objectives as ja

CITATIONS = ('purpose_evidence', *ja.FIELDS)
SCHEMA = 'word-test-spec.ja-review/1'
DEFAULT_LIMIT = 7000


def compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def packet(source, row):
    # Bind the reply to the complete checked input row and exact original document.
    digest = hashlib.sha256(compact([SCHEMA, source['document'], row]).encode()).hexdigest()[:24]
    opts = []
    lookup = {}

    def option(citation):
        key = citation['ref'], citation['quote']
        if key not in lookup:
            lookup[key] = len(opts)
            opts.append({'ref': key[0], 'quote': key[1], 'role': source['units'][key[0]]['role']})
        return lookup[key]

    fields = {field: [option(c) for c in row[field]] for field in CITATIONS}
    for ref in row['source_refs']:
        unit = source['units'][ref]
        if unit['text'].strip():
            option({'ref': ref, 'quote': unit['text']})
    return {'schema': SCHEMA, 'key': digest, 'purpose_ja': row['purpose_ja'], 'fields': fields,
            'evidence': opts, 'text_findings': row['text_findings'], 'issues': row['issues']}


def plan(source, report, limit):
    ja.require(128 <= limit <= 32000, '--max-chars must be between 128 and 32000')
    available, skipped = {}, []
    for row in report['objectives']:
        if row['review_state'] != 'DRAFT':
            skipped.append({'id': row['id'], 'reason': 'EXISTING_REVIEW'})
            continue
        item = packet(source, row)
        key = item['key']
        if len(compact(item)) > limit:
            skipped.append({'id': row['id'], 'reason': 'TOO_LARGE_FOR_PACKET'})
            continue
        ja.require(key not in available, 'Duplicate packet key')
        available[key] = row, item
    return available, skipped


def write_packets(out, available, skipped):
    out.mkdir()
    for key, (_, item) in available.items():
        with (out / (key + '.json')).open('x', encoding='utf-8') as f:
            f.write(compact(item) + '\n')
    ja.dump(out/'index.json', {'schema': SCHEMA, 'rows': [{'key': k, 'id': r['id']} for k, (r, _) in available.items()],
                              'skipped': skipped})


def patch(row, item, reply):
    ja.keys(reply, ('key', 'decision', 'purpose_ja', 'fields', 'issue'), 'reply')
    ja.require(reply.get('key') == item['key'], 'Reply key does not match packet')
    decision = reply.get('decision')
    body = set(reply) - {'key', 'decision'}
    if decision == 'KEEP':
        ja.require(not body, 'KEEP must not include changes')
        return row
    if decision == 'UNSURE':
        ja.require(body == {'issue'}, 'UNSURE needs an issue and no changes')
        issue = ja.text(reply['issue'], 'reply.issue')
        return {**row, 'review_state': 'AMBIGUOUS', 'issues': list(dict.fromkeys([*row['issues'], issue]))}

    ja.require(decision == 'EDIT' and 'issue' not in body, 'Expected KEEP, EDIT, or UNSURE')
    fields = reply.get('fields', {})
    ja.keys(fields, CITATIONS, 'reply.fields')
    ja.require(fields or 'purpose_ja' in reply, 'EDIT needs a purpose or field edit')
    result = dict(row)
    if 'purpose_ja' in reply:
        result['purpose_ja'] = ja.text(reply['purpose_ja'], 'reply.purpose_ja')
    for field, choices in fields.items():
        cites = []
        for c in ja.array(choices, field):
            index, quote = c, None
            if isinstance(c, dict):
                ja.require(set(c) == {'at', 'quote'}, 'Span needs at and quote')
                index, quote = c['at'], ja.text(c['quote'], 'span.quote')
            ja.require(type(index) is int and 0 <= index < len(item['evidence']), 'Invalid evidence number')
            evidence = item['evidence'][index]
            if quote is not None:
                ja.require(quote in evidence['quote'], 'Proposed quote is not an exact source substring')
            citation = {'ref': evidence['ref'], 'quote': evidence['quote'] if quote is None else quote}
            ja.require(citation not in cites, 'Repeated citation in field')
            cites.append(citation)
        result[field] = cites
    ja.require(result != row, 'EDIT makes no change; use KEEP')
    return result  # model agreement is never TEXT_CHECKED


def merge(source, report, available, responses):
    ja.require(responses.is_dir(), '--responses must be a directory of reply JSON files')
    replacements, decisions = {}, Counter()
    for f in sorted(responses.glob('*.json')):
        key = f.stem
        ja.require(key in available, 'Unknown, stale, or ineligible packet: ' + key)
        row, item = available[key]
        reply = ja.read_json(f)
        replacements[row['id']] = patch(row, item, reply)
        decisions[reply['decision']] += 1
    ja.require(decisions, 'No reply JSON files')
    edited = [replacements.get(row['id'], row) for row in report['objectives']]
    return ja.checked(source, {**report, 'objectives': edited}), dict(decisions)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest='command', required=True)
    create = sub.add_parser('pack', help='Split a checked objective draft into one compact packet per eligible row')
    apply = sub.add_parser('merge', help='Verify sparse local replies and produce a new, complete objective report')
    for p in (create, apply):
        p.add_argument('source', type=Path)
        p.add_argument('--draft', type=Path, required=True)
        p.add_argument('--out', type=Path, required=True)
        p.add_argument('--max-chars', type=int, default=DEFAULT_LIMIT, help='Maximum compact JSON chars per input packet')
    apply.add_argument('--responses', type=Path, required=True)
    args = cli.parse_args()
    try:
        ja.fresh(args.out)
        source = ja.source_for(args.source)
        original = ja.checked(source, ja.read_json(args.draft))
        ready, skipped = plan(source, original, args.max_chars)
        if args.command == 'pack':
            write_packets(args.out, ready, skipped)
            result = {}
        else:
            report, decisions = merge(source, original, ready, args.responses)
            ja.dump(args.out, report)
            result = {**ja.summary(report), 'reply_counts': decisions,
                      'unanswered_packets': len(ready) - sum(decisions.values())}
        print(json.dumps({**result, 'eligible_packets': len(ready), 'skipped_rows': len(skipped)}))
    except (BadZipFile, ParseError, OSError, RecursionError, ValueError, TypeError, KeyError) as exc:
        cli.exit(1, 'ja-review: ' + str(exc) + '\n')


if __name__ == '__main__':
    main()
