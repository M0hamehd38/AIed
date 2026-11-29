"""The knowledge layer (RAG): answers only from the course's own sources, otherwise «نمی‌دانم»."""
import io
import json

import pytest
from django.core.cache import cache

from apps.accounts.models import User
from apps.audit.models import AuditLog
from apps.courses.models import Concept, Enrollment
from apps.guard import engine
from apps.insights import assistant, llm, services
from apps.insights.models import Suggestion
from apps.knowledge import services as kb
from apps.knowledge.models import Document, Passage
from lib import rag

from .test_assistant import StandIn, draft

SYLLABUS = (
    'آزمون میان‌ترم در هفته‌ی هشتم برگزار می‌شود و مباحث حلقه‌ها و توابع را شامل می‌شود. '
    'آزمون پایانی ۴۰ درصد نمره دارد.\n\n'
    'برای تمرین حلقه‌ها، هر هفته سه تمرین کوتاه در سامانه بارگذاری می‌شود. '
    'تمرین‌های دیرتر از موعد پذیرفته نمی‌شوند.'
)


def passing_verdict(**kw):
    """What an LLM judge returns for an answer it accepts (the guard asks for one on medium-risk questions)."""
    v = {'decision': 'PASS', 'scores': {k: 5 for k in engine.SCORE_KEYS}, 'unsupported_claims': [], 'contradictions': [],
         'missing_information': [], 'risk_level': 'LOW', 'summary': 'مستند است.', 'recommended_action': 'APPROVE',
         'evidence_refs': []}
    v.update(kw)
    return v


class Judging(StandIn):
    """A stand-in that answers the generator's schema as told and the judge's with `verdict`."""

    def __init__(self, answer=None, verdict=None, **kw):
        super().__init__(answer, **kw)
        self.verdict = passing_verdict() if verdict is None else verdict

    def generate(self, system, prompt, schema):
        if schema is engine.JudgeVerdict:
            self.calls.append({'system': system, 'prompt': prompt, 'schema': schema})
            if isinstance(self.verdict, Exception):
                raise self.verdict
            return schema.model_validate(self.verdict)
        return super().generate(system, prompt, schema)


@pytest.fixture
def use(monkeypatch):
    def _use(p):
        if type(p) is StandIn:
            p = Judging(p.answer, fail=p.fail)
        monkeypatch.setattr(llm, 'provider', lambda: p)
        monkeypatch.setattr(llm, 'describe', lambda: {'on': p is not None, 'label': getattr(p, 'model', ''), 'where': 'آزمون'})
        return p
    return _use


@pytest.fixture
def doc(cs101):
    return kb.add_document(cs101, 'طرح درس', SYLLABUS, Document.Kind.SYLLABUS, cs101.teacher)


def answer(answerable=True, text='', cites=()):
    return {'answerable': answerable, 'answer': text, 'citations': [{'source_id': i, 'quote': q} for i, q in cites]}


def pid(doc, needle):
    return next(p.ref for p in doc.passages.all() if needle in p.text)


# ---------------------------------------------------------------- retrieval (pure Python)
def test_persian_spelling_variants_meet():
    assert rag.tokens('كتاب‌هاي درسي') == rag.tokens('کتاب‌های درسی')
    assert rag.tokens('۴۰ درصد') == rag.tokens('40 درصد')
    assert 'است' not in rag.tokens('این مفهوم دشوار است')


def test_passages_are_bounded_and_overlap():
    text = ' '.join(f'جمله‌ی شماره {i} درباره‌ی حلقه‌ها است.' for i in range(200))
    parts = rag.split(text, size=300, overlap=80)
    assert len(parts) > 5 and all(len(p) <= 300 for p in parts)
    assert parts[0][-30:].split()[-1] in parts[1]     # the next passage starts with the tail of the one before


def test_bm25_ranks_the_passage_that_answers_first():
    idx = rag.Index([('a', 'تمرین حلقه‌ها هر هفته بارگذاری می‌شود'), ('b', 'آزمون میان‌ترم در هفته‌ی هشتم است'),
                     ('c', 'کلاس در ساختمان مرکزی برگزار می‌شود')])
    assert idx.search('میان‌ترم کی است؟')[0][0] == 'b'
    assert idx.search('پایتخت فرانسه کجاست؟') == []


def test_quotes_and_numbers_are_checked_against_the_text():
    assert rag.contains('آزمون پایانی ۴۰ درصد نمره دارد.', 'آزمون پایانی 40 درصد')
    assert not rag.contains('آزمون پایانی ۴۰ درصد نمره دارد.', 'آزمون پایانی ۵۰ درصد')
    assert rag.numbers('1. اول\n2. دوم ۴۰ درصد') == {'40'}


# ---------------------------------------------------------------- storing
def test_documents_are_split_into_passages_and_logged(cs101, doc):
    assert doc.passages.count() >= 1 and Passage.objects.filter(course=cs101).count() == doc.passages.count()
    assert AuditLog.objects.filter(course=cs101, action='knowledge_add').exists()
    with pytest.raises(ValueError):
        kb.add_document(cs101, 'خالی', '   ', 'notes', cs101.teacher)


# ---------------------------------------------------------------- answering
def test_grounded_answer_is_shown_with_its_citations(cs101, doc, use):
    p = use(StandIn(lambda schema: answer(text='آزمون میان‌ترم در هفته‌ی هشتم است و حلقه‌ها و توابع را شامل می‌شود.',
                                          cites=[(pid(doc, 'میان‌ترم'), 'آزمون میان‌ترم در هفته‌ی هشتم برگزار می‌شود')])))
    a = kb.ask(services.CourseData(cs101), 'آزمون میان‌ترم چه زمانی است؟', cs101.teacher)
    assert a.status == 'answered' and a.citations[0]['label'].startswith('طرح درس')
    sent = p.calls[0]['prompt']
    assert 'هفته‌ی هشتم' in sent and 'Question: آزمون میان‌ترم چه زمانی است؟' in sent
    assert 'ONLY' in p.calls[0]['system'] and 'نمی‌دانم' in p.calls[0]['system']


def test_model_saying_it_does_not_know_gives_i_dont_know(cs101, doc, use):
    use(StandIn(answer(False, 'نمی‌دانم.')))
    a = kb.ask(services.CourseData(cs101), 'آزمون میان‌ترم چند سؤال دارد؟', cs101.teacher)
    assert (a.status, a.text, a.reason) == ('unknown', kb.UNKNOWN, 'model_unsure')


def test_invented_quote_is_not_shown(cs101, doc, use):
    use(StandIn(lambda schema: answer(text='میان‌ترم آنلاین است.', cites=[(pid(doc, 'میان‌ترم'), 'آزمون میان‌ترم به‌صورت آنلاین برگزار می‌شود')])))
    a = kb.ask(services.CourseData(cs101), 'آزمون میان‌ترم چطور برگزار می‌شود؟', cs101.teacher)
    assert (a.status, a.reason) == ('unknown', 'ungrounded') and a.text == kb.UNKNOWN


def test_citing_a_source_that_was_not_sent_is_not_shown(cs101, doc, use):
    use(StandIn(answer(text='میان‌ترم در هفته‌ی هشتم است.', cites=[('doc:99999', 'آزمون میان‌ترم در هفته‌ی هشتم برگزار می‌شود')])))
    a = kb.ask(services.CourseData(cs101), 'آزمون میان‌ترم کی است؟', cs101.teacher)
    assert (a.status, a.reason) == ('unknown', 'ungrounded')


def test_a_number_no_cited_source_contains_is_not_shown(cs101, doc, use):
    # the quote is real, but «۶۰ درصد» comes from the model, not the source
    use(StandIn(lambda schema: answer(text='آزمون پایانی ۶۰ درصد نمره دارد.', cites=[(pid(doc, 'پایانی'), 'آزمون پایانی ۴۰ درصد نمره دارد')])))
    a = kb.ask(services.CourseData(cs101), 'آزمون پایانی چند درصد نمره دارد؟', cs101.teacher)
    assert (a.status, a.reason) == ('unknown', 'numbers')
    cache.clear()
    use(StandIn(lambda schema: answer(text='آزمون پایانی ۴۰ درصد نمره دارد.', cites=[(pid(doc, 'پایانی'), 'آزمون پایانی ۴۰ درصد نمره دارد')])))
    assert kb.ask(services.CourseData(cs101), 'آزمون پایانی چند درصد نمره دارد؟', cs101.teacher).status == 'answered'


def test_unrelated_passages_are_never_sent(cs101, doc, use):
    p = use(StandIn(answer(False, 'نمی‌دانم.')))
    a = kb.ask(services.CourseData(cs101), 'پایتخت فرانسه کجاست؟', cs101.teacher)
    assert a.status == 'unknown' and a.sources == []
    assert 'هفته‌ی هشتم' not in p.calls[0]['prompt']


def test_class_figures_can_be_cited_but_nothing_about_any_student_is_sent(cs101, use):
    # distinctive codes and student numbers, so any leak is unmistakable
    for e in Enrollment.objects.filter(course=cs101).select_related('student'):
        e.code = f'9871{e.pk:04d}'
        e.save(update_fields=['code'])
        User.objects.filter(pk=e.student_id).update(student_no=f'4012{e.pk:05d}')
    data = services.CourseData(cs101)
    _, catalogue = assistant.brief(data)
    cid = next(k for k in catalogue if k.startswith('concept:'))
    fact = catalogue[cid]['fact']
    p = use(StandIn(answer(text=fact, cites=[(cid, fact)])))
    a = kb.ask(data, 'وضعیت تسلط کلاس در مفاهیم چطور است؟', cs101.teacher)
    assert a.status == 'answered' and a.citations[0]['kind'] == 'data'
    sent = p.calls[0]['system'] + p.calls[0]['prompt']
    for e in Enrollment.objects.filter(course=cs101).select_related('student'):
        assert e.student.full_name not in sent and e.student.email not in sent
        assert e.code not in sent and e.student.student_no not in sent


def test_without_a_model_relevant_passages_are_shown_and_nothing_is_written(cs101, doc, use):
    use(None)
    a = kb.ask(services.CourseData(cs101), 'تمرین حلقه‌ها چطور است؟', cs101.teacher)
    assert a.status == 'offline' and a.text == '' and 'تمرین' in a.sources[0].text
    b = kb.ask(services.CourseData(cs101), 'پایتخت فرانسه کجاست؟', cs101.teacher)
    assert (b.status, b.reason) == ('unknown', 'no_sources')


def test_questions_too_close_together_wait(cs101, doc, use):
    use(StandIn(answer(False, 'نمی‌دانم.')))
    kb.ask(services.CourseData(cs101), 'میان‌ترم کی است؟', cs101.teacher)
    with pytest.raises(kb.TooSoon):
        kb.ask(services.CourseData(cs101), 'میان‌ترم کی است؟', cs101.teacher)


# ---------------------------------------------------------------- suggestions draw on the same sources
def test_drafts_may_cite_only_material_that_was_sent(cs101, use):
    data = services.CourseData(cs101)
    weakest = min(assistant.brief(data)[0]['concepts'], key=lambda c: c['correct_rate'] if c['correct_rate'] is not None else 9)
    d = kb.add_document(cs101, 'جزوه', f'برای مرور {weakest["title"]} از مثال‌های ساده شروع کنید و سپس تمرین حل کنید.', 'notes', cs101.teacher)
    payload, _ = assistant.brief(services.CourseData(cs101))
    ref = d.passages.first().ref
    assert [m['id'] for m in payload['course_material']] == [ref]
    cid = weakest['id']
    p = use(StandIn({'drafts': [draft(cid, material_ids=[ref, 'doc:99999'])]}))
    assistant.request_drafts(services.CourseData(cs101), cs101.teacher)
    s = Suggestion.objects.get(course=cs101, source='ai')
    assert 'بر پایه‌ی منابع درس: جزوه' in s.action and '99999' not in s.action
    assert 'course_material' in p.calls[0]['prompt'] and 'Never cite material that is not listed' in p.calls[0]['system']


def test_without_documents_the_brief_is_unchanged(cs101):
    payload, _ = assistant.brief(services.CourseData(cs101))
    assert 'course_material' not in payload


# ---------------------------------------------------------------- the page
def test_page_add_ask_and_delete(teacher_client, cs101, use):
    use(None)
    body = teacher_client.get('/t/knowledge/').content.decode()
    assert 'پرسش از دستیار' in body and 'دانش درس و پرسش' in body
    r = teacher_client.post('/t/knowledge/add/', {'title': 'طرح درس', 'kind': 'syllabus', 'text': SYLLABUS}, follow=True)
    assert 'به دانش درس اضافه شد' in r.content.decode()
    f = io.BytesIO('جزوه‌ی توابع: تابع بازگشتی خودش را صدا می‌زند.'.encode('utf-8'))
    f.name = 'functions.txt'
    teacher_client.post('/t/knowledge/add/', {'kind': 'notes', 'file': f})
    assert set(Document.objects.filter(course=cs101).values_list('title', flat=True)) == {'طرح درس', 'functions'}
    bad = io.BytesIO(b'\xff\xfe\x00bad')
    bad.name = 'scan.pdf'
    assert 'فایل خوانده نشد' in teacher_client.post('/t/knowledge/add/', {'file': bad}, follow=True).content.decode()
    r = teacher_client.post('/t/knowledge/ask/', {'q': 'تابع بازگشتی چیست؟'})
    assert 'مرتبط‌ترین بخش‌های منابع' in r.content.decode() and 'خودش را صدا می‌زند' in r.content.decode()
    r = teacher_client.post('/t/knowledge/ask/', {'q': 'پایتخت فرانسه کجاست؟'})
    assert 'نمی‌دانم' in r.content.decode()
    d = Document.objects.get(title='functions')
    teacher_client.post(f'/t/knowledge/{d.pk}/delete/')
    assert not Document.objects.filter(pk=d.pk).exists() and not Passage.objects.filter(document_id=d.pk).exists()


def test_another_teacher_cannot_delete_my_sources(cs101, doc):
    from django.test import Client
    other = User.objects.create_user('other@uni.ir', 'pass-pass-123', full_name='دکتر دیگر')
    c = Client(HTTP_HOST='localhost')
    c.force_login(other)
    assert c.post(f'/t/knowledge/{doc.pk}/delete/').status_code == 404
    assert Document.objects.filter(pk=doc.pk).exists()
