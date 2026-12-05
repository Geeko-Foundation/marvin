from .models import Room


def stay_chat(request):
    """Whether to show the "Stay & chat" entry in the navigation."""
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return {}
    return {'stay_chat_count': Room.objects.filter(members=user, closed_at__isnull=True).count()}
