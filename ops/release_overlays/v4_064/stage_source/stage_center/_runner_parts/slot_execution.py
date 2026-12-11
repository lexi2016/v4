"""stage_center.runner: slot_execution (review candidate, not deployment)."""
from __future__ import annotations
from ._namespace import read_global as _v4_global


def _signature_supported_kwargs(_v4_scope, /, target, **optional_kwargs):
    parameters = _v4_global(_v4_scope, '_helper_signature')(target).parameters
    return {name: value for name, value in optional_kwargs.items() if name in parameters}


def _optional_temporal_observation_authorization(_v4_scope, /, source, plan, **kwargs):
    authorizer = _v4_scope.get('_authorize_hk_0930_tdx_temporal_false_observation')
    if authorizer is None:
        # Legacy runners have no after-fact authorization hook. Keep the
        # original source and grant no observation contract.
        return source, None
    return authorizer(source, plan, **kwargs)


def _rehydrate_native_a_0925_raw_source(_v4_scope, /, source, plan, config):
    """Restore selection-only native metadata from the exact committed source.

    The caller has already verified the original RawStore run/receipt and read
    its frozen19 fields. Its explicit native contract and SHA must match the
    independently verified native cache, and every raw value must round-trip.
    A missing/drifted source fails this A lane closed; it never becomes a print.
    """
    marker = "native_snapshot_contract=V4_A_OPENING_NATIVE_SNAPSHOT_V1"
    if marker not in source.source_evidence:
        return source
    try:
        from stage_center.live_collectors import collect_a_share_auction
        expected = {value for value in source.source_evidence if value.startswith("native_snapshot_sha256=")}
        if (plan.stage_id != "STAGE_0925" or len(expected) != 1
                or config.a_auction_root is None):
            raise ValueError("native raw source identity/root missing")
        native = collect_a_share_auction(
            plan, codes=plan.codes_for("A_SHARE"), python_path=config.python_path,
            shared_root=config.shared_data_root, auction_root=config.a_auction_root,
        )  # Verified cache-only reader; no late quote or transaction query.
        actual = {value for value in native.source_evidence if value.startswith("native_snapshot_sha256=")}
        if (marker not in native.source_evidence or actual != expected or not native.rows
                or any(row.get("native_quote_snapshot") is not True for row in native.rows)):
            raise ValueError("native raw source SHA/type cannot be restored")
        projection = _v4_global(_v4_scope, '_project_raw_rows')(
            native.rows, trade_date=plan.trade_date, stage_id=plan.stage_id, market="A_SHARE")
        normalize = lambda rows: tuple({key: "" if row.get(key) in (None, "") else row[key]
            for key in _v4_global(_v4_scope, 'RAW_FIELDS')} for row in rows)
        if normalize(projection) != normalize(source.rows):
            raise ValueError("native source differs from verified immutable raw projection")
        return _v4_global(_v4_scope, 'replace')(source, rows=native.rows,
            source_evidence=(*source.source_evidence, "native_raw_rehydration=VERIFIED_NATIVE_SNAPSHOT"))
    except Exception as error:
        return _v4_global(_v4_scope, 'replace')(source, status="CANNOT_CONFIRM", rows=(),
            cannot_confirm=(*source.cannot_confirm, f"NATIVE_RAW_REHYDRATION_ERROR:{type(error).__name__}:{error}"))


def _StageCenterRunner__run_one_body(_v4_scope, /, self, decision, *, historical_backfill, backfill_run_id, historical_markets):
    execution_scope = getattr(self, "_execution_scope", None)
    if historical_backfill and backfill_run_id is None:
        if execution_scope is not None:
            raise _v4_global(_v4_scope, 'RunnerError')("scoped recovery cannot run historical backfill")
        run_id = _v4_global(_v4_scope, 'uuid4')().hex
        return self._backfill_runner(run_id)._run_one(
            decision,
            historical_backfill=True,
            backfill_run_id=run_id,
            historical_markets=historical_markets,
        )
    trade_date, stage_id = decision.trade_date, decision.stage_id
    markets = _v4_global(_v4_scope, '_resolve_stage_market_scope')(
        stage_id,
        trade_date,
        historical_backfill=historical_backfill,
        historical_markets=historical_markets,
    )
    if execution_scope is not None:
        if (
            historical_backfill
            or execution_scope.prior.get("trade_date") != trade_date
            or execution_scope.prior.get("stage_id") != stage_id
            or not set(execution_scope.markets).issubset(markets)
        ):
            raise _v4_global(_v4_scope, 'RunnerError')("scoped recovery slot or market lane changed")
        markets = execution_scope.markets
    if not markets:
        raise _v4_global(_v4_scope, 'RunnerError')("no securities market is open for this stage date")
    _v4_global(_v4_scope, '_deadline').checkpoint("INPUT_VALIDATION_START", trade_date=trade_date, stage_id=stage_id)
    candidate_error = ""
    hk_binding: StageUniverseBinding | None = None
    hk_binding_error = ""
    try:
        candidate = _v4_global(_v4_scope, 'read_candidate_input')(self.config.candidate_acquisition_root, trade_date)
    except (_v4_global(_v4_scope, 'CandidateInputError'), _v4_global(_v4_scope, 'OSError'), _v4_global(_v4_scope, 'ValueError')) as error:
        # A and HK have separate fixed authorities; never fill either
        # lane from a full-market scan when the other lane is unavailable.
        candidate = None
        candidate_error = _v4_global(_v4_scope, 'str')(error)
        try:
            if "HK_CONNECT" not in markets or self.config.hk_d1_root is None:
                raise _v4_global(_v4_scope, 'RunnerError')("production HK D1 root is required")
            hk_binding = _v4_global(_v4_scope, '_build_hk_stage_binding')(
                self.config.hk_d1_root,
                trade_date,
                preselection_source_root=self.config.preselection_source_root,
            )
        except (_v4_global(_v4_scope, 'RunnerError'), _v4_global(_v4_scope, 'OSError'), _v4_global(_v4_scope, 'ValueError')) as hk_error:
            errors = {"A_SHARE": candidate_error, "HK_CONNECT": _v4_global(_v4_scope, 'str')(hk_error)}
            return self._write_receipt({
                "status": "CANNOT_CONFIRM", "due_status": decision.status,
                "trade_date": trade_date, "stage_id": stage_id,
                "error": candidate_error, "first_failed_layer": "EXACT_SELECTION_INPUT_BINDING",
                "markets": {market: {"status": "CANNOT_CONFIRM", "selected_rows": 0,
                            "cannot_confirm": [errors[market]], "write_performed": False}
                            for market in markets}, "write_performed": False,
            }, trade_date, stage_id)
        candidate = _v4_global(_v4_scope, '_candidate_from_hk_binding')(
            root=self.config.candidate_acquisition_root,
            trade_date=trade_date,
            binding=hk_binding,
        )
    a_candidate_missing = _v4_global(_v4_scope, 'bool')(candidate_error)
    if (
        not self.config.injected_test_mode
        and "HK_CONNECT" in markets
        and hk_binding is None
    ):
        try:
            if self.config.hk_d1_root is None:
                raise _v4_global(_v4_scope, 'RunnerError')("production HK D1 root is required")
            hk_binding = _v4_global(_v4_scope, '_build_hk_stage_binding')(
                self.config.hk_d1_root,
                trade_date,
                preselection_source_root=self.config.preselection_source_root,
            )
        except (_v4_global(_v4_scope, 'RunnerError'), _v4_global(_v4_scope, 'OSError'), _v4_global(_v4_scope, 'ValueError')) as error:
            # Keep the HK authority failure lane-local.  A valid A
            # candidate may still be planned and collected independently.
            hk_binding_error = _v4_global(_v4_scope, 'str')(error)
    universe_bindings: dict[str, StageUniverseBinding] = {}
    if a_candidate_missing:
        universe_bindings["A_SHARE"] = _v4_global(_v4_scope, 'StageUniverseBinding').unavailable(
            market="A_SHARE", trade_date=trade_date, reason=candidate_error
        )
    else:
        universe_bindings["A_SHARE"] = _v4_global(_v4_scope, 'StageUniverseBinding').ready(
            market="A_SHARE",
            trade_date=trade_date,
            role="A_SHARE_STAGE_ACQUISITION_UNIVERSE_V2",
            codes=_v4_global(_v4_scope, 'tuple')(candidate.codes),
            source_run_id=candidate.run_id,
            sha256=candidate.current_sha256,
            evidence=_v4_global(_v4_scope, 'tuple')(candidate.source_evidence),
        )
    if hk_binding is not None:
        universe_bindings["HK_CONNECT"] = hk_binding
    from stage_center.a_share_membership import resolve_membership
    a_membership = resolve_membership(candidate, trade_date)
    if "A_SHARE" in universe_bindings and not a_candidate_missing:
        universe_bindings["A_SHARE"] = a_membership.bind(universe_bindings["A_SHARE"])
    candidate_sha_by_market: dict[str, str | None] = {
        market: None for market in markets
    }
    candidate_run_id_by_market: dict[str, str | None] = {
        market: None for market in markets
    }
    if self.config.injected_test_mode:
        for market in markets:
            candidate_sha_by_market[market] = candidate.current_sha256
            candidate_run_id_by_market[market] = candidate.run_id
    else:
        if "A_SHARE" in markets and not a_candidate_missing:
            candidate_sha_by_market["A_SHARE"] = candidate.current_sha256
            candidate_run_id_by_market["A_SHARE"] = candidate.run_id
        if "HK_CONNECT" in markets and hk_binding is not None:
            candidate_sha_by_market["HK_CONNECT"] = hk_binding.sha256
            candidate_run_id_by_market["HK_CONNECT"] = hk_binding.source_run_id
    write_performed = False
    exact_input_errors: dict[str, str] = {}
    sources: dict[str, SourceResult] = {}
    try:
        if "HK_CONNECT" in markets:
            try:
                self._validate_hk_auction_root_binding(stage_id)
            except _v4_global(_v4_scope, 'RunnerError') as error:
                hk_binding_error = str(error)
        existing_state, existing = self._existing_slot(
            trade_date,
            stage_id,
            markets,
            candidate_sha_by_market,
        )
        write_performed = bool((existing or {}).get("commit_recovery_performed"))
        strict_a_auction = (stage_id == "STAGE_0925" and "A_SHARE" in markets
                            and not historical_backfill and not self.config.injected_test_mode)

        def a_auction_source_admitted(source_evidence, *, raw_rows=None):
            from infrastructure.a_auction_final import evidence_matches_admission
            return evidence_matches_admission(self.config.a_auction_root, candidate, source_evidence, raw_rows=raw_rows)

        if existing_state == "VERIFIED" and existing is not None:
            _v4_global(_v4_scope, '_deadline').checkpoint("INPUT_VALIDATION_END", trade_date=trade_date, stage_id=stage_id, reused_verified_slot=True)
            published = dict(existing["selections"])
            auction_blocked = strict_a_auction and not a_auction_source_admitted(
                (existing["raw_verified"].get("A_SHARE") or {}).get("source_evidence", ()))
            if auction_blocked:
                published["A_SHARE"] = {"status": "CANNOT_CONFIRM", "selection_status": "CANNOT_CONFIRM",
                                        "selected_rows": 0, "cannot_confirm": ["AUCTION_BLIND_FAIL_CLOSED"],
                                        "write_performed": False}
            # An immutable slot may be reused only with its same fixed
            # HK authority. A damaged/replaced D1 input must not be hidden
            # behind the A pointer's unchanged idempotency identity.
            if "HK_CONNECT" in markets and not self.config.injected_test_mode:
                try:
                    if self.config.hk_d1_root is None:
                        raise _v4_global(_v4_scope, 'RunnerError')("production HK D1 root is required")
                    current_hk = _v4_global(_v4_scope, '_build_hk_stage_binding')(
                        self.config.hk_d1_root,
                        trade_date,
                        preselection_source_root=self.config.preselection_source_root,
                    )
                    raw_hk = existing["raw_verified"].get("HK_CONNECT") or {}
                    if not _v4_global(_v4_scope, '_evidence_has')(raw_hk.get("source_evidence", ()), "hk_d1_sha256", current_hk.sha256):
                        raise _v4_global(_v4_scope, 'RunnerError')("HK D1 source SHA differs from verified slot")
                except (_v4_global(_v4_scope, 'RunnerError'), _v4_global(_v4_scope, 'OSError'), _v4_global(_v4_scope, 'ValueError')) as error:
                    published["HK_CONNECT"] = {"status": "CANNOT_CONFIRM", "selection_status": "CANNOT_CONFIRM",
                        "selected_rows": 0, "cannot_confirm": [_v4_global(_v4_scope, 'str')(error)], "write_performed": False}
                    failed = {"status": "PARTIAL_WITH_ROWS" if "A_SHARE" in published and not auction_blocked else "CANNOT_CONFIRM",
                        "trade_date": trade_date, "stage_id": stage_id, "due_status": decision.status,
                        "candidate_current_sha256": candidate.current_sha256, "markets": published,
                        "error": _v4_global(_v4_scope, 'str')(error), "first_failed_layer": "EXACT_SELECTION_INPUT_BINDING",
                        "write_performed": False}
                    return failed if auction_blocked else self._write_receipt(failed, trade_date, stage_id)
            if auction_blocked:
                return {
                    "status": "PARTIAL_WITH_ROWS" if published.get("HK_CONNECT", {}).get("selected_rows", 0) else "CANNOT_CONFIRM",
                    "trade_date": trade_date, "stage_id": stage_id, "due_status": decision.status,
                    "candidate_current_sha256": candidate.current_sha256, "markets": published,
                    "first_failed_layer": "A_AUCTION_FINAL_ADMISSION", "write_performed": False,
                }
            return self._write_receipt({"status": "NOOP_ALREADY_VERIFIED", "due_status": decision.status, "trade_date": trade_date, "stage_id": stage_id, "candidate_current_sha256": candidate.current_sha256, "candidate_run_id": candidate.run_id, "bundle_id": (existing["raw"].get("receipt") or {}).get("bundle_id"), "markets": {market: envelope for market, envelope in existing["selections"].items()}, "write_performed": write_performed, "commit_recovery_performed": write_performed, "recovered_publications": (existing or {}).get("recovered_publications", [])}, trade_date, stage_id)
        existing_raw_verified: dict[str, Mapping[str, Any]] = _v4_global(_v4_scope, 'dict')((existing or {}).get("raw_verified") or {})
        existing_selections: dict[str, Mapping[str, Any]] = _v4_global(_v4_scope, 'dict')((existing or {}).get("selections") or {})
        if strict_a_auction and "A_SHARE" in existing_selections and not a_auction_source_admitted(
                (existing_raw_verified.get("A_SHARE") or {}).get("source_evidence", ())):
            existing_selections["A_SHARE"] = {"status": "CANNOT_CONFIRM", "selection_status": "CANNOT_CONFIRM",
                                              "selected_rows": 0, "cannot_confirm": ["AUCTION_BLIND_FAIL_CLOSED"],
                                              "write_performed": False}
        exact_evidence_by_market: dict[str, tuple[str, ...]] = {}
        exact_input_errors: dict[str, str] = dict((existing or {}).get("pending_errors") or {})
        if a_candidate_missing and "A_SHARE" in markets:
            exact_input_errors["A_SHARE"] = candidate_error
            exact_evidence_by_market["A_SHARE"] = (
                f"a_share_universe_binding_error={candidate_error}",
            )
        if hk_binding_error and "HK_CONNECT" in markets:
            exact_input_errors["HK_CONNECT"] = hk_binding_error
            exact_evidence_by_market["HK_CONNECT"] = (
                f"hk_d1_universe_binding_error={hk_binding_error}",
            )
        for market in markets:
            if market == "A_SHARE" and market in exact_input_errors:
                continue
            try:
                exact_evidence_by_market[market] = _v4_global(_v4_scope, '_validate_exact_selection_inputs')(
                    self.config,
                    trade_date,
                    stage_id,
                    market=market,
                    hk_binding=universe_bindings.get(market),
                )
            except (_v4_global(_v4_scope, 'RunnerError'), _v4_global(_v4_scope, 'OSError'), _v4_global(_v4_scope, 'ValueError')) as error:
                # Exact-input failures are lane-local. Preserve the
                # reason for that market while allowing the other lane to
                # continue through collection and publication.
                exact_evidence_by_market[market] = ()
                exact_input_errors[market] = _v4_global(_v4_scope, 'str')(error)
        exact_evidence = _v4_global(_v4_scope, 'tuple')(
            item
            for market in markets
            for item in exact_evidence_by_market.get(market, ())
        )
        exact_evidence = _v4_global(_v4_scope, 'tuple')(
            _v4_global(_v4_scope, 'dict').fromkeys(
                (
                    *exact_evidence,
                    *(f"{market.lower()}_exact_input_error={error}" for market, error in exact_input_errors.items()),
                )
            )
        )
        _v4_global(_v4_scope, '_deadline').checkpoint("INPUT_VALIDATION_END", trade_date=trade_date, stage_id=stage_id, failed_markets=tuple(exact_input_errors))
        if decision.status not in {"DUE", "LATE_CATCHUP_REPLAY", "HISTORICAL_BACKFILL"}:
            return self._write_receipt({"status": decision.status, "due_status": decision.status, "trade_date": trade_date, "stage_id": stage_id, "candidate_current_sha256": candidate.current_sha256, "write_performed": False}, trade_date, stage_id)
        if self.config.injected_test_mode:
            collectors = self.collectors
        else:
            if self.config.shared_data_root is None or self.config.python_path is None:
                raise _v4_global(_v4_scope, 'RunnerError')("production shared_data_root and python_path are required")
            from stage_center.live_collectors import production_collectors
            production_snapshot_root_kwargs = _signature_supported_kwargs(
                _v4_scope, production_collectors, snapshot_root=self.config.raw_root
            )
            if self.collectors:
                collectors = self.collectors
            elif stage_id == "STAGE_1545_1555":
                from stage_center.hk_stage8 import production_natural_collectors, should_use_natural_route

                if should_use_natural_route(
                    trade_date,
                    historical_backfill=historical_backfill,
                ):
                    collectors = production_natural_collectors(
                        snapshot_root=self.config.raw_root,
                    )
                else:
                    collectors = production_collectors(
                        plan=_v4_global(_v4_scope, 'build_plan')(
                            self.config.candidate_acquisition_root,
                            trade_date,
                            stage_id,
                            candidate=candidate,
                            universe_bindings=universe_bindings,
                            historical_backfill=historical_backfill,
                        ),
                        python_path=self.config.python_path,
                        shared_root=self.config.shared_data_root,
                        **production_snapshot_root_kwargs,
                        a_auction_root=self.config.a_auction_root,
                        hk_auction_root=self.config.hk_auction_root,
                        hk_stage_replay_root=self.config.hk_stage_replay_root,
                    )
            else:
                collectors = production_collectors(
                    plan=_v4_global(_v4_scope, 'build_plan')(
                        self.config.candidate_acquisition_root,
                        trade_date,
                        stage_id,
                        candidate=candidate,
                        universe_bindings=universe_bindings,
                        historical_backfill=historical_backfill,
                    ),
                    python_path=self.config.python_path,
                    shared_root=self.config.shared_data_root,
                    **production_snapshot_root_kwargs,
                    a_auction_root=self.config.a_auction_root,
                    hk_auction_root=self.config.hk_auction_root,
                    hk_stage_replay_root=self.config.hk_stage_replay_root,
                )
        missing_raw_markets = _v4_global(_v4_scope, 'tuple')(market for market in markets if market not in existing_raw_verified)
        builders = self.config.selection_builders
        if builders is None and not self.config.injected_test_mode:
            from stage_center.live_collectors import production_selection_builders
            builders = production_selection_builders(stage_id)
        if builders is None:
            raise _v4_global(_v4_scope, 'RunnerError')("production selection builders are not installed")
        missing_builders = _v4_global(_v4_scope, 'tuple')(market for market in markets if market not in builders)
        # The stage calendar decides which lanes can run today. Keep the
        # required-market check strict, then discard builders for closed
        # markets so an HK-only observation does not fail on A's builder.
        builders = {market: builders[market] for market in markets if market in builders}
        selection_membership: dict[str, set[str] | None] = {market: None for market in markets}
        if not self.config.injected_test_mode:
            if "HK_CONNECT" in markets and "HK_CONNECT" not in exact_input_errors:
                try:
                    hk_d1_binding = universe_bindings.get("HK_CONNECT")
                    if hk_d1_binding is None:
                        raise _v4_global(_v4_scope, 'RunnerError')("HK D1 binding is unavailable after exact-input validation")
                    _v4_global(_v4_scope, '_validated_hk_binding_evidence')(hk_d1_binding, trade_date)
                    hk_d1_codes = _v4_global(_v4_scope, 'set')(hk_d1_binding.codes)
                    # Acquisition and selection share the same exact D-1
                    # Top100 binding already validated above. This binding is required for every HK stage,
                    # not just Stage8; no full-market collection is invoked.
                    selection_membership["HK_CONNECT"] = hk_d1_codes
                    # Minute stages use the frozen D-1 Top100.  The 09:25
                    # stage additionally binds the exact 09:20 second-filter
                    # universe; no current/previous-stage rows can fill it.
                    if stage_id == "STAGE_0925":
                        assert self.config.hk_second_filter_root is not None
                        second_codes, _second_sha = _v4_global(_v4_scope, '_hk_second_filter_codes')(self.config.hk_second_filter_root, trade_date)
                        selection_membership["HK_CONNECT"] = hk_d1_codes & second_codes
                except (_v4_global(_v4_scope, 'RunnerError'), _v4_global(_v4_scope, 'OSError'), _v4_global(_v4_scope, 'ValueError')) as error:
                    exact_input_errors["HK_CONNECT"] = _v4_global(_v4_scope, 'str')(error)
        plan = _v4_global(_v4_scope, 'build_plan')(
            self.config.candidate_acquisition_root,
            trade_date,
            stage_id,
            candidate=candidate,
            universe_bindings=universe_bindings,
            historical_backfill=historical_backfill,
            same_day_late_observation_recovery=bool(getattr(decision, "same_day_late_observation_recovery", False)),
        )
        sources: dict[str, SourceResult] = {}
        selection_sources: dict[str, SourceResult] = {}
        temporal_false_observation_contracts: dict[str, str] = {}
        collect_markets = [
            market for market in markets
            if market not in exact_input_errors and market not in existing_raw_verified
        ]
        collected_results: dict[str, SourceResult] = {}
        collected_errors: dict[str, Exception] = {}
        if collect_markets:
            for market in collect_markets:
                _v4_global(_v4_scope, '_deadline').checkpoint("COLLECTOR_START", market=market, stage_id=stage_id, trade_date=trade_date)
            from concurrent.futures import ThreadPoolExecutor
            from stage_center.collector_capture import retained_collector_call

            def _run_collector(target_market: str) -> SourceResult:
                return retained_collector_call(collectors[target_market], plan, target_market, self.config.raw_root)

            if len(collect_markets) == 1:
                m0 = collect_markets[0]
                try:
                    collected_results[m0] = _run_collector(m0)
                except Exception as exc:
                    collected_errors[m0] = exc
            else:
                with ThreadPoolExecutor(max_workers=len(collect_markets), thread_name_prefix="stage-collect") as pool:
                    futures = {market: pool.submit(_run_collector, market) for market in collect_markets}
                    for market in collect_markets:
                        try:
                            collected_results[market] = futures[market].result()
                        except Exception as exc:
                            collected_errors[market] = exc

        for market in markets:
            try:
                if market in exact_input_errors:
                    error = exact_input_errors[market]
                    result = _v4_global(_v4_scope, 'SourceResult')(
                        market,
                        "CANNOT_CONFIRM",
                        cannot_confirm=(error,),
                        requested_rows=_v4_global(_v4_scope, 'len')(plan.codes_for(market)) or None,
                        source_evidence=(f"exact_input_error={error}",),
                    )
                elif market in existing_raw_verified:
                    result = _v4_global(_v4_scope, '_read_verified_raw_source')(self.config.raw_root, existing_raw_verified[market])
                    if stage_id == "STAGE_0925" and market == "A_SHARE":
                        if strict_a_auction and not a_auction_source_admitted(result.source_evidence, raw_rows=result.rows):
                            result = _v4_global(_v4_scope, 'replace')(
                                result, status="CANNOT_CONFIRM", rows=(),
                                cannot_confirm=(*result.cannot_confirm, "AUCTION_BLIND_FAIL_CLOSED"))
                        elif not strict_a_auction:
                            result = _rehydrate_native_a_0925_raw_source(_v4_scope, result, plan, self.config)
                else:
                    try:
                        if market in collected_errors:
                            raise collected_errors[market]
                        result = collected_results[market]
                        _v4_global(_v4_scope, '_deadline').checkpoint("COLLECTOR_END", market=market, stage_id=stage_id, trade_date=trade_date,
                                             source_observation=_v4_global(_v4_scope, '_deadline').source_observation(result))
                        if not _v4_global(_v4_scope, 'isinstance')(result, _v4_global(_v4_scope, 'SourceResult')):
                            raise _v4_global(_v4_scope, 'RunnerError')(f"collector {market} did not return SourceResult")
                    except _v4_global(_v4_scope, '_deadline').DeadlineExceeded:
                        raise
                    except _v4_global(_v4_scope, 'Exception') as error:
                        result = _v4_global(_v4_scope, 'SourceResult')(market, "CANNOT_CONFIRM", cannot_confirm=(f"COLLECTOR_ERROR:{_v4_global(_v4_scope, 'type')(error).__name__}",), requested_rows=_v4_global(_v4_scope, 'len')(plan.codes_for(market)) or None, source_evidence=(f"collector_error={_v4_global(_v4_scope, 'type')(error).__name__}",))
                if market == "A_SHARE":
                    if strict_a_auction and result.rows and not a_auction_source_admitted(result.source_evidence):
                        result = _v4_global(_v4_scope, 'replace')(
                            result, status="CANNOT_CONFIRM", rows=(),
                            cannot_confirm=(*result.cannot_confirm, "AUCTION_BLIND_FAIL_CLOSED"))
                    result = a_membership.source(result)
                if result.rows and result.requested_rows is not None and _v4_global(_v4_scope, 'len')(result.rows) < result.requested_rows and result.status == "READY":
                    result = _v4_global(_v4_scope, 'replace')(result, status="PARTIAL_WITH_ROWS")
                elif result.rows and result.missing_symbols and result.status == "READY":
                    result = _v4_global(_v4_scope, 'replace')(result, status="PARTIAL_WITH_ROWS")
                observation_contract: str | None = None
                try:
                    result, observation_contract = _optional_temporal_observation_authorization(
                        _v4_scope,
                        result,
                        plan,
                        binding=universe_bindings.get("HK_CONNECT") if market == "HK_CONNECT" else None,
                        market=market,
                        historical_backfill=historical_backfill,
                    )
                    if observation_contract is not None:
                        temporal_false_observation_contracts[market] = observation_contract
                    if (
                        market == "HK_CONNECT"
                        and result.source_id == "futu_rt_data_afterfact"
                        and "futu_observation_contract=HK_FUTU_RTDATA_AFTERFACT_RESEARCH_20261012_R1"
                        in result.source_evidence
                    ):
                        from stage_center.raw_store import HK_FUTU_RTDATA_OBSERVATION_CONTRACT

                        temporal_false_observation_contracts[market] = (
                            HK_FUTU_RTDATA_OBSERVATION_CONTRACT
                        )
                except _v4_global(_v4_scope, 'RunnerError') as error:
                    exact_input_errors[market] = _v4_global(_v4_scope, 'str')(error)
                    result = _v4_global(_v4_scope, 'replace')(
                        result,
                        status="CANNOT_CONFIRM",
                        rows=(),
                        cannot_confirm=_v4_global(_v4_scope, 'tuple')(
                            _v4_global(_v4_scope, 'dict').fromkeys(
                                (*result.cannot_confirm, _v4_global(_v4_scope, 'str')(error))
                            )
                        ),
                        source_evidence=(*result.source_evidence, f"exact_input_error={error}"),
                    )
                # Stage8 selection recovery must re-read the exact replay
                # provider, never rebuild LIVE lanes from a current Futu
                # snapshot.  Raw publication intentionally excludes lane
                # metadata, so a missing selection cannot be reconstructed
                # from the raw CSV alone.
                if (
                    market == "HK_CONNECT"
                    and stage_id == "STAGE_1545_1555"
                    and market in existing_raw_verified
                    and market not in existing_selections
                    and market not in exact_input_errors
                    and not self.config.injected_test_mode
                ):
                    if self.config.hk_stage_replay_root is None:
                        raise _v4_global(_v4_scope, 'RunnerError')("HK Stage8 selection recovery requires explicit replay root")
                    _v4_global(_v4_scope, '_deadline').checkpoint("COLLECTOR_START", market=market, stage_id=stage_id, trade_date=trade_date)
                    result = collectors[market](plan, market)
                    _v4_global(_v4_scope, '_deadline').checkpoint("COLLECTOR_END", market=market, stage_id=stage_id, trade_date=trade_date,
                                         source_observation=_v4_global(_v4_scope, '_deadline').source_observation(result))
                # Selection-only recovery must re-run the same read-only V3
                # active trigger when raw is already complete.  Raw bars are
                # never recollected or rewritten, and the active probe's
                # canonical SHA must match the evidence bound to that raw run.
                if (
                    market == "HK_CONNECT"
                    and stage_id != "STAGE_1545_1555"
                    and stage_id != "STAGE_0925"
                    and market in existing_raw_verified
                    and market not in existing_selections
                    and market not in exact_input_errors
                    and not self.config.injected_test_mode
                ):
                    previous_sha = _v4_global(_v4_scope, '_evidence_value')(result.source_evidence, "active_snapshot_sha256")
                    previous_codes_sha = _v4_global(_v4_scope, '_evidence_value')(result.source_evidence, "active_snapshot_codes_sha256")
                    previous_pool_sha = _v4_global(_v4_scope, '_evidence_value')(result.source_evidence, "active_snapshot_pool_artifact_sha256")
                    hk_binding = universe_bindings.get("HK_CONNECT")
                    expected_pool_sha = getattr(hk_binding, "sha256", None)
                    expected_cutoff = _v4_global(_v4_scope, 'next')(
                        stage.cutoff for stage in _v4_global(_v4_scope, 'EIGHT_STAGES') if stage.stage_id == stage_id
                    )
                    previous_status = _v4_global(_v4_scope, '_evidence_value')(
                        result.source_evidence, "active_snapshot_status"
                    )
                    previous_trade_date = _v4_global(_v4_scope, '_evidence_value')(
                        result.source_evidence, "active_snapshot_trade_date"
                    )
                    previous_cutoff = _v4_global(_v4_scope, '_evidence_value')(
                        result.source_evidence, "active_snapshot_cutoff"
                    )
                    previous_temporal = _v4_global(_v4_scope, '_evidence_value')(
                        result.source_evidence, "active_snapshot_temporal_cutoff_safe"
                    )
                    reuse_degraded_observation = (
                        result.status == "PARTIAL_WITH_ROWS"
                        and _v4_global(_v4_scope, 'bool')(result.rows)
                        and previous_temporal == "false"
                        and _v4_global(_v4_scope, '_evidence_value')(
                            result.source_evidence,
                            "active_snapshot_degraded_to_pytdx_observation",
                        )
                        == "true"
                    )
                    recovery_error: str | None = None
                    if not _v4_global(_v4_scope, 'all')(
                        (
                            previous_sha,
                            previous_codes_sha,
                            previous_pool_sha,
                            expected_pool_sha,
                            previous_status,
                            previous_trade_date,
                            previous_cutoff,
                        )
                    ):
                        recovery_error = "HK_ACTIVE_SNAPSHOT_EVIDENCE_MISSING"
                    elif not _v4_global(_v4_scope, 're').fullmatch(r"[0-9a-f]{64}", previous_sha) or not _v4_global(_v4_scope, 're').fullmatch(
                        r"[0-9a-f]{64}", previous_codes_sha
                    ) or not _v4_global(_v4_scope, 're').fullmatch(r"[0-9a-f]{64}", previous_pool_sha) or not _v4_global(_v4_scope, 're').fullmatch(r"[0-9a-f]{64}", expected_pool_sha):
                        recovery_error = "HK_ACTIVE_SNAPSHOT_EVIDENCE_INVALID"
                    elif previous_pool_sha != expected_pool_sha:
                        recovery_error = "HK_ACTIVE_SNAPSHOT_POOL_ARTIFACT_SHA_MISMATCH"
                    elif (
                        previous_status != "FUTU_HKCONNECT_FULL_SCAN"
                        or previous_trade_date != trade_date
                        or previous_cutoff != expected_cutoff
                    ):
                        recovery_error = "HK_ACTIVE_SNAPSHOT_EVIDENCE_INVALID"
                    elif reuse_degraded_observation:
                        # The raw run is already exact-date/exact-stage and
                        # carries the historical PyTDX observation marker.  In
                        # this narrow mode the old runner deliberately reused
                        # those immutable rows instead of asking for a new
                        # current snapshot.  The builder will keep this lane
                        # PARTIAL/WATCH_ONLY and retain the evidence markers.
                        exact_evidence_by_market[market] = _v4_global(_v4_scope, 'tuple')(
                            _v4_global(_v4_scope, 'dict').fromkeys(
                                (
                                    *exact_evidence_by_market.get(market, ()),
                                    "hk_active_selection_recovery=DEGRADED_OBSERVATION_REUSE",
                                )
                            )
                        )
                    elif previous_temporal != "true":
                        # An unsafe or unproven historical cutoff cannot be
                        # repaired by reading a new active snapshot. Keep the
                        # HK lane unconfirmed instead of relabelling current
                        # observations as the completed historical stage.
                        recovery_error = "HK_ACTIVE_SNAPSHOT_TEMPORAL_CUTOFF_UNSAFE"
                    else:
                        try:
                            if not plan.codes_for("HK_CONNECT") or self.config.shared_data_root is None or self.config.python_path is None:
                                raise _v4_global(_v4_scope, 'RunnerError')("HK active-lane recovery requires explicit fixed D1 bridge roots")
                            from stage_center.live_collectors import refresh_hk_active_lanes
                            recovery_optional_kwargs = _signature_supported_kwargs(
                                _v4_scope,
                                refresh_hk_active_lanes,
                                snapshot_root=self.config.raw_root,
                                pool_artifact_sha256=expected_pool_sha,
                            )
                            refreshed = refresh_hk_active_lanes(
                                result,
                                codes=plan.codes_for("HK_CONNECT"),
                                python_path=self.config.python_path,
                                shared_root=self.config.shared_data_root,
                                **recovery_optional_kwargs,
                                trade_date=trade_date,
                                stage_id=stage_id,
                                cutoff_at=expected_cutoff,
                            )
                            current_sha = _v4_global(_v4_scope, '_evidence_value')(refreshed.source_evidence, "active_snapshot_sha256")
                            current_codes_sha = _v4_global(_v4_scope, '_evidence_value')(refreshed.source_evidence, "active_snapshot_codes_sha256")
                            current_pool_sha = _v4_global(_v4_scope, '_evidence_value')(refreshed.source_evidence, "active_snapshot_pool_artifact_sha256")
                            if not previous_sha or previous_sha != current_sha or not previous_codes_sha or previous_codes_sha != current_codes_sha or not previous_pool_sha or previous_pool_sha != current_pool_sha or current_pool_sha != expected_pool_sha:
                                recovery_error = "HK_ACTIVE_SNAPSHOT_EVIDENCE_CHANGED"
                            elif "HK_ACTIVE_SNAPSHOT_TEMPORAL_CUTOFF_UNSAFE" in refreshed.cannot_confirm:
                                recovery_error = "HK_ACTIVE_SNAPSHOT_TEMPORAL_CUTOFF_UNSAFE"
                            elif "HK_ACTIVE_GAINER_SNAPSHOT_UNAVAILABLE" in refreshed.cannot_confirm:
                                recovery_error = "HK_ACTIVE_SNAPSHOT_UNAVAILABLE"
                            else:
                                result = refreshed
                        except _v4_global(_v4_scope, 'Exception') as error:
                            recovery_error = f"HK_ACTIVE_SELECTION_RECOVERY_FAILED:{_v4_global(_v4_scope, 'type')(error).__name__}"
                    if recovery_error:
                        exact_input_errors[market] = recovery_error
                        exact_evidence_by_market[market] = _v4_global(_v4_scope, 'tuple')(
                            _v4_global(_v4_scope, 'dict').fromkeys(
                                (
                                    *exact_evidence_by_market.get(market, ()),
                                    f"hk_active_selection_recovery_error={recovery_error}",
                                )
                            )
                        )
                if observation_contract is not None:
                    # RawStore binds PARTIAL_WITH_ROWS status reasons into the
                    # raw manifest's source_evidence. Mirror that immutable
                    # evidence on the selection input so its exact raw/source
                    # parity check remains true after the readback boundary.
                    result = _v4_global(_v4_scope, 'replace')(
                        result,
                        source_evidence=_v4_global(_v4_scope, 'tuple')(
                            _v4_global(_v4_scope, 'dict').fromkeys(
                                (*result.source_evidence, *result.cannot_confirm)
                            )
                        ),
                    )
                sources[market] = _v4_global(_v4_scope, '_with_candidate_evidence')(
                    result,
                    candidate,
                    (
                        *exact_evidence_by_market.get(market, ()),
                        *((f"exact_input_error={exact_input_errors[market]}",) if market in exact_input_errors else ()),
                        f"due_status={decision.status}",
                    ),
                    candidate_sha=candidate_sha_by_market.get(market),
                    candidate_run_id=candidate_run_id_by_market.get(market),
                )
                if market == "A_SHARE" and not self.config.injected_test_mode and market not in exact_input_errors:
                    selected_source = sources[market]
                    if self.config.v3_formal_root is not None:
                        try:
                            selected_source = _v4_global(_v4_scope, '_attach_a_authority')(selected_source, formal_root=self.config.v3_formal_root, trade_date=trade_date)
                        except (_v4_global(_v4_scope, 'RunnerError'), _v4_global(_v4_scope, 'OSError'), _v4_global(_v4_scope, 'ValueError')) as error:
                            selected_source = _v4_global(_v4_scope, 'replace')(selected_source, source_evidence=(*selected_source.source_evidence, f"a_formal_overlay_unavailable={error}"))
                    if self.config.a_research_panel_receipt_root is not None:
                        try:
                            selected_source = _v4_global(_v4_scope, '_attach_a_name_authority')(
                                selected_source, candidate_root=self.config.candidate_acquisition_root,
                                research_panel_receipt_root=self.config.a_research_panel_receipt_root, trade_date=trade_date)
                        except (_v4_global(_v4_scope, 'RunnerError'), _v4_global(_v4_scope, 'OSError'), _v4_global(_v4_scope, 'ValueError')) as error:
                            selected_source = _v4_global(_v4_scope, 'replace')(selected_source, source_evidence=(*selected_source.source_evidence, f"a_name_overlay_unavailable={error}"))
                    selection_sources[market] = selected_source
                if (
                    market == "HK_CONNECT"
                    and not self.config.injected_test_mode
                    and self.config.hk_d1_root is not None
                    and market not in exact_input_errors
                ):
                    try:
                        selection_sources[market] = _v4_global(_v4_scope, '_attach_hk_authority')(
                            sources[market],
                            d1_root=self.config.hk_d1_root,
                            second_root=(
                                self.config.hk_second_filter_root
                                if stage_id == "STAGE_0925" or stage_id in _v4_global(_v4_scope, 'HK_CONTINUATION_STAGES')
                                else None
                            ),
                            trade_date=trade_date,
                            stage_id=stage_id,
                            preselection_source_root=self.config.preselection_source_root,
                            hk_binding=universe_bindings.get("HK_CONNECT"),
                        )
                    except _v4_global(_v4_scope, 'RunnerError') as error:
                        exact_input_errors[market] = _v4_global(_v4_scope, 'str')(error)
                if market in exact_input_errors and market not in selection_sources:
                    sources[market] = _v4_global(_v4_scope, 'replace')(
                        sources[market],
                        status="CANNOT_CONFIRM",
                        rows=(),
                        cannot_confirm=_v4_global(_v4_scope, 'tuple')(_v4_global(_v4_scope, 'dict').fromkeys((*sources[market].cannot_confirm, exact_input_errors[market]))),
                    )
                selection_sources[market] = _v4_global(_v4_scope, '_selection_source')(
                    selection_sources.get(market, sources[market]),
                    market=market,
                    membership=selection_membership.get(market),
                )
            except _v4_global(_v4_scope, '_deadline').DeadlineExceeded:
                raise
            except Exception as error:
                reason = f"MARKET_PREPARATION_ERROR:{type(error).__name__}:{error}"
                exact_input_errors[market] = reason
                failed_source = _v4_global(_v4_scope, 'SourceResult')(
                    market, "CANNOT_CONFIRM", cannot_confirm=(reason,),
                    requested_rows=_v4_global(_v4_scope, 'len')(plan.codes_for(market)) or None,
                    source_evidence=(f"market_preparation_error={reason}",),
                )
                sources[market] = failed_source
                selection_sources[market] = failed_source
        # Re-read the explicit pointer before any publication: a changed
        # candidate cannot produce a selection artifact for the old input.
        if not a_candidate_missing and "A_SHARE" in markets:
            try:
                _v4_global(_v4_scope, 'read_candidate_input')(
                    self.config.candidate_acquisition_root,
                    trade_date,
                    expected_current_sha256=candidate.current_sha256,
                )
            except (_v4_global(_v4_scope, 'CandidateInputError'), _v4_global(_v4_scope, 'OSError'), _v4_global(_v4_scope, 'ValueError')) as error:
                exact_input_errors["A_SHARE"] = str(error)
                sources["A_SHARE"] = _v4_global(_v4_scope, 'replace')(
                    sources["A_SHARE"], status="CANNOT_CONFIRM", rows=(),
                    cannot_confirm=(*sources["A_SHARE"].cannot_confirm, str(error)),
                )
                selection_sources["A_SHARE"] = sources["A_SHARE"]
        if (
            not self.config.injected_test_mode
            and "HK_CONNECT" in universe_bindings
            and "HK_CONNECT" not in exact_input_errors
        ):
            binding = universe_bindings["HK_CONNECT"]
            if binding.status == "READY" and self.config.hk_d1_root is not None:
                try:
                    fresh = _v4_global(_v4_scope, '_build_hk_stage_binding')(
                        self.config.hk_d1_root,
                        trade_date,
                        preselection_source_root=self.config.preselection_source_root,
                    )
                    if fresh.sha256 != binding.sha256 or fresh.codes != binding.codes:
                        raise _v4_global(_v4_scope, 'RunnerError')("HK D1 source SHA changed before publication")
                except (_v4_global(_v4_scope, 'RunnerError'), _v4_global(_v4_scope, 'OSError'), _v4_global(_v4_scope, 'ValueError')) as error:
                    # Reject this lane's old acquisition, not a valid A
                    # aggregate. No HK raw/selection/latest is published.
                    exact_input_errors["HK_CONNECT"] = _v4_global(_v4_scope, 'str')(error)
                    sources["HK_CONNECT"] = _v4_global(_v4_scope, 'replace')(
                        sources["HK_CONNECT"], status="CANNOT_CONFIRM", rows=(),
                        cannot_confirm=_v4_global(_v4_scope, 'tuple')(_v4_global(_v4_scope, 'dict').fromkeys((*sources["HK_CONNECT"].cannot_confirm, _v4_global(_v4_scope, 'str')(error)))),
                    )
                    selection_sources["HK_CONNECT"] = sources["HK_CONNECT"]
        raw_store = _v4_global(_v4_scope, 'RawStore')(self.config.raw_root)
        raw_markets: dict[str, dict[str, Any]] = {}
        stage_spec = _v4_global(_v4_scope, 'next')(stage for stage in _v4_global(_v4_scope, 'EIGHT_STAGES') if stage.stage_id == stage_id)
        # Validate every market's raw projection before touching the
        # store.  A sequential publish must not leave A_SHARE latest
        # behind when HK_CONNECT later violates the 19-field contract.
        projected_rows: dict[str, tuple[dict[str, Any], ...]] = {}
        raw_lane_errors: dict[str, str] = {}
        for market in markets:
            source = sources[market]
            if source.status == "CANNOT_CONFIRM" and not source.rows:
                continue
            projection_contract = temporal_false_observation_contracts.get(market)
            if projection_contract == "HK_FUTU_RTDATA_AFTERFACT_RESEARCH_20261012_R1":
                # The established projector admits only its TDX/manifest
                # contracts. RawStore separately permits these two exact
                # Futu row projections by their frozen SHA identity.
                projection_contract = None
            project_raw_rows = _v4_global(_v4_scope, '_project_raw_rows')
            projection_optional_kwargs = _signature_supported_kwargs(
                _v4_scope, project_raw_rows,
                research_observation_contract=projection_contract,
            )
            try:
                projected_rows[market] = project_raw_rows(
                    source.rows,
                    trade_date=trade_date,
                    stage_id=stage_id,
                    market=market,
                    **projection_optional_kwargs,
                )
            except _v4_global(_v4_scope, '_deadline').DeadlineExceeded:
                raise
            except Exception as error:
                raw_lane_errors[market] = f"RAW_PROJECTION_ERROR:{type(error).__name__}:{error}"
        for market in markets:
            source = sources[market]
            # A zero-row CANNOT_CONFIRM is a receipt-only outcome.  It
            # must never create a raw latest pointer or selection latest
            # entry that looks like a materialized stage.
            if (source.status == "CANNOT_CONFIRM" and not source.rows) or market in raw_lane_errors:
                continue
            window = stage_spec.hk_window if stage_id == "STAGE_0925" and market == "HK_CONNECT" else stage_spec.window
            cutoff_at = "09:20:05" if stage_id == "STAGE_0925" and market == "HK_CONNECT" else stage_spec.cutoff
            if market in existing_raw_verified:
                raw_markets[market] = _v4_global(_v4_scope, 'dict')(existing_raw_verified[market])
                continue
            try:
                _v4_global(_v4_scope, '_deadline').begin_write("RAW_PUBLISH", market=market, stage_id=stage_id)
                raw_markets[market] = _v4_global(_v4_scope, 'publish_raw_artifact')(
                    self.config.raw_root,
                    trade_date=trade_date,
                    stage_id=stage_id,
                    market=market,
                    source_id=source.source_id,
                    source_status=source.status,
                    rows=projected_rows[market],
                    cannot_confirm=source.cannot_confirm,
                    source_evidence=source.source_evidence,
                    requested_rows=source.requested_rows,
                    missing_symbols=source.missing_symbols,
                    window=window,
                    cutoff_at=cutoff_at,
                    research_observation_contract=temporal_false_observation_contracts.get(market),
                )
                write_performed = True
                _v4_global(_v4_scope, '_deadline').end_write("RAW_PUBLISH", market=market, artifact_sha256=raw_markets[market].get("artifact_sha256"))
            except _v4_global(_v4_scope, '_deadline').DeadlineExceeded:
                raise
            except Exception as error:
                raw_lane_errors[market] = f"RAW_PUBLISH_ERROR:{type(error).__name__}:{error}"
        raw_bundle: dict[str, Any] = {"markets": raw_markets}
        if not raw_markets:
            raise _v4_global(_v4_scope, 'RunnerError')("all market collectors returned zero-row CANNOT_CONFIRM")
        bundle_markets = dict(raw_markets)
        bundle_required = set(_v4_global(_v4_scope, '_stage_markets_for_date')(stage_id, trade_date))
        if execution_scope is not None:
            # Complete the ORIGINAL stage bundle from verified preserved raw;
            # never recollect/re-publish a sibling or infer a new authority.
            for sibling in bundle_required - set(markets):
                preserved = execution_scope.prior.get("markets", {}).get(sibling, {})
                preserved_sha = preserved.get("raw_artifact_sha256")
                if not preserved_sha:
                    continue
                latest = _v4_global(_v4_scope, '_latest_entry')(
                    self.config.raw_root, "latest.json", f"{trade_date}/{stage_id}/{sibling}")
                if latest is None:
                    raise _v4_global(_v4_scope, 'RunnerError')("preserved raw pointer is missing")
                verified = raw_store.verify_run(trade_date, stage_id, sibling, str(latest.get("run_id")))
                if verified.get("artifact_sha256") != preserved_sha:
                    raise _v4_global(_v4_scope, 'RunnerError')("preserved raw identity changed")
                bundle_markets[sibling] = verified
        # A missing HK D-1 input cannot erase a verified A lane. Record its
        # exact failure in the same-date raw bundle without creating HK raw.
        missing_bundle_markets = {}
        if (
            not historical_backfill
            and execution_scope is None
            and bundle_required == {"A_SHARE", "HK_CONNECT"}
            and set(bundle_markets) == {"A_SHARE"}
            and bundle_markets["A_SHARE"]["row_count"] > 0
            and "HK_CONNECT" in exact_input_errors
        ):
            missing_bundle_markets["HK_CONNECT"] = exact_input_errors["HK_CONNECT"]
        single_market_research_bundle_evidence: str | None = None
        if set(bundle_markets) == bundle_required or historical_backfill or missing_bundle_markets:
            exact_hk_only_research_backfill = (
                historical_backfill is True
                and trade_date == "20260924"
                and stage_id == "STAGE_0930_0935"
                and tuple(stage_spec.markets) == ("A_SHARE", "HK_CONNECT")
                and tuple(markets) == ("HK_CONNECT",)
                and tuple(raw_markets) == ("HK_CONNECT",)
                and _v4_scope.get('HK_0930_TDX_RESEARCH_CONTRACT') is not None
                and temporal_false_observation_contracts.get("HK_CONNECT")
                == _v4_global(_v4_scope, 'HK_0930_TDX_RESEARCH_CONTRACT')
            )
            if exact_hk_only_research_backfill:
                # The raw bundle contract requires every StageSpec market.
                # This one explicitly HK-only historical observation must
                # not fabricate an A_SHARE artifact to satisfy that contract.
                # The verified single-market raw artifact remains the input
                # to selection and is named as such in both receipts.
                single_market_research_bundle_evidence = (
                    "historical_raw_bundle=OMITTED_HK_ONLY_RESEARCH_BACKFILL"
                )
                raw_bundle["bundle_publication_status"] = (
                    "OMITTED_HK_ONLY_RESEARCH_BACKFILL"
                )
            else:
                try:
                    _v4_global(_v4_scope, '_deadline').begin_write("BUNDLE_PUBLISH", stage_id=stage_id)
                    bundle_status = (
                        "READY" if not missing_bundle_markets
                        and all(item["status"] == "READY" for item in bundle_markets.values())
                        else "PARTIAL_WITH_ROWS"
                    )
                    raw_bundle.update(raw_store.publish_bundle(
                        trade_date=trade_date, stage_id=stage_id, status=bundle_status,
                        markets=bundle_markets, missing_markets=missing_bundle_markets,
                    ))
                    _v4_global(_v4_scope, '_deadline').end_write("BUNDLE_PUBLISH", stage_id=stage_id)
                except _v4_global(_v4_scope, 'RawStoreError') as error:
                    # An immutable raw bundle may have been left absent after
                    # a prior selection-only failure.  Re-read an identical
                    # bundle if the store reports a conflict; any differing
                    # market identity remains fail-closed.
                    if "bundle slot conflict" not in _v4_global(_v4_scope, 'str')(error):
                        raise
                    existing_bundle = raw_store.read_verified_bundle(trade_date, stage_id)
                    existing_markets = existing_bundle["receipt"]["markets"]
                    if missing_bundle_markets:
                        # Keep an already completed bundle's pointer. The
                        # owner receipt below still reports today's failing lane.
                        if existing_bundle["receipt"].get("missing_markets"):
                            raise
                    else:
                        if set(existing_markets) != set(bundle_markets) or any(
                            row["receipt_sha256"] != existing_markets[market]["receipt_sha256"]
                            for market, row in bundle_markets.items()
                        ):
                            raise
                        raw_bundle.update(bundle_id=existing_bundle["receipt"]["bundle_id"])
        published: dict[str, Any] = {}
        selection_store = _v4_global(_v4_scope, 'SelectionStore')(self.config.selection_root)
        for market in markets:
            if market not in raw_markets:
                published[market] = {
                    "market": market,
                    "selection_status": "CANNOT_CONFIRM",
                    "status": "CANNOT_CONFIRM",
                    "selected_rows": 0,
                    "source_status": sources[market].status,
                    "cannot_confirm": ([raw_lane_errors[market]] if market in raw_lane_errors else _v4_global(_v4_scope, 'list')(sources[market].cannot_confirm)),
                    "write_performed": False,
                }
                continue
            if market in existing_selections:
                published[market] = _v4_global(_v4_scope, 'dict')(existing_selections[market])
                continue
            try:
                builder_raw = _v4_global(_v4_scope, 'dict')(raw_bundle["markets"][market])
                if market == "A_SHARE":
                    builder_raw = a_membership.builder_raw(builder_raw, selection_sources[market])
                # These roots have distinct owners and must remain separate in
                # the exact-date selection context.
                _v4_global(_v4_scope, '_attach_stage_research_roots')(
                    builder_raw,
                    self.config,
                    stage_id,
                    market=market,
                )
                envelope = _v4_global(_v4_scope, 'dict')(builders[market](selection_sources[market], plan, builder_raw))
                envelope.setdefault("source_evidence", [])
                envelope["source_evidence"] = _v4_global(_v4_scope, 'list')(
                    _v4_global(_v4_scope, 'dict').fromkeys(
                        (
                            *envelope["source_evidence"],
                            *(
                                (
                                    f"candidate_current_sha256={candidate_sha_by_market[market]}",
                                    f"candidate_run_id={candidate_run_id_by_market[market]}",
                                )
                                if candidate_sha_by_market.get(market) is not None
                                else ()
                            ),
                            *exact_evidence_by_market.get(market, ()),
                            *((f"exact_input_error={exact_input_errors[market]}",) if market in exact_input_errors else ()),
                            *((single_market_research_bundle_evidence,) if single_market_research_bundle_evidence else ()),
                            f"due_status={decision.status}",
                        )
                    )
                )
                envelope["raw_artifact_sha256"] = raw_bundle["markets"][market]["artifact_sha256"]
                _v4_global(_v4_scope, '_deadline').begin_write("SELECTION_PUBLISH", market=market, stage_id=stage_id)
                published[market] = selection_store.publish(envelope, market=market)
                _v4_global(_v4_scope, '_deadline').end_write("SELECTION_PUBLISH", market=market, run_id=published[market].get("run_id"))
                write_performed = True
            except _v4_global(_v4_scope, '_deadline').DeadlineExceeded:
                raise
            except Exception as error:
                # A failed builder or publish is a lane-local receipt; never
                # invent a selection artifact for a failed market.
                reason = f"SELECTION_ERROR:{type(error).__name__}:{error}"
                published[market] = {
                    "market": market, "status": "CANNOT_CONFIRM",
                    "selection_status": "CANNOT_CONFIRM", "selected_rows": 0,
                    "source_status": sources[market].status,
                    "raw_artifact_sha256": raw_markets[market].get("artifact_sha256"),
                    "cannot_confirm": [reason], "write_performed": False,
                }
        if (
            stage_id == "STAGE_1445_1500"
            and decision.status == "DUE"
            and "A_SHARE" in raw_markets
            and sources.get("A_SHARE") is not None
            and sources["A_SHARE"].rows
            and getattr(self.config, "v4_morning_news_root", None) is not None
        ):
            try:
                from datetime import datetime
                from ops.stage_a_shared_handoff import NATIVE_CLAIM, ZONE
                from ops.stage7_shared_store_bridge import publish_stage7_from_raw_run

                live_at = datetime.now(ZONE)
                if decision.scheduled_at is None or not decision.scheduled_at <= live_at < decision.scheduled_at + NATIVE_CLAIM:
                    raise ValueError("STAGE7_RAW_BRIDGE_NATURAL_WINDOW_CLOSED")
                shared_export = publish_stage7_from_raw_run(
                    self.config.v4_morning_news_root,
                    self.config.raw_root,
                    trade_date,
                    raw_markets["A_SHARE"],
                    shared_package_root=self.config.shared_data_root,
                )
                if isinstance(published.get("A_SHARE"), dict):
                    published["A_SHARE"]["stage7_shared_store_export"] = shared_export
                    if shared_export.get("status") != "READY":
                        published["A_SHARE"].setdefault("cannot_confirm", []).append("STAGE7_SHARED_STORE_EXPORT_FAILED")
            except Exception as bridge_error:
                if isinstance(published.get("A_SHARE"), dict):
                    published["A_SHARE"]["stage7_shared_store_export"] = {
                        "status": "CANNOT_CONFIRM",
                        "reason": f"{type(bridge_error).__name__}:{bridge_error}",
                    }
                    published["A_SHARE"].setdefault("cannot_confirm", []).append(
                        f"STAGE7_SHARED_STORE_EXPORT_FAILED:{type(bridge_error).__name__}"
                    )
        statuses = {_v4_global(_v4_scope, 'str')(item.get("selection_status")) for item in published.values()}
        status = "READY" if statuses == {"READY"} and _v4_global(_v4_scope, 'len')(published) == _v4_global(_v4_scope, 'len')(markets) else "READY_EMPTY" if statuses == {"READY_EMPTY"} and _v4_global(_v4_scope, 'len')(published) == _v4_global(_v4_scope, 'len')(markets) else "PARTIAL_WITH_ROWS" if statuses and ("PARTIAL_WITH_ROWS" in statuses or _v4_global(_v4_scope, 'len')(published) < _v4_global(_v4_scope, 'len')(markets) or "READY" in statuses) else "CANNOT_CONFIRM"
        source_evidence = [f"candidate_current_sha256={candidate.current_sha256}", f"candidate_run_id={candidate.run_id}", *exact_evidence]
        if decision.status in {"LATE_CATCHUP_REPLAY", "HISTORICAL_BACKFILL"}:
            source_evidence.append(decision.status)
        return self._write_receipt({"status": status, "due_status": decision.status, "trade_date": trade_date, "stage_id": stage_id, "candidate_current_sha256": candidate.current_sha256, "candidate_run_id": candidate.run_id, "bundle_id": raw_bundle.get("bundle_id"), **({"raw_bundle_publication_status": "OMITTED_HK_ONLY_RESEARCH_BACKFILL"} if single_market_research_bundle_evidence else {}), "markets": published, "source_evidence": _v4_global(_v4_scope, 'list')(_v4_global(_v4_scope, 'dict').fromkeys((*source_evidence, *((single_market_research_bundle_evidence,) if single_market_research_bundle_evidence else ())))), "write_performed": True}, trade_date, stage_id)
    except Exception as error:
        known_errors = tuple(_v4_global(_v4_scope, name) for name in
            ("RunnerError", "RawStoreError", "SelectionError", "CandidateInputError", "OSError", "ValueError"))
        if "HK_CONNECT" not in markets and not isinstance(error, known_errors):
            raise
        lane_failures = {}
        for market in markets:
            source = sources.get(market)
            reasons = ([exact_input_errors[market]] if market in exact_input_errors
                       else _v4_global(_v4_scope, 'list')(source.cannot_confirm) if source else [_v4_global(_v4_scope, 'str')(error)])
            lane_failures[market] = {
                "status": source.status if source else "CANNOT_CONFIRM",
                "cannot_confirm": reasons, "first_error": reasons[0] if reasons else _v4_global(_v4_scope, 'str')(error),
                "observed_rows": _v4_global(_v4_scope, 'len')(source.rows) if source else 0,
                "requested_rows": source.requested_rows if source else None,
                "source_evidence": _v4_global(_v4_scope, 'list')(source.source_evidence) if source else [],
            }
        return self._write_receipt({
            "status": "PARTIAL_COMMIT_RETRY_REQUIRED" if write_performed else "CANNOT_CONFIRM",
            "due_status": decision.status, "trade_date": trade_date, "stage_id": stage_id,
            "candidate_current_sha256": candidate.current_sha256, "error": _v4_global(_v4_scope, 'str')(error),
            "first_failed_layer": "EXACT_SELECTION_INPUT_BINDING" if exact_input_errors else "COLLECTION_OR_PUBLICATION",
            "markets": lane_failures, "write_performed": write_performed,
            **_v4_global(_v4_scope, '_deadline').failure_fields(error),
        }, trade_date, stage_id)
