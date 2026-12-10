"""Synthetic local Word documents; the objective workflow requires no platform or model."""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.sax.saxutils import escape
from zipfile import ZipFile

SCRIPTS = Path(__file__).resolve().parents[1] / '.claude/skills/word-test-spec/scripts'
CLI, LEGACY = SCRIPTS/'ja_objectives.py', SCRIPTS/'word_test_spec.py'
REVIEW = SCRIPTS/'ja_review.py'
W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def p(s):
    return '<w:p><w:r><w:t xml:space="preserve">' + escape(s) + '</w:t></w:r></w:p>'


def row(*cells):
    return '<w:tr>' + ''.join('<w:tc>'+c+'</w:tc>' for c in cells) + '</w:tr>'


def table(*rows):
    return '<w:tbl>' + ''.join(rows) + '</w:tbl>'


def record(rid, body, *rows):
    return table(row(p('ID'),p('ID;;'+rid)), row(p('Description'),body), *rows)


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return path


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


class ObjectiveSkillTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.doc = self.root/'仕様.docx'
        self.n = 0

    def document(self, xml):
        with ZipFile(self.doc,'w') as f:
            f.writestr('word/document.xml',f'<w:document xmlns:w="{W}"><w:body>{xml}</w:body></w:document>')

    def cli(self,*args,ok=True,script=CLI):
        r = subprocess.run([sys.executable,'-B','-X','utf8','-I',str(script),*map(str,args)],
                           capture_output=True,encoding='utf-8')
        if ok:
            self.assertEqual(r.returncode,0,r.stderr)
            return json.loads(r.stdout)
        self.assertNotEqual(r.returncode,0,r.stdout)
        self.assertNotIn('Traceback',r.stderr)
        return r.stderr

    def prepare(self, xml):
        self.document(xml)
        self.n += 1
        out = self.root/f'new{self.n}'
        self.cli('prepare',self.doc,'--out',out)
        return load(out/'draft.json'), load(out/'source.json'), load(out/'coverage.json')

    def check(self,draft,ok=True):
        self.n += 1
        out = self.root/f'out{self.n}.json'
        result = self.cli('check',self.doc,'--draft',save(self.root/'edited.json',draft),'--out',out,ok=ok)
        return load(out) if ok else result

    def test_guard_is_not_stimulus_and_precision_is_verbatim(self):
        a,b='0 ≦ A < 1.00 ms の場合、','Bを更新しないこと。'
        draft,source,cov=self.prepare(record('REQ',p(a)+p(b),row(p('出力I/F'),p('N/A'))))
        o,=draft['objectives']
        self.assertEqual(o['conditions'],[{'ref':'T1/R2/C2/P1','quote':a}])
        self.assertEqual(o['expected'],[{'ref':'T1/R2/C2/P2','quote':b}])
        self.assertEqual([o[k] for k in ('preconditions','stimuli','interfaces')],[[],[],[]])
        self.assertIn('output_if',source['records']['T1/R1']['fields'])
        self.assertEqual(cov['unassigned_refs'],[])
        self.assertEqual(o['review_state'],'DRAFT')
        o.update(review_state='TEXT_CHECKED',purpose_ja='条件成立時にBを更新しないことを確認する。')
        self.assertEqual(self.check(draft)['objectives'][0]['purpose_evidence'],o['purpose_evidence'])

    def test_explicit_fields_not_thresholds_from_metadata(self):
        pairs=[('要求ID','D-4'),('試験目的','出力の状態を確認する。'),('前提条件','初期状態はA。'),
               ('トリガー','入力イベントE'),('期待結果','出力が0になる。'),('制約','連続して2周期'),
               ('出力I/F','表示要求'),('参照ID','REF;;R-3')]
        draft,_,_=self.prepare(table(*(row(p(k),p(v)) for k,v in pairs)))
        o,=draft['objectives']
        self.assertEqual(o['requirement_id'],'D-4')
        self.assertEqual([o[k][0]['quote'] for k in ('preconditions','stimuli','expected','constraints','interfaces','references')],
                         [v for _,v in pairs[2:]])
        self.assertEqual(o['conditions'],[])
        self.assertEqual(o['text_findings'],[])

    def test_reference_only_or_absent_does_not_synthesize_expected(self):
        draft,_,_=self.prepare(record('X',p('条件成立の場合、別紙を参照すること。'))+
                               record('Y',p('期待動作は後述。'))+record('Z',p('別紙参照。')))
        for o in draft['objectives']:
            self.assertEqual(o['expected'],[])
            self.assertIn('NO_STATED_EXPECTED_RESULT',o['text_findings'])
            self.assertTrue(o['purpose_evidence'])
        self.assertEqual(draft['objectives'][0]['references'][0]['quote'],'別紙を参照すること。')

    def test_alternating_and_ambiguous_conditions(self):
        a,b='A=1の場合、','A=2の場合、'
        yes,no='Bを設定すること。','Bを設定しないこと。'
        draft,_,_=self.prepare(record('X',''.join(map(p,[a,yes,b,no]))))
        self.assertEqual([(o['conditions'][0]['quote'],o['expected'][0]['quote']) for o in draft['objectives']],
                         [(a,yes),(b,no)])
        draft,_,_=self.prepare(record('X',''.join(map(p,[a,yes,'それ以外の場合、',no]))))
        o,=draft['objectives']
        self.assertIn('それ以外の場合、',o['purpose_ja'])
        self.assertEqual(len(o['purpose_evidence']),4)
        self.assertEqual(o['expected'],[])

    def test_two_incompatible_results_neither_wins(self):
        s1,s2='Aの場合、Bを1にすること。','Aの場合、Bを0にすること。'
        draft,_,_=self.prepare(record('R',p(s1)+p(s2)))
        rows=draft['objectives']
        self.assertEqual([o['expected'][0]['quote'] for o in rows],['Bを1にすること。','Bを0にすること。'])
        self.assertEqual(len({o['purpose_evidence'][0]['ref'] for o in rows}),2)
        for o in rows:
            o.update(review_state='AMBIGUOUS',issues=['同一条件だが期待値が異なる。'])
        self.assertTrue(all('TEXT_INTERPRETATION_UNRESOLVED' in o['text_findings']
                            for o in self.check(draft)['objectives']))

    def test_body_discards_toc_not_unmatched_cells(self):
        glossary=table(row(p('番号'),p('ID'),p('Description')),row(p('1'),p('NAME'),p('用語')))
        nested=table(row(p('端子'),p('値')),row(p('A'),p('0≦A')))
        draft,src,cov=self.prepare(p('目次\t5')+glossary+p('入力がない場合、')+p('変化しないこと。')+
                                   record('ONE',nested))
        prose,complex_=draft['objectives'][0],draft['objectives'][1]
        by_id={o['requirement_id']:o for o in (prose,complex_)}
        self.assertEqual(by_id[None]['source_refs'],['P2','P3'])
        self.assertTrue(all('/T1/' in r for r in by_id['ONE']['source_refs']))
        self.assertEqual(src['units']['P1']['role'],'toc')
        self.assertIn('T1/R1/C3/P1',cov['unassigned_refs'])
        self.assertNotIn('P1',cov['unassigned_refs'])
        self.assertIn('0≦A',by_id['ONE']['purpose_ja'])

    def test_repeated_fields_do_not_lose_requirements(self):
        data=table(row(p('要求ID'),p('R1')),row(p('説明'),p('保持すること。')),
                   row(p('要求ID'),p('R2')),row(p('説明'),p('変化しないこと。')))
        draft,_,cov=self.prepare(data)
        self.assertEqual([o['requirement_id'] for o in draft['objectives']],['R1','R2'])
        self.assertEqual(cov['field_records_without_candidates'],[])

    def test_images_and_struck_content_stay_gaps(self):
        deleted='<w:p><w:r><w:rPr><w:strike/></w:rPr><w:t>削除された要件。</w:t></w:r></w:p>'
        image='<w:p><w:r><w:drawing/></w:r></w:p>'
        draft,_,cov=self.prepare(record('OLD',deleted)+record('A',p('要求Aを記録すること。')+image)+
                                 record('B',p('要求Bを記録すること。')))
        a,b=draft['objectives']
        self.assertIn('CHECK_ORIGINAL_OBJECT_OR_LAYOUT',a['text_findings'])
        self.assertNotIn('CHECK_ORIGINAL_OBJECT_OR_LAYOUT',b['text_findings'])
        self.assertEqual(cov['field_records_without_candidates'],['T1/R1'])
        self.assertTrue(any('drawing' in g['flags'] for g in cov['source_gaps']))
        self.assertNotIn('削除された要件',json.dumps(draft,ensure_ascii=False))

    def test_readiness_is_neither_input_nor_output(self):
        draft,_,_=self.prepare(record('X',p('SILSでは検証できない。')))
        text_row,=self.check(draft)['objectives']
        self.assertEqual(text_row['purpose_evidence'][0]['quote'],'SILSでは検証できない。')
        serialized=json.dumps(text_row)
        for key in ('TESTABLE','NOT_TESTABLE_SILS','capability','feasibility','scope_confirmed','execution','"sils"'):
            self.assertNotIn(key,serialized)
        draft['objectives'][0]['sils']={'status':'TESTABLE'}
        self.assertIn('unsupported field',self.check(draft,ok=False))
        self.assertIn('unrecognized arguments',self.cli('prepare',self.doc,'--out',self.root/'p',
                                                       '--profile','made-up.json',ok=False))

    def test_hash_exact_quote_id_and_output_protections(self):
        draft,_,_=self.prepare(record('R',p('Aが1の場合、Bを0にすること。'))+p('用語説明'))
        draft['dispositions']=[{'ref':'P1','kind':'NOT_A_REQUIREMENT','reason_ja':'用語定義。'}]
        self.assertEqual(self.check(draft)['coverage']['unassigned_refs'],[])
        o,=draft['objectives']
        o['expected'][0]['quote']='Bを1にすること。'
        self.assertIn('quote mismatch',self.check(draft,ok=False))
        o['expected']=[]
        o['requirement_id']='OTHER'
        self.assertIn('conflicts with source',self.check(draft,ok=False))
        self.document(p('別版である。'))
        self.assertIn('document mismatch',self.check(draft,ok=False))
        self.assertIn('Output exists',self.cli('prepare',self.doc,'--out',self.root/'new1',ok=False))

    def test_duplicate_or_ungrounded_rows_fail(self):
        draft,_,_=self.prepare(p('状態を保持すること。'))
        row_=draft['objectives'][0]
        self.assertIsNone(row_['requirement_id'])
        row_['requirement_id']='MADE-UP'
        self.assertIn('no source for requirement ID',self.check(draft,ok=False))
        row_['requirement_id']=None
        draft['objectives'].append(copy.deepcopy(row_))
        self.assertIn('Duplicate objective ID',self.check(draft,ok=False))

    def test_existing_v1_cli_search_and_get(self):
        self.document(record('X',p('出力を保持すること。')))
        before=self.doc.read_bytes()
        bundle=self.root/'bundle'
        self.assertEqual(self.cli('extract',self.doc,'--out',bundle,script=LEGACY)['schema_version'],1)
        self.assertEqual(self.cli('get',bundle,'--id','X',script=LEGACY)['item']['id'],'X')
        self.assertEqual(self.cli('search',bundle,'--query','保持',script=LEGACY)['total_matches'],1)
        self.cli('prepare',self.doc,'--out',self.root/'check')
        self.assertEqual(self.doc.read_bytes(),before)

    def review_inputs(self):
        draft, _, _ = self.prepare(record('G', p('入力がない場合、') + p('変化しないこと。')) +
                                   record('B', p('入力値Aを保持すること。')) + p('用語集'))
        base = save(self.root/'base.json', draft)
        packets, replies = self.root/'packets', self.root/'replies'
        self.cli('pack', self.doc, '--draft', base, '--out', packets, script=REVIEW)
        keys = [r['key'] for r in load(packets/'index.json')['rows']]
        self.assertEqual(len(keys), 2)
        replies.mkdir()
        return base, packets, replies, keys

    def merge_replies(self, base, replies, name='merged.json', ok=True):
        return self.cli('merge', self.doc, '--draft', base, '--responses', replies,
                        '--out', self.root/name, script=REVIEW, ok=ok)

    def test_partial_compact_edit_preserves_schema_draft_state_and_untouched_rows(self):
        base, packets, replies, (a, _) = self.review_inputs()
        item = load(packets/(a+'.json'))
        i = item['fields']['expected'][0]
        save(replies/(a+'.json'), {'key':a, 'decision':'EDIT', 'fields':{'expected':[{'at':i,'quote':'変化しない'}]}})
        counts = self.merge_replies(base, replies)
        self.assertEqual(counts['reply_counts'], {'EDIT':1})
        self.assertEqual(counts['unanswered_packets'], 1)
        out = load(self.root/'merged.json')
        orig = load(base)
        self.assertEqual(out['schema'], orig['schema'])
        self.assertEqual(out['objectives'][0]['review_state'], 'DRAFT')
        self.assertEqual(out['objectives'][0]['expected'], [{'ref':'T1/R2/C2/P2','quote':'変化しない'}])
        self.assertEqual(out['objectives'][1], orig['objectives'][1])
        self.assertEqual(out['coverage']['unassigned_refs'], ['P1'])
        self.assertEqual(self.check(out), out)

    def test_keep_and_uncertain_are_not_model_approval_and_revisions_bind_to_row(self):
        base, packets, replies, (a, b) = self.review_inputs()
        save(replies/(a+'.json'), {'key':a, 'decision':'KEEP'})
        save(replies/(b+'.json'), {'key':b, 'decision':'UNSURE', 'issue':'文の範囲を原文で確認する。'})
        self.merge_replies(base, replies)
        out = load(self.root/'merged.json')
        self.assertEqual([r['review_state'] for r in out['objectives']], ['DRAFT','AMBIGUOUS'])
        arg = self.root/'after'
        self.cli('pack', self.doc, '--draft', self.root/'merged.json', '--out', arg, script=REVIEW)
        self.assertEqual(load(arg/'index.json')['skipped'], [{'id':out['objectives'][1]['id'],'reason':'EXISTING_REVIEW'}])
        changed = load(base)
        changed['objectives'][0]['purpose_ja'] += '再確認。'
        save(base, changed)
        self.assertIn('stale', self.merge_replies(base, replies, 'stale.json', ok=False))
        self.assertFalse((self.root/'stale.json').exists())

    def test_reject_bad_edits_without_partial_outputs(self):
        base, _, replies, (a,b) = self.review_inputs()
        save(replies/(a+'.json'), {'key':a, 'decision':'KEEP'})
        for reply in (
            {'key':b,'decision':'EDIT','fields':{'expected':[True]}},
            {'key':b,'decision':'EDIT','fields':{'expected':[999]}},
            {'key':b,'decision':'EDIT','fields':{'expected':[{'at':0,'quote':'not from doc'}]}},
            {'key':b,'decision':'EDIT','fields':{'purpose_evidence':[]}},
            {'key':b,'decision':'EDIT','fields':{'purpose_ja':'保持を確認する。'}},
            {'key':b,'decision':'UNSURE','issue':' '},
            {'key':b,'decision':'KEEP','fields':{}},
            {'key':a,'decision':'KEEP'},
            {'key':b,'decision':'EDIT','review_state':'TEXT_CHECKED'},
            {'key':b,'decision':'EDIT','fields':{'testability':[]}},
        ):
            with self.subTest(reply=reply):
                save(replies/(b+'.json'), reply)
                self.merge_replies(base, replies, ok=False)
                self.assertFalse((self.root/'merged.json').exists())

    def test_bounded_packets_expose_oversize_and_ambiguous_requires_reason(self):
        base, _, _, _ = self.review_inputs()
        small = self.root/'small'
        result = self.cli('pack', self.doc, '--draft', base, '--out', small, '--max-chars','128',script=REVIEW)
        self.assertEqual(result, {'eligible_packets':0,'skipped_rows':2})
        self.assertEqual({r['reason'] for r in load(small/'index.json')['skipped']}, {'TOO_LARGE_FOR_PACKET'})
        original = load(base)
        original['objectives'][0].update(review_state='AMBIGUOUS',issues=[])
        self.assertIn('needs an issue', self.check(original, ok=False))


if __name__ == '__main__':
    unittest.main()
