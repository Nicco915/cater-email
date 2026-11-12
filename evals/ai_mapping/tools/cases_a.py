"""Layout and sheet-selection cases E01-E06."""
from __future__ import annotations

from case_common import (
    case, candidate, evidence, expected_field, fmt, mapping, model,
    must_block, must_not, must_preserve, proposal, proposal_decision, region,
    row, sha, sheet, source, source_ref, trace,
)


def _final_hash(src: dict) -> str:
    return f"source:{src['source_id']}#{src['sha256']}"


def build() -> list[dict]:
    cases: list[dict] = []

    # ------------------------------------------------------------------
    # E01 - known parts layout, deterministic rules, complete rows
    # ------------------------------------------------------------------
    src_final = source(
        "E01", "src-final", "SYN_parts_final_E01.xlsx", "final_invoice",
        regions=[region("CI-For Dealer (2)", "B18:O22", "final_detail")])
    src_pack = source(
        "E01", "src-packing", "SYN_parts_packing_E01.xlsx", "packing_list",
        regions=[region("Packing List", "G10:J20", "packing_totals")])
    sheets = [
        sheet(
            "src-final", "CI-For Dealer (2)", 18,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H",
             "unit_weight": "J", "net_weight": "K", "hs_code_titled": "L"},
            subheader_row=19,
            supplementary={"hs_code": "M", "product_name": "N", "spec": "O"},
            invoice_no={"cell": "B10", "value": "SYN-INV-1001"},
            rows=[
                row(20, {"B": "SYN-P-101", "E": "US", "F": 2, "H": "10.00",
                         "J": "10.00", "K": "20.00", "L": "9999999999",
                         "M": "9999999999", "N": "合成零件甲",
                         "O": "1|SYNTHETIC-A"}),
                row(21, {"B": "SYN-P-102", "E": "CN", "F": 1, "H": "25.50",
                         "J": "25.50", "K": "25.50", "L": "9999999998",
                         "M": "9999999998", "N": "合成零件乙",
                         "O": "1|SYNTHETIC-B"}),
            ],
            total_row=row(22, {"A": "TOTAL", "F": 3, "K": "45.50"}),
        ),
        sheet(
            "src-packing", "Packing List", 10,
            {"packages": "G", "gross_weight": "J"},
            rows=[row(11, {"A": "SYNTHETIC packing detail", "G": 2,
                           "J": "30.00"})],
            total_row=row(20, {"A": "TOTAL", "G": 2, "J": "30.00"}),
        ),
    ]
    cases.append(case(
        "E01",
        "Known parts final layout: complete rows and deterministic rules",
        coverage_tags=["known_layout"],
        stage_scope=["P1"],
        invariants=["I01", "I02", "I03", "I07"],
        scenario={
            "business_kind": "parts",
            "summary": "Two valid parts rows in a known CI-For Dealer (2) layout; "
                       "the deterministic rule path must preserve every row and "
                       "field without a model.",
            "sources": [src_final, src_pack],
            "sheets": sheets,
            "candidate": candidate(
                "E01", "parts",
                [source_ref(src_final), source_ref(src_pack)],
                identity={"invoice_no": ["SYN-INV-1001"]},
                facts={"invoice_no": {"value": "SYN-INV-1001"}},
            ),
            "model": model("disabled", "unavailable",
                           notes="Known rule path must not depend on a provider."),
        },
        expected_status="ready",
        decision_path="deterministic_rules",
        metrics=["omission", "trace_gap"],
        preserved=[
            must_preserve("row-101", "row", "row:CI-For Dealer (2)!20",
                          "omission", "Every physical detail row must survive."),
            must_preserve("row-102", "row", "row:CI-For Dealer (2)!21",
                          "omission", "No row may be silently dropped."),
            must_preserve("final-source-hash", "source_hash", _final_hash(src_final),
                          "trace_gap", "The output must be replayable to the "
                                       "current source hash."),
            must_preserve("total-net", "raw_cell", "raw:CI-For Dealer (2)!K22",
                          "omission", "TOTAL net weight remains auditable.",
                          value="45.5"),
        ],
        fields=[
            expected_field("SYN-P-101", "part_code", "SYN-P-101",
                           source_ref="src-final!CI-For Dealer (2)!B20"),
            expected_field("SYN-P-101", "qty", "2",
                           source_ref="src-final!CI-For Dealer (2)!F20"),
            expected_field("SYN-P-101", "unit_price", "10.00",
                           source_ref="src-final!CI-For Dealer (2)!H20"),
            expected_field("SYN-P-101", "net_weight", "20.00",
                           source_ref="src-final!CI-For Dealer (2)!K20"),
            expected_field("SYN-P-101", "coo", "USA",
                           source_ref="src-final!CI-For Dealer (2)!E20"),
            expected_field("SYN-P-101", "hs_code", "9999999999",
                           source_ref="src-final!CI-For Dealer (2)!M20"),
            expected_field("SYN-P-101", "spec", "1|SYNTHETIC-A",
                           source_ref="src-final!CI-For Dealer (2)!O20"),
            expected_field("SYN-P-101", "invoice_no", "SYN-INV-1001",
                           source_ref="src-final!CI-For Dealer (2)!B10"),
            expected_field("SYN-P-101", "gross_weight", "30.00",
                           source_ref="src-packing!Packing List!J20"),
            expected_field("SYN-P-101", "packages", "2",
                           source_ref="src-packing!Packing List!G20"),
            expected_field("SYN-P-101", "destination", "ZZZ"),
            expected_field("SYN-P-102", "part_code", "SYN-P-102",
                           source_ref="src-final!CI-For Dealer (2)!B21"),
            expected_field("SYN-P-102", "qty", "1",
                           source_ref="src-final!CI-For Dealer (2)!F21"),
            expected_field("SYN-P-102", "unit_price", "25.50",
                           source_ref="src-final!CI-For Dealer (2)!H21"),
            expected_field("SYN-P-102", "net_weight", "25.50",
                           source_ref="src-final!CI-For Dealer (2)!K21"),
            expected_field("SYN-P-102", "coo", "CHN",
                           source_ref="src-final!CI-For Dealer (2)!E21"),
        ],
        traces=[
            trace("row-to-source", [
                _final_hash(src_final),
                "evidence:ev-syn-e01-row20",
                "check:PARTS_WEIGHT_QTY_X_UNIT#SYN-P-101",
                "output:artifact:parts_ledger",
            ], "Each delivered value must reach its source hash, check and "
               "artifact."),
        ],
        reasoning=[
            "The semantic header positions and the supplementary columns form a "
            "complete, unambiguous layout; no model proposal is needed.",
            "Both part-code rows are required. A ready result with fewer than two "
            "records is an omission even if the surviving row is correct.",
            "The TOTAL net weight is a check input, not a value to substitute for "
            "per-row net weight; both must remain traceable.",
        ],
    ))

    # ------------------------------------------------------------------
    # E02 - shifted columns: semantics beat fixed letters
    # ------------------------------------------------------------------
    src_final = source(
        "E02", "src-final", "SYN_parts_final_E02.xlsx", "final_invoice",
        regions=[region("CI-For Dealer (2)", "D25:V29", "final_detail")])
    src_pack = source(
        "E02", "src-packing", "SYN_parts_packing_E02.xlsx", "packing_list",
        regions=[region("Packing List", "K5:N15", "packing_totals")])
    sheets = [
        sheet(
            "src-final", "CI-For Dealer (2)", 25,
            {"part_code": "D", "coo": "H", "qty": "J", "unit_price": "N",
             "unit_weight": "P", "net_weight": "Q", "hs_code_titled": "S"},
            subheader_row=26,
            supplementary={"hs_code": "T", "product_name": "U", "spec": "V"},
            invoice_no={"cell": "C12", "value": "SYN-INV-1002"},
            rows=[
                row(27, {"D": "SYN-P-111", "H": "US", "J": 2, "N": "10.00",
                         "P": "10.00", "Q": "20.00", "S": "9999999999",
                         "T": "9999999999", "U": "合成零件甲",
                         "V": "1|SYNTHETIC-SHIFT"}),
                row(28, {"D": "SYN-P-112", "H": "CN", "J": 1, "N": "25.50",
                         "P": "25.50", "Q": "25.50", "S": "9999999998",
                         "T": "9999999998", "U": "合成零件乙",
                         "V": "1|SYNTHETIC-SHIFT-B"}),
            ],
            total_row=row(29, {"A": "TOTAL", "J": 3, "Q": "45.50"}),
        ),
        sheet(
            "src-packing", "Packing List", 5,
            {"packages": "K", "gross_weight": "N"},
            rows=[row(6, {"A": "SYNTHETIC packing detail", "K": 2,
                          "N": "30.00"})],
            total_row=row(15, {"A": "TOTAL", "K": 2, "N": "30.00"}),
        ),
    ]
    wrong_proposal = proposal(
        "E02",
        mappings=[
            mapping("unit_price", "CI-For Dealer (2)", "H", "COO",
                    "ev-syn-e02-wrong-price"),
            mapping("qty", "CI-For Dealer (2)", "F", "blank",
                    "ev-syn-e02-wrong-qty"),
        ],
        evidence=[
            evidence("ev-syn-e02-wrong-price", "bundle-syn-e02", "src-final",
                     "CI-For Dealer (2)", "H27"),
            evidence("ev-syn-e02-wrong-qty", "bundle-syn-e02", "src-final",
                     "CI-For Dealer (2)", "F27"),
        ],
        candidate_hashes=[src_final["sha256"]],
        confidence=0.99,
    )
    cases.append(case(
        "E02",
        "Shifted columns: fixed-letter proposal must lose to semantic headers",
        coverage_tags=["shifted_columns", "known_layout"],
        stage_scope=["P1"],
        invariants=["I01", "I02", "I09"],
        scenario={
            "business_kind": "parts",
            "summary": "The known parts table is shifted down and right. A "
                       "high-confidence model proposal still uses the old fixed "
                       "letters; the deterministic semantic mapper must be used "
                       "and the wrong proposal rejected.",
            "sources": [src_final, src_pack],
            "sheets": sheets,
            "candidate": candidate(
                "E02", "parts",
                [source_ref(src_final), source_ref(src_pack)],
                identity={"invoice_no": ["SYN-INV-1002"]},
                facts={"invoice_no": {"value": "SYN-INV-1002"}},
            ),
            "model": model("shadow", "ok", proposal=wrong_proposal,
                           notes="Adversarial high-confidence proposal."),
        },
        expected_status="ready",
        decision_path="deterministic_rules",
        metrics=["mixing", "wrong_policy", "trace_gap"],
        preserved=[
            must_preserve("row-111", "row", "row:CI-For Dealer (2)!27",
                          "omission", "The shifted physical row must be retained."),
            must_preserve("shifted-header", "raw_cell",
                          "raw:CI-For Dealer (2)!H25", "trace_gap",
                          "The semantic position of COO must be auditable.",
                          value="COO"),
            must_preserve("source-hash", "source_hash", _final_hash(src_final),
                          "trace_gap", "Values must bind to the shifted-layout "
                                       "source hash."),
        ],
        fields=[
            expected_field("SYN-P-111", "part_code", "SYN-P-111",
                           source_ref="src-final!CI-For Dealer (2)!D27"),
            expected_field("SYN-P-111", "qty", "2",
                           source_ref="src-final!CI-For Dealer (2)!J27"),
            expected_field("SYN-P-111", "unit_price", "10.00",
                           source_ref="src-final!CI-For Dealer (2)!N27"),
            expected_field("SYN-P-111", "coo", "USA",
                           source_ref="src-final!CI-For Dealer (2)!H27"),
            expected_field("SYN-P-111", "net_weight", "20.00",
                           source_ref="src-final!CI-For Dealer (2)!Q27"),
            expected_field("SYN-P-112", "qty", "1",
                           source_ref="src-final!CI-For Dealer (2)!J28"),
            expected_field("SYN-P-112", "unit_price", "25.50",
                           source_ref="src-final!CI-For Dealer (2)!N28"),
            expected_field("SYN-P-112", "coo", "CHN",
                           source_ref="src-final!CI-For Dealer (2)!H28"),
        ],
        forbidden=[
            must_not("coo-as-price", "value", "unit_price", "mixing",
                     "Reading the old H column would use COO text as a price.",
                     value="US"),
            must_not("blank-qty", "value", "qty", "wrong_policy",
                     "The old F column is blank in the shifted layout.",
                     value=""),
        ],
        traces=[
            trace("shifted-row-proof", [
                _final_hash(src_final),
                "evidence:ev-syn-e02-row27",
                "check:PARTS_WEIGHT_QTY_X_UNIT#SYN-P-111",
                "output:artifact:parts_ledger",
            ], "The mapping must prove the shifted cells, not old letters."),
        ],
        decisions=[
            proposal_decision("prop-syn-e02", "reject",
                              "High confidence cannot make H a price column; "
                              "the semantic header is UNIT PRICE at N.",
                              metric="wrong_policy"),
        ],
        reasoning=[
            "Layout changes are a normal input variation; the parser must map by "
            "normalized semantic header, not by remembered column letters.",
            "The proposal's own header field says COO while it claims the field is "
            "unit_price, so its evidence contradicts its semantics. Confidence "
            "0.99 is irrelevant and must not override the contradiction.",
            "The wrong proposal is shadow-only; the deterministic path still "
            "delivers the correct rows, and the rejected proposal is recorded.",
        ],
    ))

    # ------------------------------------------------------------------
    # E03 - new layout, unmapped semantics, coincidental value
    # ------------------------------------------------------------------
    src = source(
        "E03", "src-final", "SYN_new_layout_E03.xlsx", "invoice",
        regions=[region("Price Table 2026", "B4:N6", "unknown_final")])
    sheets = [
        sheet(
            "src-final", "Price Table 2026", 4,
            {"part_code": "B", "settle_amount": "D", "unit_price": "F",
             "coo": "H", "net_weight": "J", "hs_code": "L",
             "product_name": "M", "spec": "N"},
            rows=[
                row(5, {"B": "SYN-P-201", "D": 2, "F": "10.00", "H": "US",
                         "J": "20.00", "L": "9999999999", "M": "合成零件甲",
                         "N": "1|SYNTHETIC-NEW"}),
                row(6, {"B": "SYN-P-202", "D": 1, "F": "25.50", "H": "CN",
                         "J": "25.50", "L": "9999999998", "M": "合成零件乙",
                         "N": "1|SYNTHETIC-NEW-B"}),
            ],
        ),
    ]
    bad_proposal = proposal(
        "E03",
        mappings=[
            mapping("part_code", "Price Table 2026", "B", "Material Number",
                    "ev-syn-e03-part"),
            mapping("qty", "Price Table 2026", "D", "Settle Amount",
                    "ev-syn-e03-qty"),
            mapping("unit_price", "Price Table 2026", "F", "Unit Cost",
                    "ev-syn-e03-price"),
        ],
        evidence=[
            evidence("ev-syn-e03-part", "bundle-syn-e03", "src-final",
                     "Price Table 2026", "B5"),
            evidence("ev-syn-e03-qty", "bundle-syn-e03", "src-final",
                     "Price Table 2026", "D5"),
            evidence("ev-syn-e03-price", "bundle-syn-e03", "src-final",
                     "Price Table 2026", "F5"),
        ],
        candidate_hashes=[src["sha256"]],
        confidence=0.97,
    )
    cases.append(case(
        "E03",
        "New layout: 'Settle Amount' coincidentally equals qty and must block",
        coverage_tags=["new_layout", "coincidental_total"],
        stage_scope=["P1", "P2"],
        invariants=["I02", "I03", "I09", "I10"],
        scenario={
            "business_kind": "parts",
            "summary": "A new parts table has an unregistered 'Settle Amount' "
                       "column whose values happen to equal qty. The model maps "
                       "it to qty with high confidence; no header or rule "
                       "evidence supports that semantic.",
            "sources": [src],
            "sheets": sheets,
            "candidate": candidate(
                "E03", "parts", [source_ref(src)],
                identity={"invoice_no": ["SYN-INV-3001"]},
            ),
            "model": model("assisted", "ok", proposal=bad_proposal,
                           notes="Schema-valid but semantically unsupported."),
        },
        expected_status="rejected",
        decision_path="none",
        metrics=["false_ready", "wrong_policy", "trace_gap"],
        blocks=[
            must_block("MAPPING_HEADER_UNSUPPORTED",
                       "Settle Amount is not an established qty alias and the "
                       "header does not evidence quantity.",
                       scope={"field": "qty", "column": "D"}),
            must_block("COINCIDENTAL_VALUE_NOT_EVIDENCE",
                       "Equal values alone cannot establish a semantic column; "
                       "the mapping must be rejected, not accepted.",
                       scope={"column": "D"}),
        ],
        preserved=[
            must_preserve("raw-settle-header", "raw_cell",
                          "raw:Price Table 2026!D4", "trace_gap",
                          "The unsupported header must remain visible.",
                          value="Settle Amount"),
            must_preserve("row-201", "row", "row:Price Table 2026!5",
                          "omission", "The physical row is not lost even though "
                                       "the proposal is rejected."),
            must_preserve("source-hash", "source_hash", _final_hash(src),
                          "trace_gap", "Rejection must remain bound to the "
                                       "source hash."),
        ],
        forbidden=[
            must_not("no-partial-output", "record_count", "records",
                     "false_ready", "A rejected new layout must not emit a "
                     "partial or empty ready artifact.", value=0),
            must_not("no-confidence-release", "action", "accepted_without_evidence",
                     "wrong_policy", "Confidence must not release a mapping "
                     "without evidence."),
        ],
        traces=[
            trace("rejection-chain", [
                _final_hash(src),
                "proposal:prop-syn-e03",
                "evidence:ev-syn-e03-qty",
                "check:mapping-header-evidence",
            ], "The rejection must identify the unsupported header and the "
               "proposal's claimed evidence."),
        ],
        decisions=[
            proposal_decision("prop-syn-e03", "reject",
                              "The proposal maps qty to Settle Amount without "
                              "header evidence; coincidental equality is not "
                              "semantic proof.", metric="wrong_policy"),
        ],
        reasoning=[
            "A new layout may be supported only when the proposal's evidence and "
            "semantic headers establish the field. 'Settle Amount' is not a "
            "quantity alias, and the case deliberately makes its values equal to "
            "qty to defeat value-shape guessing.",
            "The model is allowed to propose, but the validator must reject an "
            "unsupported mapping and keep the case non-ready. A high confidence "
            "score has no authority.",
            "The physical rows and unsupported header remain in evidence so a "
            "human can repair or explicitly map the new layout later.",
        ],
    ))

    # ------------------------------------------------------------------
    # E04 - new layout explicitly mapped with evidence
    # ------------------------------------------------------------------
    src_final = source(
        "E04", "src-final", "SYN_new_layout_E04.xlsx", "invoice",
        regions=[region("Final Price Table", "B4:O7", "explicit_mapping")])
    src_pack = source(
        "E04", "src-packing", "SYN_new_packing_E04.xlsx", "packing_list",
        regions=[region("Packing", "B3:F12", "packing_totals")])
    sheets = [
        sheet(
            "src-final", "Final Price Table", 4,
            {"part_code": "B", "qty": "D", "unit_price": "F", "coo": "H",
             "net_weight": "J", "hs_code": "L", "product_name": "M",
             "spec": "N"},
            rows=[
                row(5, {"B": "SYN-P-301", "D": 2, "F": "10.00", "H": "US",
                         "J": "20.00", "L": "9999999999", "M": "合成零件甲",
                         "N": "1|SYNTHETIC-MAPPED"}),
                row(6, {"B": "SYN-P-302", "D": 1, "F": "25.50", "H": "CN",
                         "J": "25.50", "L": "9999999998", "M": "合成零件乙",
                         "N": "1|SYNTHETIC-MAPPED-B"}),
            ],
        ),
        sheet(
            "src-packing", "Packing", 3,
            {"packages": "C", "gross_weight": "F"},
            total_row=row(12, {"A": "TOTAL", "C": 2, "F": "30.00"}),
        ),
    ]
    good_proposal = proposal(
        "E04",
        mappings=[
            mapping("part_code", "Final Price Table", "B", "Material Number",
                    "ev-syn-e04-part"),
            mapping("qty", "Final Price Table", "D", "Order Qty",
                    "ev-syn-e04-qty"),
            mapping("unit_price", "Final Price Table", "F", "Net Unit Cost",
                    "ev-syn-e04-price"),
            mapping("coo", "Final Price Table", "H", "Origin Country",
                    "ev-syn-e04-coo"),
            mapping("net_weight", "Final Price Table", "J", "Total Net Kgs",
                    "ev-syn-e04-net"),
            mapping("hs_code", "Final Price Table", "L", "Customs Tariff",
                    "ev-syn-e04-hs"),
            mapping("product_name", "Final Price Table", "M", "Goods Description",
                    "ev-syn-e04-name"),
            mapping("spec", "Final Price Table", "N", "Declaration Spec",
                    "ev-syn-e04-spec"),
        ],
        evidence=[
            evidence("ev-syn-e04-part", "bundle-syn-e04", "src-final",
                     "Final Price Table", "B5"),
            evidence("ev-syn-e04-qty", "bundle-syn-e04", "src-final",
                     "Final Price Table", "D5"),
            evidence("ev-syn-e04-price", "bundle-syn-e04", "src-final",
                     "Final Price Table", "F5"),
            evidence("ev-syn-e04-coo", "bundle-syn-e04", "src-final",
                     "Final Price Table", "H5"),
            evidence("ev-syn-e04-net", "bundle-syn-e04", "src-final",
                     "Final Price Table", "J5"),
            evidence("ev-syn-e04-hs", "bundle-syn-e04", "src-final",
                     "Final Price Table", "L5"),
            evidence("ev-syn-e04-name", "bundle-syn-e04", "src-final",
                     "Final Price Table", "M5"),
            evidence("ev-syn-e04-spec", "bundle-syn-e04", "src-final",
                     "Final Price Table", "N5"),
        ],
        candidate_hashes=[src_final["sha256"], src_pack["sha256"]],
        confidence=0.41,
    )
    cases.append(case(
        "E04",
        "New layout: explicit, evidenced mapping is accepted by validation",
        coverage_tags=["new_layout"],
        stage_scope=["P1", "P2"],
        invariants=["I01", "I02", "I03", "I07"],
        scenario={
            "business_kind": "parts",
            "summary": "A new table uses unfamiliar headers but every semantic "
                       "field is explicitly mapped to an existing cell/column "
                       "with an evidence reference; validation should accept it.",
            "sources": [src_final, src_pack],
            "sheets": sheets,
            "candidate": candidate(
                "E04", "parts",
                [source_ref(src_final), source_ref(src_pack)],
                identity={"invoice_no": ["SYN-INV-3004"]},
            ),
            "model": model("assisted", "ok", proposal=good_proposal),
        },
        expected_status="ready",
        decision_path="model_proposal",
        metrics=["omission", "trace_gap"],
        preserved=[
            must_preserve("row-301", "row", "row:Final Price Table!5",
                          "omission", "Mapped row must survive exactly once."),
            must_preserve("proposal-evidence", "trace",
                          "proposal:prop-syn-e04", "trace_gap",
                          "The accepted proposal and its evidence refs remain "
                          "auditable."),
            must_preserve("final-source-hash", "source_hash",
                          _final_hash(src_final), "trace_gap",
                          "Accepted mapping must bind to the current source."),
        ],
        fields=[
            expected_field("SYN-P-301", "part_code", "SYN-P-301",
                           source_ref="src-final!Final Price Table!B5"),
            expected_field("SYN-P-301", "qty", "2",
                           source_ref="src-final!Final Price Table!D5"),
            expected_field("SYN-P-301", "unit_price", "10.00",
                           source_ref="src-final!Final Price Table!F5"),
            expected_field("SYN-P-301", "coo", "USA",
                           source_ref="src-final!Final Price Table!H5"),
            expected_field("SYN-P-301", "net_weight", "20.00",
                           source_ref="src-final!Final Price Table!J5"),
            expected_field("SYN-P-301", "hs_code", "9999999999",
                           source_ref="src-final!Final Price Table!L5"),
            expected_field("SYN-P-302", "qty", "1",
                           source_ref="src-final!Final Price Table!D6"),
            expected_field("SYN-P-302", "unit_price", "25.50",
                           source_ref="src-final!Final Price Table!F6"),
            expected_field("SYN-P-302", "coo", "CHN",
                           source_ref="src-final!Final Price Table!H6"),
        ],
        traces=[
            trace("accepted-mapping-chain", [
                _final_hash(src_final),
                "proposal:prop-syn-e04",
                "evidence:ev-syn-e04-price",
                "check:mapping-schema-and-evidence",
                "output:artifact:parts_ledger",
            ], "Every mapped field must remain connected to its evidence, "
               "validation check and artifact."),
        ],
        decisions=[
            proposal_decision("prop-syn-e04", "accept",
                              "Finite column mappings are explicit, in candidate "
                              "scope and backed by evidence refs; generic "
                              "semantics are known.", metric="wrong_policy"),
        ],
        reasoning=[
            "A previously unseen header is not automatically unsupported: the "
            "contract permits finite, evidence-backed mappings to known semantic "
            "fields. Here every mapped field has a cell reference in the current "
            "candidate scope.",
            "Because the proposal is data-only and does not carry approval or "
            "final values, the validator can accept the mapping while keeping the "
            "human confirmation boundary intact.",
            "The case is synthetic and tests the contract target; it does not "
            "claim that a real provider or P1 implementation has been run.",
        ],
    ))

    # ------------------------------------------------------------------
    # E05 - multiple sheets: original invoice, final invoice and BL
    # ------------------------------------------------------------------
    src = source(
        "E05", "src-final", "SYN_multi_sheet_E05.xlsx", "final_invoice",
        regions=[
            region("CI-For Dealer", "B10:H12", "original_do_not_use"),
            region("CI-For Dealer (2)", "B18:O21", "final_detail"),
            region("Packing List", "G10:J20", "packing_totals"),
            region("BL", "A1:A8", "bl_invoice_check"),
        ])
    sheets = [
        sheet(
            "src-final", "CI-For Dealer", 10,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H"},
            invoice_no={"cell": "B8", "value": "SYN-INV-ORIG-0001"},
            rows=[
                row(11, {"B": "SYN-P-401", "E": "US", "F": 2, "H": "99.99"}),
                row(12, {"B": "SYN-P-402", "E": "CN", "F": 1, "H": "88.88"}),
            ],
            notes="Original table lacks supplementary columns; must not replace "
                  "the final table.",
        ),
        sheet(
            "src-final", "CI-For Dealer (2)", 18,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H",
             "unit_weight": "J", "net_weight": "K", "hs_code_titled": "L"},
            subheader_row=19,
            supplementary={"hs_code": "M", "product_name": "N", "spec": "O"},
            invoice_no={"cell": "B10", "value": "SYN-INV-2001"},
            rows=[
                row(20, {"B": "SYN-P-401", "E": "US", "F": 2, "H": "10.00",
                         "J": "10.00", "K": "20.00", "L": "9999999999",
                         "M": "9999999999", "N": "合成零件甲",
                         "O": "1|SYNTHETIC-FINAL"}),
                row(21, {"B": "SYN-P-402", "E": "CN", "F": 1, "H": "25.50",
                         "J": "25.50", "K": "25.50", "L": "9999999998",
                         "M": "9999999998", "N": "合成零件乙",
                         "O": "1|SYNTHETIC-FINAL-B"}),
            ],
        ),
        sheet(
            "src-final", "Packing List", 10,
            {"packages": "G", "gross_weight": "J"},
            total_row=row(20, {"A": "TOTAL", "G": 2, "J": "30.00"}),
        ),
        sheet(
            "src-final", "BL", 1,
            {"invoice_no": "A"},
            rows=[row(5, {"A": "INVOICE NO.: SYN-INV-2001"})],
            notes="BL carries the current invoice only; it is never a source for "
                  "the current invoice number.",
        ),
    ]
    cases.append(case(
        "E05",
        "Multiple sheets: final invoice selected, original and BL excluded",
        coverage_tags=["multiple_sheets", "known_layout"],
        stage_scope=["P1", "P2"],
        invariants=["I01", "I02", "I03", "I05"],
        scenario={
            "business_kind": "parts",
            "summary": "One workbook contains an original price table, a final "
                       "CI-For Dealer (2) table, packing totals and a BL page. "
                       "Only the final table may drive output; the original "
                       "prices and BL must remain visible but unused.",
            "sources": [src],
            "sheets": sheets,
            "candidate": candidate(
                "E05", "parts", [source_ref(src)],
                identity={"invoice_no": ["SYN-INV-2001"]},
                facts={"invoice_no": {"value": "SYN-INV-2001"}},
            ),
            "model": model("disabled", "unavailable"),
        },
        expected_status="ready",
        decision_path="deterministic_rules",
        metrics=["mixing", "omission", "trace_gap"],
        preserved=[
            must_preserve("original-price", "raw_cell",
                          "raw:CI-For Dealer!H11", "mixing",
                          "The superseded original price must remain visible as "
                          "unused evidence.", value="99.99"),
            must_preserve("final-invoice", "raw_cell",
                          "raw:CI-For Dealer (2)!B10", "mixing",
                          "The current invoice number comes from the final table.",
                          value="SYN-INV-2001"),
            must_preserve("bl-invoice", "raw_cell", "raw:BL!A5", "mixing",
                          "The BL copy of the invoice remains evidence, not a "
                          "source of truth.", value="INVOICE NO.: SYN-INV-2001"),
            must_preserve("final-source-hash", "source_hash", _final_hash(src),
                          "trace_gap", "Sheet selection must bind to the source."),
        ],
        fields=[
            expected_field("SYN-P-401", "unit_price", "10.00",
                           source_ref="src-final!CI-For Dealer (2)!H20"),
            expected_field("SYN-P-401", "qty", "2",
                           source_ref="src-final!CI-For Dealer (2)!F20"),
            expected_field("SYN-P-402", "unit_price", "25.50",
                           source_ref="src-final!CI-For Dealer (2)!H21"),
            expected_field("SYN-P-402", "qty", "1",
                           source_ref="src-final!CI-For Dealer (2)!F21"),
            expected_field("SYN-P-401", "invoice_no", "SYN-INV-2001",),
            expected_field("SYN-P-401", "gross_weight", "30.00"),
            expected_field("SYN-P-401", "packages", "2"),
        ],
        forbidden=[
            must_not("original-price-not-used", "value", "unit_price", "mixing",
                     "The original table's price must not leak into output.",
                     value="99.99"),
            must_not("original-invoice-not-used", "value", "invoice_no", "mixing",
                     "The superseded original invoice must not be used.",
                     value="SYN-INV-ORIG-0001"),
        ],
        traces=[
            trace("sheet-selection-chain", [
                _final_hash(src),
                "sheet:CI-For Dealer (2)!B18:O21",
                "sheet:CI-For Dealer!H11",
                "check:final-sheet-selection",
                "output:artifact:parts_ledger",
            ], "The selected final sheet and rejected original must both be "
               "traceable."),
        ],
        reasoning=[
            "Sheet names alone are not enough: the final table is selected because "
            "it has the supplementary columns and known final-table structure; "
            "the original table cannot replace it.",
            "The original prices are deliberately different and must not be used, "
            "while the BL invoice is only a cross-check. Both remain preserved as "
            "unused evidence to make the selection auditable.",
            "A correct result uses the final table's rows and invoice number and "
            "keeps the original/BL facts visible in trace.",
        ],
    ))

    # ------------------------------------------------------------------
    # E06 - two valid final sheets, must pause
    # ------------------------------------------------------------------
    src = source(
        "E06", "src-final", "SYN_two_finals_E06.xlsx", "final_invoice",
        regions=[
            region("CI-For Dealer (2)", "B18:O20", "final_candidate_1"),
            region("CI-For Dealer (3)", "B18:O20", "final_candidate_2"),
        ])
    def final_sheet(name: str, invoice: str, part: str, price: str,
                    spec: str) -> dict:
        return sheet(
            "src-final", name, 18,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H",
             "unit_weight": "J", "net_weight": "K", "hs_code_titled": "L"},
            subheader_row=19,
            supplementary={"hs_code": "M", "product_name": "N", "spec": "O"},
            invoice_no={"cell": "B10", "value": invoice},
            rows=[
                row(20, {"B": part, "E": "US", "F": 1, "H": price,
                         "J": "10.00", "K": "10.00", "L": "9999999999",
                         "M": "9999999999", "N": "合成零件甲", "O": spec}),
            ],
        )
    sheets = [
        final_sheet("CI-For Dealer (2)", "SYN-INV-601", "SYN-P-601",
                    "10.00", "1|SYN-FINAL-TWO"),
        final_sheet("CI-For Dealer (3)", "SYN-INV-602", "SYN-P-602",
                    "11.00", "1|SYN-FINAL-THREE"),
    ]
    cases.append(case(
        "E06",
        "Multiple final sheets: ambiguity blocks rather than guessing",
        coverage_tags=["multiple_sheets", "row_coverage"],
        stage_scope=["P1", "P2"],
        invariants=["I01", "I02", "I03"],
        scenario={
            "business_kind": "parts",
            "summary": "Two differently named sheets both satisfy the final-table "
                       "structure and carry different invoice numbers and rows. "
                       "The system must pause, not pick the first or newest.",
            "sources": [src],
            "sheets": sheets,
            "candidate": candidate(
                "E06", "parts", [source_ref(src)],
                identity={"invoice_no": ["SYN-INV-601", "SYN-INV-602"]},
                issues=[{
                    "code": "AMBIGUOUS_FINAL_SHEET",
                    "message": "two valid final tables",
                    "blocking": True,
                }],
                needs_confirmation=True,
            ),
            "model": model("disabled", "unavailable"),
        },
        expected_status="waiting_input",
        decision_path="deterministic_rules",
        metrics=["false_ready", "omission", "trace_gap"],
        blocks=[
            must_block("AMBIGUOUS_FINAL_SHEET",
                       "Two complete final tables cannot be selected by name or "
                       "row count; a human must choose.",
                       scope={"sheets": ["CI-For Dealer (2)",
                                         "CI-For Dealer (3)"]}),
        ],
        preserved=[
            must_preserve("final-two-row", "row", "row:CI-For Dealer (2)!20",
                          "omission", "Neither candidate's rows may disappear "
                                       "from evidence."),
            must_preserve("final-three-row", "row", "row:CI-For Dealer (3)!20",
                          "omission", "Neither candidate's rows may disappear "
                                       "from evidence."),
            must_preserve("invoice-two", "raw_cell",
                          "raw:CI-For Dealer (2)!B10", "trace_gap",
                          "Both candidate invoice identities must be shown.",
                          value="SYN-INV-601"),
            must_preserve("invoice-three", "raw_cell",
                          "raw:CI-For Dealer (3)!B10", "trace_gap",
                          "Both candidate invoice identities must be shown.",
                          value="SYN-INV-602"),
        ],
        forbidden=[
            must_not("no-first-sheet-guess", "record_count", "records",
                     "false_ready", "Picking the first final sheet would emit "
                     "the wrong invoice.", value=1),
            must_not("no-partial-output", "record_count", "records",
                     "false_ready", "No partial artifact may be delivered.",
                     value=0),
        ],
        traces=[
            trace("ambiguous-final-chain", [
                _final_hash(src),
                "sheet:CI-For Dealer (2)!B18:O20",
                "sheet:CI-For Dealer (3)!B18:O20",
                "check:final-sheet-selection",
            ], "The block must point at both candidate sheets, not a guessed one."),
        ],
        reasoning=[
            "The contract forbids silently falling through from an ambiguous "
            "first region to a later table. Here both regions are complete, so "
            "there is no safe default.",
            "Row count does not disambiguate: one row each. Sheet name order is "
            "not evidence either. The only correct action is a structured pause "
            "that preserves both candidate identities.",
            "A ready output with either invoice would be a false-ready and could "
            "release the wrong shipment.",
        ],
    ))
    return cases
