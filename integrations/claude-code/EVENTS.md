# Hook event names

Every structured logger emits `event_name` (canonical namespace) and `event_schema: 2`, and stamps `ts` in UTC to the millisecond (`2026-12-09T10:43:15.482+00:00`, `_logfiles.log_stamp`). The existing `event` field remains unchanged for log consumers. Set `COGNEE_LOG_EVENT_SCHEMA=2` to use canonical names in `event`; the original then appears in `legacy_event`. Consumers should read `event_name` first during migration. Unknown dynamic events receive the logger namespace; CI inventories literal call sites.

Names cover current hooks, configuration, transcript cleanup, and both watchers. Removed client-side bridge hooks are not reintroduced.

| Logger and legacy name | Canonical name |
|---|---|
| `hook:context_lookup_machine_prompt_skipped` | `recall.lookup_machine_prompt_skipped` |
| `claude-observer:completion` | `observer.completion` |
| `claude-observer:completion_failed` | `observer.completion_failed` |
| `claude-observer:handler_exception` | `observer.handler_exception` |
| `claude-observer:probe` | `observer.probe` |
| `claude-observer:retire` | `observer.retire` |
| `claude-observer:signal` | `observer.signal` |
| `claude-observer:started` | `observer.started` |
| `claude-observer:stopped` | `observer.stopped` |
| `clear-transcript-context:claude_context_cleared` | `transcript.cleared` |
| `clear-transcript-context:clear_context_failed` | `transcript.failed` |
| `clear-transcript-context:clear_context_invalid_payload` | `transcript.invalid_payload` |
| `clear-transcript-context:clear_context_skipped_stop_hook_active` | `transcript.skip_active` |
| `config:dataset_name_sanitized` | `config.dataset_name_sanitized` |
| `config:git_branch_lookup_failed` | `config.git_branch_lookup_failed` |
| `config:users_me_lookup_failed` | `config.users_me_lookup_failed` |
| `context-record:failed` | `context_record.failed` |
| `context-record:read_without_lines` | `context_record.read_without_lines` |
| `_turn_lines:line` | `turn.line` |
| `_turn_lines:summary` | `turn.summary` |
| `_turn_lines:failed` | `turn.failed` |
| `turn-summary:failed` | `turn.summary_failed` |
| `turn-summary:review_failed` | `review.stop_failed` |
| `_credit:asked` | `credit.asked` |
| `_credit:written` | `credit.written` |
| `_credit:failed` | `credit.failed` |
| `_review:decided` | `review.decided` |
| `_review:index_waited` | `review.index_waited` |
| `_review:result` | `review.result` |
| `_review:reviewer_started` | `review.reviewer_started` |
| `_review:reviewer_returned` | `review.reviewer_returned` |
| `_review:waiting` | `review.waiting` |
| `_review:report_turn` | `review.report_turn` |
| `_review:problem` | `review.problem` |
| `_review:late_problems_given` | `review.late_problems_given` |
| `_review:refused` | `review.refused` |
| `_review:rewritten` | `review.rewritten` |
| `_review:failed` | `review.failed` |
| `review-hook:failed` | `review.hook_failed` |
| `_server_wait:late` | `server.late` |
| `_server_wait:skipped` | `server.skipped` |
| `_read_gate:refused` | `read.refused` |
| `_read_gate:passed` | `read.passed` |
| `_read_gate:failed` | `read.failed` |
| `_enola:unavailable` | `enola.unavailable` |
| `_edits:classified` | `edit.classified` |
| `_edits:failed` | `edit.failed` |
| `_edits:stopped` | `edit.stopped` |
| `_edits:refused` | `edit.refused` |
| `_edits:index_waited` | `edit.index_waited` |
| `_edit_handover:rewritten` | `handover.rewritten` |
| `_edit_handover:returned` | `handover.returned` |
| `_edit_handover:launched` | `handover.launched` |
| `_edit_handover:revised` | `handover.revised` |
| `_edit_handover:delivered` | `handover.delivered` |
| `_edit_handover:waiting` | `handover.waiting` |
| `_edit_handover:gone` | `handover.gone` |
| `_edit_handover:delivery_failed` | `handover.delivery_failed` |
| `_edit_check:refused` | `handover.refused` |
| `_edit_check:check_asked` | `handover.check_asked` |
| `_edit_handover:failed` | `handover.failed` |
| `_edit_handover:turn_numbers` | `handover.turn_numbers` |
| `_edit_structure:finding` | `structure.finding` |
| `_edit_structure:failed` | `structure.failed` |
| `_hold:held` | `hold.held` |
| `_hold:released` | `hold.released` |
| `_hold:failed` | `hold.failed` |
| `hook:enola_refresh_failed` | `enola.refresh_failed` |
| `exit-watcher:already_running_for_parent` | `exit_watcher.already_running_for_parent` |
| `exit-watcher:connection_reprobe_error` | `exit_watcher.connection_reprobe_error` |
| `exit-watcher:connection_reprobe_no_heal` | `exit_watcher.connection_reprobe_no_heal` |
| `exit-watcher:connection_self_healed` | `exit_watcher.connection_self_healed` |
| `exit-watcher:exit_sync_deferred` | `exit_watcher.exit_sync_deferred` |
| `exit-watcher:exit_sync_detach_failed` | `exit_watcher.exit_sync_detach_failed` |
| `exit-watcher:exit_target_resolve_failed` | `exit_watcher.exit_target_resolve_failed` |
| `exit-watcher:exit_target_switched` | `exit_watcher.exit_target_switched` |
| `exit-watcher:exiting` | `exit_watcher.exiting` |
| `exit-watcher:fatal_bad_args` | `exit_watcher.fatal_bad_args` |
| `exit-watcher:fatal_missing_args` | `exit_watcher.fatal_missing_args` |
| `exit-watcher:fatal_no_parent_pid` | `exit_watcher.fatal_no_parent_pid` |
| `exit-watcher:parent_exited` | `exit_watcher.parent_exited` |
| `exit-watcher:pidfile_read_failed` | `exit_watcher.pidfile_read_failed` |
| `exit-watcher:pidfile_replaced` | `exit_watcher.pidfile_replaced` |
| `exit-watcher:pidfile_unlink_failed` | `exit_watcher.pidfile_unlink_failed` |
| `exit-watcher:pidfile_write_failed` | `exit_watcher.pidfile_write_failed` |
| `exit-watcher:started` | `exit_watcher.started` |
| `hook:users_me_lookup_failed` | `config.users_me_lookup_failed` |
| `hook:activity_log_write_failed` | `activity.log_write_failed` |
| `hook:activity_touch_failed` | `activity.touch_failed` |
| `hook:adhoc_setup_failed` | `adhoc.setup_failed` |
| `hook:adhoc_allow_rules_removed` | `adhoc.allow_rules_removed` |
| `hook:agent_lifecycle_error` | `agent.lifecycle_error` |
| `hook:agent_lifecycle_unsupported` | `agent.lifecycle_unsupported` |
| `hook:agent_register_failed` | `agent.register_failed` |
| `hook:dataset_ensure_before_register_failed` | `agent.dataset_ensure_before_register_failed` |
| `hook:agent_register_result` | `agent.register_result` |
| `hook:agent_unregister_failed` | `agent.unregister_failed` |
| `hook:agent_unregister_result` | `agent.unregister_result` |
| `hook:agent_unregister_skipped_no_auth` | `agent.unregister_skipped_no_auth` |
| `hook:agent_unregister_skipped_no_session_name` | `agent.unregister_skipped_no_session_name` |
| `hook:auto_improve_error` | `auto.improve_error` |
| `hook:auto_improve_fired` | `auto.improve_fired` |
| `hook:auto_improve_skipped_no_auth` | `auto.improve_skipped_no_auth` |
| `hook:auto_improve_throttled` | `auto.improve_throttled` |
| `hook:base_url_changed_mid_session` | `endpoint.base_url_changed_mid_session` |
| `hook:base_url_notice_failed` | `endpoint.base_url_notice_failed` |
| `hook:final_sync_once_released` | `sync.sync_once_released` |
| `hook:hook_notice_failed` | `notice.failed` |
| `hook:boot_refused_server_present` | `boot.refused_server_present` |
| `hook:bootstrap_complete` | `bootstrap.complete` |
| `hook:bootstrap_owns_ready` | `bootstrap.owns_ready` |
| `hook:bootstrap_registered` | `bootstrap.registered` |
| `hook:bootstrap_registration_failed` | `bootstrap.registration_failed` |
| `hook:bootstrap_failed` | `bootstrap.failed` |
| `hook:bootstrap_lock_release_failed` | `bootstrap.lock_release_failed` |
| `hook:bootstrap_lock_unlink_failed` | `bootstrap.lock_unlink_failed` |
| `hook:bootstrap_log_open_failed` | `bootstrap.log_open_failed` |
| `hook:bootstrap_main_exception` | `bootstrap.main_exception` |
| `hook:bootstrap_server_unhealthy` | `bootstrap.server_unhealthy` |
| `hook:bootstrap_spawn_failed` | `bootstrap.spawn_failed` |
| `hook:bootstrap_spawned` | `bootstrap.spawned` |
| `hook:bootstrap_waiting_for_peer` | `bootstrap.waiting_for_peer` |
| `hook:buffer_lock_error` | `buffer.lock_error` |
| `hook:buffer_lock_release_failed` | `buffer.lock_release_failed` |
| `hook:buffer_lock_timeout` | `buffer.lock_timeout` |
| `hook:capture_tools_invalid` | `capture.tools_invalid` |
| `hook:code_autoindex` | `code.autoindex` |
| `hook:code_autoindex_error` | `code.autoindex_error` |
| `hook:code_index_offer_failed` | `code.index_offer_failed` |
| `hook:code_index_offer_skipped` | `code.index_offer_skipped` |
| `hook:code_index_confirm_failed` | `code.index_confirm_failed` |
| `hook:code_index_confirm_started` | `code.index_confirm_started` |
| `hook:code_index_offered` | `code.index_offered` |
| `hook:code_index_status_failed` | `code.index_status_failed` |
| `hook:code_lane_armed` | `code.lane_armed` |
| `hook:code_lane_gate_error` | `code.lane_gate_error` |
| `hook:code_reingest_error` | `code.reingest_error` |
| `hook:code_reingest_failed` | `code.reingest_failed` |
| `hook:code_reingest_skipped` | `code.reingest_skipped` |
| `hook:code_reingest_skipped_server` | `code.reingest_skipped_server` |
| `hook:code_reingest_submitted` | `code.reingest_submitted` |
| `hook:code_reingest_unchanged` | `code.reingest_unchanged` |
| `hook:cognee_data_dir_mkdir_failed` | `cognee.data_dir_mkdir_failed` |
| `hook:cognee_extras_missing_at_newer` | `cognee.extras_missing_at_newer` |
| `hook:cognee_extras_missing_at_pin` | `cognee.extras_missing_at_pin` |
| `hook:cognee_install_failed` | `cognee.install_failed` |
| `hook:cognee_install_ready` | `cognee.install_ready` |
| `hook:cognee_install_skipped_at_pin` | `cognee.install_skipped_at_pin` |
| `hook:cognee_install_skipped_newer` | `cognee.install_skipped_newer` |
| `hook:cognee_venv_unusable` | `cognee.venv_unusable` |
| `hook:cognee_version_probe_failed` | `cognee.version_probe_failed` |
| `hook:cognify_poll_transient` | `cognify.poll_transient` |
| `hook:conn_state_unverified` | `conn.state_unverified` |
| `hook:connection_state_write_failed` | `connection.state_write_failed` |
| `hook:context_lookup_empty` | `recall.lookup_empty` |
| `hook:context_lookup_exception` | `recall.lookup_exception` |
| `hook:context_lookup_hit` | `recall.lookup_hit` |
| `hook:context_lookup_missing_session_key` | `recall.lookup_missing_session_key` |
| `hook:context_lookup_session_key` | `recall.lookup_session_key` |
| `hook:context_lookup_short_prompt` | `recall.lookup_short_prompt` |
| `hook:context_lookup_sanitize_failed` | `recall.lookup_sanitize_failed` |
| `hook:control_plane_request_failed` | `shared_memory.control_plane_request_failed` |
| `hook:credits_fetch_empty` | `credits.fetch_empty` |
| `hook:credits_fetch_failed` | `credits.fetch_failed` |
| `hook:credits_marker_write_failed` | `credits.marker_write_failed` |
| `hook:credits_payment_cleared` | `credits.payment_cleared` |
| `hook:credits_payment_required` | `credits.payment_required` |
| `hook:credits_refresh_error` | `credits.refresh_error` |
| `hook:credits_refresh_skipped_no_tenant` | `credits.refresh_skipped_no_tenant` |
| `hook:credits_tenant_not_in_overview` | `credits.tenant_not_in_overview` |
| `hook:credits_turn_refresh` | `credits.turn_refresh` |
| `hook:dataset_ensure_failed` | `dataset.ensure_failed` |
| `hook:dataset_ensure_http_status` | `dataset.ensure_http_status` |
| `hook:dataset_ensure_redirect_failed` | `dataset.ensure_redirect_failed` |
| `hook:dataset_ensured` | `dataset.ensured` |
| `hook:dataset_switched` | `dataset.switched` |
| `hook:recall_mode_set` | `recall.mode_set` |
| `hook:recall_mode_invalid` | `recall.mode_invalid` |
| `hook:recall_auto_route_error` | `recall.auto_route_error` |
| `hook:recall_mode_notice_failed` | `recall.mode_notice_failed` |
| `hook:recall_mode_notice_shown` | `recall.mode_notice_shown` |
| `hook:drain_backoff_write_failed` | `drain.backoff_write_failed` |
| `hook:drain_lock_error` | `drain.lock_error` |
| `hook:drain_lock_release_failed` | `drain.lock_release_failed` |
| `hook:endpoint_mode_selected` | `endpoint.mode_selected` |
| `hook:env_file_template_created` | `env.file_template_created` |
| `hook:exit_watcher_already_running` | `exit.watcher_already_running` |
| `hook:exit_watcher_launch_failed` | `exit.watcher_launch_failed` |
| `hook:exit_watcher_log_open_failed` | `exit.watcher_log_open_failed` |
| `hook:exit_watcher_prune_failed` | `exit.watcher_prune_failed` |
| `hook:exit_watcher_session_write_failed` | `exit.watcher_session_write_failed` |
| `hook:exit_watcher_started` | `exit.watcher_started` |
| `hook:extras_probe_failed` | `extras.probe_failed` |
| `hook:file_context_error` | `file_context.error` |
| `hook:file_context_injected` | `file_context.injected` |
| `hook:file_context_skipped` | `file_context.skipped` |
| `hook:final_sync_once_already_claimed` | `sync.sync_once_already_claimed` |
| `hook:final_sync_once_claim_failed` | `sync.sync_once_claim_failed` |
| `hook:final_sync_once_claimed` | `sync.sync_once_claimed` |
| `hook:final_sync_once_no_token` | `sync.sync_once_no_token` |
| `hook:final_sync_once_prune_failed` | `sync.sync_once_prune_failed` |
| `hook:final_sync_once_pruned` | `sync.sync_once_pruned` |
| `hook:find_claude_parent_failed` | `find.claude_parent_failed` |
| `hook:find_codex_parent_failed` | `find.codex_parent_failed` |
| `hook:host_python_marker_read_failed` | `host_python.marker_read_failed` |
| `hook:host_python_marker_unlink_failed` | `host_python.marker_unlink_failed` |
| `hook:host_python_marker_write_failed` | `host_python.marker_write_failed` |
| `hook:host_python_too_old_for_venv` | `host_python.too_old_for_venv` |
| `hook:https_context_no_ca_bundle` | `https.context_no_ca_bundle` |
| `hook:idle_watcher_kill_failed` | `idle.watcher_kill_failed` |
| `hook:idle_watcher_restart_failed` | `idle.watcher_restart_failed` |
| `hook:idle_watcher_restarted` | `idle.watcher_restarted` |
| `hook:improve_fired` | `improve.fired` |
| `hook:improve_incomplete_drain` | `improve.incomplete_drain` |
| `hook:improve_state_write_failed` | `improve.state_write_failed` |
| `hook:improve_unsupported` | `improve.unsupported` |
| `hook:invalid_payload_json` | `io.payload_json` |
| `hook:json_load_failed` | `json.load_failed` |
| `hook:json_write_failed` | `json.write_failed` |
| `hook:phase_begin_failed` | `phase.write_failed` |
| `hook:phase_end_failed` | `phase.write_failed` |
| `hook:phase_touch_failed` | `phase.write_failed` |
| `hook:last_recall_write_failed` | `last.recall_write_failed` |
| `hook:launch_dataset_ids_skipped` | `launch.dataset_ids_skipped` |
| `hook:legacy_config_json_removed` | `legacy.config_json_removed` |
| `hook:legacy_config_json_unlink_failed` | `legacy.config_json_unlink_failed` |
| `hook:legacy_resolved_dir_remove_failed` | `legacy.resolved_dir_remove_failed` |
| `hook:legacy_resolved_unlink_failed` | `legacy.resolved_unlink_failed` |
| `hook:list_datasets_failed` | `datasets.list_failed` |
| `hook:llm_state_clear_failed` | `llm.state_clear_failed` |
| `hook:llm_state_write_failed` | `llm.state_write_failed` |
| `hook:managed_endpoint_boot_refused` | `boot.refused_managed_endpoint` |
| `hook:managed_endpoint_down` | `endpoint.managed_down` |
| `hook:map_create_failed` | `map.create_failed` |
| `hook:memory_credit` | `memory.credit` |
| `hook:memory_credit_failed` | `memory.credit_failed` |
| `hook:memory_credit_write_failed` | `memory.credit_write_failed` |
| `hook:missing_payload_session_id` | `missing.payload_session_id` |
| `hook:mode_decision` | `runtime.decision` |
| `hook:no_session_id` | `session.session_id` |
| `hook:observer_applied` | `observer.applied` |
| `hook:observer_error` | `observer.error` |
| `hook:observer_record_failed` | `observer.record_failed` |
| `hook:observer_note_failed` | `observer.note_failed` |
| `hook:observer_refused` | `observer.refused` |
| `hook:observer_shim_start_failed` | `observer.shim_start_failed` |
| `hook:observer_skipped` | `observer.skipped` |
| `hook:pending_unlink_failed` | `pending.unlink_failed` |
| `hook:plugin_agent_provisioned` | `plugin.agent_provisioned` |
| `hook:plugin_capability_probe_failed` | `plugin.capability_probe_failed` |
| `hook:plugin_identity_blocked` | `plugin.identity_blocked` |
| `hook:plugin_identity_reprovisioned` | `plugin.identity_reprovisioned` |
| `hook:plugin_key_revoke_failed` | `plugin.key_revoke_failed` |
| `hook:plugin_identity_rejected_fallback` | `plugin.identity_rejected_fallback` |
| `hook:plugin_identity_reverted` | `plugin.identity_reverted` |
| `hook:plugin_identity_skipped` | `plugin.identity_skipped` |
| `hook:plugin_provision_bad_response` | `plugin.provision_bad_response` |
| `hook:plugin_provision_failed` | `plugin.provision_failed` |
| `hook:plugin_provision_retry_after_update` | `plugin.provision_retry_after_update` |
| `hook:plugin_provision_skipped` | `plugin.provision_skipped` |
| `hook:precompact_anchor` | `precompact.anchor` |
| `hook:precompact_empty` | `precompact.empty` |
| `hook:precompact_improve_request_failed` | `precompact.improve_request_failed` |
| `hook:precompact_missing_session_key` | `precompact.missing_session_key` |
| `hook:precompact_recall_error` | `precompact.recall_error` |
| `hook:precompact_run_exception` | `precompact.run_exception` |
| `hook:precompact_server_unusable` | `precompact.server_unusable` |
| `hook:precompact_start` | `precompact.start` |
| `hook:precompact_sync_defer_failed` | `precompact.sync_defer_failed` |
| `hook:precompact_sync_deferred` | `precompact.sync_deferred` |
| `hook:project_memory_prepared` | `project.memory_prepared` |
| `hook:project_tag_chosen` | `project.tag_chosen` |
| `hook:project_memory_retry_mark_failed` | `project.memory_retry_mark_failed` |
| `hook:prompt_missing_session_key` | `prompt.missing_session_key` |
| `hook:prompt_pending` | `prompt.pending` |
| `hook:prompt_run_exception` | `prompt.run_exception` |
| `hook:prompt_session_key` | `prompt.session_key` |
| `hook:prompt_watcher_alive_check_failed` | `prompt.watcher_alive_check_failed` |
| `hook:prompt_watcher_log_open_failed` | `prompt.watcher_log_open_failed` |
| `hook:prompt_watcher_stop_unlink_failed` | `prompt.watcher_stop_unlink_failed` |
| `hook:recall_audit_write_failed` | `recall.audit_write_failed` |
| `hook:recall_auth_rejected` | `recall.auth_rejected` |
| `hook:recall_breaker_open` | `recall.breaker_open` |
| `hook:recall_budget_exceeded` | `recall.budget_exceeded` |
| `hook:recall_budget_reduced` | `recall.budget_reduced` |
| `hook:recall_context_unparsed` | `recall.context_unparsed` |
| `hook:recall_context_trimmed` | `recall.context_trimmed` |
| `hook:recall_error` | `recall.error` |
| `hook:recall_graph_not_built` | `recall.graph_not_built` |
| `hook:recall_guidance_absent` | `recall.guidance_absent` |
| `hook:recall_health_accounting_failed` | `recall.health_accounting_failed` |
| `hook:recall_server_down` | `recall.server_down` |
| `hook:recall_skipped_not_ready` | `recall.skipped_not_ready` |
| `hook:run_exception` | `run.exception` |
| `hook:runtime_state_connection_lookup_failed` | `runtime.state_connection_lookup_failed` |
| `hook:runtime_state_users_me_failed` | `runtime.state_users_me_failed` |
| `hook:save_counter_read_failed` | `save.counter_read_failed` |
| `hook:save_counter_reset_read_failed` | `save.counter_reset_read_failed` |
| `hook:save_counter_reset_write_failed` | `save.counter_reset_write_failed` |
| `hook:save_counter_write_failed` | `save.counter_write_failed` |
| `hook:server_bootstrap_lock_acquired` | `server.bootstrap_lock_acquired` |
| `hook:server_bootstrap_lock_release_failed` | `server.bootstrap_lock_release_failed` |
| `hook:server_bootstrap_lock_released` | `server.bootstrap_lock_released` |
| `hook:server_bootstrap_lock_stale_reaped` | `server.bootstrap_lock_stale_reaped` |
| `hook:server_bootstrap_lock_unlink_failed` | `server.bootstrap_lock_unlink_failed` |
| `hook:server_bootstrap_warning` | `server.bootstrap_warning` |
| `hook:server_console_capture_unavailable` | `server.console_capture_unavailable` |
| `hook:server_exited_before_healthy` | `server.exited_before_healthy` |
| `hook:server_pidfile_clear_failed` | `server.pidfile_clear_failed` |
| `hook:server_pidfile_write_failed` | `server.pidfile_write_failed` |
| `hook:server_ready_clear_failed` | `server.ready_clear_failed` |
| `hook:session_detail_error` | `session.detail_error` |
| `hook:session_map_read_failed` | `session.map_read_failed` |
| `hook:session_marker_write_failed` | `session.marker_write_failed` |
| `hook:session_resolved` | `session.resolved` |
| `hook:session_start_cloud_check` | `session.start_cloud_check` |
| `hook:session_start_exception` | `session.start_exception` |
| `hook:session_stats_failed` | `session.stats_failed` |
| `hook:shared_memory_agent_select_tenant_failed` | `shared_memory.agent_select_tenant_failed` |
| `hook:shared_memory_grant_denied` | `shared_memory.grant_denied` |
| `hook:shared_memory_leave_role_failed` | `shared_memory.leave_role_failed` |
| `hook:shared_memory_opted_out` | `shared_memory.opted_out` |
| `hook:shared_memory_resolved` | `shared_memory.resolved` |
| `hook:shared_memory_role_create_failed` | `shared_memory.role_create_failed` |
| `hook:shared_memory_skipped` | `shared_memory.skipped` |
| `hook:shared_memory_tenant_create_failed` | `shared_memory.tenant_create_failed` |
| `hook:shared_memory_wired` | `shared_memory.wired` |
| `hook:bash_capture_decision` | `capture.bash_decision` |
| `hook:skip_self_cognee_bash` | `skip.self_cognee_bash` |
| `hook:slow_streak_escalated` | `slow.streak_escalated` |
| `hook:state_sweep` | `state.sweep` |
| `hook:statusline_configured` | `statusline.configured` |
| `hook:statusline_setup_failed` | `statusline.setup_failed` |
| `hook:statusline_evicted` | `statusline.evicted` |
| `hook:statusline_setup_skipped` | `statusline.setup_skipped` |
| `hook:stop_store_error` | `stop.store_error` |
| `hook:stop_stored` | `stop.stored` |
| `hook:store_buffered_after_error` | `store.buffered_after_error` |
| `hook:store_buffered_warming` | `store.buffered_warming` |
| `hook:store_missing_session_key` | `store.missing_session_key` |
| `hook:store_session_key` | `store.session_key` |
| `hook:stored_seq_write_failed` | `save.stored_seq_write_failed` |
| `hook:switch_aborted_handle_cleanup` | `switch.aborted_handle_cleanup` |
| `hook:switch_aborted_handle_cleanup_failed` | `switch.aborted_handle_cleanup_failed` |
| `hook:switch_crashed` | `switch.crashed` |
| `hook:switch_failed` | `switch.failed` |
| `hook:switch_old_handle_released` | `switch.old_handle_released` |
| `hook:switch_sync_forced_past_failure` | `switch.sync_forced_past_failure` |
| `hook:switch_sync_not_started` | `switch.sync_not_started` |
| `hook:switch_sync_queued` | `switch.sync_queued` |
| `hook:switch_sync_result` | `switch.sync_result` |
| `hook:switch_sync_started` | `switch.sync_started` |
| `hook:switch_sync_timeout` | `switch.sync_timeout` |
| `hook:switch_watcher_restart_failed` | `switch.watcher_restart_failed` |
| `hook:switch_watcher_restarted` | `switch.watcher_restarted` |
| `hook:switch_watcher_stop_failed` | `switch.watcher_stop_failed` |
| `hook:sync_bridge_deferred_busy` | `sync.bridge_deferred_busy` |
| `hook:sync_bridge_done` | `sync.bridge_done` |
| `hook:sync_deferred_to_shutdown_worker` | `sync.deferred_to_shutdown_worker` |
| `hook:sync_detach_failed` | `sync.detach_failed` |
| `hook:sync_detached_skipped_duplicate` | `sync.detached_skipped_duplicate` |
| `hook:sync_failed` | `sync.failed` |
| `hook:sync_missing_session_key` | `sync.missing_session_key` |
| `hook:sync_no_target_sessions` | `sync.no_target_sessions` |
| `hook:sync_notice_failed` | `sync.notice_failed` |
| `hook:sync_notice_shown` | `sync.notice_shown` |
| `hook:sync_payload` | `sync.payload` |
| `hook:sync_retry_scheduled` | `sync.retry_scheduled` |
| `hook:sync_session_key` | `sync.session_key` |
| `hook:sync_skipped_no_auth` | `sync.skipped_no_auth` |
| `hook:sync_start` | `sync.start` |
| `hook:sync_start_delayed` | `sync.start_delayed` |
| `hook:sync_stopped_watcher` | `sync.stopped_watcher` |
| `hook:sync_touched_handles_failed` | `sync.touched_handles_failed` |
| `hook:sync_touched_pairs_failed` | `sync.touched_pairs_failed` |
| `hook:trace_buffered_after_error` | `trace.buffered_after_error` |
| `hook:trace_store_error` | `trace.store_error` |
| `hook:trace_store_noresult` | `trace.store_noresult` |
| `hook:trace_stored` | `trace.stored` |
| `hook:turn_counter_write_failed` | `turn.counter_write_failed` |
| `hook:update_check` | `update.check` |
| `hook:update_check_failed` | `update.check_failed` |
| `hook:update_notified_write_failed` | `update.notified_write_failed` |
| `hook:update_source_read_failed` | `update.source_read_failed` |
| `hook:uv_install_failed` | `uv.install_failed` |
| `hook:venv_install_lock_release_failed` | `venv.install_lock_release_failed` |
| `hook:venv_install_lock_unlink_failed` | `venv.install_lock_unlink_failed` |
| `hook:venv_ready_write_failed` | `venv.ready_write_failed` |
| `hook:venv_reexec_failed` | `venv.reexec_failed` |
| `hook:venv_reexec_skipped` | `venv.reexec_skipped` |
| `hook:warmup_drain_backoff` | `warmup.drain_backoff` |
| `hook:warmup_drain_budget_exceeded` | `warmup.drain_budget_exceeded` |
| `hook:warmup_drain_error` | `warmup.drain_error` |
| `hook:warmup_drain_failed` | `warmup.drain_failed` |
| `hook:warmup_drain_skipped_locked` | `warmup.drain_skipped_locked` |
| `hook:warmup_drained` | `warmup.drained` |
| `hook:warmup_verify_unavailable` | `warmup.verify_unavailable` |
| `hook:watcher_log_open_failed` | `watcher.log_open_failed` |
| `hook:watcher_sigterm_failed` | `watcher.sigterm_failed` |
| `hook:watcher_stop_unlink_failed` | `watcher.stop_unlink_failed` |
| `hook:watcher_stop_write_failed` | `watcher.stop_write_failed` |
| `hook_runner:hook_run` | `runner.hook_run` |
| `idle-watcher:activity_read_failed` | `idle_watcher.activity_read_failed` |
| `idle-watcher:bridge_done` | `idle_watcher.bridge_done` |
| `idle-watcher:bridge_error` | `idle_watcher.bridge_error` |
| `idle-watcher:bridge_failed` | `idle_watcher.bridge_failed` |
| `idle-watcher:bridge_skipped_no_auth` | `idle_watcher.bridge_skipped_no_auth` |
| `idle-watcher:bridge_target_resolve_failed` | `idle_watcher.bridge_target_resolve_failed` |
| `idle-watcher:bridge_target_switched` | `idle_watcher.bridge_target_switched` |
| `idle-watcher:config_load_failed` | `idle_watcher.config_load_failed` |
| `idle-watcher:exiting` | `idle_watcher.exiting` |
| `idle-watcher:fatal_bad_args` | `idle_watcher.fatal_bad_args` |
| `idle-watcher:fatal_loop_error` | `idle_watcher.fatal_loop_error` |
| `idle-watcher:fatal_missing_args` | `idle_watcher.fatal_missing_args` |
| `idle-watcher:fatal_no_session_id` | `idle_watcher.fatal_no_session_id` |
| `idle-watcher:idle_trigger` | `idle_watcher.idle_trigger` |
| `idle-watcher:improve_throttled` | `idle_watcher.improve_throttled` |
| `idle-watcher:llm_key_auth_failed` | `idle_watcher.llm_key_auth_failed` |
| `idle-watcher:llm_key_check_error` | `idle_watcher.llm_key_check_error` |
| `idle-watcher:llm_key_check_inconclusive` | `idle_watcher.llm_key_check_inconclusive` |
| `idle-watcher:llm_key_check_skipped` | `idle_watcher.llm_key_check_skipped` |
| `idle-watcher:llm_key_not_set` | `idle_watcher.llm_key_not_set` |
| `idle-watcher:llm_key_ok` | `idle_watcher.llm_key_ok` |
| `idle-watcher:pidfile_read_failed` | `idle_watcher.pidfile_read_failed` |
| `idle-watcher:pidfile_replaced` | `idle_watcher.pidfile_replaced` |
| `idle-watcher:pidfile_unlink_failed` | `idle_watcher.pidfile_unlink_failed` |
| `idle-watcher:pidfile_write_failed` | `idle_watcher.pidfile_write_failed` |
| `idle-watcher:session_bridge_done` | `idle_watcher.session_bridge_done` |
| `idle-watcher:shared_memory_refresh_failed` | `idle_watcher.shared_memory_refresh_failed` |
| `idle-watcher:shared_memory_refreshed` | `idle_watcher.shared_memory_refreshed` |
| `idle-watcher:signal_received` | `idle_watcher.signal_received` |
| `idle-watcher:started` | `idle_watcher.started` |
| `idle-watcher:stop_sentinel_seen` | `idle_watcher.stop_sentinel_seen` |
| `idle-watcher:stopfile_unlink_failed` | `idle_watcher.stopfile_unlink_failed` |
| `idle-watcher:throttle_check_failed` | `idle_watcher.throttle_check_failed` |
| `idle-watcher:update_check_error` | `idle_watcher.update_check_error` |
| `hook:telemetry_flushed` | `telemetry.flushed` |
| `hook:telemetry_flush_failed` | `telemetry.flush_failed` |
| `hook:telemetry_record_failed` | `telemetry.record_failed` |
| `hook:telemetry_send_failed` | `telemetry.send_failed` |
| `hook:telemetry_spawn_failed` | `telemetry.spawn_failed` |
| `exit-watcher:telemetry_send_failed` | `exit_watcher.telemetry_send_failed` |
| `hook:coding_lessons_unsupported` | `coding.lessons_unsupported` |
| `hook:coding_lessons_failed` | `coding.lessons_failed` |
| `hook:coding_lessons_check_failed` | `coding.lessons_check_failed` |
| `hook:coding_lessons_unchecked` | `coding.lessons_unchecked` |
| `hook:coding_lessons_restated` | `coding.lessons_restated` |
| `hook:coding_start_lessons` | `coding.start_lessons` |
| `hook:coding_prompt_lessons` | `coding.prompt_lessons` |
| `hook:coding_cross_project_lessons` | `coding.cross_project_lessons` |
| `hook:coding_file_lessons` | `coding.file_lessons` |
| `hook:coding_lessons_used` | `coding.lessons_used` |
| `hook:coding_learning_signal` | `coding.learning_signal` |
| `hook:coding_learning_skipped` | `coding.learning_skipped` |
| `hook:coding_learning_started` | `coding.learning_started` |
| `hook:coding_learning_run` | `coding.learning_run` |
| `hook:coding_learning_failed` | `coding.learning_failed` |
| `hook:coding_lesson_learned` | `coding.lesson_learned` |
| `hook:improve_checkout_failed` | `improve.checkout_failed` |
| `hook:coding_block_delivered` | `coding.block_delivered` |
| `hook:coding_capture_failed` | `coding.capture_failed` |
| `hook:coding_capture_no_session_key` | `coding.capture_no_session_key` |
| `hook:coding_capture_pattern_invalid` | `coding.capture_pattern_invalid` |
| `hook:coding_cooldown_improve` | `coding.cooldown_improve` |
| `hook:coding_cooldown_improve_failed` | `coding.cooldown_improve_failed` |
| `hook:coding_delivery_failed` | `coding.delivery_failed` |
| `hook:coding_drain_failed` | `coding.drain_failed` |
| `hook:coding_lesson_fetch_failed` | `coding.lesson_fetch_failed` |
| `hook:coding_lessons_warmed` | `coding.lessons_warmed` |
| `hook:coding_memory_server_unsupported` | `coding.memory_server_unsupported` |
| `hook:coding_memory_support_check_failed` | `coding.memory_support_check_failed` |
| `hook:coding_payload_unreadable` | `coding.payload_unreadable` |
| `hook:coding_permission_check_failed` | `coding.permission_check_failed` |
| `hook:coding_recall_failed` | `coding.recall_failed` |
| `hook:coding_session_end_flush_failed` | `coding.session_end_flush_failed` |
| `hook:coding_kept_files_cleanup_failed` | `coding.kept_files_cleanup_failed` |
| `hook:coding_server_mode_mismatch` | `coding.server_mode_mismatch` |
| `hook:coding_server_note_failed` | `coding.server_note_failed` |
| `hook:coding_default_notice_failed` | `coding.default_notice_failed` |
| `hook:coding_session_start_failed` | `coding.session_start_failed` |
| `hook:coding_spawn_failed` | `coding.spawn_failed` |
| `hook:coding_state_locked` | `coding.state_locked` |
| `hook:coding_unit_captured` | `coding.unit_captured` |
| `hook:coding_unit_drained` | `coding.unit_drained` |

## Cloud queues and context

- `cloud.auto_memory_setup_failed`: auto memory setup failed.
- `cloud.injection_ledger_failed`: injection ledger failed.
- `cloud.capture_spooled`: capture spooled.
- `cloud.cloud_work_expired`: cloud work expired.
- `cloud.cloud_work_retry`: cloud work retry.
- `cloud.cloud_capture_delivered`: cloud capture delivered.
- `cloud.cloud_worker_error`: cloud worker error.
- `cloud.cloud_capture_rejected`: the server permanently rejected a queued capture (400/413/422); it was expired so the queue keeps moving.
- `cloud.cloud_worker_idle_exit`: the worker exited with no queued work and no session active for 30 minutes; the next hook restarts it.
- `cloud.cloud_delivery_bookkeeping_failed`: a capture was delivered but updating counters or queuing the follow-up improve failed; the event is not re-sent.
- `cloud.context_digest_inject_failed`: startup digest skipped because its cache could not be read.
- `cloud.context_cache_refresh_failed`: a digest refresh failed; it is retried with exponential backoff and the last good digest stays in use.
- `cloud.context_cache_refresh_dropped`: a pending digest refresh was removed (another account, older than the cache TTL, or too many failed attempts).

- `capture.trace_skipped_low_signal`: cloud trace omitted as low signal; counted in stats.

`recall.injection_receipt_failed`: appending the body-free recall receipt to the session's `recall-receipts.jsonl` failed; recall output remains available. `context_lookup_hit` / `context_lookup_empty` carry the prompt's `receipt_id` (empty when the write failed).

Bash capture decisions contain only host session identity and `captured`,
`skipped_self` or `skipped_low_signal`. Captured means retained for the write path,
not server acknowledgement. Self skips log an allowlisted `first_token` and
`plugin_path`, `plugin_script` or `cognee_cli` reason. Low-signal skips log the tool
and allowlisted first token; neither event includes command text.

`memory.credit`: the Stop hook's credit check, `{injected, credited}`. `injected` is whether the turn injected memory with the credit instruction (`injected_turn` in the session's `credit.json` is the current turn); `credited` whether the answer ends with the credit line. Only a credit on an injected turn is counted. Logged when either is true.

`recall.lookup_machine_prompt_skipped` records only a fixed `reason` (the envelope tag or host-prefix category); it never includes the prompt. Another agent's message, such as a subagent's hand-back report, is `agent-message`. Count it to measure automatic recalls avoided. Mixed envelopes that retain user text, including `command-args`, are not counted as skips.

## Hook runs

`runner.hook_run`: one record per hook run, written by `hook_runner.py` when the hook
finishes, whatever its outcome. Its `detail`:

- `script`, `args`: the hook script and its arguments (`--stop`).
- `hook`, `tool`, `session`, `agent_id`, `agent_type`, `prompt_id` (the turn) and
  `tool_use_id` (the tool call, which a hook before and after it share): from the
  hook's stdin payload,
  when the hook read it. Never the prompt or the tool input.
- `started_at`: when the hook process first started, in UTC with milliseconds
  (`2026-12-09T10:43:15.482+00:00`). The record's `ts` is when it was written, with
  milliseconds like every line of `hook.log`; order runs by `started_at`.
- `duration_ms`: from `started_at` to the end of the hook, including a re-exec into the
  plugin venv (`reexec: true`), not the interpreter's own start-up. A hook that re-execs
  does it before it reads its payload, which the new process could not read again. A
  hook that loads `_plugin_common` only after the read stays under the host's
  interpreter: the Stop hook does so on purpose (`_plugin_loader`), and any other hook
  that does is named by `venv.reexec_skipped`, with its `script` (SDK-2156). Before, such
  a hook started again with nothing to read, and its run had no `hook`.
- `outcome`: `ok`, `exit` (with `exit_code`) or `crash` (with `error`).
- What the host received: `shown` (the top-level `systemMessage`, the only one the
  user sees: one inside `hookSpecificOutput` is not shown and not recorded),
  `added_for_claude` and `added_chars` (the `additionalContext` inside
  `hookSpecificOutput`, where Claude Code reads it, or the plain stdout of a
  SessionStart or UserPromptSubmit hook; `added_chars` is its length as the host
  got it), `decision` and `reason` (a
  `deny`, `ask` or `block` and the text that goes with it), `continue: false`, or
  `silent: true` when the hook handed the host nothing. Output that is neither JSON nor
  context is kept as `stdout`.
- `added_for_claude` and `reason` are stored as every plugin log stores text
  (`_capture_policy.sanitize`): `<private>` spans removed and secrets masked. They
  can still quote memory, such as an earlier prompt. `withheld` lists the ones left
  out because they could not be sanitized.
- `truncated`: the fields cut at their cap (64 KiB for model text, 4 KiB for a line).

The record stays in the local log and is never sent anywhere. A hook the host kills at
its timeout leaves no record.

`context_record.read_without_lines`: a `Read` of a text file came back without
`startLine` and `numLines`, so the record holds the file without its lines. `fields`
names the fields the host sent instead (never their content).

## Coding lessons and learning runs

Written with coding memory on (SDK-2027). Lessons are named by id; their text is not in
these records. It is in the `turn.line` record of the line that showed it (see
[Turn lines](#turn-lines)). Every record stays in the local log and is never sent anywhere.

- `coding.lessons_unsupported`: the server has no `coding_lessons_v1`; `base_url`.
- `coding.lessons_unchecked`: the server was sent the checkout and could not read it
  (`stampsChecked: false`), most often because it runs without `ACCEPT_LOCAL_FILE_PATH=true`;
  `checkout_sent`.
- `coding.lessons_restated`: lessons of the project were not given because an instruction
  file of the checkout (`CLAUDE.md` and what it imports) holds their statement word for word;
  `lessons` (ids). Written by every request that left one out.
- `coding.lessons_failed`: a moment gave nothing because of an error; `moment` (`start`,
  `prompt`, `file`, `stop` or `use`) and `error`.
- `coding.start_lessons`: the lessons given at session start, or on the first prompt when the
  start could not; `lessons` (ids), `total` (the project's lessons), `open_items` (to-do items
  shown), `stamps_checked`, `source` (the SessionStart source, or `prompt`).
- `coding.prompt_lessons`, `coding.cross_project_lessons`: the lessons a prompt gave from the
  project, or from other projects; `lessons`.
- `coding.file_lessons`: the lessons a file's first read gave; `lessons` and `context` (`main`
  or `agent-<id>`).
- `coding.lessons_used`: the lessons a turn cited, at its end; `lessons` and `sent` (whether
  the server took every use).
- `coding.learning_signal`: a turn held a signal; `signal` (`command_fixed`,
  `change_reached` or `review_problem`), `program` (the command's program, for
  `command_fixed`), `changed` and `user` (the file names, for `change_reached`), `reviewer`
  and `problems` (the first reviewer that proved a problem and how many were proved, for
  `review_problem`), and `log_only`.
- `coding.learning_skipped`: a signal started no run; `reason` (`busy`: a run of the project
  holds the lock; `gap`: the project ran one less than `COGNEE_LEARNING_GAP` ago) and the
  signal's fields.
- `coding.learning_started`: a run was started; the signal's fields.
- `coding.learning_run`: the run asked the server to learn; `ok`, and `reason` for a local
  run, or `cloud: true` when it was handed to the cloud worker (which may defer it). A
  local run first waits for a drain another process is running and sends what it left
  (no event of its own: the drain's `warmup.drained`), so `reason` `incomplete_drain`
  means entries the server did not take, not ones a hook was still sending.
- `coding.learning_failed`: `step` (`spawn`, `payload`, `run`, `start` or `learned`) and
  `error`.
- `coding.lesson_learned`: a run's stored lessons were shown; `lessons` (ids).
- `improve.checkout_failed`: the checkout could not be added to an improve; `error`.

## Turn lines

`turn.line`: one record per `Cognee ·` line a hook wanted to show in chat during a turn,
written by `_turn_lines.py` whether the line was shown or not. Its `detail`:

- `kind` and `group`: the line's type and its group (`problem`, `info` or `routine`).
- `decision`: `shown`; `repeated` (its type was already shown this turn, so it is only
  counted); `held` (the turn's budget was used up); `waiting` (sent from inside a
  subagent, where the user does not see it, so it waits for the next Stop of the main
  conversation). A subagent in the background runs on after the turn that started it, so
  that Stop can end a later turn. A waiting line is recorded again with `released: true`,
  its final decision and the `prompt_id` of the turn that ended.
- `line`: the full line; `prompt_id`: the turn; `agent_id`: the subagent, when there is one.

`server.late`: a hook waited for the server longer than its limit (`_server_wait.py`:
2 s, or `COGNEE_HOOK_SERVER_WAIT`) and went on without the answer. Its `detail`: `what`
did not answer, `waited_s`, `limit_s`, `prompt_id`, `agent_id` inside a subagent, and
`first` (the session's first late answer, the only one shown in chat). A `TimeoutError`
that the request itself raises goes to the caller. After a late answer, queries for the
same checkout, memory lookups or requests for lessons pause for 60 s. Skipped calls
produce no `server.late` event. A skipped memory lookup records `read.passed` with `reason: late`.

`server.skipped`: a hook did not ask the server because less than 0.05 s of its limit was
left (other questions of the same hook had used it up). Its `detail`: `reason`
(`no_time_left`), `what` (who would have been asked), `limit_s` (the time that was left),
`prompt_id`, and `agent_id` inside a subagent. This is not a late answer: nothing is
paused, no line is shown to the user, and the tool call goes through unchanged. A memory
lookup that is skipped this way also records `read.passed` with `reason: late`.

`turn.summary`: the summary line the Stop hook showed at the end of a turn that held a
line back, as `line`. `turn.failed` and `turn.summary_failed`: the turn's record could not
be read or written (the line was shown anyway), or the Stop hook failed.

## Credit line

Written by `_credit.py`. Claude is asked to close a message that used something Cognee gave it
in the conversation with a ```` ```cognee ```` block holding one short sentence that names
Cognee's source and what it changed in the answer, at the end of the message or right before the question it ends with.
`hooks/register.ts` draws each block in its place, at most four a turn; a terminal draws it as
soon as it is written, in the middle of a turn too. The older line, `> Cognee · …`, is still
read and drawn. The request comes at every session start and with the first text of a turn
that gives Claude something from Cognee, only on text Claude Code does not show. Off with
`COGNEE_CREDIT_LINE=off`; unset, it follows `COGNEE_PLUGIN_CITE_MEMORY`.

- `credit.asked`: the instruction was given; `prompt_id` (empty at SessionStart, where it is
  given every time) and `first` (it also asked how a lesson or memory connects to the earlier
  work, since no answer of the session has credited Cognee yet).
- `credit.written`: the turn's main-conversation messages held credit lines, counted once per
  turn; `prompt_id`, `lines`, `over_cap` (lines past the four the module draws), `asked` (the
  instruction came with this turn), `given` (the `info` line types of the turn, see
  [Turn lines](#turn-lines)), `backed` (`asked` or `given`: the turn gave Claude something
  from Cognee; when false, the lines credit an earlier turn or nothing the plugin gave), and
  `notes`, the lines' texts (the first six, at most 300 characters each), masked by
  `_capture_policy.sanitize` like any stored text.
- `credit.failed`: the credit state could not be read or written; `step` and `error`.

## Reads

Written by `_read_gate.py` and `_read_memory.py` through `log_read_event` in
`_read_decision.py`. The hooks run before `Read` (`file-context.py`) and before
`Bash`, `Grep` and `Glob` (`read-gate.py`). Nothing is logged for a call that is not
a read.

`read.refused`: a read was refused once. Its `detail`: `tool`, `target`, `rule`, and
`chain` in a command of several parts (see below):

- `repeat`: unchanged content the context already read. `target` is the file's path, and
  `lines` says which lines (`the whole file`, or `lines 10 to 20`);
- `search`: a search of the whole checkout for a name, answered from the code index.
  `target` is the name;
- `overview`: a listing of every file, answered with the repository's overview. `target`
  is the checkout;
- `map`: a first full read of a large file, answered with the file's map. `target` is
  the file's path.

`read.passed`: a read that a rule matched went through. Its `detail`: `tool`, `reason`,
and `chain` in a command of several parts:

- `handled_before`: it was refused once already for this content (with `target`);
- `memory`: a search, `git log` or `git blame` was looked up in memory, with
  `memory_hits`, the number of things added for Claude (0 when memory held nothing);
- `late`: memory did not answer within the limit (see `server.late`), or the hook
  skipped recall during the 60 s pause after a timeout or HTTP error, or because none
  of the limit was left to ask (see `server.skipped`);
- `server_down`, `no_dataset`: memory was not asked;
- `recall_failed`: the call went through after an HTTP error other than 404, a refused
  connection, or a project routing error (with `error`). After an HTTP error, recall
  pauses for 60 s;
- `stale_index`: the code index is older than the code it would answer about (a file
  changed, deleted, new, staged or restored, a commit, a branch switch). The call
  went through (with `target`). A new index is asked for at most once in 30 s for a
  checkout;
- `index_age_unknown`: the age of the code index could not be told (no time in the
  receipt or git failed during the age check). No new index was asked for, and
  the call went through (with `target`).

`rule` in `read.refused` identifies the rule that refused the call.
`reason` in `read.passed` explains why the call went through or what the hook added.

In a Bash command of several parts joined by `&&`, `||` or `;` (SDK-2134), each part
logs its own `read.refused` or `read.passed`, with `chain`, the number of parts, in its
`detail`. A refused command logs one `read.refused` for each part it answered, though
the call was denied once. The lines of one call share the hook's `pid`: count denied
calls by `pid`, not by `read.refused` lines.

`read.failed`: the decision failed and the read went through, with `error`.

`enola.unavailable`: a hook asked the code index (`_enola.py`) and could not get an
answer, so its tool call went through unchanged. Its `detail`: `tool` (the enola tool,
or `refresh`) and `reason`: `available_false` (the server cannot serve this checkout,
with its own `server_reason`) or `http_error` (a server without these routes, or one
that is down, with `error`). After it, that checkout's server is not asked again for
five minutes. A late answer is `server.late`. Nothing is logged with Cognee Cloud, where
the code index is off as a state.

`enola.refresh_failed` records an error when the session-start hook tries to request
a new index for the checkout. The event includes `error` and the session goes on.

`edit.classified`: an edit of the turn was recorded with its verdict (`_edits.py`). Its
`detail`: `path` (relative to the checkout), `tool` (the edit tool, `Bash` for a file a
command changed, or `diff` when the
verdict was made at the end of the turn from the file's whole diff), `verdict`
(`trivial`, `nontrivial`, `unknown`), the number of `users` (other files that use what
changed) and of `symbols` changed, `prompt_id`, `agent_id`, `took_ms`; for a code file,
`lines`, how many lines the change added and removed, and `lines_from`, how they were
counted (SDK-2161): `edit`, `new_file` (a file the edit or the command created, whose lines
never make a change large), `command` (a command's own change), `last_commit` (a file a
command put back as the last commit has it: 0) or `not_counted` (a file a command changed
whose text from before it was not kept, or whose count ran out of its time); and for an
unknown verdict its `reason`: `index_behind` (the code index holds neither the file
before the edit nor after it), `enola_no_answer` (no answer in the time limit),
`enola_unavailable`, `enola_unparseable` (with `answer_start`: the first line of the
answer that could not be read, at most 80 characters, secrets masked; absent when enola
only cut its list of users), `not_indexed` (enola has no code of this
file: it does not read its language, or its index leaves the file out, as it does test
files. The index leaves a file out when a finished build that started after the file
last changed has no code of it, and no other build runs or is asked for. At the edit
that is told from when the file last changed before it, which the hook before the tool
or the command keeps; a command keeps it only for a file git already listed as changed.
Otherwise such a file is `index_behind` at the edit, and is logged again with
`not_indexed` and the tool `diff` once the Stop's wait finds such a build.
Counted per edit, its last reason is the one that holds),
`outside_symbols` (the change is outside every function and class),
`too_many_symbols` (the change touches more symbols than are asked about, 64, and none
of those asked about has a user in another file; the review of the whole change takes such an
edit), `no_diff` (the file's text was not kept: too large, not text, or a
sensitive path), `failed` (the verdict itself failed, with an `edit.failed` beside it),
`not_kept` (the hook before the edit kept nothing of the
file), and for a file a command changed `deleted` (removed), `restored` (put back as
the last commit has it) or `too_many_files` (the command changed more code files than
are asked about). A trivial verdict for a file that is not code has the
reason `not_code`, and for a code file the edit or the command created `new_file`: the
index holds no content of its path, so no file can use what it has, and enola is not
asked. A path that was removed and written again is `index_behind` instead, and so is a file a
command created while a code file of the last commit is gone: it may be that one, moved. The content of the edit is never logged. `edit.failed`: recording
an edit failed, with `step` and `error`; the edit itself is never affected.
`edit.index_waited`: a hook of an edit tool waited for a build of the code index that was
under way, because the index held other content of the file than the edit's (most often
the session's own edit to that file, a moment before). Its `detail`: `path`, `waited_ms`,
and `side`: `old` or `new` when the build brought the file before or after the edit, so
the edit was asked about, or empty when the wait ended first (1.5 s at most, within the
hook's limit) and the edit stays `index_behind`. After an empty one the builds of that
checkout are not waited for during 60 s.
`edit.refused`: an edit to code that other files use was stopped once, before it ran
(`_edit_stop.py`), with `path`, `tool`, the number of `users`, `prompt_id` and
`agent_id`. With it comes `hold.held` (key `edit:<file>`), and later `hold.released`
with the outcome `handed` (the edit subagent made the change) or `repeated` (Claude sent
the edit again and made it itself). `handover.returned`: the edit or the check subagent returned (`_edit_handover.py`), with
`agent` (`cognee-edit`, `cognee-check`), `agent_id`, `prompt_id`, whether its answer
ended with a conclusion `list`, `found_in` (where the answer was read: `handback`, the
call's `handbackReport`, when the subagent handed its answer back with Claude Code's
`SubagentHandback` tool; `content`, the call's text; or `transcript`, the hand-back in
the subagent's own transcript, read when neither held a list), the counts `problem`,
`passed` and `unchecked`, and what it cost: `tokens` and `duration_ms`, as Claude Code
reports them. `handover.rewritten`:
its `Agent` call was asked to run in the foreground; Claude Code 2.1.198 and later no
longer read that request. `handover.refused`: the check
subagent tried to write outside `.cognee/adhoc/`. `handover.check_asked`: Claude was asked
to start the check subagent for a change to code other files use that a command of the
main conversation made, right after the command (`after`: `command`), with `prompt_id`
and the number of `files`, of `symbols` that changed and of `users`, the files that use
them. Once per file per turn; the requests after an edit subagent's return and after a
repeated edit are not logged. `handover.failed`: a step failed, with
`step` and `error`; the call went through unchanged.

In the background (SDK-2158): `handover.launched`, the `Agent` call started the
subagent in the background and returned at once (`agent`, `agent_id`, `prompt_id`);
its `handover.returned` comes from its SubagentStop, with `background: true`, no cost
(Claude Code does not give it there), `found_in` `last_message` or `transcript`,
`prompt_id` the turn that started it and `returned_in` the prompt current when it stopped
(a subagent's hooks carry that prompt, not the one that started it: usually the one
that brings its report). `final` false: the subagent stopped without a conclusion list
and without handing its answer back; a hand-back ends it, with a list or without
(`found_in` `transcript`). In auto mode Claude Code then asks it to hand the answer
back, and it stops a second time, with its own `handover.returned`. When no second stop
comes, the answer it stopped with is told at the prompt that brings its report, after
its wait (2.5 s), or at the first Stop where it no longer works.
`handover.delivered`: what the return has to say was told (`hook`: `UserPromptSubmit`,
the prompt that brings the report, or `Stop`, which holds the turn once to ask for the
check), with the `prompt_id` of the turn that heard it. The check it asks for names
the edit subagent's edits, and what they did to the structure is told with it
(`structure.finding`), as in the foreground. The edits of the edit subagent started in
the background, and the files its commands change, are recorded under the turn that
started it (their `edit.classified` has its `prompt_id`), whatever prompt its hooks
carry: a prompt the user sent meanwhile, or one that brought a report or a task
notification and may never have a Stop. That turn stays deferred while the subagent
works, so the review that covers it reviews them.
`handover.revised`: Claude sent a message to an edit subagent started in the background
(a `SendMessage` to its id), which can change the item it was given: `agent_id`, the
number of `revisions` kept for it so far, and the `prompt_id` of the turn that sent it.
The text is never logged. The request for the check shows the item as first given and
then each message, in order.
`handover.waiting`: at Stop, the `agents` still at work in the background (`agent_ids`):
those the payload's `background_tasks` lists by agent id, for at most 30 min after
their launch (without that list, those launched less than 30 min ago that have not
returned and did not stop without a list). `listed`: the ids the payload lists at work,
sorted, at most 20 (absent without the list). The line says so, and the review waits
(`review.decided` `deferred`). `handover.gone`: at Stop, a subagent launched in the
background no longer works and its return was never seen (Claude Code stopped it, or
the hook that reads a return could not write it): the user sees "the edit subagent
didn't return", once. `agent`, `agent_id`, `prompt_id` the turn that started it,
`stopped_in` the turn whose Stop saw it, `listed` whether the payload had
`background_tasks`. A return that comes after all is still told.
A return is taken from the record to be told, and put back when telling it fails
(`handover.failed`, `step` `deliver`), for the next prompt or Stop.
`handover.delivery_failed`: one whose telling failed three times (`tries`) is not tried
again, and is lost.

`handover.turn_numbers`: at the end of a turn that had an edit stopped or a subagent of
a handed change, its numbers: edits `stopped` (each one, also two to one file), of which
`handed` to the edit subagent and `repeated` by Claude; `edit_runs` and `check_runs`; `checks_approved`,
`checks_with_problems` and `checks_without_result`; `agent_tokens` and `agent_ms`, the
sum of what those subagents cost. Not the main conversation's own tokens. Logged again
with other numbers when a turn ends more than once, or when a subagent it started
returns in the background (its Stop came before the subagent changed anything): the
last event of a `prompt_id` holds its totals. Such a return of the edit subagent also
ends as `handed` the stops of that turn for the files it changed, which its own edits
settle only under the prompt current when they run.

`structure.finding`: the code index compared the code before and after an edit and
found something new in its structure (`_edit_structure.py`), such as a dependency cycle:
`files` (how many edited files the new index holds) and `found` (how many findings were
new). They were given to Claude and shown to the user. A finding about a check script
under `.cognee/adhoc/`, or a dead-code candidate that is an Alembic migration's
`upgrade` or `downgrade`, is not counted and not given. `structure.failed`: a step
failed, with `step` and `error`; nothing was reported. For `step: "compare"` the
`error` says which: `no answer in time` (enola was late, paused or not available),
`enola's error: <its first line>`, or `answer not read: <the first line under the
title>`, the line masked and cut to 80 characters; each ends with `: not asked again`.
Two indexes that do not differ in structure are not a failure and log nothing.

`edit.stopped`: the verdicts made at the end of a turn did not reach every file, with
how many were `classified` and how many are `left` unknown: the code index did not
hold them as they are now, or the time was over.

`hold.held`: the plugin stopped Claude once in this turn (`_hold.py`), with `key` (what
was held: `review` is the end of the turn) and `prompt_id`. It happens at most once per
turn and key. `hold.released`: how that hold ended, with `key`, `prompt_id` and
`outcome`, the caller's word (for `review`: `reviewed`, `incomplete`, `no_review`).
`hold.failed`: the record could not be read or changed, with `error`; nothing was held.

## Review of the whole change

Written by `_review.py` (SDK-2028). Paths, counts and names only, except `review.problem`
and the `problems` of `review.reviewer_returned`, which hold a reviewer's own words with secrets masked. Every record has `prompt_id`, the turn.

`review.decided`: what the Stop hook decided for a turn that made edits. `decision`:
`hold` (with `why`: `shared` when an edit changed code another file uses, `large` when
an edit is `too_many_symbols` or a code file's edits add and remove more than 100 lines
counted together, without a file an edit or a Bash command of the turns created and
with only the change a command made itself, or both; `files`, the `reviewers` asked for, `security`, why the security
reviewer is among them, empty when it is not, `base`, where the commit the review
compares with came from: `start` for the one the prompt hook recorded for this prompt,
`head` for `HEAD` at Stop, `none` in a repository with no commit, `runs`, how many
check-script runs the review's inputs hold, `stale_runs`, how many of them ran against
code that has changed since, `checks`, how many returns of the edit and check subagents
the inputs hold, and `shared_checked`, whether the behaviour reviewer was left out
because the check subagent had tested all the shared code as it is now. Each `security`
reason is `path <file>`, or `word <name> in <file>` or `api <call> in <file>` for the
first changed line of code that names a permission or reaches a file, the network or a
deletion); `no_review` (every edit trivial, and none
large); `review_unknown` (no non-trivial or large edit, and some that could not be
checked); `not_held`
(a non-trivial edit or a large change in a turn a Stop hook had already continued,
`reason` `stop_hook_active`; or a turn whose prompt brought the report of a reviewer of an earlier
turn's review that still waits for its other reviewers (`review.report_turn`), `reason`
`review_running`: what Claude changes there handles the review's results and is
reviewed by nothing, as in a held turn after its hold); `deferred` (the turn's edits are reviewed with those of a later
turn: the edit or check subagent of a handed change still works in the background,
`waiting` names it, or an earlier turn's review waits for its reviewers, `reason`
`review_running`. The Stop that ends that review starts the review of the deferred
turns, with the result's line before its own); `already_held`;
`hold_failed` (the record of holds could not be changed, so the turn was not held).
With either, the turns deferred before stay deferred, for the next review;
`off` (no indexed checkout this server reads from disk). `review_unknown` and
`no_review` have `edits` and `late`: whether the index was behind and did not catch up
in the Stop's time. A `hold` that reviews deferred turns has `covered`, their
`prompt_id`s, oldest first, with the held turn's last unless it brought a reviewer's
report; the review's inputs then hold the commit the oldest one started from, and the
check-script runs of them all.

`review.index_waited`: before deciding, Stop waited for the code index to hold edits
that could not be classified because it was behind. `files`, `current` (whether it
caught up), `left_out` (how many of the files the index leaves out: those are not
waited for, and are classified `not_indexed`) and `waited_s` (at most `COGNEE_REVIEW_INDEX_WAIT`, 10 s, and within the
15 s the review has at one Stop).

`review.reviewer_started` and `review.reviewer_returned`: a reviewer's run, with
`reviewer` (`behaviour`, `cross-system` or `security`) and `agent_id`. `held` is false
for a reviewer started in a turn that was not held. A return has `list` (whether the
answer ended with a conclusion list that could be read), `found_in` (`last_message`,
SubagentStop's `last_assistant_message`, or `transcript`, the hand-back in the reviewer's
transcript: a reviewer that hands its answer back ends on that tool call, and its last
message is empty), the counts `problem`, `passed`
and `unchecked`, `problems` (the conclusions it proved wrong, in its own words with
secrets masked), `took_s` (from its start to its return) and `late` (it returned after its
turn had ended and proved a problem, which the next prompt hands to Claude:
`review.late_problems_given`, with `problems`, a count). A reviewer's return is kept
with the review that started it, found by its `agent_id`: in the background its
SubagentStop comes with the prompt current when it stops, named by `returned_in`
(usually the one that brings its report, but it can be a request of the user's).
`again`: the reviewer had stopped before. In auto mode Claude Code asks a reviewer that
ended without handing its answer back to hand it back, and it stops a second time. The
later return replaces the earlier one, unless it holds no list where the earlier one
did; its problems are logged (`review.problem`) and waited for once.

`review.waiting`: at Stop, reviewers of a held turn still work in the background, so
the review stays open: the first such Stop shows "review running in the background",
and the first Stop after they have returned ends the review, in whichever turn
(`stop_of`, when that is not the held one). `reviewers`, by name: those with a run the
payload's `background_tasks` lists by agent id that has not stopped with a conclusion
list. A run that stopped without one is at work while it is listed: in auto mode Claude
Code sends it back to hand its answer in, and it stops again. `listed`: the ids the
payload lists at work, sorted, at most 20. The review stays open at most 2 min past its
time limit. A Claude Code that does not send `background_tasks` ends the review at the
Stop after the hold, as before.

`review.report_turn`: a prompt names a reviewer of an open review by its agent id, as
Claude Code's message that brings a background subagent's report does
(`<agent-message from="…">`, or a task notification). Its turn is a report turn of
that review (`review_of`, the held turn's `prompt_id`): `review.decided` gives it
`not_held`, not `deferred`. Only such a prompt: a request of the user's during which a
reviewer stops is reviewed after the open review ends.

`review.problem`: one problem a reviewer proved with a test: `reviewer`, `conclusion`,
`command` and `output`, each cut at 600 characters.

`review.refused`: a reviewer's tool call was refused. `reason`: `deadline` (the review's
time, `COGNEE_REVIEW_LIMIT`, 300 s, was over), `write_path` (a Write outside
`.cognee/adhoc/`), or what a Bash command would change: `git <command>`, `sed in place`,
`perl in place`, `redirect` or `tee`; `tool` names the tool. `review.rewritten`: a call
was changed before it ran. `what`: `bash_time_left` (a reviewer's Bash call, and each
`cognee-adhoc` run in it, stops after the time that is left, in the foreground) or
`foreground` (a reviewer Claude started runs in the foreground).

`review.result`: the Stop after the hold. `outcome`: `reviewed` (every reviewer asked
for returned a readable list), `incomplete` (a reviewer was still running, was not
started, or returned no readable list), `no_review` (Claude started none), or
`interrupted` (written at the next prompt: the user interrupted the turn, so its last
Stop never came; never for a review waiting for reviewers in the background).
`reviewers_started`, `reviewers_returned`, `limit_hit`, and the counts `problem`,
`passed` and `unchecked`. `stop_of`: the turn whose Stop ended the review, when it is
not the held one.

`review.failed`, `review.hook_failed` and `review.stop_failed`: a step of the review
failed (`step` or `hook`, `error`); the turn, the tool call or the prompt went on as if
the review were off. `step` `inputs` or `record`: the review's inputs or the held turn
could not be written, so the hold was released; `start_commit`: the prompt's start
commit could not be read, and the review compared with `HEAD`.
