"""The staff operations dashboard (Bit 16, ADR-0019). Views only call services.

Staff (is_staff) can look; operators (permission operations.act) can also act.
Actions are POST + CSRF only, and every one is audited.
"""

from functools import wraps

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from providers.payouts import UnknownProvider
from security.audit import verify_chain

from . import services

ACT = "operations.act"


def operator_required(view):
    """Staff with the `operations.act` permission. Others get 403, even if they guess the URL."""

    @staff_member_required
    @require_POST
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.has_perm(ACT):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper


def _page(request, template, **context):
    context["can_act"] = request.user.has_perm(ACT)
    return render(request, f"operations/{template}", context)


@staff_member_required
def overview(request):
    return _page(request, "overview.html", now=services.overview(), section="overview")


@staff_member_required
def attention(request):
    return _page(request, "attention.html", queues=services.needs_attention(), section="attention")


@staff_member_required
def search(request):
    query = request.GET.get("q", "")
    kind, results = services.search(query, staff=request.user)
    return _page(request, "search.html", query=query, kind=kind, results=results, section="search")


@staff_member_required
def transfer(request, transfer_id):
    story = services.transfer_story(transfer_id, staff=request.user)
    if story is None:
        raise Http404
    return _page(request, "transfer.html", section="search", **story)


@staff_member_required
def audit_log(request):
    problems = None
    if request.method == "POST":
        problems = verify_chain()  # reading only: any staff member may check
    return _page(
        request,
        "audit.html",
        events=services.audit_trail(),
        problems=problems,
        section="audit",
    )


@operator_required
def check_payout(request, transfer_id):
    try:
        payout = services.check_payout_now(transfer_id, staff=request.user)
        messages.success(request, f"The provider answered: payout is now {payout.status}.")
    except services.NotAllowed as error:
        messages.error(request, str(error))
    except UnknownProvider:
        # A timeout or outage is not an error here: the client records it as UNKNOWN.
        messages.error(request, "That provider is no longer configured.")
    return redirect("operations:transfer", transfer_id=transfer_id)


@operator_required
def retry_webhook(request, delivery_id):
    try:
        services.retry_webhook(delivery_id, staff=request.user)
        messages.success(request, "The delivery will be tried once more within seconds.")
    except services.NotAllowed as error:
        messages.error(request, str(error))
    return redirect("operations:attention")
