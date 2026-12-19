"""正式题自动化查重归并与冲突裁决领域服务。"""

from app.services.questions.deduplication.adjudicator import adjudicate_cluster_async
from app.services.questions.deduplication.clustering import (
    ADJUDICATION_PROMPT_VERSION,
    CandidateCluster,
    discover_clusters,
)
from app.services.questions.deduplication.merger import (
    choose_authoritative_winner,
    merge_group_atomic,
)
from app.services.questions.deduplication.service import (
    execute_run,
    get_overview,
    list_cases,
    reconcile_runs_and_stale_cases,
    resolve_case,
    start_run,
    update_config,
)

__all__ = [
    "ADJUDICATION_PROMPT_VERSION",
    "CandidateCluster",
    "adjudicate_cluster_async",
    "choose_authoritative_winner",
    "discover_clusters",
    "execute_run",
    "get_overview",
    "list_cases",
    "merge_group_atomic",
    "reconcile_runs_and_stale_cases",
    "resolve_case",
    "start_run",
    "update_config",
]
