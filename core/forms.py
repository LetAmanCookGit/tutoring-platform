from datetime import timedelta

from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from . import algorithms, services
from .middleware import zone_label
from .models import (Message, ProficiencyLevel, Question, Resource, StudentProfile,
                     TeacherProfile, User)


# The real name is saved, and the readable one (without underscores) is shown
ZONE_CHOICES = [(zone, zone_label(zone)) for zone in algorithms.TIME_ZONES]


class SignUpForm(UserCreationForm):
    """Public sign-up. Only Teacher or Student can be chosen; Admins are created by the manager."""

    role = forms.ChoiceField(label=_("I am a"),
                             choices=[(User.Role.TEACHER, _("Teacher")), (User.Role.STUDENT, _("Student"))])

    # A drop-down of real zone names, so a typo such as "Africa/Addis Ababa" cannot be saved.
    time_zone = forms.ChoiceField(label=_("Time zone"), initial="Asia/Shanghai",
                                  choices=ZONE_CHOICES)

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


class TimeZoneForm(forms.ModelForm):
    """Lets any account change its time zone after sign-up."""

    time_zone = forms.ChoiceField(label=_("Time zone"), choices=ZONE_CHOICES)

    class Meta:
        model = User
        fields = ("time_zone",)


class DiagnosticTestForm(forms.Form):
    """One radio-button question per active Question. Every question must be answered."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for q in Question.objects.filter(is_active=True).order_by("pk").prefetch_related("options"):
            self.fields[f"q{q.pk}"] = forms.ModelChoiceField(
                queryset=q.options.all(), widget=forms.RadioSelect, label=q.text,
                required=True, empty_label=None)

    def selected_option_ids(self):
        return [option.pk for option in self.cleaned_data.values()]


class QuestionForm(forms.Form):
    """The admin edits one test question: its text, its answers and which answer is correct."""

    text = forms.CharField(label=_("Question"), widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}))

    def __init__(self, *args, question, **kwargs):
        options = list(question.options.order_by("pk"))
        self.numbers = range(1, max(len(options), 4) + 1)      # a question has at least four answers
        initial = {"text": question.text}
        for number, option in enumerate(options, start=1):
            initial[f"option_{number}"] = option.text
            if option.is_correct:
                initial["correct"] = str(number)
        super().__init__(*args, initial=initial, **kwargs)
        for number in self.numbers:
            self.fields[f"option_{number}"] = forms.CharField(
                label=_("Answer %(number)s") % {"number": number}, max_length=255,
                widget=forms.TextInput(attrs={"class": "form-control"}))
        # Radio buttons, so exactly one answer can be marked as correct
        self.fields["correct"] = forms.ChoiceField(
            label=_("Correct answer"), widget=forms.RadioSelect, choices=[(str(n), n) for n in self.numbers])

    def option_rows(self):
        """Each answer box next to its radio button, for the template."""
        return zip(self["correct"], [self[f"option_{n}"] for n in self.numbers])

    def option_texts(self):
        return [self.cleaned_data[f"option_{n}"] for n in self.numbers]

    def clean(self):
        data = super().clean()
        if not self.errors and len(set(self.option_texts())) < len(self.numbers):
            # Two equal answers would let a student choose the right text and still lose the mark
            raise forms.ValidationError(_("Every answer must be different."))
        return data


class TeacherApplicationForm(forms.ModelForm):
    preferred_levels = forms.ModelMultipleChoiceField(
        queryset=ProficiencyLevel.objects.all(), widget=forms.CheckboxSelectMultiple,
        label=_("Student levels you prefer to teach"))

    class Meta:
        model = TeacherProfile
        fields = ("bio", "preferred_levels")
        labels = {"bio": _("Bio")}
        widgets = {"bio": forms.Textarea(attrs={
            "rows": 5, "placeholder": _("Your experience, your teaching style, what your students enjoy...")})}


class ScheduleLessonForm(forms.Form):
    teacher = forms.ModelChoiceField(label=_("Teacher"), queryset=TeacherProfile.objects.select_related("user"))
    student = forms.ModelChoiceField(label=_("Student"), queryset=StudentProfile.objects.select_related("user"))
    lesson_type = forms.ChoiceField(label=_("Lesson type"), choices=[("TRIAL", _("Trial")), ("REGULAR", _("Regular"))])
    start_time = forms.DateTimeField(label=_("Start time"), widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))
    duration_minutes = forms.IntegerField(label=_("Duration minutes"), min_value=15, max_value=180, initial=30)
    meeting_code = forms.CharField(
        label=_("Meeting code"), max_length=50,
        help_text=_("Trial lesson: your own meeting code. Regular lesson: the code the teacher sent on the communication board."))
    meeting_link = forms.URLField(label=_("Meeting link"), required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Name the zone, so the admin cannot type the teacher's or the student's time by mistake
        self.fields["start_time"].help_text = _("In your own time zone: %(zone)s") % {
            "zone": zone_label(timezone.get_current_timezone_name())}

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


class MessageForm(forms.ModelForm):
    """The chat box on a communication board. An empty message is refused."""

    class Meta:
        model = Message
        fields = ("body",)


class TrialReviewForm(forms.Form):
    outcome = forms.ChoiceField(label=_("Outcome"), choices=[("PASSED", _("Passed")), ("FAILED", _("Failed"))])
    notes = forms.CharField(label=_("Notes"), widget=forms.Textarea, required=False)
