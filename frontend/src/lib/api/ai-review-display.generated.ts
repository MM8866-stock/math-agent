// 由 backend/scripts/sync_ai_review_display.py 生成，请勿手工修改。
export const statuses = ["passed", "corrected", "needs_review", "failed", "stale"] as const
export const fields = ["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text", "formulas", "figures"] as const
export const issues = ["text_missing", "text_extra", "text_incorrect", "duplicate_transcription", "formula_missing", "formula_symbol", "formula_number", "formula_script", "formula_structure", "option_missing", "option_duplicate", "option_misplaced", "option_label", "figure_missing", "figure_duplicate", "figure_assignment", "figure_option_binding", "content_assignment", "subquestion_missing", "cross_page_join", "order", "source_unreadable", "ambiguous", "source_conflict", "source_incomplete", "asset_unavailable", "answer_option_mismatch", "figure_reference", "structure_inconsistent"] as const
export const actions = ["add", "remove", "replace", "deduplicate", "reassign", "reorder", "exclude_figure", "none"] as const
export const outcomes = ["applied", "verified", "pending", "rejected", "unresolved"] as const
export const failureReasons = ["timeout", "service_error", "model_unavailable", "budget_exhausted", "latex_invalid", "response_invalid", "source_invalid", "secondary_failed", "record_invalid"] as const
export const repairRules = {
  text_missing: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text"], ["add"]],
  text_extra: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text"], ["remove"]],
  text_incorrect: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text"], ["replace"]],
  duplicate_transcription: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text", "formulas"], ["deduplicate"]],
  formula_missing: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text", "formulas"], ["add"]],
  formula_symbol: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text", "formulas"], ["replace"]],
  formula_number: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text", "formulas"], ["replace"]],
  formula_script: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text", "formulas"], ["replace"]],
  formula_structure: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text", "formulas"], ["replace", "remove"]],
  option_missing: [["options_json"], ["add"]],
  option_duplicate: [["options_json"], ["deduplicate"]],
  option_misplaced: [["options_json"], ["reorder", "reassign"]],
  option_label: [["options_json"], ["replace"]],
  figure_assignment: [["figures"], ["reassign"]],
  figure_option_binding: [["figures"], ["reassign"]],
  content_assignment: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text"], ["add", "remove", "reassign"]],
  subquestion_missing: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text"], ["add"]],
  cross_page_join: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text"], ["replace", "add", "reorder"]],
  order: [["stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text", "formulas"], ["reorder"]],
} as const
