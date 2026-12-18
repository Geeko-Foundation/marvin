from django.contrib import admin

from funds.models import FundAccount, InboundAssignment, LedgerEntry, PoolWaiting


@admin.register(FundAccount)
class FundAccountAdmin(admin.ModelAdmin):
    list_display = ('label', 'kind', 'currency', 'provider', 'is_active')
    list_filter = ('kind', 'currency', 'is_active')
    search_fields = ('label', 'external_id')


@admin.register(LedgerEntry)
class LedgerEntryAdmin(admin.ModelAdmin):
    """Read-only: a ledger row is history, and a correction is a new row."""

    list_display = ('occurred_at', 'account', 'direction', 'amount', 'currency', 'status', 'source')
    list_filter = ('direction', 'status', 'source', 'currency')
    search_fields = ('description', 'external_id')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(InboundAssignment)
class InboundAssignmentAdmin(admin.ModelAdmin):
    list_display = ('account', 'owner_label', 'valid_from', 'valid_until', 'quarantine_until')

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PoolWaiting)
class PoolWaitingAdmin(admin.ModelAdmin):
    list_display = ('owner_label', 'currency', 'valid_from', 'valid_until', 'requested_at')
