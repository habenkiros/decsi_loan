from django.contrib import admin

from group_lending.models import (
    GroupApplicationMember,
    GroupDocument,
    GroupLoanApplication,
    GroupMember,
    LoanGroup,
)


class GroupMemberInline(admin.TabularInline):
    model = GroupMember
    extra = 0


@admin.register(LoanGroup)
class LoanGroupAdmin(admin.ModelAdmin):
    list_display = ('name', 'branch', 'status', 'kebele', 'created_at')
    list_filter = ('status', 'branch')
    search_fields = ('name', 'kebele')
    inlines = [GroupMemberInline]


class GroupApplicationMemberInline(admin.TabularInline):
    model = GroupApplicationMember
    extra = 0
    raw_id_fields = ('member', 'loan_request')


@admin.register(GroupLoanApplication)
class GroupLoanApplicationAdmin(admin.ModelAdmin):
    list_display = ('group', 'cycle_number', 'category', 'status', 'created_at')
    list_filter = ('status', 'category')
    raw_id_fields = ('loan_request',)
    inlines = [GroupApplicationMemberInline]


admin.site.register(GroupDocument)
