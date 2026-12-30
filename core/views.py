from datetime import timedelta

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
from .forms import (DiagnosticTestForm, MessageForm, ResourceForm, ScheduleLessonForm,
                    SignUpForm, TeacherApplicationForm, TrialReviewForm)
from .models import (Announcement, DiagnosticAttempt, Lesson, Message, Notification, Resource,
                     TeacherProfile, User)


def signup(request):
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
    context = {
        "pending": TeacherProfile.objects.filter(application_status=statuses.PENDING),
        "accepted": TeacherProfile.objects.filter(application_status=statuses.ACCEPTED),
        "rejected": TeacherProfile.objects.filter(application_status=statuses.REJECTED),
        "notifications": request.user.notifications.filter(is_read=False),
    }
    return render(request, "core/admin_dashboard.html", context)


@role_required(User.Role.ADMIN)
def matching(request):
    zone = timezone.get_current_timezone()
    proposals = []
    for student, teacher in algorithms.fifo_trial_matching():   # queue order = fairness order
        slot = algorithms.first_common_free_slot(teacher, student) if teacher else None
        # datetime-local text in the admin's own zone, so the schedule form is pre-filled
        start = timezone.localtime(slot, zone).strftime("%Y-%m-%dT%H:%M") if slot else ""
        proposals.append({"student": student, "teacher": teacher, "slot": slot, "start": start})
    return render(request, "core/matching.html", {"proposals": proposals,
                                                  "suggestions": services.matching_suggestions()})


@role_required(User.Role.ADMIN)
def schedule_lesson(request):
    form = ScheduleLessonForm(request.POST or None, initial=request.GET or None)
    if request.method == "POST" and form.is_valid():
        Lesson.objects.create(created_by=request.user, **form.cleaned_data)
        messages.success(request, _("Lesson scheduled."))
        return redirect("calendar")
    return render(request, "core/form.html", {"form": form, "title": _("Schedule a lesson")})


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
    return render(request, "core/form.html", {"form": form, "title": _("Review trial lesson")})


@role_required(User.Role.ADMIN)
def upload_resource(request):
    form = ResourceForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        resource = form.save(commit=False)
        resource.uploaded_by = request.user
        resource.save()
        return redirect("resources")
    return render(request, "core/form.html", {"form": form, "title": _("Upload a resource"), "multipart": True})


# ---------------- Teacher ----------------
@role_required(User.Role.TEACHER)
def teacher_dashboard(request):
    teacher = request.user.teacher_profile
    upcoming = (teacher.lessons.filter(status=Lesson.Status.SCHEDULED)
                .select_related("student__user").order_by("start_time"))
    return render(request, "core/teacher_dashboard.html", {"teacher": teacher, "upcoming": upcoming})


@role_required(User.Role.TEACHER)
def teacher_application(request):
    teacher = request.user.teacher_profile
    form = TeacherApplicationForm(request.POST or None, instance=teacher,
                                  initial={"preferred_levels": teacher.preferred_levels.all()})
    if request.method == "POST" and form.is_valid():
        form.save()  # also saves preferred_levels through TeacherLevelPreference
        return redirect("teacher_dashboard")
    return render(request, "core/form.html", {"form": form, "title": _("Trial lesson application")})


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
    upcoming = (student.lessons.filter(status=Lesson.Status.SCHEDULED)
                .select_related("teacher__user").order_by("start_time"))
    return render(request, "core/student_dashboard.html", {"student": student, "upcoming": upcoming})


@role_required(User.Role.STUDENT)
def diagnostic_test(request):
    form = DiagnosticTestForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        attempt = DiagnosticAttempt.objects.create(student=request.user.student_profile)
        level = services.submit_attempt(attempt, form.selected_option_ids())
        messages.success(request, _("Your level is %(level)s.") % {"level": level.name})
        return redirect("student_dashboard")
    return render(request, "core/form.html", {"form": form, "title": _("Diagnostic test")})


# ---------------- Shared ----------------
@login_required
def resources(request):
    items = Resource.objects.select_related("level")
    if request.user.role == User.Role.STUDENT:
        items = items.filter(level=request.user.student_profile.current_level)
    return render(request, "core/resources.html", {"resources": items})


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
        "author": str(m.author),
        "mine": m.author_id == request.user.pk,
        "body": m.body,
        "time": date_format(timezone.localtime(m.created_at), "DATETIME_FORMAT"),
    } for m in reversed(newest)], safe=False)


@login_required
def calendar_page(request):
    return render(request, "core/calendar.html")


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
            "teacher__user", "student__user"):
        start = timezone.localtime(lesson.start_time, zone)
        end = start + timedelta(minutes=lesson.duration_minutes)
        is_admin, is_trial = user.role == User.Role.ADMIN, lesson.lesson_type == Lesson.LessonType.TRIAL
        show_code = not is_admin or is_trial
        # Same rule as review_trial, so the button never leads to a "not found" page
        can_review = is_admin and is_trial and lesson.status == Lesson.Status.SCHEDULED
        events.append({
            "id": lesson.pk,
            "title": f"{lesson.get_lesson_type_display()}: {lesson.teacher.user} / {lesson.student.user}",
            "start": start.replace(tzinfo=None).isoformat(),
            "end": end.replace(tzinfo=None).isoformat(),
            "extendedProps": {          # shown when the lesson is clicked
                "type": lesson.get_lesson_type_display(),
                "status": lesson.get_status_display(),
                "teacher": str(lesson.teacher.user),
                "student": str(lesson.student.user),
                "time": f"{start:%d-%m-%Y %H:%M}–{end:%H:%M} ({zone.key})",
                "code": lesson.meeting_code if show_code else None,
                "link": lesson.meeting_link if show_code else None,
                "review": reverse("review_trial", args=[lesson.pk]) if can_review else None,
            },
        })
    return JsonResponse(events, safe=False)


@login_required
@require_POST
def check_in(request, lesson_id):
    lesson = get_object_or_404(Lesson, pk=lesson_id, status=Lesson.Status.SCHEDULED)
    if request.user not in (lesson.teacher.user, lesson.student.user):
        raise PermissionDenied
    services.check_in(lesson, request.user)
    return redirect("dashboard")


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
