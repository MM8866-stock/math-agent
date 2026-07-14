"""Embedding validation shared by probes and runtime clients."""

import math


MIN_EMBEDDING_L2_NORM = 1e-12


def is_valid_embedding_vector(value: object, *, dimension: int) -> bool:
    if not _has_valid_embedding_components(value, dimension=dimension):
        return False
    return not is_degenerate_embedding_vector(value, dimension=dimension)


def is_degenerate_embedding_vector(value: object, *, dimension: int) -> bool:
    if not _has_valid_embedding_components(value, dimension=dimension):
        return False
    return math.sqrt(sum(float(item) ** 2 for item in value)) <= MIN_EMBEDDING_L2_NORM


def _has_valid_embedding_components(value: object, *, dimension: int) -> bool:
    if not isinstance(value, list) or len(value) != dimension:
        return False
    if any(
        isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item)
        for item in value
    ):
        return False
    return True
