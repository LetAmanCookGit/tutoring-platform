from datetime import timedelta
from zoneinfo import available_timezones

from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from . import services
from .models import (Announcement, Message, ProficiencyLevel, Question, Resource,
                     StudentProfile, TeacherProfile, User)


class SignUpForm(UserCreationForm):
    """Public sign-up. Only Teacher or Student can be chosen; Admins are created by the manager."""

    role = forms.ChoiceField(label=_("I am a"),
                             choices=[(User.Role.TEACHER, _("Teacher")), (User.Role.STUDENT, _("Student"))])

    # A drop-down of real zone names, so a typo such as "Africa/Addis Ababa" cannot be saved.
    time_zone = forms.ChoiceField(label=_("Time zone"), initial="Asia/Shanghai",
                                  choices=[(z, z) for z in sorted(available_timezones())])

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "email", "first_name", "last_name", "preferred_language", "time_zone")
        labels = {"preferred_language": _("Preferred language")}

    @transaction.atomic
    def save(self, commit=True):
        user = super().save(commit=False)
        user.role = self.cleaned_data["role"]
        user.save()
        if user.role == User.Role.TEACHER:
            TeacherProfile.objects.create(user=user)
        else:
            StudentProfile.objects.create(user=user)
        return user


class DiagnosticTestForm(forms.Form):
    """One radio-button question per active Question. Every question must be answered."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for q in Question.objects.filter(is_active=True).prefetch_related("options"):
            self.fields[f"q{q.pk}"] = forms.ModelChoiceField(
                queryset=q.options.all(), widget=forms.RadioSelect, label=q.text,
                required=True, empty_label=None)

    def selected_option_ids(self):
        return [option.pk for option in self.cleaned_data.values()]


class TeacherApplicationForm(forms.ModelForm):
    preferred_levels = forms.ModelMultipleChoiceField(
        queryset=ProficiencyLevel.objects.all(), widget=forms.CheckboxSelectMultiple,
        label=_("Student levels you prefer to teach"))

    class Meta:
        model = TeacherProfile
        fields = ("bio", "preferred_levels")
        labels = {"bio": _("Bio")}


class ScheduleLessonForm(forms.Form):
    teacher = forms.ModelChoiceField(label=_("Teacher"), queryset=TeacherProfile.objects.select_related("user"))
    student = forms.ModelChoiceField(label=_("Student"), queryset=StudentProfile.objects.select_related("user"))
    lesson_type = forms.ChoiceField(label=_("Lesson type"), choices=[("TRIAL", _("Trial")), ("REGULAR", _("Regular"))])
    start_time = forms.DateTimeField(label=_("Start time"), widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
                                     help_text=_("In your own time zone"))
    duration_minutes = forms.IntegerField(label=_("Duration minutes"), min_value=15, max_value=180, initial=30)
    meeting_code = forms.CharField(
        label=_("Meeting code"), max_length=50,
        help_text=_("Trial lesson: your own meeting code. Regular lesson: the code the teacher sent on the communication board."))
    meeting_link = forms.URLField(label=_("Meeting link"), required=False)

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if data["start_time"] <= timezone.now():
            raise forms.ValidationError(_("The lesson must start in the future."))
        if data["lesson_type"] == "REGULAR" and data["teacher"].application_status != "ACCEPTED":
            raise forms.ValidationError(_("Only accepted teachers can teach regular lessons."))
        if data["teacher"].application_status in ("REJECTED", "RETIRED"):
            raise forms.ValidationError(_("This teacher cannot be scheduled."))
        if not services.is_free(data["teacher"], data["student"], data["start_time"],
                                data["duration_minutes"]):
            raise forms.ValidationError(_("The teacher or the student already has a lesson at that time."))
        return data


class ResourceForm(forms.ModelForm):
    class Meta:
        model = Resource
        fields = ("title", "description", "level", "file", "url")
        labels = {"title": _("Title"), "description": _("Description"), "level": _("Level"),
                  "file": _("File"), "url": _("Link")}

    def clean(self):
        data = super().clean()
        if not data.get("file") and not data.get("url"):
            raise forms.ValidationError(_("Upload a file or give a link."))
        return data


class AnnouncementForm(forms.ModelForm):
    class Meta:
        model = Announcement
        fields = ("title", "body", "category", "is_pinned")
        labels = {"title": _("Title"), "body": _("Message"), "category": _("Category"),
                  "is_pinned": _("Pin to the top")}


class MessageForm(forms.ModelForm):
    """The chat box on a communication board. An empty message is refused."""

    class Meta:
        model = Message
        fields = ("body",)


class TrialReviewForm(forms.Form):
    outcome = forms.ChoiceField(label=_("Outcome"), choices=[("PASSED", _("Passed")), ("FAILED", _("Failed"))])
    notes = forms.CharField(label=_("Notes"), widget=forms.Textarea, required=False)
