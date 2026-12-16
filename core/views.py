from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .middleware import zone_for
from . import algorithms, services
from .decorators import role_required
from .forms import (AnnouncementForm, DiagnosticTestForm, ResourceForm, ScheduleLessonForm,
                    SignUpForm, TeacherApplicationForm, TrialReviewForm)
from .models import (Announcement, DiagnosticAttempt, Lesson, Notification, Resource,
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
        d = form.cleaned_data
        Lesson.objects.create(teacher=d["teacher"], student=d["student"], created_by=request.user,
                              lesson_type=d["lesson_type"], start_time=d["start_time"],
                              duration_minutes=d["duration_minutes"], meeting_link=d["meeting_link"])
        messages.success(request, _("Lesson scheduled."))
        return redirect("matching")
    return render(request, "core/form.html", {"form": form, "title": _("Schedule a lesson")})


@role_required(User.Role.ADMIN)
def review_trial(request, lesson_id):
    lesson = get_object_or_404(Lesson, pk=lesson_id, lesson_type=Lesson.LessonType.TRIAL)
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


@role_required(User.Role.ADMIN)
def post_announcement(request):
    form = AnnouncementForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        announcement = form.save(commit=False)
        announcement.author = request.user
        announcement.save()
        return redirect("announcements")
    return render(request, "core/form.html", {"form": form, "title": _("Post an announcement")})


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


@role_required(User.Role.TEACHER, User.Role.ADMIN)
def announcements(request):
    return render(request, "core/announcements.html", {"announcements": Announcement.objects.all()})


@login_required
def calendar_page(request):
    return render(request, "core/calendar.html")


@login_required
def calendar_events(request):
    """JSON for FullCalendar. Times are sent already converted to the user's zone, without an offset."""
    user = request.user
    if user.role == User.Role.TEACHER:
        lessons = Lesson.objects.filter(teacher__user=user)
    elif user.role == User.Role.STUDENT:
        lessons = Lesson.objects.filter(student__user=user)
    else:
        lessons = Lesson.objects.all()
    zone = zone_for(user.time_zone)
    events = []
    for lesson in lessons.exclude(status__in=["CANCELLED", "AUTO_CANCELLED"]).select_related(
            "teacher__user", "student__user"):
        start = timezone.localtime(lesson.start_time, zone)
        end = start + timedelta(minutes=lesson.duration_minutes)
        events.append({
            "id": lesson.pk,
            "title": f"{lesson.get_lesson_type_display()}: {lesson.teacher.user} / {lesson.student.user}",
            "start": start.replace(tzinfo=None).isoformat(),
            "end": end.replace(tzinfo=None).isoformat(),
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
