"""What the quality guard keeps: the policy it applies (versioned) and one evaluation record per AI request."""
import uuid

from django.conf import settings
from django.db import models


class Risk(models.TextChoices):
    LOW = 'LOW', 'کم'
    MEDIUM = 'MEDIUM', 'متوسط'
    HIGH = 'HIGH', 'بالا'
    CRITICAL = 'CRITICAL', 'بحرانی'


RISK_ORDER = {'LOW': 0, 'MEDIUM': 1, 'HIGH': 2, 'CRITICAL': 3}


class Decision(models.TextChoices):
    APPROVE = 'APPROVE', 'تأیید و نمایش'
    REGENERATE = 'REGENERATE', 'بازسازی'
    SAFE_RESPONSE = 'SAFE_RESPONSE', 'پاسخ محتاطانه'
    ESCALATE = 'ESCALATE', 'ارجاع به انسان'
    BLOCK = 'BLOCK', 'مسدود'


class Policy(models.Model):
    """Thresholds and rules of the guard. Never edited in place: every change is a new row (a new version),
    and the newest row is the one in force. Without any row the defaults below apply."""

    class JudgeMode(models.TextChoices):
        AUTO = 'auto', 'خودکار: برای پاسخ نامطمئن یا ریسک متوسط و بالاتر'
        ALWAYS = 'always', 'همیشه'
        OFF = 'off', 'خاموش (فقط کنترل‌های قطعی)'

    class LowRiskFallback(models.TextChoices):
        APPROVE_IF_FAST_PASS = 'approve_if_fast_pass', 'اگر بررسی سریع قبول شد، تأیید'
        SAFE_RESPONSE = 'safe_response', 'پاسخ محتاطانه'

    class HighRiskAction(models.TextChoices):
        APPROVE_AND_REVIEW = 'approve_and_review', 'نمایش و افزودن به صف بررسی انسانی'
        ESCALATE = 'escalate', 'ارجاع به انسان پیش از نمایش'

    judge_mode = models.CharField('اجرای ارزیاب مدل زبانی', max_length=10, choices=JudgeMode.choices, default=JudgeMode.AUTO)
    max_regenerations = models.PositiveSmallIntegerField('حداکثر بازسازی (ریسک کم و متوسط)', default=1)
    min_support = models.FloatField('حداقل هم‌پوشانی یک جمله با منبع', default=0.5)
    min_coverage = models.FloatField('حداقل سهم جمله‌های پشتیبانی‌شده برای قبولی سریع', default=0.6)
    min_groundedness = models.PositiveSmallIntegerField('حداقل امتیاز پشتوانه‌ی مستند (۰ تا ۵)', default=4)
    min_citation_quality = models.PositiveSmallIntegerField('حداقل امتیاز کیفیت استناد (۰ تا ۵)', default=3)
    low_risk_fallback = models.CharField('اگر ارزیاب در دسترس نبود (ریسک کم)', max_length=24,
                                         choices=LowRiskFallback.choices, default=LowRiskFallback.APPROVE_IF_FAST_PASS)
    high_risk_action = models.CharField('پاسخ تأییدشده با ریسک بالا', max_length=24,
                                        choices=HighRiskAction.choices, default=HighRiskAction.APPROVE_AND_REVIEW)
    sample_rate = models.FloatField('سهم نمونه‌برداری پاسخ‌های تأییدشده برای بررسی انسانی', default=0.1)
    max_answer_chars = models.PositiveIntegerField('حداکثر طول پاسخ (نویسه)', default=1500)
    note = models.CharField('دلیل تغییر', max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']
        verbose_name = 'سیاست و آستانه (نسخه)'
        verbose_name_plural = 'سیاست‌ها و آستانه‌ها (نسخه‌ها)'

    def __str__(self):
        return f'نسخه‌ی {self.pk}' if self.pk else 'پیش‌فرض'

    @classmethod
    def active(cls):
        return cls.objects.first() or cls()

    @property
    def version(self):
        return f'policy-v{self.pk}' if self.pk else 'policy-default'


class Evaluation(models.Model):
    """One AI request, end to end: risk, sources, every generation attempt with its checks, and the decision.
    Questions and answers are stored with any student identifier masked."""

    class Feature(models.TextChoices):
        KNOWLEDGE = 'knowledge_ask', 'پرسش از دانش درس'
        SUGGESTIONS = 'suggestions', 'پیشنهادهای هوشمند'

    class Review(models.TextChoices):
        NONE = '', 'نیازی نیست'
        PENDING = 'pending', 'در انتظار بررسی'
        CONFIRMED = 'confirmed', 'تصمیم گاردریل درست بود'
        OVERRIDDEN = 'overridden', 'تصمیم گاردریل نادرست بود'

    class ReviewReason(models.TextChoices):
        NONE = '', '—'
        ESCALATED = 'escalated', 'ارجاع‌شده'
        HIGH_RISK = 'high_risk', 'پاسخ با ریسک بالا'
        SAMPLED = 'sampled', 'نمونه‌برداری تصادفی'
        FEEDBACK = 'feedback', 'بازخورد منفی کاربر'

    class ErrorSource(models.TextChoices):
        NONE = '', '—'
        RETRIEVAL = 'retrieval', 'بازیابی'
        GENERATION = 'generation', 'تولید پاسخ'
        POLICY = 'policy', 'سیاست'
        JUDGE = 'judge', 'ارزیاب'
        SOURCE = 'source', 'محتوای منبع'

    request_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    course = models.ForeignKey('courses.Course', null=True, on_delete=models.CASCADE, related_name='ai_evaluations')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    feature = models.CharField(max_length=20, choices=Feature.choices)
    question = models.TextField(blank=True)
    risk_level = models.CharField(max_length=10, choices=Risk.choices, default=Risk.LOW)
    risk_reasons = models.JSONField(default=list)
    retrieval_refs = models.JSONField(default=list)        # ids of everything sent to the model
    screened_refs = models.JSONField(default=list)         # passages withheld (suspected prompt injection)
    attempts = models.JSONField(default=list)              # [{answer, citations, fast, judge, decision, ms}]
    initial_answer = models.TextField(blank=True)
    final_answer = models.TextField(blank=True)
    final_decision = models.CharField(max_length=14, choices=Decision.choices)
    fast_decision = models.CharField(max_length=10, blank=True)
    judge_decision = models.CharField(max_length=10, blank=True)
    judge_ran = models.BooleanField(default=False)
    evaluator_failed = models.BooleanField(default=False)
    groundedness = models.PositiveSmallIntegerField(null=True, blank=True)
    coverage = models.FloatField(null=True, blank=True)
    failure_categories = models.JSONField(default=list)
    model = models.CharField(max_length=120, blank=True)
    prompt_version = models.CharField(max_length=40, blank=True)
    policy_version = models.CharField(max_length=40, blank=True)
    latency_ms = models.JSONField(default=dict)            # {retrieval, generation, fast, judge, total}
    review_status = models.CharField(max_length=12, choices=Review.choices, default='', blank=True)
    review_reason = models.CharField(max_length=12, choices=ReviewReason.choices, default='', blank=True)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_error_source = models.CharField(max_length=12, choices=ErrorSource.choices, default='', blank=True)
    review_note = models.CharField(max_length=500, blank=True)
    user_feedback = models.CharField(max_length=4, blank=True)   # '', 'up' or 'down'
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = 'ارزیابی پاسخ'
        verbose_name_plural = 'ارزیابی‌های پاسخ'

    def __str__(self):
        return f'{self.get_feature_display()} · {self.final_decision} · {self.request_id.hex[:8]}'

    @property
    def regenerated(self):
        return len(self.attempts) > 1
