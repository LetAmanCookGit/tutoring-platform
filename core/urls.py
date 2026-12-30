from django.urls import path

from . import views

urlpatterns = [
    path("signup/", views.signup, name="signup"),
    path("", views.dashboard, name="dashboard"),
    path("manage/", views.admin_dashboard, name="admin_dashboard"),
    path("manage/matching/", views.matching, name="matching"),
    path("manage/schedule/", views.schedule_lesson, name="schedule_lesson"),
    path("manage/trial/<int:lesson_id>/review/", views.review_trial, name="review_trial"),
    path("manage/resources/new/", views.upload_resource, name="upload_resource"),
    path("manage/announcements/new/", views.post_announcement, name="post_announcement"),
    path("teacher/", views.teacher_dashboard, name="teacher_dashboard"),
    path("teacher/application/", views.teacher_application, name="teacher_application"),
    path("teacher/retire/", views.retire, name="retire"),
    path("student/", views.student_dashboard, name="student_dashboard"),
    path("student/test/", views.diagnostic_test, name="diagnostic_test"),
    path("lessons/<int:lesson_id>/cancel/", views.cancel_lesson, name="cancel_lesson"),
    path("lessons/undo/", views.undo_cancellation, name="undo_cancellation"),
    path("lessons/<int:lesson_id>/check-in/", views.check_in, name="check_in"),
    path("resources/", views.resources, name="resources"),
    path("board/", views.board, name="board"),
    path("board/<int:user_id>/", views.board, name="board"),
    path("board/<int:user_id>/messages/", views.board_messages, name="board_messages"),
    path("calendar/", views.calendar_page, name="calendar"),
    path("calendar/events/", views.calendar_events, name="calendar_events"),
    path("language/", views.save_language, name="save_language"),
]
