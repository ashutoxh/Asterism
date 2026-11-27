"""Resolve the exact scope and limits presented for a proposed follow-up batch."""

from pydantic import ValidationError

from ..store import DomainError
from .capture import _destination, _matches
from .connectors import connector_for_url
from .contracts import ApproveFollowUp, Scope
from .provider_http import check_search_scope


def follow_up_plan(
    proposal,
    parent: Scope,
    run,
    request: ApproveFollowUp | None = None,
    *,
    roles: dict | None = None,
):
    target = (request and request.target) or proposal["target"]
    domains = proposal["domains"] or parent.domains
    excluded = parent.excluded_domains
    if request and request.domains is not None:
        domains = request.domains
    if request and request.excluded_domains is not None:
        excluded = request.excluded_domains

    direct = proposal["kind"] != "query"
    try:
        scope = Scope.model_validate(
            {
                **parent.model_dump(),
                "questions": [proposal["question_prompt"]],
                "queries": [] if direct else [target],
                "direct_url": target if direct else None,
                "query_questions": [],
                "domains": domains,
                "excluded_domains": excluded,
            },
            context={"direct_capture": direct},
        )
    except ValidationError as exc:
        raise DomainError(
            "Invalid follow-up domains or query (maximum 240 characters)"
        ) from exc
    if parent.domains and (
        not scope.domains or any(not _matches(d, parent.domains) for d in scope.domains)
    ):
        raise DomainError("Follow-up domains must stay within the approved domains")
    if any(not _matches(d, scope.excluded_domains) for d in parent.excluded_domains):
        raise DomainError("Follow-up must retain the approved domain exclusions")
    if direct:
        target = _destination(target, scope).url
        scope = scope.model_copy(update={"direct_url": target})
        if proposal["kind"] == "registry" and not connector_for_url(target):
            raise DomainError("Choose a supported public registry URL")
    elif roles and roles.get("discovery"):
        check_search_scope(roles["discovery"], scope)

    suggested = [n for n in (proposal["max_calls"], run["max_calls"]) if n is not None]
    calls = min(suggested) if suggested else None
    workers = run["workers"]
    network = run["max_network_requests"] or 50
    if request:
        if request.max_calls is not None:
            calls = request.max_calls
        workers = request.workers or workers
        network = request.max_network_requests or network
    if run["max_calls"] is not None and (calls is None or calls > run["max_calls"]):
        raise DomainError("Follow-up exceeds the approved provider-call limit")
    if workers > run["workers"] or (
        run["max_network_requests"] is not None
        and network > run["max_network_requests"]
    ):
        raise DomainError("Follow-up exceeds the approved worker or network limit")
    return {
        "target": target,
        "scope": scope,
        "workers": workers,
        "max_calls": calls,
        "max_network_requests": network,
        "propose_follow_ups": bool(request and request.propose_follow_ups),
    }
