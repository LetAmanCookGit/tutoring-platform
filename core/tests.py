from io import StringIO
from datetime import datetime, time, timedelta

from django.core import mail
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import algorithms, services
from .forms import ScheduleLessonForm
from .models import (AnswerOption, DiagnosticAttempt, Lesson, LessonCancellation, Message, Notification, ProficiencyLevel,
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
        button = f'<a class="btn btn-primary btn-sm" href="{reverse("dashboard")}">Home</a>'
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
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(sorted(mail.outbox[0].to), ["s@example.com", "t@example.com"])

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
        for language in ("en", "zh-hans"):
            User.objects.update(preferred_language=language)
            for user, page in pages:
                with self.subTest(language=language, page=page):
                    self.client.force_login(user)
                    self.assertContains(self.client.get(page), "25-03-2090 14:05")

    def test_reminder_email_uses_the_format(self):
        services.send_due_reminders(now=self.booked.start_time - timedelta(hours=2))
        self.assertIn("25-03-2090 14:05 UTC", mail.outbox[0].body)

    def test_trial_queue_uses_the_format(self):
        Lesson.objects.all().delete()                # so that the student is waiting again
        TeacherLevelPreference.objects.create(teacher=self.teacher, level=self.intermediate)
        DiagnosticAttempt.objects.create(student=self.student, score=12, submitted_at=timezone.now())
        self.client.force_login(self.admin)
        self.assertRegex(self.client.get(reverse("matching")).content.decode(),
                         r"<td>\w+ \d\d-\d\d-\d{4} \d\d:\d\d</td>")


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
        self.send(self.student.user, self.student.user, "private")
        for other in (self.second_student(), self.teacher.user):
            self.assertEqual(self.send(other, self.student.user, "hello").status_code, 403)
            for name in ("board", "board_messages"):
                self.assertEqual(self.client.get(reverse(name, args=[self.student.user.pk])).status_code, 403)
            self.assertNotContains(self.client.get(reverse("board")), "private")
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
