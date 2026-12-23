"""How a person looks in the chat: their first name, and their picture or an initial for the avatar."""

from django.urls import reverse

MARVIN = {'name': 'Marvin', 'initial': 'M', 'user_id': None}


def display_name(user) -> str:
    """First name, or the username when they have not given one."""
    return (user.first_name or '').strip() or user.get_username()


def person(user) -> dict:
    name = display_name(user)
    profile = getattr(user, 'profile', None)
    at = getattr(profile, 'avatar_at', None)
    picture = f"{reverse('avatar', args=[user.pk])}?v={int(at.timestamp())}" if at else None
    return {'name': name, 'initial': name[:1].upper(), 'user_id': user.pk, 'avatar': picture}
