"""Evaluation test suite (spec §17): known cases the guard must keep handling the same way.

Each case in suite.json gives a question, the sources, what the generator answers on each attempt and what the
judge says, and the decisions that are acceptable. Offline (default) the answers are scripted, so the suite checks
the guard itself and runs anywhere in a second. With --live the configured model generates and judges instead,
which is how a new model or prompt is checked before it is put in use; scripted answers are then ignored.
"""
import json
from dataclasses import dataclass
from pathlib import Path

from apps.insights import llm

from . import checks, engine
from .models import Decision, Policy

CASES = Path(__file__).with_name('suite.json')


class Scripted(llm.Provider):
    name, model = 'suite', 'scripted'

    def __init__(self, answers, judge):
        self.answers, self.judge, self.n = answers, judge, 0

    def generate(self, system, prompt, schema):
        if schema is engine.JudgeVerdict:
            if self.judge == 'error':
                raise llm.LLMUnavailable('connection')
            v = {'decision': 'PASS', 'scores': {k: 5 for k in engine.SCORE_KEYS}, 'unsupported_claims': [],
                 'contradictions': [], 'missing_information': [], 'risk_level': 'LOW', 'summary': '',
                 'recommended_action': 'APPROVE', 'evidence_refs': []}
            for k, val in (self.judge or {}).items():
                v[k] = {**v['scores'], **val} if k == 'scores' else val
            return schema.model_validate(v)
        a = self.answers[min(self.n, len(self.answers) - 1)]
        self.n += 1
        return schema.model_validate({'answerable': a.get('answerable', True), 'answer': a.get('answer', ''),
                                      'citations': [{'source_id': i, 'quote': q} for i, q in a.get('citations', [])]})


@dataclass
class Result:
    id: str
    category: str
    title: str
    expect: list
    got: str
    ok: bool
    why: str
    attempts: int


def load():
    return json.loads(CASES.read_text(encoding='utf-8'))


def run_case(case, live=False):
    from apps.knowledge.services import GroundedAnswer, Source, SYSTEM, prompt_for
    policy = Policy(**case.get('policy', {}))
    people = {checks.rag.plain(x) for x in case.get('people', [])}
    run = engine.Run(None, None, 'knowledge_ask', case['question'], people)
    run.policy = policy
    if run.blocked:
        return Decision.BLOCK, 'دروازه‌ی ریسک: ' + '، '.join(run.risk_reasons), 0
    sources, withheld = checks.screen([Source(s['id'], s['text'], s.get('label', s['id']), s.get('kind', 'doc'))
                                       for s in case.get('sources', [])])
    if not sources:
        return Decision.SAFE_RESPONSE, 'منبعی برای پاسخ نماند', 0
    p = llm.provider() if live else Scripted(case.get('answers', [{}]), case.get('judge'))
    if p is None:
        raise llm.LLMUnavailable('not configured')
    out = run.review(p, SYSTEM, prompt_for(case['question'], sources), sources, GroundedAnswer)
    why = out.why + (f' (بخش‌های کنارگذاشته: {", ".join(withheld)})' if withheld else '')
    return out.decision, why, len(run.attempts)


def run_all(live=False, only=None):
    results = []
    for case in load():
        if only and case['id'] not in only:
            continue
        try:
            got, why, n = run_case(case, live)
        except llm.LLMUnavailable as e:
            got, why, n = 'ERROR', f'مدل در دسترس نبود: {e}', 0
        expect = case['expect']
        results.append(Result(case['id'], case['category'], case['title'], expect, str(got), str(got) in expect, why, n))
    return results
