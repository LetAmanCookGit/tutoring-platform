from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.management.base import BaseCommand

from core.models import User


class Command(BaseCommand):
    help = "Repair saved time zone names, e.g. 'Africa/Addis Ababa' becomes 'Africa/Addis_Ababa'."

    def handle(self, *args, **options):
        fixed = 0
        for user in User.objects.all():
            try:
                ZoneInfo(user.time_zone)
                continue
            except (ZoneInfoNotFoundError, ValueError, OSError):
                pass
            candidate = user.time_zone.strip().replace(" ", "_")
            try:
                ZoneInfo(candidate)
            except (ZoneInfoNotFoundError, ValueError, OSError):
                candidate = "Asia/Shanghai"          # the platform default
            self.stdout.write(f"{user.username}: {user.time_zone!r} -> {candidate!r}")
            user.time_zone = candidate
            user.save(update_fields=["time_zone"])
            fixed += 1
        self.stdout.write(f"Fixed {fixed} user(s).")
