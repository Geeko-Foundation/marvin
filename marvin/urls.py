from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from profile.views import save_push_subscription

urlpatterns = [
    # One sign-in page for everyone, with its attempt limit and two-step check.
    path('admin/login/', RedirectView.as_view(pattern_name='login', query_string=True)),
    path('admin/', admin.site.urls),
    # Before the library's own, which would take any address from anyone.
    path('webpush/save_information', save_push_subscription, name='save_webpush_info'),
    path('webpush/', include('webpush.urls')),
    path('', include('chat.urls')),
    path('lodging/', include('lodging.urls')),
    path('payments/', include('payments.urls')),
    path('funds/', include('funds.urls')),
    path('profile/', include('profile.urls')),
    path('', include('tsp.urls')),
]
