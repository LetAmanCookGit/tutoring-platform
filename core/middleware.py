from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone, translation
from django.utils.cache import add_never_cache_headers


def zone_for(name):
    """Return the ZoneInfo for a saved time zone name, or UTC if the name is not a real zone."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo("UTC")


def zone_label(name):
    """A zone name as people read it: "Africa/Addis_Ababa" is shown as "Africa/Addis Ababa"."""
    return str(name).replace("_", " ")


class UserPreferencesMiddleware:
    """For a logged-in user, use the language and time zone saved on their account."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        logged_in = request.user.is_authenticated     # asked now, because the view may log the user out
        if logged_in:
            translation.activate(request.user.preferred_language)
            request.LANGUAGE_CODE = translation.get_language()
            timezone.activate(zone_for(request.user.time_zone))
        else:
            timezone.deactivate()
        response = self.get_response(request)
        if logged_in:
            # The browser may not keep private pages, so "Back" after logging out shows nothing
            add_never_cache_headers(response)
        return response
