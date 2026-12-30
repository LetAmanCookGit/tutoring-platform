# Tutoring platform (CS IA exemplar, "butterfly project")

Bilingual (English / Simplified Chinese) Django tutoring platform with admin, teacher and student roles.
Built as an IB Computer Science IA exemplar for students. Owner: Amanuel (IB CS / HL Math teacher).

## Project history
The full history and decisions are in `CS_IA_Session_Context.md` (long). At the start of a session read only the
newest entries: `Get-Content CS_IA_Session_Context.md -Encoding UTF8 -Tail 40`. Search the rest when you need it.
**After every session, add a dated entry just above the line `## 7. How to work with him`.**

## Packaging (do this without being asked)
After every finished change to `core`, `templates`, `locale` or `tutorplatform`, use the `/package` skill. It logs the
session, runs `.\venv\Scripts\python.exe package_for_claude.py` and refreshes `for_claude\for_claude.zip`, the one file
Amanuel sends to the claude.ai chat. That chat builds Appendix A and Criterion D; do not try to build them here.
Never commit `for_claude`, `doc_tools`, `.claude` or the notes.

## Environment
- Windows, PowerShell. Project folder: `C:\dev\tutoring-platform`
- Use the venv: `.\venv\Scripts\python.exe manage.py ...`
- Django 6.1, MariaDB via XAMPP (MySQL must be started in XAMPP first), DB `tutoring_db`
- The DB password comes from the env var `TUTOR_DB_PASSWORD`. NEVER write passwords into files or ask for them in chat.

## Commands
- Run server: `python manage.py runserver`
- Tests (must stay green, currently 59): `python manage.py test core --noinput`
- After a model change: `python manage.py makemigrations core`, then `python manage.py migrate`
- Auto-cancel and reminders: `python manage.py check_lessons`
- Translations: edit `locale/zh_Hans/LC_MESSAGES/django.po`, then `python manage.py compilemessages`

## Architecture
- `core/models.py`: custom `User` with roles; profiles, Lesson, Question, Message, Announcement, etc. Keep it in 3NF.
- `core/services.py`: business logic (scoring, overlap check, cancelling, reminders, chat inbox)
- `core/algorithms.py`: linked-list queue, 2D timetable array, undo stack
- `core/views.py`, `core/forms.py`, `core/urls.py`, `core/decorators.py` (`role_required`), `templates/core/`
- Times are stored in UTC; `UserPreferencesMiddleware` activates the user's language and time zone.
- Django 6.1 uses the `MAILERS` setting, not `EMAIL_BACKEND`.

## Product rules
- Only the admin schedules lessons. Trial code: the admin's own. Regular code: the teacher sends it in the private chat.
- Calendar click shows the lesson details. Teacher and student see the code of all their own lessons; the admin sees
  codes of trial lessons only.
- Chats are private between one teacher or student and the admin.
- Dates are shown as dd-MM-yyyy HH:mm in both languages (`tutorplatform/formats/`): write `{{ some_date }}` in templates.

## Working rules
- Every user-facing string uses `{% translate %}` / `gettext` and gets a Chinese entry in the .po file.
- Add or update a test in `core/tests.py` for every behaviour change.
- Comments must explain why, because the IA is marked on readable, commented code.
- Give PowerShell-safe commands only. Commit small, with a message in plain English. Keep replies short.
