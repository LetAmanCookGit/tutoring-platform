from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone, translation


def zone_for(name):
    """Return the ZoneInfo for a saved time zone name, or UTC if the name is not a real zone."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo("UTC")


class UserPreferencesMiddleware:
    """For a logged-in user, use the language and time zone saved on their account."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            translation.activate(request.user.preferred_language)
            request.LANGUAGE_CODE = translation.get_language()
            timezone.activate(zone_for(request.user.time_zone))
        else:
            timezone.deactivate()
        return self.get_response(request)
