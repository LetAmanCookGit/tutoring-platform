from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .middleware import zone_for
from . import algorithms, services
from .decorators import role_required
from .forms import (DiagnosticTestForm, MessageForm, QuestionForm, ResourceForm, ScheduleLessonForm,
                    SignUpForm, TeacherApplicationForm, TimeZoneForm, TrialReviewForm)
from .models import (Announcement, DiagnosticAttempt, Lesson, Message, Notification, ProficiencyLevel, Question,
                     Resource,
                     TeacherProfile, User)


def csrf_failure(request, reason=""):
    """A form was sent from a page that is out of date, usually because another account has
    logged in since in another tab. Nothing is saved; the user is told who is logged in now."""
    return render(request, "403.html", {"out_of_date": True}, status=403)


def signup(request):
    if request.user.is_authenticated:      # signing up would silently replace the account in every tab
        return redirect("dashboard")
    form = SignUpForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        return redirect("dashboard")
    return render(request, "registration/signup.html", {"form": form})


@login_required
def dashboard(request):
    """Send each role to its own dashboard."""
    targets = {User.Role.ADMIN: "admin_dashboard",
               User.Role.TEACHER: "teacher_dashboard",
               User.Role.STUDENT: "student_dashboard"}
    return redirect(targets[request.user.role])


# ---------------- Admin ----------------
@role_required(User.Role.ADMIN)
def admin_dashboard(request):
    statuses = TeacherProfile.Status
    teachers = TeacherProfile.objects.select_related("user").prefetch_related("preferred_levels")
    # One query for all the trials, instead of one for each teacher
    trials = {lesson.teacher_id: lesson for lesson in Lesson.objects.filter(
        lesson_type=Lesson.LessonType.TRIAL, status=Lesson.Status.SCHEDULED).order_by("-start_time")}
    columns = []
    for status, colour in ((statuses.PENDING, "amber"), (statuses.ACCEPTED, "green"), (statuses.REJECTED, "red")):
        people = list(teachers.filter(application_status=status))
        for teacher in people:
            teacher.trial = trials.get(teacher.pk)
        columns.append({"label": status.label, "colour": colour, "teachers": people})
    return render(request, "core/admin_dashboard.html", {
        "columns": columns, "proposals": trial_proposals(),
        "notifications": request.user.notifications.filter(is_read=False)})


def trial_proposals():
    """One proposed tutor and time for each waiting student, for the dashboard and the queue page."""
    zone = timezone.get_current_timezone()
    proposals = []
    for student, teacher in algorithms.fifo_trial_matching():   # queue order = fairness order
        slot = algorithms.first_common_free_slot(teacher, student) if teacher else None
        # datetime-local text in the admin's own zone, so the schedule form is pre-filled
        start = timezone.localtime(slot, zone).strftime("%Y-%m-%dT%H:%M") if slot else ""
        proposals.append({"student": student, "teacher": teacher, "slot": slot, "start": start})
    return proposals


@role_required(User.Role.ADMIN)
def matching(request):
    return render(request, "core/matching.html", {"proposals": trial_proposals(),
                                                  "suggestions": services.matching_suggestions()})


@role_required(User.Role.ADMIN)
def schedule_lesson(request):
    form = ScheduleLessonForm(request.POST or None, initial=request.GET or None)
    if request.method == "POST" and form.is_valid():
        Lesson.objects.create(created_by=request.user, **form.cleaned_data)
        messages.success(request, _("Lesson scheduled."))
        return redirect("calendar")
    return render(request, "core/form.html", {
        "form": form, "title": _("Schedule a lesson"),
        "confirm": _("Are you sure you want to schedule this lesson? The teacher and the student will see it at once.")})


@role_required(User.Role.ADMIN)
def review_trial(request, lesson_id):
    # Only a scheduled trial: a review completes the lesson, so it can never be reviewed twice
    lesson = get_object_or_404(Lesson, pk=lesson_id, lesson_type=Lesson.LessonType.TRIAL,
                               status=Lesson.Status.SCHEDULED)
    form = TrialReviewForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        services.record_trial_review(lesson, request.user, form.cleaned_data["outcome"],
                                     form.cleaned_data["notes"])
        return redirect("admin_dashboard")
    return render(request, "core/form.html", {
        "form": form, "title": _("Review trial lesson"),
        "confirm": _("Are you sure you want to save this decision? It accepts or rejects the teacher and cannot be changed here.")})


@role_required(User.Role.ADMIN)
def upload_resource(request):
    form = ResourceForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        resource = form.save(commit=False)
        resource.uploaded_by = request.user
        resource.save()
        return redirect("resources")
    return render(request, "core/form.html", {"form": form, "title": _("Upload a resource"), "multipart": True})


@role_required(User.Role.ADMIN)
def edit_test(request):
    """The whole diagnostic test with its correct answers, and an Edit button for each question."""
    questions = Question.objects.filter(is_active=True).order_by("pk").prefetch_related("options")
    return render(request, "core/edit_test.html", {"questions": questions})


@role_required(User.Role.ADMIN)
def edit_question(request, question_id):
    # Only an active question: an inactive one is the record of what earlier students answered
    question = get_object_or_404(Question, pk=question_id, is_active=True)
    form = QuestionForm(request.POST or None, question=question)
    if request.method == "POST" and form.is_valid():
        if form.has_changed():                      # saving without a change must not make a copy
            services.update_question(question, form.cleaned_data["text"], form.option_texts(),
                                     int(form.cleaned_data["correct"]))
        messages.success(request, _("Question saved."))
        return redirect("edit_test")
    return render(request, "core/edit_question.html", {"form": form})


@role_required(User.Role.ADMIN)
@require_POST
def delete_resource(request, resource_id):
    resource = get_object_or_404(Resource, pk=resource_id)
    file = resource.file
    resource.delete()
    if file:
        file.delete(save=False)      # Django keeps the uploaded file unless it is removed separately
    messages.success(request, _("Resource deleted."))
    return redirect("resources")


@role_required(User.Role.ADMIN)
@require_POST
def delete_lesson(request, lesson_id):
    """Remove a lesson completely, with its check-ins and trial review (unlike cancelling it)."""
    get_object_or_404(Lesson, pk=lesson_id).delete()
    messages.success(request, _("Lesson deleted."))
    return redirect("calendar")


@role_required(User.Role.ADMIN)
@require_POST
def clear_notifications(request, notification_id=None):
    newest = request.POST.get("up_to", "")
    services.clear_notifications(request.user, only=notification_id,
                                 up_to=int(newest) if newest.isdecimal() else None)
    return redirect("admin_dashboard")


# ---------------- Teacher ----------------
@role_required(User.Role.TEACHER)
def teacher_dashboard(request):
    return teacher_home(request)


def teacher_home(request, form=None):
    """The teacher's home page. With a form the teaching profile can be edited; without one it is
    shown as a finished card, so that a saved profile cannot be changed by accident."""
    teacher = request.user.teacher_profile
    levels = list(teacher.preferred_levels.all())
    if form is None and not levels:              # nothing saved yet: start with the form
        form = TeacherApplicationForm(instance=teacher)
    return render(request, "core/teacher_dashboard.html", {
        "teacher": teacher, "form": form, "levels": levels,
        "upcoming": services.upcoming_lessons(teacher.lessons, request.user),
        "chat": request.user.chat.select_related("author").order_by("-pk")[:3]})


@role_required(User.Role.TEACHER)
def teacher_application(request):
    teacher = request.user.teacher_profile
    form = TeacherApplicationForm(request.POST or None, instance=teacher,
                                  initial={"preferred_levels": teacher.preferred_levels.all()})
    if request.method == "POST" and form.is_valid():
        form.save()  # also saves preferred_levels through TeacherLevelPreference
        messages.success(request, _("Your teaching profile is saved."))
        return redirect("teacher_dashboard")
    return teacher_home(request, form)      # editing, or a mistake that must be corrected first


@role_required(User.Role.TEACHER)
@require_POST
def retire(request):
    services.retire_teacher(request.user.teacher_profile)
    return redirect("teacher_dashboard")


@role_required(User.Role.TEACHER, User.Role.ADMIN)
@require_POST
def cancel_lesson(request, lesson_id):
    lesson = get_object_or_404(Lesson, pk=lesson_id, status=Lesson.Status.SCHEDULED)
    if request.user.role == User.Role.TEACHER and lesson.teacher.user != request.user:
        raise PermissionDenied
    services.cancel_lesson(lesson, request.user, request.POST.get("reason", ""))
    if request.user.role == User.Role.TEACHER:
        stack = algorithms.Stack(request.session.get("undo_stack", []))
        stack.push(lesson.pk)                       # remember it so it can be undone
        request.session["undo_stack"] = stack.items
    return redirect("dashboard")


@role_required(User.Role.TEACHER)
@require_POST
def undo_cancellation(request):
    stack = algorithms.Stack(request.session.get("undo_stack", []))
    lesson = algorithms.undo_last_cancellation(request.user, stack)
    request.session["undo_stack"] = stack.items     # save the stack after popping
    if lesson:
        messages.success(request, _("Lesson restored."))
    else:
        messages.warning(request, _("Nothing could be restored."))
    return redirect("teacher_dashboard")


# ---------------- Student ----------------
@role_required(User.Role.STUDENT)
def student_dashboard(request):
    student = request.user.student_profile
    return render(request, "core/student_dashboard.html", {
        "student": student, "result": latest_result(student), "now": clock_of(request.user),
        "upcoming": services.upcoming_lessons(student.lessons, request.user),
        "resources": Resource.objects.filter(level=student.current_level).order_by("-uploaded_at")[:5]})


def latest_result(student):
    """The student's last finished test with its score as a percentage, or None."""
    attempt = student.attempts.filter(submitted_at__isnull=False).order_by("-submitted_at").first()
    if attempt:
        attempt.total = attempt.answers.count()
        attempt.percent = round(100 * attempt.score / attempt.total) if attempt.total else 0
    return attempt


@role_required(User.Role.STUDENT)
def diagnostic_test(request):
    form = DiagnosticTestForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        attempt = DiagnosticAttempt.objects.create(student=request.user.student_profile)
        level = services.submit_attempt(attempt, form.selected_option_ids())
        messages.success(request, _("Your level is %(level)s.") % {"level": level.name})
        return redirect("test_result")
    return render(request, "core/diagnostic_test.html", {"form": form})


@role_required(User.Role.STUDENT)
def test_result(request):
    student = request.user.student_profile
    result = latest_result(student)
    if result is None:
        return redirect("diagnostic_test")
    return render(request, "core/test_result.html", {"student": student, "result": result})


# ---------------- Shared ----------------
@login_required
def resources(request):
    items = Resource.objects.select_related("level").order_by("level__sort_order", "title")
    if request.user.role == User.Role.STUDENT:
        items = items.filter(level=request.user.student_profile.current_level)
    return render(request, "core/resources.html", {
        "resources": items, "levels": ProficiencyLevel.objects.all()})


def chat_member(request, user_id):
    """Whose private chat is this? Teachers and students only ever get their own; the admin
    can open anybody's."""
    if request.user.role != User.Role.ADMIN:
        if user_id not in (None, request.user.pk):
            raise PermissionDenied
        return request.user
    return get_object_or_404(User, pk=user_id, role__in=[User.Role.TEACHER, User.Role.STUDENT])


@login_required
def board(request, user_id=None):
    """The communication board: a private chat with the admin. The admin also gets an inbox."""
    is_admin = request.user.role == User.Role.ADMIN
    member = None if is_admin and user_id is None else chat_member(request, user_id)
    if request.method == "POST" and member:
        form = MessageForm(request.POST, instance=Message(member=member, author=request.user))
        if form.is_valid():
            form.save()
        return redirect("board", user_id=member.pk)
    context = {"member": member}
    role = member.role if member else request.GET.get("role", User.Role.TEACHER)
    if is_admin:
        role = role if role == User.Role.STUDENT else User.Role.TEACHER
        context.update(role=role, inbox=services.chat_inbox(role))
    if role == User.Role.TEACHER:
        context["announcements"] = Announcement.objects.select_related("author")
    return render(request, "core/announcements.html", context)


@login_required
def board_messages(request, user_id):
    """JSON for one chat: only messages newer than ?after=<id>, so each refresh stays small."""
    member = chat_member(request, user_id)
    after = request.GET.get("after", "0")
    newest = list(Message.objects.filter(member=member, pk__gt=int(after) if after.isdecimal() else 0)
                  .select_related("author").order_by("-pk")[:100])
    # Opening the chat marks the other side's messages as read (one query)
    received = Message.objects.filter(member=member, is_read=False)
    if request.user == member:
        received.exclude(author=member).update(is_read=True)
    else:
        received.filter(author=member).update(is_read=True)
    return JsonResponse([{
        "id": m.pk,
        "author": m.author.display_name,
        "mine": m.author_id == request.user.pk,
        "body": m.body,
        "time": date_format(timezone.localtime(m.created_at), "DATETIME_FORMAT"),
        "day": date_format(timezone.localtime(m.created_at), "DATE_FORMAT"),
        "clock": date_format(timezone.localtime(m.created_at), "TIME_FORMAT"),
    } for m in reversed(newest)], safe=False)


@login_required
def calendar_page(request):
    return render(request, "core/calendar.html", {"now": clock_of(request.user)})


def clock_of(user):
    """The user's own clock, so that "today" is right even if the computer is set to another zone."""
    return timezone.localtime(timezone.now(), zone_for(user.time_zone)).strftime("%Y-%m-%dT%H:%M:%S")


@login_required
def calendar_events(request):
    """JSON for FullCalendar. Times are sent already converted to the user's zone, without an offset.

    Teachers and students get the meeting code of all their own lessons. The admin only gets
    the codes of trial lessons, because the admin joins those to help the teacher."""
    user = request.user
    if user.role == User.Role.TEACHER:
        lessons = Lesson.objects.filter(teacher__user=user)
    elif user.role == User.Role.STUDENT:
        lessons = Lesson.objects.filter(student__user=user)
    else:
        lessons = Lesson.objects.all()
    zone = zone_for(user.time_zone)
    events = []
    for lesson in lessons.filter(status__in=["SCHEDULED", "COMPLETED"]).select_related(
            "teacher__user", "student__user").prefetch_related("attendance"):
        start = timezone.localtime(lesson.start_time, zone)
        end = timezone.localtime(services.lesson_end(lesson), zone)
        is_admin, is_trial = user.role == User.Role.ADMIN, lesson.lesson_type == Lesson.LessonType.TRIAL
        show_code = not is_admin or is_trial
        # Same rule as review_trial, so the button never leads to a "not found" page
        can_review = is_admin and is_trial and lesson.status == Lesson.Status.SCHEDULED
        present = services.checked_in_ids(lesson)
        expected = {lesson.teacher_id, lesson.student_id}
        # Green for a teacher or student means "I have checked in"; for the admin, "both have"
        checked_in = expected <= present if is_admin else user.pk in present
        teacher, student = lesson.teacher.user.display_name, lesson.student.user.display_name
        people = f"{teacher} / {student}" if is_admin else student if user.role == User.Role.TEACHER else teacher
        kind = _("Checked in") if checked_in else lesson.get_lesson_type_display()
        events.append({
            "classNames": ["checked-in"] if checked_in else [],
            "id": lesson.pk,
            "title": f"{'✓ ' if checked_in else ''}{kind}: {people}",
            "start": start.replace(tzinfo=None).isoformat(),
            "end": end.replace(tzinfo=None).isoformat(),
            "extendedProps": {          # shown when the lesson is clicked
                "type": lesson.get_lesson_type_display(),
                "colour": "completed" if lesson.status == Lesson.Status.COMPLETED else lesson.lesson_type.lower(),
                "status": lesson.get_status_display(),
                "teacher": teacher,
                "teacher_in": lesson.teacher_id in present,
                "student": student,
                "student_in": lesson.student_id in present,
                "time": services.local_time(lesson, user),
                # The same moment on both clocks, so that everybody can see the time difference
                "teacher_time": services.local_time(lesson, lesson.teacher.user),
                "student_time": services.local_time(lesson, lesson.student.user),
                "code": lesson.meeting_code if show_code else None,
                "link": lesson.meeting_link if show_code else None,
                "review": reverse("review_trial", args=[lesson.pk]) if can_review else None,
                "delete": reverse("delete_lesson", args=[lesson.pk]) if is_admin else None,
            },
        })
    return JsonResponse(events, safe=False)


@login_required
@require_POST
def check_in(request, lesson_id):
    lesson = get_object_or_404(Lesson, pk=lesson_id, status=Lesson.Status.SCHEDULED)
    if request.user not in (lesson.teacher.user, lesson.student.user):
        raise PermissionDenied
    if services.check_in(lesson, request.user):
        messages.success(request, _("You are checked in."))
    else:
        messages.warning(request, _("Check-in opens 10 minutes before the lesson and closes when it ends."))
    return redirect("dashboard")


@login_required
def change_time_zone(request):
    form = TimeZoneForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Time zone saved."))
        return redirect("calendar")
    return render(request, "core/time_zone.html", {"form": form})


def time_zone_search(request):
    """JSON for the time zone search box. No login needed, because the sign-up page uses it too."""
    return JsonResponse(algorithms.search_time_zones(request.GET.get("q", "")), safe=False)


@login_required
@require_POST
def save_language(request):
    """Remember the chosen language on the account, then let Django switch it."""
    from django.views.i18n import set_language
    language = request.POST.get("language")
    if language in dict(User.Language.choices):
        request.user.preferred_language = language
        request.user.save(update_fields=["preferred_language"])
    return set_language(request)
