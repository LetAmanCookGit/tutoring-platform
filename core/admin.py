from django import forms
from django.apps import apps
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .forms import ZONE_CHOICES
from .models import AnswerOption, Question, User


@admin.register(User)
class TutoringUserAdmin(UserAdmin):
    """The normal Django user admin, plus our three extra fields."""
    fieldsets = UserAdmin.fieldsets + (("Platform", {"fields": ("role", "preferred_language", "time_zone")}),)
    list_display = ("username", "email", "role", "is_staff")
    list_filter = ("role",)

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name == "time_zone":       # a list of real zones instead of free text
            return forms.ChoiceField(choices=ZONE_CHOICES, initial=db_field.default)
        return super().formfield_for_dbfield(db_field, request, **kwargs)


class AnswerOptionInline(admin.TabularInline):
    model = AnswerOption
    extra = 4  # four empty answer rows under each question


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    inlines = [AnswerOptionInline]
    list_display = ("text", "is_active")


# Every other model gets a plain admin page.
for model in apps.get_app_config("core").get_models():
    if not admin.site.is_registered(model):
        admin.site.register(model)
