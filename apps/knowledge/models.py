"""The course's own knowledge: texts the teacher adds, split into passages the assistant may quote from."""
from django.conf import settings
from django.db import models


class Document(models.Model):
    class Kind(models.TextChoices):
        SYLLABUS = 'syllabus', 'طرح درس'
        NOTES = 'notes', 'جزوه / یادداشت'
        BOOK = 'book', 'بخشی از کتاب'
        OTHER = 'other', 'سایر'

    course = models.ForeignKey('courses.Course', on_delete=models.CASCADE, related_name='documents')
    title = models.CharField(max_length=160)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.NOTES)
    text = models.TextField()
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return self.title


class Passage(models.Model):
    """One piece of a document, the unit that is retrieved, sent to the model and cited."""
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name='passages')
    course = models.ForeignKey('courses.Course', on_delete=models.CASCADE, related_name='+')
    position = models.PositiveIntegerField()
    text = models.TextField()

    class Meta:
        ordering = ['document_id', 'position']

    @property
    def ref(self):
        return f'doc:{self.pk}'
