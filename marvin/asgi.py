"""
ASGI config for marvin project.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/howto/deployment/asgi/
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'marvin.settings')

#application = get_asgi_application()
django_marvin_app = get_asgi_application()

# django channels setup (for the chat app)

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import AllowedHostsOriginValidator
import chat.routing

# Says so in the log if the chat is running without a working Redis. It only stops the server
# starting when REDIS_REQUIRED is set.
from django.conf import settings
from chat.startup import check_channel_layer
check_channel_layer(settings.CHANNEL_LAYERS, required=settings.REDIS_REQUIRED)

application = ProtocolTypeRouter({
    "http": django_marvin_app,
    "websocket": AllowedHostsOriginValidator(
        AuthMiddlewareStack(URLRouter(chat.routing.websocket_urlpatterns))
    ),
})