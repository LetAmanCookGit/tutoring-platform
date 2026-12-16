# Tutoring platform (CS IA exemplar, "butterfly project")

Bilingual (English / Simplified Chinese) Django tutoring platform with admin, teacher and student roles.
Built as an IB Computer Science IA exemplar for students. Owner: Amanuel (IB CS / HL Math teacher).

## Environment
- Windows, PowerShell, VS Code. Project folder: `C:\dev\tutoring-platform`
- Activate venv first: `.\venv\Scripts\Activate.ps1`
- Django 6.1, MariaDB via XAMPP (start MySQL in XAMPP first), DB `tutoring_db`
- DB password comes from the env var `TUTOR_DB_PASSWORD`. NEVER write passwords into files or ask for them in chat.

## Commands (PowerShell)
- Run server: `python manage.py runserver`
- Tests (must stay green, currently 26): `python manage.py test core`
- Check: `python manage.py check`
- Auto-cancel and reminders: `python manage.py check_lessons`
- Load question bank: `python manage.py loaddata question_bank`
- Translations: edit `locale/zh_Hans/LC_MESSAGES/django.po`, then `python manage.py compilemessages`

## Architecture
- `core/models.py`: custom `User` with roles (ADMIN, TEACHER, STUDENT); Teacher, Student, Lesson, Level, Question, etc.
- `core/views.py`, `core/forms.py`, `core/services.py` (scheduling, matching, level_for_score), `core/urls.py`
- `templates/core/`, `locale/`, `core/management/commands/check_lessons.py`
- Times are stored in UTC; `UserPreferencesMiddleware` activates the user's language and time zone.
- Django 6.1 uses the `MAILERS` setting, not `EMAIL_BACKEND`.

## Rules
- Every user-facing string uses `{% translate %}` / `gettext`, and gets a Chinese entry in the .po file.
- Add or update a test in `core/tests.py` for every behaviour change.
- Show PowerShell-safe commands only (no `/dev/null`, no `mkdir a b`; use `mkdir a, b`).
- Commit small, message in plain English, push with `git push`.
- Append a dated entry to `CS_IA_Session_Context.md` after each working session.
