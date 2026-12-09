"""Position-preserving evidence and conservative seeds for Japanese design objectives."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter

import word_test_spec as word

W = word.W
# These recognize possible objective text, never readiness or correctness.
CONDITION = r'(?:場合|とき|時|際)(?:において|には|に|は)?'
INLINE = re.compile(r'^([^。\n]+?' + CONDITION + r'[、，,])\s*([^。\n]+[。．]?)$')
LEAD = re.compile(CONDITION + r'(?:[、，,:：。])?\s*$')
NORMATIVE = re.compile(r'(?:こと|とする|しなければならない|してはならない|するものとする)[。．]?$')
KANA = re.compile(r'[\u3040-\u30ff]')
REFERENCE_ONLY = re.compile(r'^(?:(?:詳細|仕様|判定基準|結果)は[、，]?)?'
                            r'(?:別紙|別表|付録|添付|参照先|[表図]\s*[0-9０-９])[^。\n]{0,100}'
                            r'(?:参照(?:する)?(?:こと)?|による(?:こと)?|に従う(?:こと)?)[。．]?$')
OBJECTIVE_LABELS = {
    '試験目的': 'purpose', 'テスト目的': 'purpose', '目的': 'purpose',
    '条件': 'conditions', '成立条件': 'conditions', '前提条件': 'preconditions', '事前条件': 'preconditions',
    '入力条件': 'stimuli', '刺激': 'stimuli', 'トリガ': 'stimuli', 'トリガー': 'stimuli',
    '期待結果': 'expected', '期待値': 'expected', '判定基準': 'expected',
}
FOCUS_FIELDS = {'description', 'purpose', 'expected'}
NON_TEXT = {'oMath', 'oMathPara', 'sym', 'drawing', 'pict', 'object', 'altChunk',
            'AlternateContent', 'footnoteReference', 'endnoteReference', 'fldChar', 'fldSimple',
            'vertAlign'}
OMITTED_PARTS = re.compile(r'^word/(?:header\d+|footer\d+|footnotes|endnotes|comments)\.xml$')


def placeholder(text):
    value = unicodedata.normalize('NFKC', word.typed_value(text)).casefold().strip()
    return not value or bool(re.fullmatch(r'[-‐‑–—―ー－/….\s]+|n/?a|未定|tbd', value))


def visible(paragraph, extractor):
    flags = set()
    for node in paragraph.iter():
        name = node.tag.rsplit('}', 1)[-1]
        if name in NON_TEXT:
            flags.add(name)
        if node.tag in word.REVISION_TAGS:
            flags.add('revision')
    if word.strike_on(paragraph) or any(word.strike_on(s) for s in extractor.style_chain(paragraph)):
        return '', flags | {'strikethrough'}
    pieces = []
    for part in word.inline_content(paragraph):
        if isinstance(part, tuple):
            text, struck = part
            if struck:
                flags.add('strikethrough')
            else:
                pieces.append(text)
    return ''.join(pieces), flags


def field_label(cell, extractor):
    value = ' '.join(visible(p, extractor)[0] for p in word.children(cell, W + 'p'))
    key = ' '.join(unicodedata.normalize('NFKC', value).casefold().strip().rstrip(':').split())
    return OBJECTIVE_LABELS.get(key) or word.LABELS.get(key)


def row_cells(row):
    column = int(word.w_value(row, f'{W}trPr/{W}gridBefore') or 0) + 1
    for cell in word.children(row, W + 'tc'):
        yield column, cell
        column += int(word.w_value(cell, f'{W}tcPr/{W}gridSpan') or 1)


def field_records(rows, extractor):
    """Only vertical records. A horizontal ID/Description header is not a requirement."""
    firsts = {}
    ids = []
    for rn, cells in enumerate(rows, 1):
        if len(cells) < 2:
            continue
        first, second = (cell for _, cell in cells[:2])
        label = field_label(first, extractor)
        if label and not field_label(second, extractor):
            firsts[rn] = label
            if label == 'id':
                ids.append(rn)
    if not ids or not FOCUS_FIELDS.intersection(firsts.values()):
        return {}, {}
    roles, records = {}, {}
    for n, start in enumerate(ids):
        stop = ids[n + 1] if n + 1 < len(ids) else len(rows) + 1
        first = 1 if len(ids) == 1 else start
        # Refuse to assign adjacent descriptions to the wrong record.
        if not FOCUS_FIELDS.intersection(firsts.get(r) for r in range(first, stop)):
            continue
        id_cell = rows[start - 1][1][1]
        rid = word.typed_value('\n'.join(visible(p, extractor)[0] for p in word.children(id_cell, W + 'p')))
        for r in range(first, stop):
            records[r] = (start, None if placeholder(rid) else rid)
            if r not in firsts:
                continue
            cells = rows[r - 1]
            i = 0
            while i + 1 < len(cells):
                col, cell = cells[i]
                field = field_label(cell, extractor)
                val_col, val_cell = cells[i + 1]
                if field and not field_label(val_cell, extractor):
                    roles[r, col], roles[r, val_col] = 'label', field
                    i += 2
                else:
                    i += 1
    return roles, records


def inventory(package, document):
    extractor = word.Extractor(package)
    root = word.xml_part(package, word.PART, required=True)
    body = root.find(W + 'body')
    if body is None:
        raise ValueError('No supported Word body')
    units, gaps = {}, []
    heading = None
    def unit(paragraph, ref, role, record, rid):
        nonlocal heading
        raw, flags = visible(paragraph, extractor)
        if flags:
            gaps.append({'ref': ref, 'record': record, 'flags': sorted(flags)})
        if not raw.strip():
            return
        if role == 'body':
            styles = [word.w_value(paragraph, f'{W}pPr/{W}pStyle') or '']
            styles += [word.w_value(s, W + 'name') or '' for s in extractor.style_chain(paragraph)]
            is_toc = (any(re.match(r'^(toc|目次)', s, re.I) for s in styles)
                      or any((link.get(W + 'anchor') or '').startswith('_Toc')
                             for link in paragraph.iter(W + 'hyperlink'))
                      or bool(re.search(r'\t\s*[0-9０-９]+\s*$', raw)))
            if is_toc:
                role = 'toc'
            elif not flags and word.Extractor.heading(extractor, paragraph) and not NORMATIVE.search(raw.strip()):
                role, heading = 'heading', ref
        units[ref] = {'text': raw, 'role': role, 'record': record, 'requirement_id': rid,
                      'heading_ref': heading, 'gaps': sorted(flags)}
        for styled in (paragraph, *extractor.style_chain(paragraph)):
            num = styled.find(f'{W}pPr/{W}numPr')
            if num is not None:
                units[ref]['list'] = {'id': word.w_value(num, W+'numId'), 'level': word.w_value(num, W+'ilvl')}
                break

    def walk(container, prefix='', role='body', record=None, rid=None):
        indexes = Counter()
        for child in word.children(container):
            if child.tag not in (W + 'p', W + 'tbl'):
                continue
            kind = 'P' if child.tag == W + 'p' else 'T'
            indexes[kind] += 1
            ref = f'{prefix}{kind}{indexes[kind]}'
            if kind == 'P':
                unit(child, ref, role, record, rid)
                continue
            rows = [list(row_cells(row)) for row in word.children(child, W + 'tr')]
            roles, records = field_records(rows, extractor) if not prefix else ({}, {})
            for rn, cells in enumerate(rows, 1):
                for col, cell in cells:
                    location = f'{ref}/R{rn}/C{col}'
                    inner_role = roles.get((rn, col), role if prefix else 'table')
                    inner_record, inner_id = record, rid
                    if rn in records:
                        start, inner_id = records[rn]
                        inner_record = f'{ref}/R{start}'
                    if cell.find(f'{W}tcPr/{W}vMerge') is not None:
                        gaps.append({'ref': location, 'record': inner_record, 'flags': ['vertical_merge']})
                    walk(cell, location + '/', inner_role, inner_record, inner_id)

    walk(body)
    for name in package.namelist():
        if OMITTED_PARTS.fullmatch(name):
            gaps.append({'ref': name, 'flags': ['outside_body']})
    # Objects/alternate content outside a visible paragraph may not be visited by the walker.
    if any(node.tag in word.REVISION_TAGS for node in body.iter()):
        gaps.append({'ref': word.PART, 'flags': ['tracked_changes']})
    if any(node.tag == W + 'altChunk' or node.tag.endswith('}AlternateContent') for node in body.iter()):
        gaps.append({'ref': word.PART, 'flags': ['alternate_content']})
    records = {}
    for ref, u in units.items():
        if u['record'] and u['role'] not in {'label', 'table'}:
            fields = records.setdefault(u['record'], {'requirement_id': u['requirement_id'], 'fields': {}})['fields']
            fields.setdefault(u['role'], []).append(ref)
    return {'schema': 'word-test-spec.ja-source/1', 'document': document, 'units': units, 'records': records, 'gaps': gaps}


def citation(ref, quote):
    return {'ref': ref, 'quote': quote}


def packets(refs, units):
    """Split only self-contained rules or a single explicit lead plus parallel result clauses."""
    texts = [units[r]['text'].strip() for r in refs]
    unmixed = all('/T' not in r and not units[r]['gaps'] for r in refs)
    if len(refs) > 1 and unmixed and all(INLINE.fullmatch(t) for t in texts):
        return [[r] for r in refs]
    if len(refs) >= 4 and len(refs) % 2 == 0 and unmixed and all(
        LEAD.search(t) and not re.search(r'ただし|それ以外|上記|前項', t) if i % 2 == 0 else
        NORMATIVE.search(t) and not LEAD.search(t) and not re.search(r'ただし|同様|上記|前項|以下|次の', t)
        and '。' not in t.rstrip('。') for i, t in enumerate(texts)
    ):
        return [refs[i:i+2] for i in range(0, len(refs), 2)]
    if len(refs) > 2 and unmixed and LEAD.search(texts[0]) and all(
        NORMATIVE.search(t) and '。' not in t.rstrip('。') and not LEAD.search(t)
        and not re.search(r'ただし|又は|または|いずれか|それ以外|一方|前項|上記|以下|次の', t) for t in texts[1:]
    ):
        return [[refs[0], r] for r in refs[1:]]
    return [refs]



def initial_draft(source):
    units = source['units']
    groups = {}
    for record, data in source['records'].items():
        fields = data['fields']
        for field in ('purpose', 'description', 'expected'):
            refs = [r for r in fields.get(field, []) if not placeholder(units[r]['text'])]
            if refs:
                groups[record] = refs
                break
    previous = None
    for ref, u in units.items():
        value = u['text'].strip()
        if u['role'] == 'body' and KANA.search(value) and (NORMATIVE.search(value) or INLINE.fullmatch(value)):
            refs = [ref]
            if previous and NORMATIVE.search(value) and not INLINE.fullmatch(value):
                prior = units[previous]
                if (prior['role'] == 'body' and prior['heading_ref'] == u['heading_ref']
                        and int(previous[1:]) + 1 == int(ref[1:]) and not prior['gaps']
                        and LEAD.search(prior['text'].strip())):
                    refs.insert(0, previous)
            groups[ref] = refs
        previous = ref
    objectives = []
    order = {ref: i for i, ref in enumerate(units)}
    for group, members in sorted(groups.items(), key=lambda pair: order[pair[1][0]]):
        field_refs = source['records'].get(group, {}).get('fields', {})
        branches = packets(members, units)
        for refs in branches:
            first = units[refs[0]]
            texts = [units[r]['text'].strip() for r in refs]
            purpose_evidence = [citation(r, t) for r, t in zip(refs, texts)]
            fields = {k: [] for k in ('conditions', 'preconditions', 'stimuli', 'expected', 'constraints', 'interfaces', 'references')}
            notes = []
            # Explicit table fields bind to one record. Do not distribute across multiple branches.
            if len(branches) == 1:
                for key, field in (('conditions','conditions'), ('preconditions','preconditions'), ('stimuli','stimuli'), ('expected','expected'),
                                   ('constraints','constraints'), ('interfaces','output_if'), ('references','reference_id')):
                    fields[key] = [citation(r, units[r]['text'].strip()) for r in field_refs.get(field, [])
                                   if not placeholder(units[r]['text'])]
            elif any(k in field_refs for k in ('conditions', 'preconditions', 'stimuli', 'expected', 'constraints', 'output_if')):
                notes.append('CHECK_SHARED_FIELDS_SCOPE')
            guards, expected = [], []
            if len(refs) == 1 and (m := INLINE.fullmatch(texts[0])):
                guards = [citation(refs[0], m[1])]
                expected = [citation(refs[0], m[2])]
            elif len(refs) == 2 and LEAD.search(texts[0]) and NORMATIVE.search(texts[1]):
                guards, expected = [purpose_evidence[0]], [purpose_evidence[1]]
            elif (len(refs) == 1 and NORMATIVE.search(texts[0]) and '。' not in texts[0].rstrip('。')
                  and not re.search(r'参照|別紙|別表|後述|次のとおり|以下の通り|以下のとおり', texts[0])):
                expected = [purpose_evidence[0]]
            elif not fields['expected']:
                notes.append('REVIEW_CLAUSE_GROUPING')
                if len(refs) == 1 and REFERENCE_ONLY.fullmatch(texts[0]):
                    fields['references'].append(purpose_evidence[0])
                    notes.append('EXPECTED_ONLY_IN_REFERENCE')
            # Keep the authored labels authoritative when present; no inferred missing branch.
            for key, fallback in (('conditions', guards), ('expected', expected)):
                if not fields[key]:
                    fields[key] = fallback
            indirect = [s for s in fields['expected'] if REFERENCE_ONLY.fullmatch(s['quote'].strip())]
            if indirect:
                fields['expected'] = [s for s in fields['expected'] if s not in indirect]
                fields['references'] += [s for s in indirect if s not in fields['references']]
                notes.append('EXPECTED_ONLY_IN_REFERENCE')
            evidence_refs = list(dict.fromkeys([*refs, *(s['ref'] for items in fields.values() for s in items)]))
            if any(units[r]['gaps'] for r in evidence_refs):
                notes.append('CHECK_SOURCE_GAPS')
            oid = 'obj:' + refs[0] + ('..' + refs[-1] if len(refs) > 1 else '')
            objectives.append({'id': oid, 'requirement_id': first['requirement_id'], 'purpose_ja': '\n'.join(texts),
                               'purpose_evidence': purpose_evidence, 'source_refs': evidence_refs, **fields,
                               'review_state': 'DRAFT', 'issues': notes})
    return {'schema': 'word-test-spec.ja-objectives/1', 'document': source['document'], 'language': 'ja',
            'objectives': objectives, 'dispositions': []}
