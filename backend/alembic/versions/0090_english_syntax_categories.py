"""扩充搭配出现表的句法类别，不改动词条分级。"""

from alembic import op

revision = "0090_english_syntax_categories"
down_revision = "0089_english_grades"
branch_labels = None
depends_on = None

_TABLE = "english_collocation_occurrences"
_CHECK = "ck_english_collocation_occurrences_category"
_PREVIOUS = (
    "phrasal_verb", "verb_prep", "verb_nonfinite", "adj_prep", "verb_noun",
    "linking", "prep_phrase", "quantity_time", "comparison", "other",
)


def _replace(categories: tuple[str, ...]) -> None:
    op.drop_constraint(_CHECK, _TABLE, type_="check")
    op.create_check_constraint(_CHECK, _TABLE, f"category IN {categories}")


def upgrade() -> None:
    _replace((*_PREVIOUS, "noun_prep", "verb_adj"))


def downgrade() -> None:
    op.execute("UPDATE english_collocation_occurrences SET category='other' "
               "WHERE category IN ('noun_prep', 'verb_adj')")
    _replace(_PREVIOUS)
