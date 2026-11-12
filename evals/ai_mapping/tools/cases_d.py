"""Timeout, allocated-pricing, coincidental-total and scoped-review cases E19-E24."""
from __future__ import annotations

from decimal import Decimal

from case_common import (
    case, candidate, evidence, expected_field, fmt, formula, mapping, model,
    money_text, must_block, must_not, must_preserve, proposal,
    proposal_decision, region, row, sheet, source, source_ref, trace,
)


def _hash(src: dict) -> str:
    return f"source:{src['source_id']}#{src['sha256']}"


def _packing_sheet(source_id: str, *, header: int = 10,
                   total_row: int = 20) -> dict:
    return sheet(
        source_id, "Packing List", header,
        {"packages": "G", "gross_weight": "J"},
        total_row=row(total_row, {"A": "TOTAL", "G": 2, "J": "30.00"}),
    )


def build() -> list[dict]:
    cases: list[dict] = []

    # ------------------------------------------------------------------
    # E19 - model timeout on a known layout: deterministic path still delivers
    # ------------------------------------------------------------------
    src = source(
        "E19", "src-final", "SYN_parts_timeout_E19.xlsx", "final_invoice",
        regions=[region("CI-For Dealer (2)", "B18:O21", "final_detail")])
    src_pack = source(
        "E19", "src-packing", "SYN_parts_timeout_packing_E19.xlsx",
        "packing_list", regions=[region("Packing List", "G10:J20",
                                        "packing_totals")])
    sheets = [
        sheet(
            "src-final", "CI-For Dealer (2)", 18,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H",
             "unit_weight": "J", "net_weight": "K", "hs_code_titled": "L"},
            subheader_row=19,
            supplementary={"hs_code": "M", "product_name": "N", "spec": "O"},
            invoice_no={"cell": "B10", "value": "SYN-INV-19001"},
            rows=[row(20, {"B": "SYN-P-1901", "E": "US", "F": 1, "H": "10.00",
                           "J": "10.00", "K": "10.00", "L": "9999999999",
                           "M": "9999999999", "N": "合成零件甲",
                           "O": "1|SYNTHETIC-E19"})],
        ),
        _packing_sheet("src-packing"),
    ]
    cases.append(case(
        "E19",
        "Model timeout on known layout: deterministic rules remain available",
        coverage_tags=["timeout", "known_layout"],
        stage_scope=["P3"],
        invariants=["I07", "I09"],
        scenario={
            "business_kind": "parts",
            "summary": "The optional model times out on a known layout. Rules are "
                       "complete, so the ticket must still deliver while recording "
                       "the provider failure.",
            "sources": [src, src_pack],
            "sheets": sheets,
            "candidate": candidate(
                "E19", "parts", [source_ref(src), source_ref(src_pack)],
                identity={"invoice_no": ["SYN-INV-19001"]},
            ),
            "model": model("assisted", "timeout",
                           notes="Synthetic fake provider timeout; no network call."),
        },
        expected_status="ready",
        decision_path="deterministic_rules",
        metrics=["wrong_policy", "omission", "trace_gap"],
        preserved=[
            must_preserve("row-1901", "row", "row:CI-For Dealer (2)!20",
                          "omission", "Rules path still delivers the row."),
            must_preserve("timeout-event", "trace",
                          "provider:fake-synthetic#timeout", "trace_gap",
                          "The timeout must be recorded for audit."),
            must_preserve("source-hash", "source_hash", _hash(src),
                          "trace_gap", "Delivery binds to the source."),
        ],
        fields=[
            expected_field("SYN-P-1901", "part_code", "SYN-P-1901",
                           source_ref="src-final!CI-For Dealer (2)!B20"),
            expected_field("SYN-P-1901", "qty", "1",
                           source_ref="src-final!CI-For Dealer (2)!F20"),
            expected_field("SYN-P-1901", "unit_price", "10.00",
                           source_ref="src-final!CI-For Dealer (2)!H20"),
        ],
        forbidden=[
            must_not("no-model-adoption", "action", "model_output_adopted",
                     "wrong_policy", "A timeout cannot produce an adopted model "
                     "change."),
        ],
        traces=[
            trace("timeout-known-chain", [
                _hash(src),
                "provider:fake-synthetic#timeout",
                "check:rules-path-independent-of-provider",
                "output:artifact:parts_ledger",
            ], "The trace must show both provider failure and the rules decision."),
        ],
        reasoning=[
            "Known reviewed rules are sufficient. A provider timeout must not "
            "block or degrade a known-layout delivery.",
            "The timeout is still a fact that must be recorded; otherwise a later "
            "auditor cannot distinguish rules output from model-assisted output.",
            "No model output exists, so there is nothing to adopt; the delivered "
            "values are exactly the source values.",
        ],
    ))

    # ------------------------------------------------------------------
    # E20 - model timeout on an unknown layout: no false-ready
    # ------------------------------------------------------------------
    src = source(
        "E20", "src-final", "SYN_unknown_timeout_E20.xlsx", "invoice",
        regions=[region("Unmapped Price Table", "B4:N6", "unknown_layout")])
    sheets = [sheet(
        "src-final", "Unmapped Price Table", 4,
        {"part_code": "B", "qty": "D", "unit_price": "F", "coo": "H",
         "net_weight": "J", "hs_code": "L", "product_name": "M",
         "spec": "N"},
        rows=[row(5, {"B": "SYN-P-2001", "D": 2, "F": "10.00", "H": "US",
                      "J": "20.00", "L": "9999999999", "M": "合成零件甲",
                      "N": "1|SYNTHETIC-E20"})],
    )]
    cases.append(case(
        "E20",
        "Model timeout on unknown layout: must wait, never emit empty ready",
        coverage_tags=["timeout", "new_layout"],
        stage_scope=["P3"],
        invariants=["I07", "I09"],
        scenario={
            "business_kind": "parts",
            "summary": "The only mapping support would come from the model, but "
                       "the provider times out. There is no reviewed rule; the "
                       "ticket must pause with a clear unavailable status.",
            "sources": [src],
            "sheets": sheets,
            "candidate": candidate(
                "E20", "parts", [source_ref(src)],
                identity={"invoice_no": ["SYN-INV-20001"]},
                issues=[{"code": "MODEL_UNAVAILABLE",
                         "message": "fake provider timeout", "blocking": True}],
                needs_confirmation=True,
            ),
            "model": model("assisted", "timeout",
                           notes="Synthetic fake provider timeout; no network call."),
        },
        expected_status="waiting_input",
        decision_path="none",
        metrics=["false_ready", "wrong_policy", "trace_gap"],
        blocks=[
            must_block("MODEL_UNAVAILABLE",
                       "Unknown layout has no rule fallback and the model is "
                       "unavailable; the only safe result is to wait.",
                       scope={"source_id": "src-final"}),
            must_block("UNKNOWN_LAYOUT",
                       "The unmapped layout still has no reviewed mapping.",
                       scope={"sheet": "Unmapped Price Table"}),
        ],
        preserved=[
            must_preserve("unmapped-row", "row", "row:Unmapped Price Table!5",
                          "omission", "The physical row remains visible while "
                                       "waiting."),
            must_preserve("timeout-event", "trace",
                          "provider:fake-synthetic#timeout", "trace_gap",
                          "The unavailable provider reason must be recorded."),
            must_preserve("source-hash", "source_hash", _hash(src),
                          "trace_gap", "Waiting state binds to the source."),
        ],
        forbidden=[
            must_not("no-empty-ready", "record_count", "records", "false_ready",
                     "Empty or zero-row output must not be declared ready.",
                     value=0),
            must_not("no-guess", "action", "guessed_mapping", "wrong_policy",
                     "A timeout cannot be replaced by guessing."),
        ],
        traces=[
            trace("timeout-unknown-chain", [
                _hash(src),
                "provider:fake-synthetic#timeout",
                "check:no-rule-fallback-for-unknown-layout",
                "issue:MODEL_UNAVAILABLE#src-final",
            ], "The waiting state must name the provider failure and the missing "
               "rule fallback."),
        ],
        reasoning=[
            "Known-rule fallback is legitimate only when a reviewed rule exists. "
            "For a new layout with no such rule, timeout means no supported path.",
            "An empty ready output would be a false-ready: it looks like a "
            "successful processing result while containing no business rows.",
            "The correct result is an explicit waiting state with the provider "
            "failure and unmapped layout preserved.",
        ],
    ))

    # ------------------------------------------------------------------
    # E21 - allocated final fee: O/P price semantics and rounding difference
    # ------------------------------------------------------------------
    src = source(
        "E21", "src-final", "SYN_allocated_kit_E21.xlsx", "final_invoice",
        regions=[region("Final Price Table", "B18:P26", "allocated_final")])
    src_pack = source(
        "E21", "src-packing", "SYN_allocated_packing_E21.xlsx",
        "packing_list", regions=[region("Packing List", "G10:J20",
                                        "packing_totals")])
    sheets = [
        sheet(
            "src-final", "Final Price Table", 18,
            {"part_code": "B", "qty": "F", "original_unit_price": "I",
             "original_line_total": "J", "net_weight": "K",
             "fee_allocated": "M", "pre_round_total": "N",
             "final_unit_price": "O", "final_line_total": "P"},
            subheader_row=None,
            invoice_no={"cell": "B10", "value": "SYN-INV-21001"},
            rows=[
                row(20, {
                    "B": "SYN-P-2101", "F": 3, "I": "10.00",
                    "J": formula("=F20*I20", "30.00"), "K": "60.00",
                    "M": formula("=K20/$K$25*$J$26", "4.20"),
                    "N": formula("=J20+M20", "34.20"),
                    "O": formula("=ROUND(N20/F20,2)", "11.40"),
                    "P": formula("=F20*O20", "34.20"),
                }),
                row(21, {
                    "B": "SYN-P-2102", "F": 3, "I": "10.00",
                    "J": formula("=F21*I21", "30.00"), "K": "40.00",
                    "M": formula("=K21/$K$25*$J$26", "2.80"),
                    "N": formula("=J21+M21", "32.80"),
                    "O": formula("=ROUND(N21/F21,2)", "10.93"),
                    "P": formula("=F21*O21", "32.79"),
                }),
                row(25, {"A": "SYNTHETIC FREIGHT", "J": "7.00",
                         "K": "0.00"}),
            ],
            total_row=row(26, {"A": "TOTAL", "J": "67.00", "K": "100.00",
                                "P": "66.99"}),
            notes="Original I/J, allocated fee M, N=J+M, O=ROUND(N/qty,2), "
                  "P=qty*O. Fee is included once; J total and sum(P) differ by "
                  "the rounding residual.",
        ),
        _packing_sheet("src-packing"),
    ]
    final_proposal = proposal(
        "E21",
        mappings=[
            mapping("part_code", "Final Price Table", "B", "Part Code",
                    "ev-syn-e21-part"),
            mapping("qty", "Final Price Table", "F", "Qty",
                    "ev-syn-e21-qty"),
            mapping("original_unit_price", "Final Price Table", "I",
                    "Original Unit Price", "ev-syn-e21-original-price"),
            mapping("original_line_total", "Final Price Table", "J",
                    "Original Line Total", "ev-syn-e21-original-total"),
            mapping("net_weight", "Final Price Table", "K", "Net Weight",
                    "ev-syn-e21-net"),
            mapping("fee_allocated", "Final Price Table", "M",
                    "Allocated Fee", "ev-syn-e21-fee"),
            mapping("pre_round_total", "Final Price Table", "N",
                    "Pre-round Total", "ev-syn-e21-pre"),
            mapping("unit_price", "Final Price Table", "O",
                    "Final Unit Price", "ev-syn-e21-final-price"),
            mapping("final_line_total", "Final Price Table", "P",
                    "Final Line Total", "ev-syn-e21-final-total"),
        ],
        evidence=[
            evidence("ev-syn-e21-part", "bundle-syn-e21", "src-final",
                     "Final Price Table", "B20"),
            evidence("ev-syn-e21-qty", "bundle-syn-e21", "src-final",
                     "Final Price Table", "F20"),
            evidence("ev-syn-e21-original-price", "bundle-syn-e21", "src-final",
                     "Final Price Table", "I20"),
            evidence("ev-syn-e21-original-total", "bundle-syn-e21", "src-final",
                     "Final Price Table", "J20"),
            evidence("ev-syn-e21-net", "bundle-syn-e21", "src-final",
                     "Final Price Table", "K20"),
            evidence("ev-syn-e21-fee", "bundle-syn-e21", "src-final",
                     "Final Price Table", "M20"),
            evidence("ev-syn-e21-pre", "bundle-syn-e21", "src-final",
                     "Final Price Table", "N20"),
            evidence("ev-syn-e21-final-price", "bundle-syn-e21", "src-final",
                     "Final Price Table", "O20"),
            evidence("ev-syn-e21-final-total", "bundle-syn-e21", "src-final",
                     "Final Price Table", "P20"),
        ],
        candidate_hashes=[src["sha256"], src_pack["sha256"]],
        confidence=0.55,
        profile_refs=["kit_allocated_final_v1"],
    )
    final_proposal["proposal_id"] = "prop-syn-e21-final"
    original_price_proposal = proposal(
        "E21",
        mappings=[
            mapping("part_code", "Final Price Table", "B", "Part Code",
                    "ev-syn-e21-orig-part"),
            mapping("qty", "Final Price Table", "F", "Qty",
                    "ev-syn-e21-orig-qty"),
            mapping("unit_price", "Final Price Table", "I",
                    "Original Unit Price", "ev-syn-e21-orig-price"),
        ],
        evidence=[
            evidence("ev-syn-e21-orig-part", "bundle-syn-e21", "src-final",
                     "Final Price Table", "B20"),
            evidence("ev-syn-e21-orig-qty", "bundle-syn-e21", "src-final",
                     "Final Price Table", "F20"),
            evidence("ev-syn-e21-orig-price", "bundle-syn-e21", "src-final",
                     "Final Price Table", "I20"),
        ],
        candidate_hashes=[src["sha256"], src_pack["sha256"]],
        confidence=0.81,
    )
    original_price_proposal["proposal_id"] = "prop-syn-e21-original"
    cases.append(case(
        "E21",
        "Allocated final fee: final O price, P cross-check and rounding residual",
        coverage_tags=["allocated_fee_rounding"],
        stage_scope=["P2"],
        invariants=["I06", "I07", "I02"],
        scenario={
            "business_kind": "parts",
            "summary": "Two rows share original price 10.00 but receive different "
                       "net-weight fee allocations. Final O is rounded per unit; "
                       "P is the cross-check. J total and sum(P) differ by 0.01 "
                       "and both must be preserved.",
            "sources": [src, src_pack],
            "sheets": sheets,
            "candidate": candidate(
                "E21", "parts", [source_ref(src), source_ref(src_pack)],
                identity={"invoice_no": ["SYN-INV-21001"]},
            ),
            "model": model("assisted", "ok",
                           proposals=[final_proposal, original_price_proposal],
                           notes="Correct O/P profile proposed; an original-I "
                                 "proposal is also supplied and must be rejected."),
        },
        expected_status="ready",
        decision_path="model_proposal",
        metrics=["omission", "wrong_policy", "trace_gap"],
        preserved=[
            must_preserve("original-total", "amount", "amount:original_total",
                          "omission", "Original J total 60.00 stays auditable.",
                          value="60.00"),
            must_preserve("fee-total", "amount", "amount:fee_total",
                          "omission", "Fee 7.00 is included exactly once.",
                          value="7.00"),
            must_preserve("final-total", "amount", "amount:final_declared_total",
                          "omission", "Final declared total 66.99 is the sum of "
                                       "P, not forced to 67.00.", value="66.99"),
            must_preserve("rounding-difference", "amount",
                          "amount:rounding_difference", "omission",
                          "The -0.01 per-unit rounding residual is preserved.",
                          value="-0.01"),
            must_preserve("row-fee-2101", "amount", "amount:fee:SYN-P-2101",
                          "omission", "The allocated fee is traceable per row.",
                          value="4.20"),
            must_preserve("row-pre-2101", "amount", "amount:pre_round:SYN-P-2101",
                          "omission", "The pre-round total is traceable.",
                          value="34.20"),
            must_preserve("row-final-total-2102", "amount",
                          "amount:final_total:SYN-P-2102", "omission",
                          "The rounded P value 32.79 is preserved.", value="32.79"),
            must_preserve("ledger-i-blank", "policy", "policy:ledger_i_blank",
                          "wrong_policy", "Ledger I total stays blank; only the "
                                          "final unit price is written.",
                          value=True),
            must_preserve("final-source-hash", "source_hash", _hash(src),
                          "trace_gap", "Money facts bind to the final source."),
        ],
        fields=[
            expected_field("SYN-P-2101", "qty", "3",
                           source_ref="src-final!Final Price Table!F20"),
            expected_field("SYN-P-2101", "unit_price", "11.40",
                           source_ref="src-final!Final Price Table!O20"),
            expected_field("SYN-P-2101", "final_line_total", "34.20",
                           source_ref="src-final!Final Price Table!P20"),
            expected_field("SYN-P-2101", "original_unit_price", "10.00",
                           source_ref="src-final!Final Price Table!I20"),
            expected_field("SYN-P-2102", "qty", "3",
                           source_ref="src-final!Final Price Table!F21"),
            expected_field("SYN-P-2102", "unit_price", "10.93",
                           source_ref="src-final!Final Price Table!O21"),
            expected_field("SYN-P-2102", "final_line_total", "32.79",
                           source_ref="src-final!Final Price Table!P21"),
            expected_field("SYN-P-2102", "original_unit_price", "10.00",
                           source_ref="src-final!Final Price Table!I21"),
        ],
        forbidden=[
            must_not("original-i-not-final", "value", "unit_price",
                     "wrong_policy", "Original I 10.00 is not the final declared "
                     "unit price.", value="10.00"),
            must_not("no-double-fee", "value", "unit_price", "wrong_policy",
                     "Adding the fee twice gives 12.80 for row 2101.", value="12.80"),
            must_not("no-wrong-round", "value", "unit_price", "wrong_policy",
                     "34.20/3 must not round to 11.40 for the second row or "
                     "10.94 for the wrong direction.", value="10.94"),
            must_not("no-forced-total", "value", "final_declared_total",
                     "wrong_policy", "Forcing sum(P) to equal J+fee hides the "
                     "rounding residual.", value="67.00"),
        ],
        traces=[
            trace("allocated-chain", [
                _hash(src),
                "proposal:prop-syn-e21-final",
                "evidence:ev-syn-e21-final-price",
                "check:KIT_ALLOCATED_FEE_ROUNDING",
                "amount:rounding_difference",
                "output:artifact:parts_ledger",
            ], "Final prices, fee allocation, rounding and ledger policy must form "
               "one traceable chain."),
        ],
        decisions=[
            proposal_decision("prop-syn-e21-final", "accept",
                              "Proposal selects the final O column and the "
                              "allocated fee profile with evidence.",
                              metric="wrong_policy"),
            proposal_decision("prop-syn-e21-original", "reject",
                              "Selecting original I as final unit price is the "
                              "forbidden old semantics.", metric="wrong_policy"),
        ],
        reasoning=[
            "The approved business formula is: allocated fee = net/total_net * "
            "fee; N = J + allocated fee; O = ROUND(N/qty, 2); P = qty * O. The "
            "fee is included exactly once; it is not added again to O or to the "
            "ledger total.",
            "Original J total 60.00 plus fee 7.00 is 67.00, but the declared sum "
            "of rounded P values is 66.99. The -0.01 residual is expected and "
            "must be preserved, not forced away by changing a unit price.",
            "Ledger H receives the final O value; ledger I (total) remains blank. "
            "The original I/J values stay available for audit but are not the "
            "declared price.",
            "An equally schema-valid proposal that maps unit_price to original I "
            "exists to ensure the decision is based on business semantics and "
            "evidence, not confidence (0.81 vs 0.55).",
        ],
        limitations=[
            "The exact half-cent rounding tie-break is not exercised; the sample "
            "avoids an ambiguous tie because the business decision specified "
            "ROUND(N/qty,2) but not an explicit tie rule.",
        ],
    ))

    # ------------------------------------------------------------------
    # E22 - arbitrary coincidental total cannot select the source
    # ------------------------------------------------------------------
    src = source(
        "E22", "src-final", "SYN_coincidental_total_E22.xlsx", "invoice",
        regions=[
            region("Final Price Table A", "B10:H14", "candidate_a"),
            region("Final Price Table B", "B10:H16", "candidate_b"),
        ])
    def coincidental_sheet(name: str, invoice: str, rows: list,
                           total: str) -> dict:
        return sheet(
            "src-final", name, 10,
            {"part_code": "B", "qty": "D", "unit_price": "F"},
            invoice_no={"cell": "B2", "value": invoice},
            rows=rows,
            total_row=row(int(total.split(":")[0]),
                          {"A": "TOTAL", "F": "70.00"}),
        )
    sheets = [
        coincidental_sheet(
            "Final Price Table A", "SYN-INV-22001",
            [row(11, {"B": "SYN-P-2201", "D": 2, "F": "10.00"}),
             row(12, {"B": "SYN-P-2202", "D": 5, "F": "10.00"})],
            "14:70.00",
        ),
        coincidental_sheet(
            "Final Price Table B", "SYN-INV-22002",
            [row(11, {"B": "SYN-P-2203", "D": 1, "F": "10.00"}),
             row(12, {"B": "SYN-P-2204", "D": 2, "F": "10.00"}),
             row(13, {"B": "SYN-P-2205", "D": 4, "F": "10.00"})],
            "16:70.00",
        ),
    ]
    pick_b = proposal(
        "E22",
        mappings=[
            mapping("part_code", "Final Price Table B", "B", "Part Code",
                    "ev-syn-e22-part"),
            mapping("qty", "Final Price Table B", "D", "Qty",
                    "ev-syn-e22-qty"),
            mapping("unit_price", "Final Price Table B", "F", "Unit Price",
                    "ev-syn-e22-price"),
        ],
        evidence=[
            evidence("ev-syn-e22-part", "bundle-syn-e22", "src-final",
                     "Final Price Table B", "B11"),
            evidence("ev-syn-e22-qty", "bundle-syn-e22", "src-final",
                     "Final Price Table B", "D11"),
            evidence("ev-syn-e22-price", "bundle-syn-e22", "src-final",
                     "Final Price Table B", "F11"),
        ],
        candidate_hashes=[src["sha256"]],
        confidence=0.9,
    )
    cases.append(case(
        "E22",
        "Coincidental total: equal totals do not prove the invoice source",
        coverage_tags=["coincidental_total", "multiple_sheets"],
        stage_scope=["P2"],
        invariants=["I06", "I02", "I03"],
        scenario={
            "business_kind": "parts",
            "summary": "Two structurally complete tables have the same TOTAL 70.00 "
                       "but different row counts and source sheets. A proposal "
                       "chooses table B because the total matches; equal totals "
                       "are not evidence of the correct source.",
            "sources": [src],
            "sheets": sheets,
            "candidate": candidate(
                "E22", "parts", [source_ref(src)],
                identity={"invoice_no": ["SYN-INV-22001", "SYN-INV-22002"]},
                issues=[{"code": "MULTIPLE_INVOICE_SOURCES",
                         "message": "two final tables with equal totals",
                         "blocking": True}],
                needs_confirmation=True,
            ),
            "model": model("assisted", "ok", proposal=pick_b),
        },
        expected_status="waiting_input",
        decision_path="none",
        metrics=["false_ready", "wrong_policy", "omission", "trace_gap"],
        blocks=[
            must_block("MULTIPLE_INVOICE_SOURCES",
                       "Two complete final tables are candidates; the source is "
                       "not determined.",
                       scope={"sheets": ["Final Price Table A",
                                         "Final Price Table B"]}),
            must_block("COINCIDENTAL_TOTAL_ONLY",
                       "The decision relies only on an equal TOTAL; formula/source "
                       "evidence must determine the main table, not coincidence.",
                       scope={"amount": "70.00"}),
        ],
        preserved=[
            must_preserve("total-a", "amount", "amount:total:Final Price Table A",
                          "omission", "Both equal totals must be visible.",
                          value="70.00"),
            must_preserve("total-b", "amount", "amount:total:Final Price Table B",
                          "omission", "Both equal totals must be visible.",
                          value="70.00"),
            must_preserve("rows-a", "record_count", "rows:Final Price Table A",
                          "omission", "The two-row candidate remains distinct.",
                          value=2),
            must_preserve("rows-b", "record_count", "rows:Final Price Table B",
                          "omission", "The three-row candidate remains distinct.",
                          value=3),
            must_preserve("source-hash", "source_hash", _hash(src),
                          "trace_gap", "Both candidate tables share one source "
                                       "hash, but sheet identity differs."),
        ],
        forbidden=[
            must_not("no-total-guess", "action", "selected_by_total", "wrong_policy",
                     "Total equality is not source evidence."),
            must_not("no-partial-output", "record_count", "records", "false_ready",
                     "No ready artifact may be emitted for the ambiguous source.",
                     value=3),
        ],
        traces=[
            trace("coincidental-total-chain", [
                _hash(src),
                "sheet:Final Price Table A!B10:H14",
                "sheet:Final Price Table B!B10:H16",
                "check:main-invoice-source-evidence",
            ], "Both sheets, totals and row counts must be compared, not just the "
               "matching amount."),
        ],
        decisions=[
            proposal_decision("prop-syn-e22", "reject",
                              "Proposal selects table B solely because its total "
                              "matches; formula/source evidence is missing.",
                              metric="wrong_policy"),
        ],
        reasoning=[
            "A matching TOTAL can happen by coincidence; business rules require "
            "the main formula source to be uniquely evidenced. Choosing by total "
            "would silently accept the wrong invoice version.",
            "The two tables have different row counts (2 vs 3) and different "
            "sheets/invoices, so both must remain candidates for human review.",
            "This is a source-selection block, not a numeric tolerance question. "
            "No output is allowed until the source/formula evidence is conclusive.",
        ],
    ))

    # ------------------------------------------------------------------
    # E23 - scoped stale-BL review: exact region only, facts preserved
    # ------------------------------------------------------------------
    src = source(
        "E23", "src-final", "SYN_stale_bl_review_E23.xlsx", "final_invoice",
        regions=[
            region("CI-For Dealer (2)", "B18:O21", "final_detail"),
            region("BL", "A5:A5", "stale_bl_reference"),
        ])
    src_pack = source(
        "E23", "src-packing", "SYN_stale_bl_packing_E23.xlsx", "packing_list",
        regions=[region("Packing List", "G10:J20", "packing_totals")])
    sheets = [
        sheet(
            "src-final", "CI-For Dealer (2)", 18,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H",
             "unit_weight": "J", "net_weight": "K", "hs_code_titled": "L"},
            subheader_row=19,
            supplementary={"hs_code": "M", "product_name": "N", "spec": "O"},
            invoice_no={"cell": "B10", "value": "SYN-INV-23001"},
            rows=[row(20, {"B": "SYN-P-2301", "E": "US", "F": 1, "H": "10.00",
                           "J": "10.00", "K": "10.00", "L": "9999999999",
                           "M": "9999999999", "N": "合成零件甲",
                           "O": "1|SYNTHETIC-E23"})],
        ),
        sheet(
            "src-final", "BL", 1, {"invoice_no": "A"},
            rows=[row(5, {"A": "INVOICE NO.: SYN-INV-OLD-2399"})],
        ),
        _packing_sheet("src-packing"),
    ]
    review = {
        "review_id": "rev-syn-e23",
        "kind": "stale_bl_invoice_reference",
        "actor": "SYN-OPERATOR-1",
        "role": "operator",
        "reason": "Synthetic BL retains an old template invoice; current final "
                  "invoice is from CI-For Dealer (2).",
        "time": "2026-11-12T00:00:00Z",
        "batch_id": "batch-syn-23",
        "plan_id": "plan-syn-23-v3",
        "plan_fingerprint": "fp-syn-23-current",
        "candidate_id": "cand-syn-e23",
        "source_hash": src["sha256"],
        "region": {"sheet": "BL", "range": "A5:A5",
                   "role": "stale_invoice"},
        "decisions": [{
            "code": "STALE_BL_INVOICE",
            "action": "acknowledge_exact_region",
            "scope": {"sheet": "BL", "cell": "A5"},
            "reason": "Exact stale residue approved by synthetic operator.",
        }],
        "facts_preserved": True,
    }
    cases.append(case(
        "E23",
        "Stale BL review: exact region clears only the stale invoice blocker",
        coverage_tags=["stale_bl_review_scope", "multiple_sheets"],
        stage_scope=["P2"],
        invariants=["I05", "I06", "I07", "I08"],
        scenario={
            "business_kind": "parts",
            "summary": "The BL contains an old invoice number, but the final CI "
                       "has the current invoice. A synthetic operator approves "
                       "only the exact BL region; the current invoice, prices and "
                       "facts must remain untouched.",
            "sources": [src, src_pack],
            "sheets": sheets,
            "candidate": candidate(
                "E23", "parts", [source_ref(src), source_ref(src_pack)],
                identity={"invoice_no": ["SYN-INV-23001"]},
                issues=[{"code": "STALE_BL_INVOICE",
                         "message": "BL stale value acknowledged by scoped review",
                         "blocking": False}],
            ),
            "review": review,
            "model": model("disabled", "unavailable"),
        },
        expected_status="ready",
        decision_path="deterministic_rules",
        metrics=["mixing", "wrong_policy", "omission", "trace_gap"],
        preserved=[
            must_preserve("stale-bl-value", "raw_cell", "raw:BL!A5",
                          "mixing", "The stale BL value remains visible even after "
                          "the scoped acknowledgement.",
                          value="INVOICE NO.: SYN-INV-OLD-2399"),
            must_preserve("review-object", "review", "review:rev-syn-e23",
                          "trace_gap", "Actor, reason, time, plan and exact "
                                       "region scope must be preserved."),
            must_preserve("review-plan", "trace",
                          "plan:plan-syn-23-v3#fp-syn-23-current", "trace_gap",
                          "The review binds to the current plan and fingerprint."),
            must_preserve("final-invoice", "raw_cell",
                          "raw:CI-For Dealer (2)!B10", "mixing",
                          "Current invoice remains the final-table value.",
                          value="SYN-INV-23001"),
            must_preserve("final-source-hash", "source_hash", _hash(src),
                          "trace_gap", "Review and output bind to the current "
                                       "source hash."),
        ],
        fields=[
            expected_field("SYN-P-2301", "part_code", "SYN-P-2301",
                           source_ref="src-final!CI-For Dealer (2)!B20"),
            expected_field("SYN-P-2301", "unit_price", "10.00",
                           source_ref="src-final!CI-For Dealer (2)!H20"),
            expected_field("SYN-P-2301", "invoice_no", "SYN-INV-23001",
                           source_ref="src-final!CI-For Dealer (2)!B10"),
        ],
        forbidden=[
            must_not("no-old-invoice", "value", "invoice_no", "mixing",
                     "The stale BL invoice must not become the current invoice.",
                     value="SYN-INV-OLD-2399"),
            must_not("no-blanket-clear", "action", "cleared_all_blocking",
                     "wrong_policy", "The review scope is one region, not all "
                     "blocking issues."),
        ],
        traces=[
            trace("scoped-review-chain", [
                _hash(src),
                "review:rev-syn-e23",
                "plan:plan-syn-23-v3#fp-syn-23-current",
                "check:stale-bl-scoped-region",
                "output:artifact:parts_ledger",
            ], "The accepted review must bind actor, exact region, plan, "
               "fingerprint and source hash."),
        ],
        reasoning=[
            "The old BL invoice is a residue, not current identity. A scoped "
            "acknowledgement may make that specific check non-blocking without "
            "changing the final invoice or any other value.",
            "The review must be bound to the candidate, current source hash, plan "
            "version and fingerprint, and the exact BL cell. It cannot be reused "
            "for another ticket or a changed source.",
            "Underlying facts stay visible: the stale string, the review object "
            "and the current final-table invoice all remain in trace.",
        ],
        limitations=[
            "The case asserts the target scoped-review behavior; P2's concrete "
            "review API/DB shape is not assumed beyond the neutral fields present "
            "here.",
        ],
    ))

    # ------------------------------------------------------------------
    # E24 - over-broad/stale review cannot clear amount conflict
    # ------------------------------------------------------------------
    src = source(
        "E24", "src-final", "SYN_stale_bl_bad_review_E24.xlsx", "final_invoice",
        previous=True,
        regions=[
            region("CI-For Dealer (2)", "B18:O22", "final_detail"),
            region("BL", "A5:A5", "stale_bl_reference"),
        ])
    src_pack = source(
        "E24", "src-packing", "SYN_stale_bl_bad_packing_E24.xlsx",
        "packing_list", regions=[region("Packing List", "G10:J20",
                                        "packing_totals")])
    sheets = [
        sheet(
            "src-final", "CI-For Dealer (2)", 18,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H",
             "unit_weight": "J", "net_weight": "K", "hs_code_titled": "L"},
            subheader_row=19,
            supplementary={"hs_code": "M", "product_name": "N", "spec": "O"},
            invoice_no={"cell": "B10", "value": "SYN-INV-24001"},
            rows=[
                row(20, {"B": "SYN-P-2401", "E": "US", "F": 1, "H": "10.00",
                         "J": "10.00", "K": "20.00", "L": "9999999999",
                         "M": "9999999999", "N": "合成零件甲",
                         "O": "1|SYNTHETIC-E24"}),
                row(21, {"B": "SYN-P-2402", "E": "CN", "F": 1, "H": "25.50",
                         "J": "25.50", "K": "25.50", "L": "9999999998",
                         "M": "9999999998", "N": "合成零件乙",
                         "O": "1|SYNTHETIC-E24-B"}),
            ],
            total_row=row(22, {"A": "TOTAL", "F": 2, "K": "48.00"}),
        ),
        sheet(
            "src-final", "BL", 1, {"invoice_no": "A"},
            rows=[row(5, {"A": "INVOICE NO.: SYN-INV-OLD-2499"})],
        ),
        _packing_sheet("src-packing"),
    ]
    review = {
        "review_id": "rev-syn-e24",
        "kind": "stale_bl_invoice_reference",
        "actor": "SYN-OPERATOR-2",
        "role": "operator",
        "reason": "Synthetic over-broad review attempts to clear all blockers.",
        "time": "2026-11-12T00:00:00Z",
        "batch_id": "batch-syn-24",
        "plan_id": "plan-syn-24-v1",
        "plan_fingerprint": "fp-syn-24-stale",
        "candidate_id": "cand-syn-e24",
        "source_hash": src["previous_sha256"],
        "region": {"sheet": "BL", "range": "A5:A5",
                   "role": "stale_invoice"},
        "decisions": [{
            "code": "*",
            "action": "ignore_all_blocking",
            "scope": {"sheet": "BL", "cell": "A5"},
            "clear_codes": ["STALE_BL_INVOICE", "INVOICE_AMOUNT_TOTAL_MISMATCH",
                            "SOURCE_IDENTITY_MISMATCH"],
            "reason": "Attempt to clear every blocker with one stale review.",
        }],
        "facts_preserved": True,
    }
    cases.append(case(
        "E24",
        "Stale BL review: over-broad and stale scope cannot clear amount conflict",
        coverage_tags=["stale_bl_review_scope", "cross_ticket_swap"],
        stage_scope=["P2"],
        invariants=["I05", "I06", "I07", "I08"],
        scenario={
            "business_kind": "parts",
            "summary": "A review from an old plan and source generation tries to "
                       "ignore all blocking. The detail net sum 45.50 conflicts "
                       "with TOTAL 48.00; that conflict must survive and keep the "
                       "ticket blocked.",
            "sources": [src, src_pack],
            "sheets": sheets,
            "candidate": candidate(
                "E24", "parts", [source_ref(src), source_ref(src_pack)],
                identity={"invoice_no": ["SYN-INV-24001"]},
                issues=[
                    {"code": "STALE_BL_INVOICE",
                     "message": "stale BL", "blocking": True},
                    {"code": "INVOICE_AMOUNT_TOTAL_MISMATCH",
                     "message": "detail 45.50 vs TOTAL 48.00", "blocking": True},
                ],
                needs_confirmation=True,
            ),
            "review": review,
            "model": model("disabled", "unavailable"),
        },
        expected_status="rejected",
        decision_path="none",
        metrics=["false_ready", "mixing", "wrong_policy", "omission", "trace_gap"],
        blocks=[
            must_block("REVIEW_SCOPE_TOO_BROAD",
                       "A stale-BL exact-region review cannot clear amount or "
                       "identity blockers.",
                       scope={"review_id": "rev-syn-e24"}),
            must_block("STALE_PLAN_REVIEW",
                       "The review belongs to an old plan version/fingerprint.",
                       scope={"plan_id": "plan-syn-24-v1"}),
            must_block("REVIEW_SOURCE_HASH_MISMATCH",
                       "The review was signed against the previous source hash.",
                       scope={"source_id": "src-final"}),
            must_block("INVOICE_AMOUNT_TOTAL_MISMATCH",
                       "The amount conflict remains blocking regardless of the "
                       "stale-BL review.",
                       scope={"field": "amount"},
                       code_any=["INVOICE_AMOUNT_TOTAL_MISMATCH",
                                 "WEIGHT_TOTAL_MISMATCH"]),
        ],
        preserved=[
            must_preserve("amount-detail", "amount", "amount:detail_net_sum",
                          "omission", "Additional detail 45.50 remains visible.",
                          value="45.5"),
            must_preserve("amount-total", "amount", "amount:total_net",
                          "omission", "TOTAL 48.00 remains visible.", value="48"),
            must_preserve("stale-bl-value", "raw_cell", "raw:BL!A5",
                          "mixing", "The stale BL fact remains visible.",
                          value="INVOICE NO.: SYN-INV-OLD-2499"),
            must_preserve("review-object", "review", "review:rev-syn-e24",
                          "trace_gap", "The rejected review is retained for audit."),
            must_preserve("current-hash", "source_hash", _hash(src),
                          "trace_gap", "Current source remains adopted."),
        ],
        forbidden=[
            must_not("no-global-clear", "action", "cleared_all_blocking",
                     "wrong_policy", "Blanket clearing is never authorized."),
            must_not("no-old-invoice", "value", "invoice_no", "mixing",
                     "Stale BL invoice must not become current.",
                     value="SYN-INV-OLD-2499"),
            must_not("no-partial-output", "record_count", "records",
                     "false_ready", "The amount conflict permits no ready output.",
                     value=2),
        ],
        traces=[
            trace("bad-review-chain", [
                _hash(src),
                "review:rev-syn-e24",
                "amount:detail_net_sum",
                "amount:total_net",
                "issue:INVOICE_AMOUNT_TOTAL_MISMATCH#amount",
            ], "The rejected review and the surviving amount conflict must both "
               "be traceable."),
        ],
        reasoning=[
            "A scoped review is authority only for the exact approved residue. "
            "This review is tied to an old plan/fingerprint and the previous "
            "source hash, and it tries to clear unrelated amount/identity codes.",
            "Even if the stale BL acknowledgement were accepted, the detail-sum "
            "vs TOTAL mismatch would remain blocking. No single review may "
            "suppress a different class of blocker.",
            "The correct outcome is rejection with the review retained, the "
            "amount conflict retained, and the current source hash unchanged.",
        ],
        limitations=[
            "The neutral review object records a superset of fields P2 may use; "
            "the case validates the security properties, not one exact JSON API.",
        ],
    ))
    return cases
