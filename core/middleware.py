from zoneinfo import ZoneInfo
 
from django.utils import timezone, translation
 
 
class UserPreferencesMiddleware:
    """For a logged-in user, use the language and time zone saved on their account."""
 
    def __init__(self, get_response):
        self.get_response = get_response
 
    def __call__(self, request):
        if request.user.is_authenticated:
            translation.activate(request.user.preferred_language)
            request.LANGUAGE_CODE = translation.get_language()
            timezone.activate(ZoneInfo(request.user.time_zone))
        else:
            timezone.deactivate()
        return self.get_response(request)