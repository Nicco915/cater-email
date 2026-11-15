# v4 manifest coverage (fixed checks)

Manifest `reviews/p4-independent/v4/manifests/p4-final.json` sha256 `3066bf8593f5c4db8b6908cc74218fa2d89ead2018638f30583f21f92a51235f`.
Each required check is fixed by the manifest, not elected by the child. `observed` comes from the frozen child payload; false checks are findings, not omitted.

## V4-00 — child exit 0

- `targeted_selected_files_exit_zero`: **PASS**
- `targeted_selected_files_pass`: **PASS**
- `app_suite_exit_zero`: **PASS**
- `app_suite_no_failures`: **PASS**
- `config_suite_exit_zero`: **PASS**
- `config_suite_pass`: **PASS**
- `skipped_tests_have_recorded_reasons`: **PASS**
- `imports_are_from_selected_checkout`: **PASS**

## V4-01 — child exit 0

- `new_duplicate_row_identity_exact`: **PASS**
- `legacy_duplicate_no_500`: **PASS**
- `legacy_duplicate_honest_partial`: **PASS**
- `legacy_unique_control_honest`: **PASS**
- `version_record_binds_historical`: **PASS**
- `old_callers_omitting_version_compatible`: **PASS**
- `version_web_binds_and_refuses`: **PASS**
- `cross_version_refusal_no_data_leak`: **PASS**

## V4-02 — child exit 1

- `net_inputs_structured_values_and_cells`: **PASS**
- `so_normalization_and_mail_raw`: **PASS**
- `so_structured_input_resolved`: **PASS**
- `reference_exact_row_value_and_v_prefix_snapshot`: **PASS**
- `tampered_reference_not_complete_or_current_fallback`: **PASS**
- `merged_sources_structured`: **PASS**
- `record_view_expands_structured_inputs`: **PASS**
- `wrong_input_value_not_complete`: **PASS**
- `wrong_unit_not_complete`: **FAIL** — P4-V4-03
- `blank_input_not_complete`: **PASS**
- `wrong_ref_not_complete`: **PASS**
- `wrong_mail_field_not_complete`: **PASS**
- `tampered_mail_not_complete`: **PASS**
- `missing_mail_not_complete`: **PASS**
- `formula_without_cache_not_proof`: **PASS**
- `allocated_final_inputs_arithmetic`: **PASS**

## V4-03 — child exit 0

- `f5_absent_field_is_na_not_mismatch`: **PASS**
- `f5_cell_views_both_workbooks`: **PASS**
- `f6_issue_evidence_candidate_scoped`: **PASS**
- `f6_page_shows_own_origin`: **PASS**
- `f6_review_page_links_candidate_scoped`: **PASS**

## V4-04 — child exit 0

- `real_output_template_verified`: **PASS**
- `adversarial_labels_unverified_no_false_claim`: **PASS**
- `history_current_template_change_not_false_corruption`: **PASS**
- `artifact_tamper_still_untrusted`: **PASS**

## V4-05 — child exit 0

- `preview_projects_real_values`: **PASS**
- `preview_zero_write`: **PASS**
- `preview_page_before_after_no_adopt`: **PASS**
- `stale_proposal_not_projected`: **PASS**
- `duplicate_rows_refused_not_fabricated`: **PASS**

## V4-06 — child exit 0

- `public_import_analyze_preview_stage_confirm`: **PASS**
- `cli_destination_confirmed`: **PASS**
- `offline_register_trace_supported_and_isolated`: **PASS**
- `catalog_and_retained_bytes_bound`: **PASS**
- `ui_labels_offline_unreleased_no_download`: **PASS**
- `artifact_and_record_trace_complete_chain`: **PASS**
- `default_cli_no_registration`: **PASS**

## V4-07 — child exit 1

- `positive_cli_registration_verified`: **PASS**
- `same_key_changed_truth_rejected`: **PASS**
- `no_public_payload_minting`: **PASS**
- `session_dataclass_forgery_rejected`: **FAIL** — P4-V4-01
- `runner_factory_forgery_rejected`: **FAIL** — P4-V4-01
- `same_token_altered_rejected`: **FAIL** — P4-V4-01
- `changed_inputs_zero_publication`: **PASS**
- `corrupt_replay_refused`: **PASS**
- `symlink_escapes_refused`: **PASS**

## V4-08 — child exit 1

- `pages_do_not_pump`: **PASS**
- `off_refused_zero_side_effects`: **PASS**
- `shadow_stage_refused_zero_side_effects`: **PASS**
- `csrf_origin_host_cross_ticket`: **PASS**
- `model_text_escaped`: **PASS**
- `rule_enablement_separate`: **PASS**
- `missing_artifact_honest`: **PASS**
- `clear_batch_dependency_preflight_before_files`: **PASS**
- `clear_nonbatch_success`: **PASS**
- `clear_db_failure_restores_originals`: **PASS**
- `clear_quarantine_restore_failure_preserves_originals`: **FAIL** — P4-V4-02
- `clear_symlink_refused_without_deletion`: **PASS**

**Total: 69/74 required checks true; 5 failed checks across 3 failing probes.**
