"""
Butterfly Tutoring - database models (Criterion C exemplar)

Every table below is in Third Normal Form (3NF):
  1NF - every field holds one atomic value; no repeating groups
        (e.g. a teacher's preferred levels live in their own junction table,
        not in a comma-separated column).
  2NF - every non-key field depends on the WHOLE primary key
        (all tables use a single-column surrogate key `id`, or the junction
        table's composite key has no extra non-key fields).
  3NF - no non-key field depends on another non-key field
        (e.g. a level's name and score range are stored once in
        ProficiencyLevel, not copied into every student row).
"""
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils.translation import gettext_lazy as _


# --------------------------------------------------------------------------
# 1. Users and roles
# --------------------------------------------------------------------------
class User(AbstractUser):
    """One login for everybody. The role decides which dashboard they see."""

    class Role(models.TextChoices):
        ADMIN = "ADMIN", _("Admin")
        TEACHER = "TEACHER", _("Teacher")
        STUDENT = "STUDENT", _("Student")

    class Language(models.TextChoices):
        ENGLISH = "en", "English"
        CHINESE = "zh-hans", "简体中文"

    role = models.CharField(max_length=10, choices=Role.choices, default=Role.STUDENT)
    preferred_language = models.CharField(
        max_length=10, choices=Language.choices, default=Language.ENGLISH
    )
    time_zone = models.CharField(max_length=50, default="Asia/Shanghai")

    def __str__(self):
        return f"{self.display_name} ({self.role})"

    @property
    def display_name(self):
        """The full name, or else the login name with spaces instead of underscores.

        Only what people see changes: they still log in with their real username."""
        return self.get_full_name() or self.username.replace("_", " ").strip() or self.username

    @property
    def initials(self):
        """One or two letters for the round picture next to a name."""
        return "".join(word[0] for word in self.display_name.split()[:2]).upper()

    @property
    def avatar_colour(self):
        """0-5: the same person always gets the same colour."""
        return self.pk % 6


class ProficiencyLevel(models.Model):
    """Lookup table: Beginner / Intermediate / Advanced and their score bands."""

    name = models.CharField(max_length=30, unique=True)
    min_score = models.PositiveSmallIntegerField()
    max_score = models.PositiveSmallIntegerField()
    sort_order = models.PositiveSmallIntegerField(unique=True)

    class Meta:
        ordering = ["sort_order"]

    def __str__(self):
        return self.name


class TeacherProfile(models.Model):
    """Extra data that only teachers have (1:1 with User)."""

    class Status(models.TextChoices):
        PENDING = "PENDING", _("Pending")
        ACCEPTED = "ACCEPTED", _("Accepted")
        REJECTED = "REJECTED", _("Rejected")
        RETIRED = "RETIRED", _("Retired")

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True,
        related_name="teacher_profile",
    )
    bio = models.TextField(blank=True)
    application_status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING
    )
    applied_at = models.DateTimeField(auto_now_add=True)
    retired_at = models.DateTimeField(null=True, blank=True)
    preferred_levels = models.ManyToManyField(
        ProficiencyLevel, through="TeacherLevelPreference", related_name="teachers"
    )

    def __str__(self):
        return str(self.user)


class TeacherLevelPreference(models.Model):
    """Junction table (M:N): which student levels a teacher wants to teach."""

    teacher = models.ForeignKey(TeacherProfile, on_delete=models.CASCADE)
    level = models.ForeignKey(ProficiencyLevel, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["teacher", "level"], name="uniq_teacher_level")
        ]


class StudentProfile(models.Model):
    """Extra data that only students have (1:1 with User)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True,
        related_name="student_profile",
    )
    # Null until the diagnostic test is finished. The admin may override it.
    current_level = models.ForeignKey(
        ProficiencyLevel, on_delete=models.PROTECT, null=True, blank=True,
        related_name="students",
    )

    def __str__(self):
        return str(self.user)


# --------------------------------------------------------------------------
# 2. Diagnostic test
# --------------------------------------------------------------------------
class Question(models.Model):
    text = models.TextField()
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.text[:60]


class AnswerOption(models.Model):
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="options")
    text = models.CharField(max_length=255)
    is_correct = models.BooleanField(default=False)

    def __str__(self):
        return self.text


class DiagnosticAttempt(models.Model):
    student = models.ForeignKey(StudentProfile, on_delete=models.CASCADE, related_name="attempts")
    started_at = models.DateTimeField(auto_now_add=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    # Calculated once on submission and never edited, so it is a fixed record of
    # the result. The level is NOT stored here (it is looked up from the score
    # range), which avoids a transitive dependency.
    score = models.PositiveSmallIntegerField(null=True, blank=True)


class AttemptAnswer(models.Model):
    """One row per option a student picked. The question is reached through the
    option (option -> question), so it is not repeated here."""

    attempt = models.ForeignKey(DiagnosticAttempt, on_delete=models.CASCADE, related_name="answers")
    selected_option = models.ForeignKey(AnswerOption, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["attempt", "selected_option"], name="uniq_attempt_option")
        ]


# --------------------------------------------------------------------------
# 3. Lessons, trials, attendance
# --------------------------------------------------------------------------
class Lesson(models.Model):
    """Both 30-minute trial lessons and normal paid lessons."""

    class LessonType(models.TextChoices):
        TRIAL = "TRIAL", _("Trial")
        REGULAR = "REGULAR", _("Regular")

    class Status(models.TextChoices):
        SCHEDULED = "SCHEDULED", _("Scheduled")
        COMPLETED = "COMPLETED", _("Completed")
        CANCELLED = "CANCELLED", _("Cancelled")
        AUTO_CANCELLED = "AUTO_CANCELLED", _("Auto-cancelled (20 min absence)")

    teacher = models.ForeignKey(TeacherProfile, on_delete=models.PROTECT, related_name="lessons")
    student = models.ForeignKey(StudentProfile, on_delete=models.PROTECT, related_name="lessons")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="lessons_created"
    )
    lesson_type = models.CharField(max_length=10, choices=LessonType.choices)
    start_time = models.DateTimeField()  # stored in UTC, shown in each user's time zone
    duration_minutes = models.PositiveSmallIntegerField(default=30)
    # Trial lesson: the admin's code. Regular lesson: the code the teacher sent in the board chat.
    meeting_code = models.CharField(max_length=50, blank=True)
    meeting_link = models.URLField(blank=True)
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.SCHEDULED)
    reminder_sent = models.BooleanField(default=False)

    class Meta:
        ordering = ["start_time"]


class LessonCancellation(models.Model):
    """Only exists for cancelled lessons, so Lesson has no mostly-empty columns."""

    lesson = models.OneToOneField(Lesson, on_delete=models.CASCADE, primary_key=True,
                                  related_name="cancellation")
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True
    )  # null = cancelled automatically by the system
    reason = models.TextField(blank=True)
    cancelled_at = models.DateTimeField(auto_now_add=True)


class TrialReview(models.Model):
    """The admin's decision after a trial lesson. Drives the Accepted/Rejected dashboard."""

    class Outcome(models.TextChoices):
        PASSED = "PASSED", _("Passed")
        FAILED = "FAILED", _("Failed")

    lesson = models.OneToOneField(Lesson, on_delete=models.CASCADE, primary_key=True,
                                  related_name="trial_review")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    notes = models.TextField(blank=True)
    reviewed_at = models.DateTimeField(auto_now_add=True)


class AttendanceRecord(models.Model):
    """A check-in. Lateness is calculated (checked_in_at - lesson.start_time), not stored."""

    lesson = models.ForeignKey(Lesson, on_delete=models.CASCADE, related_name="attendance")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    checked_in_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["lesson", "user"], name="uniq_lesson_checkin")
        ]


class Notification(models.Model):
    class Kind(models.TextChoices):
        TARDY = "TARDY", _("Late arrival")
        AUTO_CANCEL = "AUTO_CANCEL", _("Automatic cancellation")
        CANCEL = "CANCEL", _("Lesson cancelled")
        RETIREMENT = "RETIREMENT", _("Teacher retirement")
        REMINDER = "REMINDER", _("Lesson reminder")

    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                  related_name="notifications")
    lesson = models.ForeignKey(Lesson, on_delete=models.SET_NULL, null=True, blank=True)
    kind = models.CharField(max_length=15, choices=Kind.choices)
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]


# --------------------------------------------------------------------------
# 4. Resources and communication board
# --------------------------------------------------------------------------
class Resource(models.Model):
    title = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    file = models.FileField(upload_to="resources/", blank=True)
    url = models.URLField(blank=True)
    level = models.ForeignKey(ProficiencyLevel, on_delete=models.PROTECT, related_name="resources")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    @property
    def file_type(self):
        """PDF, DOCX, MP3 ... for a file, or an empty string for a link."""
        return self.file.name.rpartition(".")[2].upper() if self.file and "." in self.file.name else ""

    @property
    def address(self):
        return self.file.url if self.file else self.url

    @property
    def thumbnail_kind(self):
        """Which kind of thumbnail the Resources page can draw for this resource."""
        kinds = {"image": ("PNG", "JPG", "JPEG", "GIF", "WEBP", "SVG"), "pdf": ("PDF",),
                 "video": ("MP4", "WEBM", "MOV"), "audio": ("MP3", "WAV", "M4A", "OGG"),
                 "slides": ("PPT", "PPTX"), "sheet": ("XLS", "XLSX", "CSV"), "text": ("DOC", "DOCX", "TXT")}
        if not self.file:
            return "youtube" if self.youtube_id else "link"
        return next((kind for kind, types in kinds.items() if self.file_type in types), "file")

    @property
    def youtube_id(self):
        """The id of a YouTube video, which gives the address of its picture. Empty for other links."""
        link = urlparse(self.url)
        host = (link.hostname or "").removeprefix("www.").removeprefix("m.")
        if host == "youtu.be":
            video = link.path.strip("/")
        elif host == "youtube.com":
            video = parse_qs(link.query).get("v", [""])[0]
        else:
            return ""
        # Real ids only have letters, digits, - and _, so nothing else can get into the address
        return video if video.replace("-", "").replace("_", "").isalnum() else ""

    @property
    def site(self):
        return (urlparse(self.url).hostname or "").removeprefix("www.")


class Announcement(models.Model):
    class Category(models.TextChoices):
        GENERAL = "GENERAL", _("General")
        PAYMENT = "PAYMENT", _("Payment")

    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    title = models.CharField(max_length=150)
    body = models.TextField()
    category = models.CharField(max_length=10, choices=Category.choices, default=Category.GENERAL)
    is_pinned = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_pinned", "-created_at"]


class Message(models.Model):
    """One message in a private chat between one teacher or student (the member) and the admin."""

    member = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="chat")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="messages_sent")
    body = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)  # True once the other side has opened the chat

    class Meta:
        ordering = ["pk"]
