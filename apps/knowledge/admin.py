from django.contrib import admin

from .models import Document, Passage


class PassageInline(admin.TabularInline):
    model = Passage
    extra = 0
    fields = ['position', 'text']
    readonly_fields = fields


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ['title', 'course', 'kind', 'created_at']
    list_filter = ['course', 'kind']
    inlines = [PassageInline]
