from django.core.management.base import BaseCommand

from core import services


class Command(BaseCommand):
    help = "Auto-cancel lessons with no check-in after 20 minutes and send 24-hour reminders."

    def handle(self, *args, **options):
        cancelled = services.auto_cancel_overdue()
        reminded = services.send_due_reminders()
        self.stdout.write(self.style.SUCCESS(
            f"Auto-cancelled {cancelled} lesson(s); sent {reminded} reminder(s)."))
