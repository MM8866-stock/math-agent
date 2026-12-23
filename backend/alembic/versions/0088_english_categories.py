"""按命中扩充英语搭配类别。"""
from alembic import op

revision = "0088_english_categories"
down_revision = "0087_student_portal"
branch_labels = None
depends_on = None

_TABLE = "english_collocation_occurrences"
_CHECK = "ck_english_collocation_occurrences_category"
_OLD = ("phrasal_verb", "verb_prep", "verb_nonfinite", "adj_prep", "verb_noun",
        "linking", "prep_phrase", "other")


def _replace(categories: tuple[str, ...]) -> None:
    op.drop_constraint(_CHECK, _TABLE, type_="check")
    op.create_check_constraint(_CHECK, _TABLE, f"category IN {categories}")


def upgrade() -> None:
    _replace((*_OLD, "quantity_time", "comparison"))


def downgrade() -> None:
    op.execute("UPDATE english_collocation_occurrences SET category='other' "
               "WHERE category IN ('quantity_time', 'comparison')")
    _replace(_OLD)
