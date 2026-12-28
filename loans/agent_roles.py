"""Assist role profiles: which tools each role gets and how the assistant should help them.

Role permissions are the upper bound (enforced in dispatch_tool, never by the prompt);
each tool still checks the specific loan with the hub's own rule (user_can_view_loan).
Write tools never run straight from the model: they wait for the user's Confirm.
"""
from __future__ import annotations

from typing import Dict, List, Set
from django.utils.translation import gettext_noop

# Read tools every staff member gets.
COMMON_TOOLS = {'my_work', 'loan_summary', 'find_loans', 'process_rules'}
# Read tools for roles with report access (scoped by the reporting rules).
REPORT_TOOLS = {'pipeline_report', 'loan_ageing', 'portfolio_summary', 'turnaround'}
# Committee members (any role sitting on a committee level).
COMMITTEE_TOOLS = {'committee_queue', 'committee_memo', 'peer_checks'}
# Loan-file coaching for the people who prepare files.
FILE_TOOLS = {'document_checklist', 'file_blockers', 'read_appraisal', 'peer_checks'}
# Draft a loan application (branch managers); the create itself needs Confirm.
CREATE_TOOLS = {'lookup_workspace', 'get_story', 'update_story', 'clear_story', 'commit_story', 'bootstrap_loan'}

# Tools that change data. They only run after the user confirms (see agent_chat).
WRITE_TOOLS = {'commit_story', 'bootstrap_loan', 'register_collateral'}

ROLE_EXTRA_TOOLS: Dict[str, Set[str]] = {
    'branch_manager': FILE_TOOLS | CREATE_TOOLS,
    'loan_officer': FILE_TOOLS | {'register_collateral'},
    'credit_loan_officer': FILE_TOOLS | {'register_collateral'},
    'credit_head': FILE_TOOLS | {'committee_memo'},
    'risk_compliance': {'risk_queue', 'read_appraisal', 'file_blockers', 'peer_checks'},
    'legal_officer': {'legal_queue'},
    'admin': FILE_TOOLS | {'committee_memo'},
    'superadmin': FILE_TOOLS | {'committee_memo'},
}

ROLE_BRIEF: Dict[str, str] = {
    'loan_officer': gettext_noop('Help them finish files: what is waiting on them, missing documents, appraisal gaps, overdue stages.'),
    'credit_loan_officer': gettext_noop('Head-office credit officer: finish assigned files — documents, appraisal gaps, overdue stages.'),
    'branch_manager': gettext_noop('Branch manager: officer assignment, branch pipeline, overdue files, drafting new loan applications.'),
    'district_manager': gettext_noop('District manager: district pipeline, overdue and escalated files, district committee queue.'),
    'accountant': gettext_noop('Branch accountant: branch pipeline and their committee votes.'),
    'cooperative_manager': gettext_noop('Branch Cooperative Manager: intake queue across branches and how long files wait at intake.'),
    'engineering_head': gettext_noop('Engineering head: valuation queue, overdue valuations.'),
    'engineer': gettext_noop('Engineer / valuer: their assigned valuations and how long each has waited.'),
    'credit_head': gettext_noop('Credit department head: head-office pipeline, committee queue, overdue files, file quality.'),
    'finance_manager': gettext_noop('Finance manager: disbursement queue and portfolio figures.'),
    'risk_compliance': gettext_noop('Risk & compliance: files awaiting risk sign-off, risk flags, overdue risk reviews.'),
    'legal_officer': gettext_noop('Legal officer: legal clearance queue and overdue clearances.'),
    'ceo': gettext_noop('CEO: portfolio quality, approvals and turnaround, escalated files, management committee queue.'),
    'vp': gettext_noop('Vice President: portfolio and turnaround figures, escalations, management committee queue.'),
    'vp_operations': gettext_noop('VP Operations: operations turnaround, escalations, cooperative and disbursement flow.'),
    'vp_it': gettext_noop('VP IT: portfolio figures and system process rules.'),
    'vp_customer_service': gettext_noop('VP Customer Service: turnaround times customers feel, overdue files.'),
    'board_member': gettext_noop('Board member: portfolio quality and management committee queue.'),
    'auditor': gettext_noop('Auditor: read-only portfolio figures and process rules.'),
    'admin': gettext_noop('System administrator: pipeline, process rules and file status questions.'),
    'superadmin': gettext_noop('Super administrator: pipeline, process rules and file status questions.'),
}

ROLE_SUGGESTIONS: Dict[str, List[str]] = {
    'loan_officer': [gettext_noop('What is waiting on me?'), gettext_noop('Which of my files are overdue?'), gettext_noop('What is missing on my newest file?')],
    'credit_loan_officer': [gettext_noop('What is waiting on me?'), gettext_noop('Which of my files are overdue?')],
    'branch_manager': [gettext_noop('What is waiting on me?'), gettext_noop('Which branch files are late?'), gettext_noop('How long do our loans take?')],
    'district_manager': [gettext_noop('What is waiting on me?'), gettext_noop('Escalated files in my district'), gettext_noop('Which branches are slow?')],
    'cooperative_manager': [gettext_noop('What is waiting on me?'), gettext_noop('How long are files waiting at intake?')],
    'risk_compliance': [gettext_noop('Files awaiting risk sign-off'), gettext_noop('Overdue risk reviews'), gettext_noop('Which files look unusual?')],
    'legal_officer': [gettext_noop('Legal clearance queue'), gettext_noop('Overdue legal clearances')],
    'finance_manager': [gettext_noop('What is waiting on me?'), gettext_noop('Portfolio summary')],
    'ceo': [gettext_noop('Portfolio summary'), gettext_noop('Where do loans slow down?'), gettext_noop('Escalated files'), gettext_noop('Management committee queue')],
    'vp': [gettext_noop('Portfolio summary'), gettext_noop('Escalated files'), gettext_noop('Management committee queue')],
    'vp_operations': [gettext_noop('Where do loans slow down?'), gettext_noop('Escalated files'), gettext_noop('Portfolio summary')],
    'board_member': [gettext_noop('Portfolio summary'), gettext_noop('Management committee queue')],
    'credit_head': [gettext_noop('What is waiting on me?'), gettext_noop('Committee queue'), gettext_noop('Overdue files'), gettext_noop('Which files look unusual?')],
    'engineering_head': [gettext_noop('Overdue valuations'), gettext_noop('What is waiting on me?')],
    'engineer': [gettext_noop('What is waiting on me?')],
}
DEFAULT_SUGGESTIONS = [gettext_noop('What is waiting on me?'), gettext_noop('How does loan approval escalate?'), gettext_noop('Find a loan')]


def _role(user) -> str:
    if getattr(user, 'is_superuser', False) and getattr(user, 'role', None) not in ROLE_EXTRA_TOOLS:
        return 'superadmin'
    return getattr(user, 'role', None) or ''


def allowed_tools(user) -> Set[str]:
    """The most this user's role may call (each tool still checks the specific loan)."""
    from loans.agent_permissions import user_can_use_agent
    from loans.committee import user_is_approval_participant
    from loans.reporting import user_can_access_reports

    if not user_can_use_agent(user):
        return set()
    role = _role(user)
    tools = set(COMMON_TOOLS) | ROLE_EXTRA_TOOLS.get(role, set())
    if user_can_access_reports(user):
        tools |= REPORT_TOOLS
    if role in ('superadmin', 'admin') or user_is_approval_participant(user):
        tools |= COMMITTEE_TOOLS
    from loans.peer_checks import user_can_see_peer_report
    if user_can_see_peer_report(user):
        tools.add('peer_checks')
    if 'commit_story' in tools or 'bootstrap_loan' in tools:
        from loans.agent_permissions import user_can_create_loan_via_agent
        if not user_can_create_loan_via_agent(user):
            tools -= CREATE_TOOLS
    return tools


def role_brief(user) -> str:
    return ROLE_BRIEF.get(_role(user), gettext_noop('Help with loan file status, process rules and what is waiting on them.'))


def suggestions_for(user) -> List[str]:
    return ROLE_SUGGESTIONS.get(_role(user), DEFAULT_SUGGESTIONS)
