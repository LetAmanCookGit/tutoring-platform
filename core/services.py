"""Business logic, kept out of the views so it can be unit-tested directly."""
import logging
from datetime import timedelta

from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Case, Count, F, Max, OuterRef, Q, Subquery, When
from django.utils import timezone, translation
from django.utils.formats import date_format

from .middleware import zone_for, zone_label
from .models import (AnswerOption, AttemptAnswer, Lesson, LessonCancellation,
                     Message, Notification, ProficiencyLevel, Question, StudentProfile, TeacherProfile,
                     TrialReview, User)

logger = logging.getLogger(__name__)

ABSENCE_LIMIT = timedelta(minutes=20)
CHECK_IN_OPENS = timedelta(minutes=10)      # how long before the start people may check in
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


def keep_old_version(question, options):
    """Copy a question to an inactive one and move the students' past answers to the copy.

    Without this, changing an answer's text would also change what earlier students
    appear to have chosen. The live question keeps its id, and so its place in the test."""
    copy = Question.objects.create(text=question.text, is_active=False)
    for option in options:
        old = AnswerOption.objects.create(question=copy, text=option.text, is_correct=option.is_correct)
        AttemptAnswer.objects.filter(selected_option=option).update(selected_option=old)


@transaction.atomic
def update_question(question, text, option_texts, correct_number):
    """Save the admin's changes to one question. correct_number counts from 1, as on the page."""
    # @transaction.atomic: a question can never be left with half of its answers changed.
    options = list(question.options.order_by("pk"))
    if AttemptAnswer.objects.filter(selected_option__question=question).exists():
        keep_old_version(question, options)
    question.text = text
    question.save()
    for number, option_text in enumerate(option_texts, start=1):
        option = options[number - 1] if number <= len(options) else AnswerOption(question=question)
        option.text = option_text
        option.is_correct = number == correct_number     # exactly one answer is correct
        option.save()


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


def local_time(lesson, user):
    """The lesson's time as this user's own clock shows it, always with the name of the zone."""
    zone = zone_for(user.time_zone)
    start = timezone.localtime(lesson.start_time, zone)
    end = timezone.localtime(lesson_end(lesson), zone)
    return f"{date_format(start, 'DATETIME_FORMAT')} – {date_format(end, 'TIME_FORMAT')} ({zone_label(zone.key)})"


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


def email_student(lesson, subject, first_line):
    """Tell the student about a change to a lesson, with the time on the student's own clock.

    on_commit: the email only goes out once the change is really saved. robust=True: if the email
    fails, the error is logged, but the lesson stays cancelled and the teacher sees no error page."""
    student = lesson.student.user
    if not student.email:
        return
    with translation.override("en"):         # the email is in English, so its dates are too
        body = f"{first_line}\nLesson: {local_time(lesson, student)}\nTeacher: {lesson.teacher.user.display_name}"
    transaction.on_commit(lambda: send_mail(subject, body, None, [student.email]), robust=True)


@transaction.atomic
def cancel_lesson(lesson, cancelled_by, reason, automatic=False):
    lesson.status = Lesson.Status.AUTO_CANCELLED if automatic else Lesson.Status.CANCELLED
    lesson.save()
    LessonCancellation.objects.create(lesson=lesson, cancelled_by=cancelled_by, reason=reason)
    kind = Notification.Kind.AUTO_CANCEL if automatic else Notification.Kind.CANCEL
    for admin in admins():
        Notification.objects.create(recipient=admin, lesson=lesson, kind=kind,
                                    message=f"Lesson {lesson.pk} cancelled: {reason}")
    if not automatic:
        # The reason is left out: the teacher writes it for the admin, and it can be private
        email_student(lesson, "Lesson cancelled", "Your lesson has been cancelled.")


def clear_notifications(user, up_to=None, only=None):
    """Hide the user's notifications: one of them, or all those up to the newest one on the page.

    They are marked as read instead of deleted, so the record of absences is kept. With up_to,
    an alert that arrives while the admin is looking at the page is not cleared unseen."""
    unread = user.notifications.filter(is_read=False)
    if only is not None:
        unread = unread.filter(pk=only)
    if up_to is not None:
        unread = unread.filter(pk__lte=up_to)
    return unread.update(is_read=True)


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
def check_in_is_open(lesson, now=None):
    """Check-in is possible from 10 minutes before the start until the end of the lesson."""
    now = now or timezone.now()
    return (lesson.status == Lesson.Status.SCHEDULED
            and lesson.start_time - CHECK_IN_OPENS <= now < lesson_end(lesson))


def checked_in_ids(lesson):
    """The users who have checked in. Uses .all(), so prefetch_related avoids a query per lesson."""
    return {record.user_id for record in lesson.attendance.all()}


def upcoming_lessons(lessons, user, now=None):
    """Scheduled lessons that have not ended, with what the dashboard needs for the check-in button."""
    now = now or timezone.now()
    upcoming = []
    for lesson in (lessons.filter(status=Lesson.Status.SCHEDULED).order_by("start_time")
                   .select_related("teacher__user", "student__user").prefetch_related("attendance")):
        if lesson_end(lesson) <= now:
            continue
        lesson.checked_in = user.pk in checked_in_ids(lesson)
        lesson.can_check_in = check_in_is_open(lesson, now)
        lesson.started = lesson.start_time <= now
        lesson.check_in_opens = lesson.start_time - CHECK_IN_OPENS
        lesson.opens_in_seconds = max(0, int((lesson.check_in_opens - now).total_seconds()) + 1)
        upcoming.append(lesson)
    return upcoming


def check_in(lesson, user, now=None):
    """Record a check-in, or return None if check-in is not open.

    A check-in after the start time is a tardy and alerts the admin."""
    now = now or timezone.now()
    if not check_in_is_open(lesson, now):
        return None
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


def send_reminder(address, body):
    """Send one reminder; True if it worked. Everybody gets an email of their own, so that teacher
    and student never see each other's address (they only have contact through the admin)."""
    try:
        send_mail("Lesson reminder", body, None, [address])
        return True
    except OSError:                          # includes every SMTP error and a lost connection
        # One bad address must not stop the reminders of the other lessons
        logger.exception("A lesson reminder could not be sent")
        return False


def send_due_reminders(now=None):
    """Email teacher and student once for every lesson starting within the next 24 hours."""
    now = now or timezone.now()
    sent = 0
    for lesson in Lesson.objects.filter(status=Lesson.Status.SCHEDULED, reminder_sent=False,
                                        start_time__gt=now, start_time__lte=now + REMINDER_WINDOW):
        with translation.override("en"):     # the email is in English, so its dates are too
            # Both people read the same text, so it gives the time on each person's clock
            body = ("You have a lesson soon.\n"
                    f"Teacher's time: {local_time(lesson, lesson.teacher.user)}\n"
                    f"Student's time: {local_time(lesson, lesson.student.user)}")
        delivered = [send_reminder(user.email, body) for user in (lesson.teacher.user, lesson.student.user)
                     if user.email]
        # If the mail server is down nobody is reached, so the flag stays off and the next run tries
        # again. If one of the two is reached the flag is set, or that person would get it every run.
        if delivered and not any(delivered):
            continue
        lesson.reminder_sent = True
        lesson.save(update_fields=["reminder_sent"])
        sent += 1
    return sent
