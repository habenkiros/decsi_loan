from django.contrib import admin

from branch_queue.models import QueueTicket


@admin.register(QueueTicket)
class QueueTicketAdmin(admin.ModelAdmin):
    list_display = ('ticket_code', 'service_date', 'branch', 'customer_name', 'channel', 'status', 'outcome', 'eligibility')
    list_filter = ('status', 'channel', 'eligibility', 'branch', 'service_date')
    search_fields = ('customer_name', 'phone_number', 'customer_number')
    raw_id_fields = ('loan_request', 'served_by', 'created_by')
