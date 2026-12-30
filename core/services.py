"""Business logic, kept out of the views so it can be unit-tested directly."""
from datetime import timedelta

from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Case, Count, F, Max, OuterRef, Q, Subquery, When
from django.utils import timezone

from .models import (AnswerOption, AttemptAnswer, Lesson, LessonCancellation,
                     Message, Notification, ProficiencyLevel, StudentProfile, TeacherProfile,
                     TrialReview, User)

ABSENCE_LIMIT = timedelta(minutes=20)
REMINDER_WINDOW = timedelta(hours=24)


# ---------- Task 4: diagnostic test ----------
def level_for_score(score):
    """Return the ProficiencyLevel whose min_score <= score <= max_score."""
    # One range query: the bands live in the database, so changing a band needs no code change.
    return ProficiencyLevel.objects.get(min_score__lte=score, max_score__gte=score)


@transaction.atomic
def submit_attempt(attempt, selected_option_ids):
    # @transaction.atomic: the answers, the score and the level are saved together or not at all.
    options = AnswerOption.objects.filter(id__in=selected_option_ids)
    # bulk_create stores all 25 answers with a single INSERT instead of 25.
    AttemptAnswer.objects.bulk_create(
        [AttemptAnswer(attempt=attempt, selected_option=o) for o in options])
    # The database counts the correct answers, so the browser can never send its own score.
    attempt.score = options.filter(is_correct=True).count()
    attempt.submitted_at = timezone.now()
    attempt.save()
    student = attempt.student
    student.current_level = level_for_score(attempt.score)
    student.save()
    return student.current_level


# ---------- Task 5: tutor applications ----------
@transaction.atomic
def record_trial_review(lesson, admin_user, outcome, notes=""):
    review = TrialReview.objects.create(lesson=lesson, reviewed_by=admin_user,
                                        outcome=outcome, notes=notes)
    lesson.status = Lesson.Status.COMPLETED
    lesson.save()
    teacher = lesson.teacher
    teacher.application_status = (TeacherProfile.Status.ACCEPTED
                                  if outcome == TrialReview.Outcome.PASSED
                                  else TeacherProfile.Status.REJECTED)
    teacher.save()
    return review


# ---------- Task 6: matching and scheduling ----------
def students_waiting_for_trial():
    return (StudentProfile.objects
            .filter(current_level__isnull=False)
            .exclude(lessons__lesson_type=Lesson.LessonType.TRIAL)
            .select_related("user", "current_level"))


def matching_suggestions():
    """{student: [pending teachers whose preferred levels include the student's level]}"""
    # For each waiting student, a join through TeacherLevelPreference finds the pending
    # teachers who prefer that student's level. select_related("user") avoids one query per name.
    return {
        s: list(TeacherProfile.objects.filter(
            application_status=TeacherProfile.Status.PENDING,
            preferred_levels=s.current_level).select_related("user"))
        for s in students_waiting_for_trial()
    }


def lesson_end(lesson):
    return lesson.start_time + timedelta(minutes=lesson.duration_minutes)


def is_free(teacher, student, start, duration_minutes, ignore_lesson=None):
    """True if neither person has another scheduled lesson overlapping [start, end)."""
    end = start + timedelta(minutes=duration_minutes)
    # The database narrows the search to this teacher's or student's lessons that start before
    # the new lesson ends (and within the last 24 hours, which bounds the lesson length).
    nearby = (Lesson.objects
              .filter(status=Lesson.Status.SCHEDULED,
                      start_time__lt=end,
                      start_time__gt=start - timedelta(hours=24))
              .filter(Q(teacher=teacher) | Q(student=student)))
    if ignore_lesson is not None:
        nearby = nearby.exclude(pk=ignore_lesson.pk)
    # Two intervals overlap when each starts before the other ends; a lesson that ends exactly
    # when the new one starts (back to back) is allowed because the test is a strict ">".
    return not any(lesson_end(other) > start for other in nearby)


# ---------- Communication board: private chats with the admin ----------
def unread_from_member():
    """A message the admin side has not read yet: unread and written by the member."""
    return Q(chat__is_read=False, chat__author=F("pk"))


def chat_inbox(role):
    """The admin's inbox for one role: one row per person, unread chats first, then the most recent.

    One query, however many people there are: the database counts the unread messages and
    finds the last message of each chat."""
    last = Message.objects.filter(member=OuterRef("pk")).order_by("-pk")
    return (User.objects.filter(role=role, is_active=True)
            .annotate(unread=Count("chat", filter=unread_from_member()),
                      last_id=Max("chat__pk"),
                      last_body=Subquery(last.values("body")[:1]),
                      last_time=Subquery(last.values("created_at")[:1]))
            .annotate(waiting=Case(When(unread__gt=0, then=1), default=0))
            .order_by("-waiting", "-last_id", "username"))


def unread_chats(user):
    """The number on the Board link. Admin: how many people are waiting. Others: unread replies."""
    if user.role == User.Role.ADMIN:
        return User.objects.filter(unread_from_member()).distinct().count()
    return user.chat.filter(is_read=False).exclude(author=user).count()


# ---------- Task 6 / Task 2: retirement and cancellation ----------
def admins():
    return User.objects.filter(role=User.Role.ADMIN)


@transaction.atomic
def cancel_lesson(lesson, cancelled_by, reason, automatic=False):
    lesson.status = Lesson.Status.AUTO_CANCELLED if automatic else Lesson.Status.CANCELLED
    lesson.save()
    LessonCancellation.objects.create(lesson=lesson, cancelled_by=cancelled_by, reason=reason)
    kind = Notification.Kind.AUTO_CANCEL if automatic else Notification.Kind.CANCEL
    for admin in admins():
        Notification.objects.create(recipient=admin, lesson=lesson, kind=kind,
                                    message=f"Lesson {lesson.pk} cancelled: {reason}")


@transaction.atomic
def retire_teacher(teacher):
    teacher.application_status = TeacherProfile.Status.RETIRED
    teacher.retired_at = timezone.now()
    teacher.save()
    for lesson in teacher.lessons.filter(status=Lesson.Status.SCHEDULED,
                                         start_time__gt=timezone.now()):
        cancel_lesson(lesson, teacher.user, "Teacher retired")
    for admin in admins():
        Notification.objects.create(recipient=admin, kind=Notification.Kind.RETIREMENT,
                                    message=f"{teacher.user} has retired.")


# ---------- Task 8: attendance, tardiness, reminders ----------
def check_in(lesson, user, now=None):
    """Record a check-in. A check-in after the start time is a tardy and alerts the admin."""
    now = now or timezone.now()
    record, created = lesson.attendance.get_or_create(user=user, defaults={"checked_in_at": now})
    if created and now > lesson.start_time:
        minutes = int((now - lesson.start_time).total_seconds() // 60)
        for admin in admins():
            Notification.objects.create(recipient=admin, lesson=lesson, kind=Notification.Kind.TARDY,
                                        message=f"{user} checked in {minutes} min late to lesson {lesson.pk}.")
    return record


def auto_cancel_overdue(now=None):
    """Cancel scheduled lessons where teacher or student has not checked in 20 minutes after the start."""
    now = now or timezone.now()
    cancelled = 0
    for lesson in Lesson.objects.filter(status=Lesson.Status.SCHEDULED,
                                        start_time__lte=now - ABSENCE_LIMIT):
        checked_in = set(lesson.attendance.values_list("user_id", flat=True))
        # Set difference: anyone expected (teacher, student) who has not checked in.
        # Only SCHEDULED lessons are read, so a cancelled lesson is never cancelled twice.
        if {lesson.teacher.user_id, lesson.student.user_id} - checked_in:
            cancel_lesson(lesson, None, "No check-in within 20 minutes of the start", automatic=True)
            cancelled += 1
    return cancelled


def send_due_reminders(now=None):
    """Email teacher and student once for every lesson starting within the next 24 hours."""
    now = now or timezone.now()
    sent = 0
    for lesson in Lesson.objects.filter(status=Lesson.Status.SCHEDULED, reminder_sent=False,
                                        start_time__gt=now, start_time__lte=now + REMINDER_WINDOW):
        recipients = [lesson.teacher.user.email, lesson.student.user.email]
        send_mail("Lesson reminder",
                  f"Your lesson starts at {lesson.start_time:%Y-%m-%d %H:%M} UTC.",
                  None, [r for r in recipients if r])
        # The flag is saved straight after sending, so the next run (every 5 minutes) skips it.
        lesson.reminder_sent = True
        lesson.save(update_fields=["reminder_sent"])
        sent += 1
    return sent
