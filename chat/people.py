"""How a person looks in the chat: their first name, and their picture or an initial for the avatar."""

MARVIN = {'name': 'Marvin', 'initial': 'M', 'user_id': None}


def display_name(user) -> str:
    """First name, or the username when they have not given one."""
    return (user.first_name or '').strip() or user.get_username()


def person(user) -> dict:
    name = display_name(user)
    profile = getattr(user, 'profile', None)
    at = getattr(profile, 'avatar_at', None)
    # The page builds the address of the picture from the user id; this number changes with every new picture.
    return {'name': name, 'initial': name[:1].upper(), 'user_id': user.pk, 'avatar': int(at.timestamp()) if at else None}
