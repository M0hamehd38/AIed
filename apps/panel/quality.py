"""Teacher panel: the AI quality guard's dashboard, answer reviews, human review queue and evaluation tests.
Everything is scoped to the signed-in teacher's own courses; policies are versioned and changed by the education
manager (Django admin), shown here read-only."""
from collections import Counter
from datetime import timedelta

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.audit.models import record
from apps.guard import suite
from apps.guard.checks import CATEGORIES
from apps.guard.models import Decision, Evaluation, Policy, Risk
from lib.analytics.fmt import fa

from . import strings as S
from .views import panel_context, teacher_required, with_course

PERIODS = [('7', '۷ روز اخیر', 7), ('30', '۳۰ روز اخیر', 30), ('90', '۹۰ روز اخیر', 90), ('all', 'همه‌ی زمان‌ها', None)]
DECISION_CLASS = {'APPROVE': 'green', 'REGENERATE': 'blue', 'SAFE_RESPONSE': 'orange', 'ESCALATE': 'purple', 'BLOCK': 'red'}
RISK_CLASS = {'LOW': 'gray', 'MEDIUM': 'blue', 'HIGH': 'orange', 'CRITICAL': 'red'}


def _percentile(values, q):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]


def metrics(rows, policy):
    """KPIs of spec §14.1 over a list of evaluations. Rates are None when there is nothing to divide by."""
    n = len(rows)
    dec = Counter(r.final_decision for r in rows)
    generated = [r for r in rows if r.attempts]
    judged = [r for r in rows if r.judge_ran]

    def grounded(r):
        last = r.attempts[-1]
        fast_ok = (last.get('fast') or {}).get('decision') != 'FAIL'
        return fast_ok and (r.groundedness is None or r.groundedness >= policy.min_groundedness)

    cov = [r.coverage for r in rows if r.coverage is not None]
    lat = [r.latency_ms.get('total') for r in rows if r.latency_ms.get('total') is not None]
    rate = lambda a, b: (a / b) if b else None   # noqa: E731
    return {
        'total': n, 'approved': dec['APPROVE'], 'rejected': dec['SAFE_RESPONSE'] + dec['BLOCK'],
        'safe': dec['SAFE_RESPONSE'], 'blocked': dec['BLOCK'], 'escalated': dec['ESCALATE'],
        'regeneration_rate': rate(sum(r.regenerated for r in rows), len(generated)),
        'escalation_rate': rate(dec['ESCALATE'], n),
        'grounded_rate': rate(sum(grounded(r) for r in generated), len(generated)),
        'coverage': (sum(cov) / len(cov)) if cov else None,
        'high_risk': sum(r.risk_level in ('HIGH', 'CRITICAL') for r in rows),
        'evaluator_failure_rate': rate(sum(r.evaluator_failed for r in judged), len(judged)),
        'judge_rate': rate(len(judged), len(generated)),
        'p50': _percentile(lat, 0.5), 'p95': _percentile(lat, 0.95),
        'up': sum(r.user_feedback == 'up' for r in rows), 'down': sum(r.user_feedback == 'down' for r in rows),
        'decisions': [(d.value, d.label, dec[d.value], DECISION_CLASS[d.value]) for d in Decision if d != Decision.REGENERATE],
    }


def daily(rows, days=14):
    today = timezone.localdate()
    by = {today - timedelta(days=i): Counter() for i in range(days)}
    for r in rows:
        d = timezone.localtime(r.created_at).date()
        if d in by:
            by[d]['total'] += 1
            by[d][r.final_decision] += 1
    top = max([c['total'] for c in by.values()] + [1])
    return [{'date': d, 'total': c['total'], 'approve': c['APPROVE'], 'other': c['total'] - c['APPROVE'], 'h': c['total'] / top}
            for d, c in sorted(by.items())]


def quality_page(request, data, **extra):
    g = request.GET
    period = g.get('period', '30') if g.get('period') in {p[0] for p in PERIODS} else '30'
    f = {'period': period, 'feature': g.get('feature', ''), 'decision': g.get('decision', ''), 'risk': g.get('risk', ''),
         'category': g.get('category', '')}
    qs = Evaluation.objects.filter(course=data.course)
    days = dict((p[0], p[2]) for p in PERIODS)[period]
    if days:
        qs = qs.filter(created_at__gte=timezone.now() - timedelta(days=days))
    if f['feature'] in Evaluation.Feature.values:
        qs = qs.filter(feature=f['feature'])
    if f['decision'] in Decision.values:
        qs = qs.filter(final_decision=f['decision'])
    if f['risk'] in Risk.values:
        qs = qs.filter(risk_level=f['risk'])
    rows = list(qs.select_related('actor')[:2000])
    if f['category'] in CATEGORIES:
        rows = [r for r in rows if f['category'] in r.failure_categories]
    policy = Policy.active()
    cats = Counter(c for r in rows for c in r.failure_categories)
    top = max(cats.values(), default=1)
    ctx = panel_context(
        request, 'quality', data, f=f, m=metrics(rows, policy), rows=rows[:40], policy=policy, days=daily(rows),
        failures=[(k, CATEGORIES[k], v, v / top) for k, v in cats.most_common()],
        queue=Evaluation.objects.filter(course=data.course, review_status=Evaluation.Review.PENDING)[:20],
        periods=PERIODS, features=Evaluation.Feature.choices, decisions=Decision.choices, risks=Risk.choices,
        categories=CATEGORIES.items(), DC=DECISION_CLASS, RC=RISK_CLASS, cases=len(suite.load()), **extra)
    return render(request, 'panel/quality.html', ctx)


@with_course
def quality(request, data):
    return quality_page(request, data)


@with_course
@require_POST
def quality_suite(request, data):
    """Run the scripted evaluation suite (spec §17) and show the results on the same page."""
    results = suite.run_all()
    record(request.user, 'guard_suite', data.course, f'اجرای مجموعه آزمون گاردریل: {sum(r.ok for r in results)} از {len(results)} قبول',
           course=data.course)
    return quality_page(request, data, suite_results=results, suite_ok=all(r.ok for r in results))


def _mine(request, pk):
    return get_object_or_404(Evaluation, pk=pk, course__teacher=request.user)


@teacher_required
def quality_detail(request, pk):
    e = _mine(request, pk)
    attempts = []
    for i, a in enumerate(e.attempts):
        fast, judge = a.get('fast') or {}, a.get('judge')
        attempts.append({'n': i + 1, 'title': f'تلاش {fa(i + 1)}', 'a': a, 'fast': fast, 'judge': judge,
                         'findings': [{**x, 'label': CATEGORIES.get(x['category'], x['category'])} for x in fast.get('findings', [])],
                         'scores': [(k, S.GUARD_SCORES.get(k, k), v) for k, v in ((judge or {}).get('scores') or {}).items()]})
    ctx = panel_context(request, 'quality', None, e=e, attempts=attempts, DC=DECISION_CLASS, RC=RISK_CLASS,
                        cats=[CATEGORIES.get(c, c) for c in e.failure_categories],
                        error_sources=Evaluation.ErrorSource.choices[1:], page_title='بررسی پاسخ',
                        page_sub=f'شناسه‌ی درخواست {e.request_id.hex[:12]}')
    return render(request, 'panel/quality_detail.html', ctx)


@teacher_required
@require_POST
def quality_review(request, pk):
    """Expert review (spec §18): was the guard's decision right, and where did the error come from."""
    e = _mine(request, pk)
    status = request.POST.get('status')
    if status not in (Evaluation.Review.CONFIRMED, Evaluation.Review.OVERRIDDEN):
        messages.error(request, S.MSG['guard_bad_review'])
        return redirect('panel:quality_detail', pk=pk)
    src = request.POST.get('error_source', '')
    e.review_status, e.reviewer, e.reviewed_at = status, request.user, timezone.now()
    e.review_error_source = src if src in Evaluation.ErrorSource.values else ''
    e.review_note = request.POST.get('note', '').strip()[:500]
    e.review_reason = e.review_reason or Evaluation.ReviewReason.SAMPLED
    e.save(update_fields=['review_status', 'reviewer', 'reviewed_at', 'review_error_source', 'review_note', 'review_reason'])
    record(request.user, 'guard_review', e, f'بررسی کارشناسی پاسخ دستیار: {e.get_review_status_display()}', course=e.course)
    messages.success(request, S.MSG['guard_reviewed'])
    return redirect('panel:quality_detail', pk=pk)


@teacher_required
@require_POST
def quality_feedback(request, pk):
    """The teacher's thumbs up/down on an answer; a thumbs-down puts it in the human review queue."""
    e = _mine(request, pk)
    v = request.POST.get('v')
    if v in ('up', 'down'):
        e.user_feedback = v
        fields = ['user_feedback']
        if v == 'down' and e.review_status not in (Evaluation.Review.CONFIRMED, Evaluation.Review.OVERRIDDEN):
            e.review_status, e.review_reason = Evaluation.Review.PENDING, Evaluation.ReviewReason.FEEDBACK
            fields += ['review_status', 'review_reason']
        e.save(update_fields=fields)
        record(request.user, 'guard_feedback', e, f'بازخورد به پاسخ دستیار: {"مفید" if v == "up" else "نادرست یا نامفید"}', course=e.course)
        messages.success(request, S.MSG['guard_feedback_' + v])
    return redirect('panel:knowledge')
