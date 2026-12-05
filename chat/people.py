"""How a person looks in the chat: their first name and an initial for the avatar."""

MARVIN = {'name': 'Marvin', 'initial': 'M', 'user_id': None}


def display_name(user) -> str:
    """First name, or the username when they have not given one."""
    return (user.first_name or '').strip() or user.get_username()


def person(user) -> dict:
    name = display_name(user)
    return {'name': name, 'initial': name[:1].upper(), 'user_id': user.pk}
