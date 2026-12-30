import re
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock
from datetime import datetime, time, timedelta

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from . import algorithms, services
from .forms import QuestionForm, ScheduleLessonForm
from .models import (AnswerOption, AttemptAnswer, DiagnosticAttempt, Lesson, LessonCancellation, Message, Notification, ProficiencyLevel,
                     Question, Resource, StudentProfile, TeacherLevelPreference, TeacherProfile,
                     User)


class BaseData(TestCase):
    """Creates the three levels, one admin, one teacher and one student for every test."""

    @classmethod
    def setUpTestData(cls):
        cls.beginner = ProficiencyLevel.objects.create(name="Beginner", min_score=0, max_score=9, sort_order=1)
        cls.intermediate = ProficiencyLevel.objects.create(name="Intermediate", min_score=10, max_score=17, sort_order=2)
        cls.advanced = ProficiencyLevel.objects.create(name="Advanced", min_score=18, max_score=25, sort_order=3)
        cls.admin = User.objects.create_user("manager", "m@example.com", "pw-123456", role=User.Role.ADMIN)
        t = User.objects.create_user("ms_lee", "t@example.com", "pw-123456", role=User.Role.TEACHER)
        cls.teacher = TeacherProfile.objects.create(user=t)
        s = User.objects.create_user("wang", "s@example.com", "pw-123456", role=User.Role.STUDENT)
        cls.student = StudentProfile.objects.create(user=s, current_level=cls.intermediate)

    def lesson(self, minutes_from_now, **extra):
        return Lesson.objects.create(teacher=self.teacher, student=self.student, created_by=self.admin,
                                     lesson_type=extra.pop("lesson_type", "TRIAL"),
                                     start_time=timezone.now() + timedelta(minutes=minutes_from_now), **extra)


class SC2_SC3_LevelTests(BaseData):
    def test_score_boundaries_map_to_correct_level(self):
        expected = {0: "Beginner", 9: "Beginner", 10: "Intermediate", 17: "Intermediate",
                    18: "Advanced", 25: "Advanced"}
        for score, name in expected.items():
            with self.subTest(score=score):
                self.assertEqual(services.level_for_score(score).name, name)

    def test_submit_attempt_scores_and_assigns_level(self):
        right = []
        for i in range(12):
            q = Question.objects.create(text=f"Q{i}")
            right.append(AnswerOption.objects.create(question=q, text="right", is_correct=True).pk)
            AnswerOption.objects.create(question=q, text="wrong")
        attempt = DiagnosticAttempt.objects.create(student=self.student)
        level = services.submit_attempt(attempt, right)
        attempt.refresh_from_db()
        self.assertEqual(attempt.score, 12)
        self.assertEqual(level, self.intermediate)


class SC1_Auth_And_Roles(BaseData):
    def test_signup_creates_matching_profile(self):
        response = self.client.post(reverse("signup"), {
            "username": "newteacher", "email": "n@example.com", "first_name": "N", "last_name": "T",
            "preferred_language": "zh-hans", "time_zone": "Asia/Shanghai", "role": "TEACHER",
            "password1": "A-very-long-pass-123", "password2": "A-very-long-pass-123"})
        self.assertRedirects(response, reverse("dashboard"), target_status_code=302)
        user = User.objects.get(username="newteacher")
        self.assertEqual(user.role, "TEACHER")
        self.assertTrue(TeacherProfile.objects.filter(user=user).exists())

    def test_student_cannot_open_admin_pages(self):
        self.client.force_login(self.student.user)
        self.assertEqual(self.client.get(reverse("admin_dashboard")).status_code, 403)

    def test_dashboard_redirects_by_role(self):
        self.client.force_login(self.teacher.user)
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("teacher_dashboard"))

    def test_home_button_leads_every_role_to_its_own_dashboard(self):
        button = f'<a class="" href="{reverse("dashboard")}">Home</a>'
        for user, page in ((self.admin, "admin_dashboard"), (self.teacher.user, "teacher_dashboard"),
                           (self.student.user, "student_dashboard")):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                self.assertContains(self.client.get(reverse("calendar")), button, html=True)
                self.assertRedirects(self.client.get(reverse("dashboard")), reverse(page))

    def test_site_name_in_both_languages(self):
        for language, name in (("en", "Butterfly Tutoring"), ("zh-hans", "蝴蝶辅导")):
            with self.subTest(language=language):
                response = self.client.get(reverse("login"), headers={"accept-language": language})
                self.assertContains(response, f"<title>{name}</title>", html=True)

    def test_language_switch_is_saved_on_account(self):
        self.client.force_login(self.student.user)
        self.client.post(reverse("save_language"), {"language": "zh-hans", "next": "/"})
        self.student.user.refresh_from_db()
        self.assertEqual(self.student.user.preferred_language, "zh-hans")


class SC4_SC5_MatchingAndReview(BaseData):
    def test_pending_teacher_with_matching_level_is_suggested(self):
        TeacherLevelPreference.objects.create(teacher=self.teacher, level=self.intermediate)
        self.assertEqual(services.matching_suggestions()[self.student], [self.teacher])

    def test_teacher_with_other_level_is_not_suggested(self):
        TeacherLevelPreference.objects.create(teacher=self.teacher, level=self.advanced)
        self.assertEqual(services.matching_suggestions()[self.student], [])

    def test_student_with_trial_is_no_longer_waiting(self):
        self.lesson(60)
        self.assertNotIn(self.student, services.matching_suggestions())

    def test_overlapping_lesson_is_rejected(self):
        existing = self.lesson(120)
        form = ScheduleLessonForm({"teacher": self.teacher.pk, "student": self.student.pk,
                                   "lesson_type": "TRIAL", "duration_minutes": 30,
                                   "start_time": existing.start_time + timedelta(minutes=15)})
        self.assertFalse(form.is_valid())

    def test_back_to_back_lesson_is_allowed(self):
        existing = self.lesson(120)
        self.assertTrue(services.is_free(self.teacher, self.student,
                                         existing.start_time + timedelta(minutes=30), 30))

    def test_passed_trial_accepts_teacher(self):
        services.record_trial_review(self.lesson(-60), self.admin, "PASSED")
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.application_status, "ACCEPTED")

    def test_failed_trial_rejects_teacher(self):
        services.record_trial_review(self.lesson(-60), self.admin, "FAILED")
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.application_status, "REJECTED")

    def review_links_seen_by(self, user):
        self.client.force_login(user)
        return [e["extendedProps"]["review"] for e in self.client.get(reverse("calendar_events")).json()]

    def test_only_the_admin_gets_a_review_link_and_only_for_trials(self):
        trial = self.lesson(60)
        self.lesson(180, lesson_type="REGULAR")
        self.assertCountEqual(self.review_links_seen_by(self.admin),
                              [reverse("review_trial", args=[trial.pk]), None])
        for user in (self.teacher.user, self.student.user):
            self.assertEqual(self.review_links_seen_by(user), [None, None])

    def test_a_trial_can_only_be_reviewed_once(self):
        page = reverse("review_trial", args=[self.lesson(-10).pk])
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.post(page, {"outcome": "PASSED"}), reverse("admin_dashboard"))
        self.assertEqual(self.review_links_seen_by(self.admin), [None])
        self.assertEqual(self.client.post(page, {"outcome": "FAILED"}).status_code, 404)
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.application_status, "ACCEPTED")     # the first decision stands


class SC6_CancelAndRetire(BaseData):
    def test_retiring_cancels_future_lessons_and_alerts_admin(self):
        future = self.lesson(60 * 24)
        services.retire_teacher(self.teacher)
        future.refresh_from_db()
        self.assertEqual(future.status, "CANCELLED")
        self.assertTrue(Notification.objects.filter(recipient=self.admin, kind="RETIREMENT").exists())

    def test_teacher_cannot_cancel_someone_elses_lesson(self):
        other_user = User.objects.create_user("other", "o@example.com", "pw", role=User.Role.TEACHER)
        TeacherProfile.objects.create(user=other_user)
        lesson = self.lesson(60)
        self.client.force_login(other_user)
        self.assertEqual(self.client.post(reverse("cancel_lesson", args=[lesson.pk])).status_code, 403)


class SC7_SC8_AttendanceAndReminders(BaseData):
    def test_no_check_in_after_20_minutes_auto_cancels(self):
        lesson = self.lesson(-21)
        services.check_in(lesson, self.teacher.user, now=lesson.start_time)  # student never arrives
        self.assertEqual(services.auto_cancel_overdue(), 1)
        lesson.refresh_from_db()
        self.assertEqual(lesson.status, "AUTO_CANCELLED")
        self.assertTrue(Notification.objects.filter(recipient=self.admin, kind="AUTO_CANCEL").exists())

    def test_19_minutes_is_not_yet_cancelled(self):
        self.lesson(-19)
        self.assertEqual(services.auto_cancel_overdue(), 0)

    def test_both_checked_in_is_never_cancelled(self):
        lesson = self.lesson(-30)
        services.check_in(lesson, self.teacher.user, now=lesson.start_time)
        services.check_in(lesson, self.student.user, now=lesson.start_time)
        self.assertEqual(services.auto_cancel_overdue(), 0)

    def test_late_check_in_creates_tardy_notification(self):
        lesson = self.lesson(-5)
        services.check_in(lesson, self.teacher.user)
        self.assertTrue(Notification.objects.filter(recipient=self.admin, kind="TARDY").exists())

    def test_reminder_sent_once(self):
        self.lesson(60 * 3)
        call_command("check_lessons", stdout=StringIO())
        call_command("check_lessons", stdout=StringIO())
        # One email each, so that nobody sees the other person's address
        self.assertEqual([message.to for message in mail.outbox], [["t@example.com"], ["s@example.com"]])

    def test_one_bad_address_does_not_stop_the_other_reminders(self):
        self.lesson(60 * 3); self.lesson(60 * 5)
        with mock.patch("core.services.send_mail", side_effect=[OSError("bad address"), 1, 1, 1]) as send:
            with self.assertLogs("core.services"):
                self.assertEqual(services.send_due_reminders(), 2)
            self.assertEqual((send.call_count, services.send_due_reminders()), (4, 0))

    def test_reminder_is_tried_again_after_the_mail_server_was_down(self):
        self.lesson(60 * 3)
        with mock.patch("core.services.send_mail", side_effect=OSError("no connection")), self.assertLogs("core.services"):
            self.assertEqual(services.send_due_reminders(), 0)
        self.assertEqual(services.send_due_reminders(), 1)
        self.assertEqual(len(mail.outbox), 2)

    def test_calendar_json_uses_users_time_zone(self):
        self.student.user.time_zone = "Asia/Shanghai"   # UTC+8
        self.student.user.save()
        lesson = self.lesson(60 * 24)
        self.client.force_login(self.student.user)
        event = self.client.get(reverse("calendar_events")).json()[0]
        expected = (lesson.start_time + timedelta(hours=8)).replace(tzinfo=None, microsecond=0)
        self.assertTrue(event["start"].startswith(expected.isoformat()[:16]))


class SC9_Resources(BaseData):
    def test_student_only_sees_own_level(self):
        Resource.objects.create(title="Mid", level=self.intermediate, uploaded_by=self.admin, url="https://example.com/a")
        Resource.objects.create(title="Hard", level=self.advanced, uploaded_by=self.admin, url="https://example.com/b")
        self.client.force_login(self.student.user)
        titles = [r.title for r in self.client.get(reverse("resources")).context["resources"]]
        self.assertEqual(titles, ["Mid"])

    def test_teacher_sees_all_levels(self):
        Resource.objects.create(title="Mid", level=self.intermediate, uploaded_by=self.admin, url="https://example.com/a")
        Resource.objects.create(title="Hard", level=self.advanced, uploaded_by=self.admin, url="https://example.com/b")
        self.client.force_login(self.teacher.user)
        self.assertEqual(len(self.client.get(reverse("resources")).context["resources"]), 2)


class SC1_SavedLanguage(BaseData):
    def test_saved_language_is_used_after_login(self):
        self.student.user.preferred_language = "zh-hans"
        self.student.user.save()
        self.client.force_login(self.student.user)
        response = self.client.get(reverse("student_dashboard"))
        self.assertEqual(response.headers["Content-Language"], "zh-hans")


class SC7_Dashboards(BaseData):
    """Both dashboards list scheduled lessons only, and say so when there are none."""

    def test_dashboards_list_only_scheduled_lessons(self):
        upcoming = self.lesson(60)
        self.lesson(120, status=Lesson.Status.COMPLETED)
        for username in ("ms_lee", "wang"):
            with self.subTest(user=username):
                self.client.force_login(User.objects.get(username=username))
                response = self.client.get(reverse("dashboard"), follow=True)
                self.assertEqual(list(response.context["upcoming"]), [upcoming])

    def test_empty_message_when_no_scheduled_lessons(self):
        self.lesson(60, status=Lesson.Status.COMPLETED)
        self.client.force_login(User.objects.get(username="wang"))
        response = self.client.get(reverse("dashboard"), follow=True)
        self.assertContains(response, "No upcoming lessons.")


class DateFormat(BaseData):
    """Every date is written dd-MM-yyyy, in English and in Chinese."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # The year is far ahead and the day is above 12, so day and month cannot be confused
        cls.booked = Lesson.objects.create(
            teacher=cls.teacher, student=cls.student, created_by=cls.admin, lesson_type="TRIAL",
            start_time=datetime(2090, 3, 25, 14, 5, tzinfo=timezone.get_default_timezone()))
        User.objects.update(time_zone="UTC")

    def test_pages_use_the_same_format_in_both_languages(self):
        message = Message.objects.create(member=self.student.user, author=self.admin, body="hi")
        Message.objects.filter(pk=message.pk).update(created_at=self.booked.start_time)
        note = Notification.objects.create(recipient=self.admin, kind="TARDY", message="late")
        Notification.objects.filter(pk=note.pk).update(created_at=self.booked.start_time)
        pages = ((self.teacher.user, reverse("teacher_dashboard")),
                 (self.student.user, reverse("student_dashboard")),
                 (self.admin, reverse("admin_dashboard")),
                 (self.admin, reverse("board") + "?role=STUDENT"),
                 (self.student.user, reverse("board_messages", args=[self.student.user.pk])),
                 (self.student.user, reverse("calendar_events")))
        for language, expected in (("en", "25-03-2090 2:05 PM"), ("zh-hans", "25-03-2090 下午 2:05")):
            User.objects.update(preferred_language=language)
            for user, page in pages:
                with self.subTest(language=language, page=page):
                    self.client.force_login(user)
                    reply = self.client.get(page)
                    is_json = reply.headers["Content-Type"] == "application/json"   # writes 下午 as \\u4e0b...
                    self.assertIn(expected, str(reply.json()) if is_json else reply.content.decode())

    def test_reminder_email_uses_the_format(self):
        services.send_due_reminders(now=self.booked.start_time - timedelta(hours=2))
        self.assertIn("25-03-2090 2:05 PM – 2:35 PM (UTC)", mail.outbox[0].body)

    def test_trial_queue_uses_the_format(self):
        Lesson.objects.all().delete()                # so that the student is waiting again
        TeacherLevelPreference.objects.create(teacher=self.teacher, level=self.intermediate)
        DiagnosticAttempt.objects.create(student=self.student, score=12, submitted_at=timezone.now())
        self.client.force_login(self.admin)
        self.assertRegex(self.client.get(reverse("matching")).content.decode(),
                         r"<td>\w+ \d\d-\d\d-\d{4} \d{1,2}:\d\d [AP]M</td>")


class TimeZoneSafety(TestCase):
    """A bad saved time zone must never crash the site, and sign-up must not accept one."""

    def test_bad_saved_zone_does_not_crash_pages(self):
        user = User.objects.create_user("badzone", password="pw-12345-xyz", role="STUDENT")
        StudentProfile.objects.create(user=user)
        user.time_zone = "Africa/Addis Ababa"          # a space instead of an underscore
        user.save()
        self.client.login(username="badzone", password="pw-12345-xyz")
        self.assertEqual(self.client.get("/student/").status_code, 200)
        self.assertEqual(self.client.get("/calendar/events/").status_code, 200)

    def test_signup_rejects_unknown_zone(self):
        data = {"username": "newbie", "email": "n@example.com", "first_name": "N", "last_name": "B",
                "preferred_language": "en", "time_zone": "Africa/Addis Ababa", "role": "STUDENT",
                "password1": "pw-12345-xyz", "password2": "pw-12345-xyz"}
        response = self.client.post("/signup/", data)
        self.assertEqual(response.status_code, 200)                  # form shown again with an error
        self.assertFalse(User.objects.filter(username="newbie").exists())

    def test_signup_accepts_real_zone(self):
        data = {"username": "newbie", "email": "n@example.com", "first_name": "N", "last_name": "B",
                "preferred_language": "en", "time_zone": "Africa/Addis_Ababa", "role": "STUDENT",
                "password1": "pw-12345-xyz", "password2": "pw-12345-xyz"}
        self.client.post("/signup/", data)
        self.assertTrue(User.objects.filter(username="newbie").exists())


class FixTimeZonesCommand(TestCase):
    def test_command_repairs_spaces(self):
        user = User.objects.create_user("fixme", password="pw-12345-xyz", role="STUDENT")
        user.time_zone = "Africa/Addis Ababa"
        user.save()
        call_command("fix_time_zones", stdout=StringIO())
        user.refresh_from_db()
        self.assertEqual(user.time_zone, "Africa/Addis_Ababa")


class Efficiency(TestCase):
    """Efficiency: the number of database queries must not grow with the amount of data."""

    def setUp(self):
        self.level = ProficiencyLevel.objects.create(name="Beginner", min_score=0, max_score=25, sort_order=1)

    def _lessons(self, n):
        teacher_user = User.objects.create_user("eff_t", password="pw-12345-xyz", role="TEACHER")
        student_user = User.objects.create_user("eff_s", password="pw-12345-xyz", role="STUDENT")
        teacher = TeacherProfile.objects.create(user=teacher_user, application_status="ACCEPTED")
        student = StudentProfile.objects.create(user=student_user, current_level=self.level)
        base = timezone.now() + timedelta(days=2)
        for i in range(n):
            Lesson.objects.create(teacher=teacher, student=student, lesson_type="REGULAR", created_by=teacher_user,
                                  start_time=base + timedelta(hours=2 * i), duration_minutes=30)
        return teacher, student, base

    def test_is_free_uses_one_query_whatever_the_number_of_lessons(self):
        teacher, student, base = self._lessons(100)
        with self.assertNumQueries(1):
            services.is_free(teacher, student, base + timedelta(days=30), 30)

    def test_auto_cancel_and_reminders_finish_quickly_for_many_lessons(self):
        self._lessons(300)
        start = timezone.now()
        services.send_due_reminders()
        services.auto_cancel_overdue()
        self.assertLess((timezone.now() - start).total_seconds(), 2.0)

    def test_matching_queries_grow_per_waiting_student_not_per_teacher(self):
        for i in range(5):
            u = User.objects.create_user(f"w{i}", password="pw-12345-xyz", role="STUDENT")
            StudentProfile.objects.create(user=u, current_level=self.level)
        # 1 query for the waiting students + 1 per student for matching teachers
        with self.assertNumQueries(6):
            services.matching_suggestions()


class DataStructures(BaseData):
    """Correctness and reliability of the hand-written structures in core/algorithms.py."""

    def test_linked_queue_is_first_in_first_out(self):
        q = algorithms.LinkedQueue()
        for item in [1, 2, 3]:
            q.enqueue(item)
        self.assertEqual([q.dequeue(), q.dequeue()], [1, 2])
        q.enqueue(4)                                  # tail still correct after dequeues
        self.assertEqual([q.dequeue(), q.dequeue()], [3, 4])
        self.assertTrue(q.is_empty())
        with self.assertRaises(IndexError):
            q.dequeue()
        q.enqueue(5)                                  # works again after being emptied
        self.assertEqual((len(q), q.dequeue()), (1, 5))

    def test_stack_is_last_in_first_out_and_limited(self):
        s = algorithms.Stack(limit=3)
        for item in [1, 2, 3, 4]:
            s.push(item)
        self.assertEqual(s.items, [2, 3, 4])          # oldest action dropped
        self.assertEqual([s.pop(), s.peek()], [4, 3])
        s.pop(); s.pop()
        with self.assertRaises(IndexError):
            s.pop()

    def _pending_teacher(self, name):
        u = User.objects.create_user(name, f"{name}@example.com", "pw-123456", role=User.Role.TEACHER)
        t = TeacherProfile.objects.create(user=u)
        TeacherLevelPreference.objects.create(teacher=t, level=self.intermediate)
        return t

    def _waiting_student(self, name, minutes_ago):
        u = User.objects.create_user(name, f"{name}@example.com", "pw-123456", role=User.Role.STUDENT)
        s = StudentProfile.objects.create(user=u, current_level=self.intermediate)
        DiagnosticAttempt.objects.create(student=s, score=12,
                                         submitted_at=timezone.now() - timedelta(minutes=minutes_ago))
        return s

    def test_fifo_matching_keeps_test_order_and_shares_tutors(self):
        self.student.current_level = None             # the base student is not waiting
        self.student.save()
        a, b = self._pending_teacher("tutor_a"), self._pending_teacher("tutor_b")
        late = self._waiting_student("late", 5)
        early = self._waiting_student("early", 50)
        middle = self._waiting_student("middle", 20)
        pairs = algorithms.fifo_trial_matching()
        self.assertEqual([s for s, _ in pairs], [early, middle, late])
        self.assertEqual([t for _, t in pairs], [a, b, a])    # least-loaded tutor each time

    def test_busy_grid_marks_every_slot_a_lesson_touches(self):
        zone = timezone.get_current_timezone()                # UTC in tests
        day = (timezone.now() + timedelta(days=2)).date()
        start = datetime.combine(day, time(16, 15), tzinfo=zone)
        lesson = Lesson(start_time=start, duration_minutes=60)
        grid = algorithms.busy_grid([lesson], day, zone)
        # 16:15-17:15 touches the 16:00, 16:30 and 17:00 slots (16, 17, 18 from 08:00)
        self.assertEqual([s for s in range(algorithms.SLOTS_PER_DAY) if grid[0][s]], [16, 17, 18])
        self.assertEqual(len(grid), 7)

    def test_first_free_slot_skips_both_timetables(self):
        zone = algorithms.zone_for(self.student.user.time_zone)   # the grid uses the student's zone
        now = datetime.combine(timezone.now().date(), time(23, 0), tzinfo=zone)   # today is over
        tomorrow = now.date() + timedelta(days=1)
        at = lambda h, m: datetime.combine(tomorrow, time(h, m), tzinfo=zone)
        Lesson.objects.create(teacher=self.teacher, student=self.student, created_by=self.admin,
                              lesson_type="TRIAL", start_time=at(8, 0), duration_minutes=60)
        other = User.objects.create_user("other_t", "o@example.com", "pw-123456", role=User.Role.TEACHER)
        Lesson.objects.create(teacher=TeacherProfile.objects.create(user=other), student=self.student,
                              created_by=self.admin, lesson_type="TRIAL", start_time=at(9, 0),
                              duration_minutes=30)
        self.assertEqual(algorithms.first_common_free_slot(self.teacher, self.student, 30, now=now),
                         at(9, 30))

    def test_undo_restores_the_most_recent_cancellation_first(self):
        self.client.force_login(self.teacher.user)
        first, second = self.lesson(60 * 24), self.lesson(60 * 48)
        for lesson in (first, second):
            self.client.post(reverse("cancel_lesson", args=[lesson.pk]), {"reason": "ill"})
        self.client.post(reverse("undo_cancellation"))
        first.refresh_from_db(); second.refresh_from_db()
        self.assertEqual((first.status, second.status), ("CANCELLED", "SCHEDULED"))
        self.assertFalse(LessonCancellation.objects.filter(lesson=second).exists())

    def test_undo_skips_a_lesson_whose_time_was_taken(self):
        lesson = self.lesson(60 * 24)
        services.cancel_lesson(lesson, self.teacher.user, "ill")
        self.lesson(60 * 24)                           # the slot is booked again
        stack = algorithms.Stack([lesson.pk])
        self.assertIsNone(algorithms.undo_last_cancellation(self.teacher.user, stack))
        self.assertTrue(stack.is_empty())


class SC7_MeetingCodes(BaseData):
    """The admin schedules a lesson with its meeting code, which is then read on the calendar."""

    def codes_seen_by(self, user):
        self.client.force_login(user)
        return [e["extendedProps"]["code"] for e in self.client.get(reverse("calendar_events")).json()]

    def schedule(self, lesson_type, **extra):
        start = timezone.localtime(timezone.now() + timedelta(days=3), algorithms.zone_for(self.admin.time_zone))
        self.client.force_login(self.admin)
        return self.client.post(reverse("schedule_lesson"), {
            "teacher": self.teacher.pk, "student": self.student.pk, "lesson_type": lesson_type,
            "start_time": start.strftime("%Y-%m-%dT%H:%M"), "duration_minutes": 60, **extra})

    def test_lesson_cannot_be_scheduled_without_a_code(self):
        self.schedule("TRIAL")
        self.assertFalse(Lesson.objects.exists())

    def test_trial_code_is_seen_by_admin_teacher_and_student(self):
        self.schedule("TRIAL", meeting_code="111-222")
        for user in (self.admin, self.teacher.user, self.student.user):
            self.assertEqual(self.codes_seen_by(user), ["111-222"])

    def test_regular_code_is_seen_by_teacher_and_student_but_not_admin(self):
        self.teacher.application_status = "ACCEPTED"
        self.teacher.save()
        self.schedule("REGULAR", meeting_code="999-888")
        for user in (self.teacher.user, self.student.user):
            self.assertEqual(self.codes_seen_by(user), ["999-888"])
        self.assertEqual(self.codes_seen_by(self.admin), [None])

    def test_other_students_never_receive_the_lesson(self):
        self.schedule("TRIAL", meeting_code="111-222")
        user = User.objects.create_user("other", "x@example.com", "pw-123456", role=User.Role.STUDENT)
        StudentProfile.objects.create(user=user, current_level=self.beginner)
        self.assertEqual(self.codes_seen_by(user), [])


class SC10_CommunicationBoard(BaseData):
    """Every teacher and student has a private chat with the admin, who has a sorted inbox."""

    def send(self, user, member, body):
        self.client.force_login(user)
        return self.client.post(reverse("board", args=[member.pk]), {"body": body})

    def read(self, user, member, after=0):
        self.client.force_login(user)
        reply = self.client.get(reverse("board_messages", args=[member.pk]), {"after": after})
        return [m["body"] for m in reply.json()]

    def second_student(self):
        user = User.objects.create_user("zhang", "z@example.com", "pw-123456", role=User.Role.STUDENT)
        StudentProfile.objects.create(user=user)
        return user

    def test_teacher_and_student_can_each_chat_with_the_admin(self):
        for user in (self.teacher.user, self.student.user):
            self.send(user, user, "Hello")
            self.send(self.admin, user, "Thank you")
            for reader in (user, self.admin):
                self.assertEqual(self.read(reader, user), ["Hello", "Thank you"])

    def test_chat_is_private(self):
        self.send(self.student.user, self.student.user, "my secret")
        for other in (self.second_student(), self.teacher.user):
            self.assertEqual(self.send(other, self.student.user, "hello").status_code, 403)
            for name in ("board", "board_messages"):
                self.assertEqual(self.client.get(reverse(name, args=[self.student.user.pk])).status_code, 403)
            self.assertNotContains(self.client.get(reverse("board")), "my secret")
        self.assertEqual(Message.objects.count(), 1)

    def test_admin_can_no_longer_post_announcements(self):
        self.client.force_login(self.admin)      # the private chats replaced them
        self.assertNotContains(self.client.get(reverse("admin_dashboard")), "announcement")
        self.assertEqual(self.client.get("/manage/announcements/new/").status_code, 404)

    def test_blank_message_is_not_saved(self):
        self.send(self.student.user, self.student.user, "   ")
        self.assertFalse(Message.objects.exists())

    def test_refresh_only_returns_newer_messages(self):
        user = self.student.user
        self.send(self.admin, user, "first")
        first = Message.objects.get()
        self.send(self.admin, user, "second")
        self.assertEqual(self.read(user, user, after=first.pk), ["second"])

    def test_inbox_puts_people_waiting_for_a_reply_first(self):
        wang, zhang = self.student.user, self.second_student()
        self.send(wang, wang, "one")
        self.send(wang, wang, "two")
        self.send(zhang, zhang, "newer, but already read")
        self.read(self.admin, zhang)
        rows = [(u.username, u.unread, u.last_body) for u in services.chat_inbox("STUDENT")]
        self.assertEqual(rows, [("wang", 2, "two"), ("zhang", 0, "newer, but already read")])

    def test_unread_number_counts_people_and_clears_when_the_chat_is_opened(self):
        wang, zhang = self.student.user, self.second_student()
        for user in (wang, wang, zhang):
            self.send(user, user, "hi")
        self.assertEqual(services.unread_chats(self.admin), 2)     # two people, not three messages
        self.read(wang, wang)                                      # reading your own message changes nothing
        self.assertEqual(services.unread_chats(self.admin), 2)
        self.read(self.admin, wang)
        self.assertEqual(services.unread_chats(self.admin), 1)
        self.send(self.admin, wang, "reply")
        self.assertEqual(services.unread_chats(wang), 1)
        self.read(wang, wang)
        self.assertEqual(services.unread_chats(wang), 0)

    def test_inbox_uses_one_query_whatever_the_number_of_people(self):
        for i in range(30):
            user = User.objects.create_user(f"s{i}", password="pw-123456", role=User.Role.STUDENT)
            Message.objects.create(member=user, author=user, body="hi")
        with self.assertNumQueries(1):
            self.assertEqual(len(services.chat_inbox("STUDENT")), 31)


class LessonTimesInTwoZones(BaseData):
    """One lesson at 10:00 UTC, a teacher in Addis Ababa (UTC+3) and a student in Shanghai (UTC+8)."""

    TEACHER_TIME = "30-12-2090 1:00 PM – 1:30 PM (Africa/Addis Ababa)"
    STUDENT_TIME = "30-12-2090 6:00 PM – 6:30 PM (Asia/Shanghai)"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        User.objects.filter(pk=cls.teacher.pk).update(time_zone="Africa/Addis_Ababa")
        User.objects.filter(pk__in=[cls.student.pk, cls.admin.pk]).update(time_zone="Asia/Shanghai")
        cls.booked = Lesson.objects.create(
            teacher=cls.teacher, student=cls.student, created_by=cls.admin, lesson_type="TRIAL",
            start_time=datetime(2090, 12, 30, 10, 0, tzinfo=timezone.get_default_timezone()))

    def event_for(self, user):
        self.client.force_login(User.objects.get(pk=user.pk))
        return self.client.get(reverse("calendar_events")).json()[0]

    def test_each_person_sees_the_lesson_on_their_own_clock(self):
        for user, start, shown in ((self.teacher.user, "2090-12-30T13:00:00", self.TEACHER_TIME),
                                   (self.student.user, "2090-12-30T18:00:00", self.STUDENT_TIME),
                                   (self.admin, "2090-12-30T18:00:00", self.STUDENT_TIME)):
            with self.subTest(user=user.username):
                event = self.event_for(user)
                self.assertEqual((event["start"], event["extendedProps"]["time"]), (start, shown))

    def test_everybody_sees_both_local_times(self):
        for user in (self.teacher.user, self.student.user, self.admin):
            with self.subTest(user=user.username):
                details = self.event_for(user)["extendedProps"]
                self.assertEqual((details["teacher_time"], details["student_time"]),
                                 (self.TEACHER_TIME, self.STUDENT_TIME))

    def test_pages_name_the_zone_of_the_times(self):
        for user, zone in ((self.teacher.user, "Africa/Addis Ababa"), (self.student.user, "Asia/Shanghai")):
            self.client.force_login(User.objects.get(pk=user.pk))
            for page in ("calendar", "dashboard"):
                with self.subTest(user=user.username, page=page):
                    self.assertContains(self.client.get(reverse(page), follow=True), zone)

    def test_schedule_form_names_the_admins_zone(self):
        self.client.force_login(self.admin)
        User.objects.filter(pk=self.admin.pk).update(time_zone="Africa/Addis_Ababa")
        self.assertContains(self.client.get(reverse("schedule_lesson")), "In your own time zone: Africa/Addis Ababa")

    def test_end_time_is_right_when_the_clocks_change(self):
        self.student.user.time_zone = "Europe/London"      # 25-03-2029: 01:00 becomes 02:00
        lesson = Lesson(start_time=datetime(2029, 3, 25, 0, 45, tzinfo=timezone.get_default_timezone()),
                        duration_minutes=30)
        self.assertEqual(services.local_time(lesson, self.student.user),
                         "25-03-2029 12:45 AM – 2:15 AM (Europe/London)")

    def test_reminder_email_gives_both_local_times(self):
        services.send_due_reminders(now=self.booked.start_time - timedelta(hours=2))
        self.assertIn(self.TEACHER_TIME, mail.outbox[0].body)
        self.assertIn(self.STUDENT_TIME, mail.outbox[0].body)


class TimeZoneSearch(BaseData):
    """The binary search in core/algorithms.py and the pages that use it."""

    def test_first_match_in_small_arrays(self):
        index = [(key, key) for key in ("b", "d", "d", "f")]
        # before the first, on the first, on a repeated key, between two keys, after the last
        for prefix, position in (("a", 0), ("b", 0), ("d", 1), ("e", 3), ("f", 3), ("g", 4)):
            with self.subTest(prefix=prefix):
                self.assertEqual(algorithms.first_match(index, prefix), position)
        self.assertEqual(algorithms.first_match([], "a"), 0)

    def test_same_results_as_a_linear_search(self):
        for text in ("a", "add", "asia/", "new york", "shang", "utc", "z", "zzz"):
            with self.subTest(text=text):
                expected = {zone for key, zone in algorithms.ZONE_INDEX if key.startswith(text)}
                found = algorithms.search_time_zones(text)
                self.assertEqual(set(found), expected)
                self.assertEqual(len(found), len(expected))        # no zone is listed twice

    def test_needs_at_most_eleven_comparisons(self):
        reads = []

        class CountingList(list):
            def __getitem__(self, position):
                reads.append(position)
                return super().__getitem__(position)

        index = CountingList(algorithms.ZONE_INDEX)
        for prefix in ("a", "shanghai", "zzz"):
            reads.clear()
            algorithms.first_match(index, prefix)
            self.assertLessEqual(len(reads), 11)

    def test_city_is_found_however_it_is_typed(self):
        for text in ("Addis", "addis ababa", "ADDIS_ABABA", " africa/addis "):
            with self.subTest(text=text):
                self.assertEqual(algorithms.search_time_zones(text), ["Africa/Addis_Ababa"])

    def test_search_works_without_login_for_the_sign_up_page(self):
        reply = self.client.get(reverse("time_zone_search"), {"q": "addis"})
        self.assertEqual(reply.json(), ["Africa/Addis_Ababa"])
        self.assertEqual(self.client.get(reverse("time_zone_search")).json(), [])
        self.assertContains(self.client.get(reverse("signup")), reverse("time_zone_search"))

    def test_every_role_can_change_its_time_zone(self):
        for user in (self.admin, self.teacher.user, self.student.user):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                self.assertContains(self.client.get(reverse("change_time_zone")), reverse("time_zone_search"))
                self.client.post(reverse("change_time_zone"), {"time_zone": "Africa/Addis_Ababa"})
                user.refresh_from_db()
                self.assertEqual(user.time_zone, "Africa/Addis_Ababa")
                self.client.post(reverse("change_time_zone"), {"time_zone": "Africa/Addis Ababa"})
                user.refresh_from_db()
                self.assertEqual(user.time_zone, "Africa/Addis_Ababa")     # a wrong name is refused


class SC2_EditDiagnosticTest(BaseData):
    """Only the admin can change the questions, and earlier results never change."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.questions = []
        for i in range(3):
            question = Question.objects.create(text=f"Question {i}")
            for n in range(1, 5):
                AnswerOption.objects.create(question=question, text=f"answer {n}", is_correct=n == 1)
            cls.questions.append(question)
        cls.question = cls.questions[0]

    def save(self, user=None, **changes):
        data = {"text": "New text", "option_1": "one", "option_2": "two", "option_3": "three",
                "option_4": "four", "correct": "3", **changes}
        self.client.force_login(user or self.admin)
        return self.client.post(reverse("edit_question", args=[self.question.pk]), data)

    def options(self, question):
        return list(question.options.order_by("pk").values_list("text", "is_correct"))

    def test_admin_changes_text_answers_and_correct_answer(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("edit_test")), "Question 0")
        self.assertContains(self.client.get(reverse("edit_question", args=[self.question.pk])), "answer 4")
        self.assertRedirects(self.save(), reverse("edit_test"))
        self.question.refresh_from_db()
        self.assertEqual(self.question.text, "New text")
        self.assertEqual(self.options(self.question),
                         [("one", False), ("two", False), ("three", True), ("four", False)])
        self.assertEqual(Question.objects.count(), 3)          # nobody had answered: no copy needed

    def test_teacher_and_student_are_refused(self):
        for user in (self.teacher.user, self.student.user):
            with self.subTest(role=user.role):
                self.assertEqual(self.save(user).status_code, 403)
                self.assertEqual(self.client.get(reverse("edit_test")).status_code, 403)
        self.question.refresh_from_db()
        self.assertEqual(self.question.text, "Question 0")

    def test_new_correct_answer_is_used_for_the_next_score(self):
        self.save()
        self.client.force_login(self.student.user)
        picks = {f"q{q.pk}": q.options.order_by("pk")[2 if q == self.question else 1].pk for q in self.questions}
        self.client.post(reverse("diagnostic_test"), picks)
        self.assertEqual(DiagnosticAttempt.objects.get().score, 1)

    def test_earlier_answers_and_score_stay_as_they_were(self):
        attempt = DiagnosticAttempt.objects.create(student=self.student)
        services.submit_attempt(attempt, [q.options.order_by("pk")[0].pk for q in self.questions])
        self.save()
        attempt.refresh_from_db()
        self.assertEqual(attempt.score, 3)
        self.assertEqual(list(AttemptAnswer.objects.filter(attempt=attempt, selected_option__is_correct=True)
                              .values_list("selected_option__text", flat=True)), ["answer 1"] * 3)
        # The test itself still has three questions, in the same order
        self.client.force_login(self.student.user)
        fields = self.client.get(reverse("diagnostic_test")).context["form"].fields
        self.assertEqual([f.label for f in fields.values()], ["New text", "Question 1", "Question 2"])
        # The old version is only a record, so it cannot be edited
        old = Question.objects.get(is_active=False)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("edit_question", args=[old.pk])).status_code, 404)

    def test_saving_without_a_change_makes_no_copy(self):
        attempt = DiagnosticAttempt.objects.create(student=self.student)
        services.submit_attempt(attempt, [self.question.options.order_by("pk")[0].pk])
        self.save(text="Question 0", correct="1", **{f"option_{n}": f"answer {n}" for n in range(1, 5)})
        self.assertEqual(Question.objects.count(), 3)

    def test_incomplete_or_repeated_answers_are_refused(self):
        for changes in ({"text": " "}, {"option_2": ""}, {"option_2": "one"}, {"correct": ""}, {"correct": "5"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.save(**changes).status_code, 200)      # the form is shown again
        self.assertEqual(self.options(self.question)[0], ("answer 1", True))

    def test_question_with_too_few_answers_gets_empty_boxes(self):
        short = Question.objects.create(text="Short")
        AnswerOption.objects.create(question=short, text="only", is_correct=True)
        self.assertEqual(len(list(QuestionForm(question=short).option_rows())), 4)


class SC1_AccountsStaySeparate(BaseData):
    """All tabs of a browser share one login, so an old tab must never act for another account."""

    def test_old_form_is_refused_after_another_account_logs_in(self):
        browser = Client(enforce_csrf_checks=True)          # the normal test client skips this check
        lesson = self.lesson(60)
        browser.force_login(self.teacher.user)
        browser.get(reverse("teacher_dashboard"))
        old_token = browser.cookies["csrftoken"].value
        browser.post(reverse("logout"), {"csrfmiddlewaretoken": old_token})
        browser.get(reverse("login"))
        browser.post(reverse("login"), {"username": "wang", "password": "pw-123456",
                                        "csrfmiddlewaretoken": browser.cookies["csrftoken"].value})
        reply = browser.post(reverse("cancel_lesson", args=[lesson.pk]), {"csrfmiddlewaretoken": old_token})
        self.assertContains(reply, "This page was out of date", status_code=403)
        self.assertContains(reply, "<strong>wang</strong>", status_code=403)      # says who is logged in now
        lesson.refresh_from_db()
        self.assertEqual(lesson.status, "SCHEDULED")

    def test_logged_in_user_cannot_silently_become_another_account(self):
        self.client.force_login(self.teacher.user)
        self.client.post(reverse("login"), {"username": "wang", "password": "pw-123456"})
        self.client.post(reverse("signup"), {
            "username": "second", "email": "n@example.com", "first_name": "N", "last_name": "T",
            "preferred_language": "en", "time_zone": "Asia/Shanghai", "role": "STUDENT",
            "password1": "A-very-long-pass-123", "password2": "A-very-long-pass-123"})
        self.assertFalse(User.objects.filter(username="second").exists())
        self.assertEqual(self.client.get(reverse("calendar")).context["user"], self.teacher.user)

    def test_every_page_names_its_account_and_is_not_kept_by_the_browser(self):
        self.client.force_login(self.student.user)
        reply = self.client.get(reverse("calendar"))
        self.assertContains(reply, f'data-account="{self.student.pk}"')
        self.assertIn("no-store", reply.headers["Cache-Control"])

    def test_pages_and_actions_of_other_roles_are_refused(self):
        trial = self.lesson(60)
        pages = {"ADMIN": [reverse(n) for n in ("admin_dashboard", "matching", "schedule_lesson", "upload_resource",
                                                "edit_test")] + [reverse("review_trial", args=[trial.pk])],
                 "TEACHER": [reverse(n) for n in ("teacher_dashboard", "teacher_application", "retire")],
                 "STUDENT": [reverse(n) for n in ("student_dashboard", "diagnostic_test", "test_result")]}
        for user in (self.admin, self.teacher.user, self.student.user):
            self.client.force_login(user)
            for role, addresses in pages.items():
                for page in addresses if role != user.role else []:
                    with self.subTest(user=user.role, page=page):
                        self.assertEqual(self.client.get(page).status_code, 403)
                        self.assertEqual(self.client.post(page).status_code, 403)

    def test_only_the_two_people_of_a_lesson_can_check_in(self):
        lesson = self.lesson(5)
        other = User.objects.create_user("zhang", password="pw-123456", role=User.Role.STUDENT)
        StudentProfile.objects.create(user=other)
        for user in (other, self.admin):
            self.client.force_login(user)
            self.assertEqual(self.client.post(reverse("check_in", args=[lesson.pk])).status_code, 403)
        self.assertFalse(lesson.attendance.exists())


class SC8_CheckIn(BaseData):
    """Check-in opens 10 minutes before the lesson, and then the lesson is green on the calendar."""

    def event_for(self, user):
        self.client.force_login(user)
        return self.client.get(reverse("calendar_events")).json()[0]

    def test_check_in_window(self):
        lesson = self.lesson(60)                                  # 30 minutes long
        for minutes, is_open in ((-11, False), (-10, True), (0, True), (29, True), (30, False)):
            with self.subTest(minutes=minutes):
                now = lesson.start_time + timedelta(minutes=minutes)
                self.assertEqual(services.check_in_is_open(lesson, now), is_open)

    def test_too_early_is_refused_with_an_explanation(self):
        lesson = self.lesson(30)
        self.client.force_login(self.student.user)
        self.assertContains(self.client.get(reverse("student_dashboard")), "Opens at")
        reply = self.client.post(reverse("check_in", args=[lesson.pk]), follow=True)
        self.assertContains(reply, "Check-in opens 10 minutes before")
        self.assertFalse(lesson.attendance.exists())

    def test_dashboard_says_checked_in(self):
        lesson = self.lesson(5)
        for user in (self.teacher.user, self.student.user):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                address = reverse("check_in", args=[lesson.pk])
                self.assertContains(self.client.get(reverse("dashboard"), follow=True), address)
                reply = self.client.post(address, follow=True)
                self.assertContains(reply, "✓ Checked in")
                self.assertNotContains(reply, address)            # the button is gone

    def test_calendar_turns_green_for_the_person_and_for_the_admin_when_both_are_there(self):
        lesson = self.lesson(5)
        teacher, student = self.teacher.user, self.student.user
        services.check_in(lesson, teacher)
        green = [self.event_for(u)["classNames"] == ["checked-in"] for u in (teacher, student, self.admin)]
        self.assertEqual(green, [True, False, False])
        self.assertTrue(self.event_for(teacher)["title"].startswith("✓ Checked in"))
        self.assertTrue(self.event_for(student)["extendedProps"]["teacher_in"])
        services.check_in(lesson, student)
        self.assertEqual(self.event_for(self.admin)["classNames"], ["checked-in"])

    def test_calendar_queries_do_not_grow_with_the_number_of_lessons(self):
        self.client.force_login(self.admin)
        self.lesson(60)
        with self.assertNumQueries(4):                            # session, user, lessons, attendance
            self.client.get(reverse("calendar_events"))
        for i in range(2, 12):
            self.lesson(60 * i)
        with self.assertNumQueries(4):
            self.client.get(reverse("calendar_events"))


class SC9_DeleteResource(BaseData):
    def test_admin_deletes_the_resource_and_its_file(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
            resource = Resource.objects.create(title="Guide", level=self.beginner, uploaded_by=self.admin,
                                               file=SimpleUploadedFile("guide.pdf", b"text"))
            path = Path(resource.file.path)
            self.assertEqual((path.exists(), resource.file_type), (True, "PDF"))
            self.client.force_login(self.admin)
            self.assertContains(self.client.get(reverse("resources")), "Are you sure you want to delete “Guide”?")
            address = reverse("delete_resource", args=[resource.pk])
            self.assertEqual(self.client.get(address).status_code, 405)      # opening a link deletes nothing
            self.assertRedirects(self.client.post(address), reverse("resources"))
            self.assertEqual((path.exists(), Resource.objects.exists()), (False, False))

    def test_teacher_and_student_cannot_delete(self):
        resource = Resource.objects.create(title="Mid", level=self.intermediate, uploaded_by=self.admin,
                                           url="https://example.com/a")
        address = reverse("delete_resource", args=[resource.pk])
        for user in (self.teacher.user, self.student.user):
            self.client.force_login(user)
            self.assertNotContains(self.client.get(reverse("resources")), address)
            self.assertEqual(self.client.post(address).status_code, 403)
        self.assertTrue(Resource.objects.exists())


class ConfirmationsAndPages(BaseData):
    """Important decisions ask "Are you sure you want to ...?", and every page opens in both languages."""

    def test_important_decisions_ask_first(self):
        trial = self.lesson(60)
        question = Question.objects.create(text="Q")
        for user, page in ((self.teacher.user, reverse("teacher_dashboard")),
                           (self.student.user, reverse("diagnostic_test")),
                           (self.admin, reverse("review_trial", args=[trial.pk])),
                           (self.admin, reverse("schedule_lesson")),
                           (self.admin, reverse("edit_question", args=[question.pk]))):
            with self.subTest(page=page):
                self.client.force_login(user)
                self.assertContains(self.client.get(page), 'data-confirm="Are you sure you want to')
        self.client.force_login(self.teacher.user)
        self.assertContains(self.client.get(reverse("teacher_dashboard")), "data-confirm", count=2)

    def test_result_page_shows_the_percentage(self):
        self.client.force_login(self.student.user)
        self.assertRedirects(self.client.get(reverse("test_result")), reverse("diagnostic_test"))
        picks = {}
        for i in range(4):
            question = Question.objects.create(text=f"Q{i}")
            picks[f"q{question.pk}"] = AnswerOption.objects.create(question=question, text="a", is_correct=i > 0).pk
        reply = self.client.post(reverse("diagnostic_test"), picks, follow=True)
        self.assertContains(reply, "75%")
        self.assertContains(reply, "3 / 4")

    def test_every_page_opens_in_both_languages(self):
        self.lesson(5)
        TeacherLevelPreference.objects.create(teacher=self.teacher, level=self.beginner)
        waiting = User.objects.create_user("zhang", password="pw-123456", role=User.Role.STUDENT)
        StudentProfile.objects.create(user=waiting, current_level=self.beginner)
        Notification.objects.create(recipient=self.admin, kind="TARDY", message="late")
        shared = ["calendar", "resources", "board", "change_time_zone"]
        pages = {self.admin: ["admin_dashboard", "matching", "schedule_lesson", "upload_resource", "edit_test"],
                 self.teacher.user: ["teacher_dashboard", "teacher_application"],
                 self.student.user: ["student_dashboard", "diagnostic_test"]}
        for language in ("en", "zh-hans"):
            User.objects.update(preferred_language=language)
            for user, names in pages.items():
                self.client.force_login(User.objects.get(pk=user.pk))
                for name in names + shared:
                    with self.subTest(language=language, user=user.role, page=name):
                        self.assertEqual(self.client.get(reverse(name)).status_code, 200)


class AdminDeletesLessonsAndClearsNotifications(BaseData):
    def test_admin_deletes_a_lesson_with_its_records(self):
        lesson = self.lesson(5)
        services.check_in(lesson, self.student.user)
        note = Notification.objects.create(recipient=self.admin, kind="TARDY", message="late", lesson=lesson)
        address = reverse("delete_lesson", args=[lesson.pk])
        self.client.force_login(self.admin)
        event = self.client.get(reverse("calendar_events")).json()[0]
        self.assertEqual(event["extendedProps"]["delete"], address)
        self.assertEqual(self.client.get(address).status_code, 405)          # opening a link deletes nothing
        self.assertRedirects(self.client.post(address), reverse("calendar"))
        self.assertFalse(Lesson.objects.exists())
        note.refresh_from_db()                                               # the alert itself is kept
        self.assertIsNone(note.lesson)

    def test_student_waits_for_a_trial_again_after_it_is_deleted(self):
        lesson = self.lesson(60)
        self.assertNotIn(self.student, services.matching_suggestions())
        self.client.force_login(self.admin)
        self.client.post(reverse("delete_lesson", args=[lesson.pk]))
        self.assertIn(self.student, services.matching_suggestions())

    def test_only_the_admin_can_delete_or_clear(self):
        lesson = self.lesson(60)
        note = Notification.objects.create(recipient=self.admin, kind="TARDY", message="late")
        for user in (self.teacher.user, self.student.user):
            self.client.force_login(user)
            self.assertIsNone(self.client.get(reverse("calendar_events")).json()[0]["extendedProps"]["delete"])
            for address in (reverse("delete_lesson", args=[lesson.pk]), reverse("clear_notifications"),
                            reverse("clear_notification", args=[note.pk])):
                with self.subTest(role=user.role, address=address):
                    self.assertEqual(self.client.post(address).status_code, 403)
        self.assertTrue(Lesson.objects.exists() and Notification.objects.filter(is_read=False).exists())

    def test_clear_one_and_clear_all_but_not_an_alert_that_arrived_later(self):
        notes = [Notification.objects.create(recipient=self.admin, kind="TARDY", message=f"late {i}") for i in range(4)]
        unread = lambda: [n.message for n in self.admin.notifications.filter(is_read=False).order_by("pk")]
        self.client.force_login(self.admin)
        self.client.post(reverse("clear_notification", args=[notes[0].pk]))
        self.assertEqual(unread(), ["late 1", "late 2", "late 3"])
        self.client.post(reverse("clear_notifications"), {"up_to": notes[2].pk})     # the page showed up to 2
        self.assertEqual(unread(), ["late 3"])
        self.assertEqual(Notification.objects.count(), 4)                            # hidden, not deleted

    def test_another_admins_notification_is_not_cleared(self):
        other = User.objects.create_user("boss", password="pw-123456", role=User.Role.ADMIN)
        note = Notification.objects.create(recipient=other, kind="TARDY", message="late")
        self.client.force_login(self.admin)
        self.client.post(reverse("clear_notification", args=[note.pk]))
        note.refresh_from_db()
        self.assertFalse(note.is_read)


class NewDesign(BaseData):
    def test_no_page_shows_a_time_zone_with_an_underscore(self):
        User.objects.update(time_zone="America/New_York")
        self.lesson(60)
        for user in (self.admin, self.teacher.user, self.student.user):
            self.client.force_login(User.objects.get(pk=user.pk))
            for page in ("dashboard", "calendar", "change_time_zone"):
                with self.subTest(role=user.role, page=page):
                    # Text between tags only: the drop-down must still send the real name
                    text = strip_tags(re.sub(r"<script.*?</script>", "", self.client.get(reverse(page), follow=True).content.decode(), flags=re.S))
                    self.assertIn("America/New York", text)
                    self.assertNotRegex(text, r"[A-Z][a-z]+/[A-Za-z]+_")
            self.assertNotIn("_", self.client.get(reverse("calendar_events")).json()[0]["extendedProps"]["time"])

    def test_thumbnail_kinds(self):
        for name, url, kind in (("a.PNG", "", "image"), ("a.pdf", "", "pdf"), ("a.docx", "", "text"), ("a.xyz", "", "file"),
                                ("", "https://www.youtube.com/watch?v=abc-DEF_123", "youtube"), ("", "https://youtu.be/abc", "youtube"),
                                ("", "https://youtube.com/watch?v=a/../b", "link"), ("", "https://notyoutube.com/watch?v=abc", "link")):
            with self.subTest(name=name or url):
                self.assertEqual(Resource(file=name, url=url).thumbnail_kind, kind)

    def test_resources_are_a_gallery(self):
        Resource.objects.create(title="Film", level=self.intermediate, uploaded_by=self.admin, url="https://youtu.be/abc")
        for user in (self.admin, self.teacher.user, self.student.user):
            self.client.force_login(user)
            self.assertContains(self.client.get(reverse("resources")), "https://i.ytimg.com/vi/abc/hqdefault.jpg")

    def test_accessibility_menu_is_on_every_page_also_before_the_login(self):
        self.assertContains(self.client.get(reverse("login")), 'id="a11y-open"')
        self.client.force_login(self.student.user)
        self.assertContains(self.client.get(reverse("calendar")), 'id="a11y-open"')

    def test_initials(self):
        self.assertEqual(User(username="wang").initials, "W")
        self.assertEqual(User(first_name="Li", last_name="Wei").initials, "LW")

    def test_accessibility_settings_never_restyle_the_page_as_another_element(self):
        """The settings are classes on <html>. The reading guide's bar once had the same class, so
        switching it on gave the whole page the bar's style and no button could be pressed."""
        folder = Path(__file__).parent / "static" / "core"
        names = re.search(r"const names = \[(.*?)\]", (folder / "accessibility.js").read_text(encoding="utf-8"))[1]
        html = self.client.get(reverse("login")).content.decode()
        used = {name for group in re.findall(r'class="([^"]*)"', html) for name in group.split()}
        for name in re.findall(r'"(\w+)"', names):
            with self.subTest(setting=name):
                self.assertNotIn(f"a11y-{name}", used)

    def test_dashboard_shortcuts_all_look_the_same(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("admin_dashboard"))
        for name in ("schedule_lesson", "upload_resource", "edit_test"):
            self.assertContains(page, f'<a class="shortcut" href="{reverse(name)}">')

    def test_login_name_is_shown_without_underscores(self):
        user = User.objects.create_user("demo_admin", password="pw-123456", role=User.Role.ADMIN)
        self.assertEqual((user.display_name, user.initials), ("demo admin", "DA"))
        self.client.force_login(user)
        for page in ("admin_dashboard", "calendar", "board"):
            with self.subTest(page=page):
                self.assertNotContains(self.client.get(reverse(page)), "demo_admin")
        self.assertTrue(self.client.login(username="demo_admin", password="pw-123456"))   # login is unchanged


class SC4_TeachingProfile(BaseData):
    """The bio and the preferred levels: a form until they are saved, then a card with an Edit button."""

    def setUp(self):
        self.client.force_login(self.teacher.user)
        self.home, self.edit = reverse("teacher_dashboard"), reverse("teacher_application")

    def save(self, **changes):
        return self.client.post(self.edit, {"bio": "Ten years of teaching", "preferred_levels": [self.beginner.pk], **changes})

    def test_saved_profile_stays_fixed_until_edit_is_pressed(self):
        self.assertContains(self.client.get(self.home), "<textarea")           # nothing saved yet
        self.assertRedirects(self.save(), self.home)
        page = self.client.get(self.home)
        self.assertContains(page, "Ten years of teaching")
        self.assertNotContains(page, "<textarea")
        self.assertContains(page, f'href="{self.edit}#profile"')               # the Edit button
        page = self.client.get(self.edit)
        self.assertContains(page, "Ten years of teaching</textarea>")          # the form has the saved text
        self.assertRegex(page.content.decode(), f'value="{self.beginner.pk}"[^>]* checked')

    def test_a_mistake_keeps_the_form_open_and_the_saved_profile_unchanged(self):
        self.save()
        page = self.save(bio="New text", preferred_levels=[])
        self.assertContains(page, "New text</textarea>")
        self.assertContains(page, "errorlist")
        self.teacher.refresh_from_db()
        self.assertEqual((self.teacher.bio, list(self.teacher.preferred_levels.all())),
                         ("Ten years of teaching", [self.beginner]))

    def test_levels_can_be_changed_later(self):
        self.save()
        self.save(preferred_levels=[self.intermediate.pk, self.advanced.pk])
        self.assertEqual(list(self.teacher.preferred_levels.all()), [self.intermediate, self.advanced])


class SC7_NextLesson(BaseData):
    def test_both_home_pages_show_the_other_person_of_the_next_lesson(self):
        self.lesson(300)
        lesson = self.lesson(120)
        for user, other in ((self.teacher.user, "wang"), (self.student.user, "ms lee")):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                page = self.client.get(reverse("dashboard"), follow=True)
                self.assertEqual(page.context["upcoming"][0], lesson)
                hero = page.content.decode().split('class="panel hero')[1].split("</section>")[0]
                self.assertIn(f"<strong>{other}</strong>", hero)
                self.assertIn("starts in", hero)


class SC6_CancellationEmail(BaseData):
    """The student gets an email when a lesson is cancelled, and when that is undone."""

    def setUp(self):
        User.objects.filter(pk=self.student.pk).update(time_zone="Asia/Shanghai")
        self.booked = Lesson.objects.create(
            teacher=self.teacher, student=self.student, created_by=self.admin, lesson_type="REGULAR",
            start_time=datetime(2090, 12, 30, 10, 0, tzinfo=timezone.get_default_timezone()))
        self.client.force_login(self.teacher.user)

    def post(self, name, *args, **data):
        with self.captureOnCommitCallbacks(execute=True):      # a test never commits by itself
            self.client.post(reverse(name, args=args), data)

    def test_student_is_told_in_local_time_but_not_the_private_reason(self):
        self.post("cancel_lesson", self.booked.pk, reason="I am ill")
        message, = mail.outbox
        self.assertEqual((message.subject, message.to), ("Lesson cancelled", ["s@example.com"]))
        self.assertIn("30-12-2090 6:00 PM – 6:30 PM (Asia/Shanghai)", message.body)
        self.assertNotIn("ill", message.body)
        self.assertIn("I am ill", Notification.objects.get(recipient=self.admin).message)

    def test_undo_sends_a_second_email(self):
        self.post("cancel_lesson", self.booked.pk)
        self.post("undo_cancellation")
        self.assertEqual([m.subject for m in mail.outbox], ["Lesson cancelled", "Lesson restored"])

    def test_retiring_emails_the_student_of_each_cancelled_lesson(self):
        self.post("retire")
        self.assertEqual([m.subject for m in mail.outbox], ["Lesson cancelled"])

    def test_no_email_without_an_address_or_when_nothing_was_saved(self):
        with self.captureOnCommitCallbacks() as waiting:       # collected, but never run
            services.cancel_lesson(self.booked, self.teacher.user, "ill")
        self.assertEqual((len(waiting), mail.outbox), (1, []))
        User.objects.filter(pk=self.student.pk).update(email="")
        with self.captureOnCommitCallbacks() as waiting:
            services.email_student(Lesson.objects.get(), "Subject", "Text")
        self.assertEqual(waiting, [])

    def test_a_broken_email_server_does_not_stop_the_cancellation(self):
        with mock.patch("core.services.send_mail", side_effect=OSError("no connection")), self.assertLogs("django.test"):
            self.post("cancel_lesson", self.booked.pk)
        self.booked.refresh_from_db()
        self.assertEqual(self.booked.status, "CANCELLED")
