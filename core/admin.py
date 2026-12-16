from django.apps import apps
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import AnswerOption, Question, User


@admin.register(User)
class TutoringUserAdmin(UserAdmin):
    """The normal Django user admin, plus our three extra fields."""
    fieldsets = UserAdmin.fieldsets + (("Platform", {"fields": ("role", "preferred_language", "time_zone")}),)
    list_display = ("username", "email", "role", "is_staff")
    list_filter = ("role",)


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
