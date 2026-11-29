"""The education manager's side of the guard (Django admin): policy versions and the review of every evaluation."""
from django.contrib import admin
from django.utils import timezone

from apps.audit.models import record

from .models import Evaluation, Policy


@admin.register(Policy)
class PolicyAdmin(admin.ModelAdmin):
    """A policy is never changed in place: saving creates a new version, so every threshold change stays auditable."""
    list_display = ['__str__', 'judge_mode', 'max_regenerations', 'min_coverage', 'min_groundedness', 'high_risk_action',
                    'created_by', 'created_at']
    readonly_fields = ['created_by', 'created_at']

    def save_model(self, request, obj, form, change):
        obj.pk = None                       # always a new version
        obj.created_by = request.user
        obj.save()
        record(request.user, 'guard_policy', obj, f'سیاست گاردریل: نسخه‌ی {obj.pk} ({obj.note or "بدون توضیح"})')

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Evaluation)
class EvaluationAdmin(admin.ModelAdmin):
    list_display = ['created_at', 'feature', 'course', 'risk_level', 'final_decision', 'fast_decision', 'judge_decision',
                    'review_status', 'review_reason']
    list_filter = ['final_decision', 'risk_level', 'feature', 'review_status', 'review_reason', 'evaluator_failed', 'course']
    search_fields = ['question', 'request_id']
    fields = ['request_id', 'course', 'actor', 'feature', 'created_at', 'question', 'risk_level', 'risk_reasons',
              'retrieval_refs', 'screened_refs', 'attempts', 'initial_answer', 'final_answer', 'final_decision',
              'fast_decision', 'judge_decision', 'judge_ran', 'evaluator_failed', 'groundedness', 'coverage',
              'failure_categories', 'model', 'prompt_version', 'policy_version', 'latency_ms', 'user_feedback',
              'review_status', 'review_reason', 'review_error_source', 'review_note', 'reviewer', 'reviewed_at']
    editable = {'review_status', 'review_error_source', 'review_note'}

    def get_readonly_fields(self, request, obj=None):
        return [f for f in self.fields if f not in self.editable]

    def save_model(self, request, obj, form, change):
        obj.reviewer, obj.reviewed_at = request.user, timezone.now()
        super().save_model(request, obj, form, change)
        record(request.user, 'guard_review', obj, f'بررسی کارشناسی ارزیابی {obj.request_id.hex[:8]}: {obj.get_review_status_display()}',
               course=obj.course)

    def has_add_permission(self, request):
        return False
