from django import template
from django.utils import timezone
from django.utils.formats import date_format

from core.middleware import zone_for, zone_label

register = template.Library()
register.filter("zone_label", zone_label)


@register.filter
def clock_in(name):
    """{{ user.time_zone|clock_in }} gives the time it is now in that zone, e.g. 2:05 PM."""
    return date_format(timezone.localtime(timezone.now(), zone_for(name)), "TIME_FORMAT")
