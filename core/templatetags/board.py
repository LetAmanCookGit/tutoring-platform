from django import template

from core import services

register = template.Library()


@register.simple_tag
def unread_chats(user):
    """{% unread_chats user as n %} gives the number shown on the Board link."""
    return services.unread_chats(user)
