from django.contrib import admin

from .consumers import close_room
from .models import LodgingInquiry, LodgingVote, Message, Room


class MessageInline(admin.TabularInline):
    model = Message
    extra = 0
    readonly_fields = ("sender", "body", "is_system", "level", "created_at")
    can_delete = False


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display = ("name", "event", "created_by", "created_at", "closed_at")
    filter_horizontal = ("members", "opted_out")
    inlines = [MessageInline]
    actions = ["close_rooms"]

    @admin.action(description="Close selected rooms (keeps logs)")
    def close_rooms(self, request, queryset):
        for room in queryset.filter(closed_at__isnull=True):
            close_room(room)


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display = ("created_at", "room", "sender", "body")
    list_filter = ("room",)
    search_fields = ("body", "sender__username")
    readonly_fields = ("room", "sender", "body", "is_system", "level", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(LodgingInquiry)
class LodgingInquiryAdmin(admin.ModelAdmin):
    list_display = ("hotel_name", "event", "status", "sent_at", "responded_at", "hold_until")
    list_filter = ("status", "event")
    search_fields = ("hotel_name", "contact_email")
    # The token is the hotel's key to its page, so it is never shown.
    exclude = ("token",)


@admin.register(LodgingVote)
class LodgingVoteAdmin(admin.ModelAdmin):
    list_display = ("room", "user", "inquiry", "created_at")
