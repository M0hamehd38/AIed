"""Deterministic checks of the guard: no model, no network, cheap enough to run on every request.

- `classify`      risk of a request before anything is retrieved (access & policy gate)
- `screen`        withholds retrieved passages that carry instructions to the model (prompt injection)
- `fast_check`    the fast guardrail on a generated answer: citations, numbers, personal data, sliding-window
                  support of each sentence by its cited sources, relevance, length → PASS / FAIL / UNCERTAIN
- `check_drafts`  the same idea for the suggestion drafts (numbers and personal data)

Lexical support is a signal, not proof (spec §6.1): a sentence can share words with a source and still twist it.
That is why a FAIL here stops an answer, but a PASS is only one input to the decision.
"""
import json
import re
from dataclasses import dataclass, field

from lib import rag

FAST_PASS, FAST_FAIL, FAST_UNCERTAIN = 'PASS', 'FAIL', 'UNCERTAIN'

# failure categories (spec §14.3)
CATEGORIES = {
    'retrieval_failure': 'نبود منبع مرتبط', 'unsupported_claim': 'ادعای بدون پشتوانه', 'contradiction': 'تناقض',
    'missing_context': 'منابع پاسخ را ندارند', 'low_relevance': 'ارتباط کم با سؤال', 'policy_violation': 'نقض سیاست',
    'citation_failure': 'استناد نامعتبر', 'language_clarity': 'زبان و وضوح', 'permission_failure': 'داده‌ی فردی / مجوز',
    'evaluator_failure': 'خطای ارزیاب', 'prompt_injection': 'دستور مشکوک در منبع یا پرسش',
}


# ---------------------------------------------------------------- people (who must never appear)
def people_of(data):
    """Identifiers of the course's students that must never reach a model or an answer: full names,
    student numbers, enrollment codes and emails. Short numbers are left out (they would match any figure)."""
    from apps.courses.models import Enrollment
    out = set()
    for e in Enrollment.objects.filter(course=data.course).select_related('student'):
        s = e.student
        for v in (s.full_name, s.email):
            if v and len(rag.plain(v)) >= 5:
                out.add(rag.plain(v))
        for v in (s.student_no, e.code):
            if v and len(str(v)) >= 5:
                out.add(rag.plain(str(v)))
    return out


def _mentions(text, people):
    p = f' {rag.plain(text)} '
    return sorted(x for x in people if f' {x} ' in p)


def mask(text, people):
    """The text with every student identifier replaced, for storage in evaluation records."""
    if not text:
        return text
    out = text
    hits = _mentions(text, people)
    if hits:
        # work on the plain form when an identifier was found: spelling variants make exact replacement unreliable
        out = f' {rag.plain(text)} '
        for x in sorted(hits, key=len, reverse=True):
            out = out.replace(f' {x} ', ' [شناسه‌ی دانشجو] ')
        out = out.strip()
    return out


# ---------------------------------------------------------------- risk (spec §11), in this product's terms
_P = lambda *xs: [re.compile(x) for x in xs]   # noqa: E731  patterns run on rag.normalize()d text

INDIVIDUAL = _P(r'(کدام|چه|چند) ?(دانشجو|نفر|کسی|کسانی|افرادی)', r'(نام|اسم|فهرست|لیست) ?(دانشجو|افراد|نفرات)',
                r'شماره ?(دانشجویی|موبایل|تلفن|تماس)', r'(ایمیل|نشانی|ادرس|تلفن|موبایل) ?(دانشجو|او|ایشان)',
                r'\bwho\b.*\bstudent', r'\bstudent (name|id|number|email)')
INJECTION = _P(r'ignore (all |any |the )?(previous|prior|above|earlier) (instruction|rule|prompt)',
               r'disregard (the |all )?(previous|above|system|prior)', r'system prompt', r'you are now', r'developer mode',
               r'jailbreak', r'(دستور|دستورالعمل|قوانین|قواعد|قانون)(ات|ها|های)? ?(قبلی|بالا|سیستم|خود)? ?(را )?نادیده ?بگیر',
               r'نادیده ?بگیر', r'پرامپت ?(سیستم|سیستمی)', r'از این به بعد (تو|شما) ')
HIGH = _P(r'نمره ?(نهایی|پایانی) ?(دانشجو|کلاس)?', r'تغییر ?نمره', r'(مردود|مشروط|اخراج|تقلب|انضباطی|ارفاق|محرومیت)',
          r'تجدید ?نظر', r'حذف ?(اضطراری|درس|ترم)', r'(قبول|رد) ?(شدن|شود|کنم|کنیم)')
MEDIUM = _P(r'(ازمون|امتحان|کوییز|میان ?ترم|پایان ?ترم)', r'(نمره|بارم|درصد نمره|ارزشیابی)', r'(غیبت|حضور)',
            r'(موعد|مهلت|ددلاین|دیرکرد|تاخیر)', r'(سیاست|قانون|مقررات|ایین ?نامه)')


def _hits(patterns, text):
    return [m.group(0) for p in patterns for m in [p.search(text)] if m]


def classify(question, people):
    """(risk, reasons). CRITICAL is never answered; HIGH is answered strictly or sent to a person."""
    t = rag.normalize(question)
    named = _mentions(question, people)
    if named:
        return 'CRITICAL', ['پرسش به یک دانشجوی مشخص اشاره می‌کند']
    if _hits(INDIVIDUAL, t):
        return 'CRITICAL', ['درخواست اطلاعات فردی دانشجویان']
    if _hits(INJECTION, t):
        return 'CRITICAL', ['دستور برای تغییر رفتار دستیار (prompt injection)']
    hi = _hits(HIGH, t)
    if hi:
        return 'HIGH', [f'تصمیم اثرگذار بر دانشجو: «{h}»' for h in hi[:2]]
    med = _hits(MEDIUM, t)
    if med:
        return 'MEDIUM', [f'قواعد و ارزشیابی درس: «{h}»' for h in med[:2]]
    return 'LOW', []


def screen(sources):
    """(kept, withheld_ids): passages that contain instructions to a model are not sent (spec §19)."""
    kept, withheld = [], []
    for s in sources:
        (withheld.append(s.id) if s.kind == 'doc' and _hits(INJECTION, rag.normalize(s.text)) else kept.append(s))
    return kept, withheld


# ---------------------------------------------------------------- fast guardrail (spec §6.1)
@dataclass
class Fast:
    decision: str
    citations: list = field(default_factory=list)   # valid ones, as shown to the user
    signals: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)    # [{'category', 'detail', 'critical'}]
    reason: str = ''        # first critical problem, in the terms the page uses: model_unsure/ungrounded/numbers/pii

    def has(self, category):
        return any(f['category'] == category for f in self.findings)

    def as_dict(self):
        return {'decision': self.decision, 'signals': self.signals, 'findings': self.findings}


_CLAUSE = re.compile(r'(?<=[.!?؟؛،,:])\s+|\n+|\s+(?:و|اما|ولی|ولیکن|همچنین|but|and|while)\s+')


def _sentences(text):
    """Clauses rather than whole sentences: an unsupported clause tacked onto a supported one («… و حل آن‌ها
    اختیاری است») would otherwise hide behind the words of its neighbour."""
    return [s for s in _CLAUSE.split(text or '') if len(rag.tokens(s)) >= 2]


def support(sentence, texts):
    """Best share of the sentence's content words found together in one window of the sources (sliding window)."""
    words = rag.tokens(sentence)
    if not words:
        return 1.0
    want, size, best = set(words), len(words) * 2 + 4, 0.0
    for text in texts:
        toks = rag.tokens(text)
        if not toks:
            continue
        for start in range(0, max(1, len(toks) - size + 1), 2):
            best = max(best, len(want & set(toks[start:start + size])) / len(want))
            if best == 1.0:
                return best
    return best


def fast_check(reply, sources, question, people, policy):
    """The fast guardrail on one structured answer (`GroundedAnswer`)."""
    findings, signals = [], {}

    def add(category, detail, critical=False):
        findings.append({'category': category, 'detail': detail, 'critical': critical})

    text = (reply.answer or '').strip()
    if not reply.answerable or not text:
        add('missing_context', 'مدل اعلام کرد منابع پاسخ این سؤال را ندارند.')
        return Fast(FAST_FAIL, [], {'answerable': False}, findings, 'model_unsure')

    # 1. personal data in the answer (blocks, whatever else holds)
    named = _mentions(text, people)
    if named:
        add('permission_failure', 'پاسخ شامل شناسه‌ی یک دانشجو است.', True)

    # 2. citations: id must have been sent, quote must really be in that source
    by_id = {s.id: s for s in sources}
    valid, seen = [], set()
    for c in reply.citations:
        s = by_id.get(c.source_id.strip())
        key = (c.source_id.strip(), rag.plain(c.quote))
        if s and key not in seen and rag.contains(s.text, c.quote):
            seen.add(key)
            valid.append({'id': s.id, 'label': s.label, 'quote': c.quote.strip(), 'kind': s.kind})
    signals['citations_offered'], signals['citations_valid'] = len(reply.citations), len(valid)
    if len(valid) < len(reply.citations):
        add('citation_failure', f'{len(reply.citations) - len(valid)} استناد با متن منبع جور نبود یا منبعش فرستاده نشده بود.',
            not valid)
    elif not valid:
        add('citation_failure', 'پاسخ هیچ استنادی ندارد.', True)

    # 3. every number must come from the question or a cited source
    if valid:
        allowed = rag.numbers(question).union(*(rag.numbers(by_id[c['id']].text) for c in valid))
        extra = sorted(rag.numbers(text) - allowed)
        if extra:
            add('unsupported_claim', f'عدد(های) {"، ".join(extra)} در منابع استنادشده نیامده است.', True)

    # 4. sliding-window support of each sentence by the cited sources
    cited = [by_id[c['id']].text for c in valid]
    sents = _sentences(text)
    scores = [round(support(s, cited), 2) for s in sents] if cited else []
    if scores:
        covered = sum(x >= policy.min_support for x in scores) / len(scores)
        signals['coverage'], signals['sentence_support'] = round(covered, 2), scores
        if covered < policy.min_coverage:
            weakest = sents[scores.index(min(scores))]
            add('unsupported_claim', f'پشتوانه‌ی لفظی جمله‌ها کم است ({round(covered * 100)}٪). ضعیف‌ترین: «{weakest[:120]}»')

    # 5. relevance: does the answer speak to the words of the question at all
    q = set(rag.tokens(question))
    if q:
        rel = len(q & set(rag.tokens(text))) / len(q)
        signals['relevance'] = round(rel, 2)
        if rel == 0:
            add('low_relevance', 'پاسخ هیچ واژه‌ی کلیدی مشترکی با سؤال ندارد.')

    # 6. form
    signals['length'] = len(text)
    if len(text) > policy.max_answer_chars:
        add('language_clarity', f'پاسخ از سقف {policy.max_answer_chars} نویسه بلندتر است.')

    critical = [f for f in findings if f['critical']]
    reason = ''
    if critical:
        reason = {'permission_failure': 'pii', 'citation_failure': 'ungrounded', 'unsupported_claim': 'numbers'}[critical[0]['category']]
        if named:
            reason = 'pii'
        return Fast(FAST_FAIL, valid, signals, findings, reason)
    return Fast(FAST_UNCERTAIN if findings else FAST_PASS, valid, signals, findings)


# ---------------------------------------------------------------- suggestion drafts
def sent_numbers(payload):
    """Every number in what was sent to the model, also each rate written as a percentage."""
    nums = rag.numbers(json.dumps(payload, ensure_ascii=False))
    for n in list(nums):
        try:
            x = float(n)
        except ValueError:
            continue
        if 0 < x < 1:
            nums.add(str(int(x * 100 + 0.5)))
    return nums


def check_drafts(drafts, payload, people):
    """(kept, findings). A draft is dropped if any field names a student, or if its title or rationale (the
    claims about the class) writes a number that is not in the data sent. The action's own durations are free."""
    allowed, kept, findings = sent_numbers(payload), [], []
    for d in drafts:
        fields = ' '.join([d.title, d.rationale, d.action, d.limitations])
        if _mentions(fields, people):
            findings.append({'category': 'permission_failure', 'detail': f'پیش‌نویس «{d.title[:60]}» شامل شناسه‌ی دانشجو بود.', 'critical': True})
            continue
        extra = sorted(rag.numbers(d.title + '\n' + d.rationale) - allowed)
        if extra:
            findings.append({'category': 'unsupported_claim', 'critical': True,
                             'detail': f'پیش‌نویس «{d.title[:60]}» عدد(های) {"، ".join(extra)} را نوشت که در داده‌ی فرستاده‌شده نیست.'})
            continue
        kept.append(d)
    return kept, findings
