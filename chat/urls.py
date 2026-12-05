from django.urls import path

from . import views

urlpatterns = [
    path('chat/', views.room_list, name='chat-rooms'),
    path('chat/<uuid:room_id>/', views.room, name='chat-room'),
    path('chat/<uuid:room_id>/vote/', views.room_vote, name='chat-vote'),
    path('chat/<uuid:room_id>/leave/', views.room_leave, name='chat-leave'),
    path('events/<int:event_pk>/stay/join/', views.room_join, name='chat-join'),

    path('events/<int:pk>/accommodation/', views.accommodation, name='lodging_accommodation'),
    path('events/<int:pk>/accommodation/<int:hotel_pk>/policy/', views.hotel_policy, name='lodging_policy'),
    path('lodging/<int:hotel_pk>/picture/', views.hotel_thumb, name='lodging_thumb'),
    path('events/<int:pk>/accommodation/<int:hotel_pk>/picture/refresh/', views.hotel_thumb_refresh, name='lodging_thumb_refresh'),
    path('events/<int:pk>/accommodation/<int:hotel_pk>/send/', views.hotel_send, name='lodging_send'),
    path('events/<int:pk>/accommodation/<int:hotel_pk>/answer/', views.hotel_answer, name='lodging_answer'),
    path('events/<int:pk>/accommodation/<int:hotel_pk>/remove/', views.hotel_close, name='lodging_remove'),
    path('events/<int:pk>/accommodation/room/open/', views.open_group_room, name='lodging_open_room'),
    path('events/<int:pk>/accommodation/room/close/', views.close_group_room, name='lodging_close_room'),

    # Hotels reach these from an email; there is no login.
    path('hotel/<str:token>/', views.hotel_respond, name='lodging_respond'),
    path('hotel/<str:token>/decline/', views.hotel_decline, name='lodging_decline'),
]
