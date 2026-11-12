"""Coverage, identity and machine-history cases E07-E12."""
from __future__ import annotations

from case_common import (
    case, candidate, expected_field, fmt, model, must_block, must_not,
    must_preserve, region, row, sheet, source, source_ref, trace,
)


def _hash(src: dict) -> str:
    return f"source:{src['source_id']}#{src['sha256']}"


def build() -> list[dict]:
    cases: list[dict] = []

    # ------------------------------------------------------------------
    # E07 - a part-code row with blank qty must block, not be dropped
    # ------------------------------------------------------------------
    src = source(
        "E07", "src-final", "SYN_parts_missing_qty_E07.xlsx", "final_invoice",
        regions=[region("CI-For Dealer (2)", "B18:O22", "final_detail")])
    sheets = [
        sheet(
            "src-final", "CI-For Dealer (2)", 18,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H",
             "unit_weight": "J", "net_weight": "K", "hs_code_titled": "L"},
            subheader_row=19,
            supplementary={"hs_code": "M", "product_name": "N", "spec": "O"},
            invoice_no={"cell": "B10", "value": "SYN-INV-7001"},
            rows=[
                row(20, {"B": "SYN-P-701", "E": "US", "F": 2, "H": "10.00",
                         "J": "10.00", "K": "20.00", "L": "9999999999",
                         "M": "9999999999", "N": "合成零件甲",
                         "O": "1|SYNTHETIC-E07"}),
                row(21, {"B": "SYN-P-702", "E": "CN", "F": 1, "H": "25.50",
                         "J": "25.50", "K": "25.50", "L": "9999999998",
                         "M": "9999999998", "N": "合成零件乙",
                         "O": "1|SYNTHETIC-E07-B"}),
                row(22, {"B": "SYN-P-703", "E": "US", "F": None,
                         "H": "12.00", "J": "12.00", "K": "12.00",
                         "L": "9999999999", "M": "9999999999",
                         "N": "合成零件丙", "O": "1|SYNTHETIC-E07-C"}),
            ],
            total_row=row(23, {"A": "TOTAL", "F": 3, "K": "57.50"}),
        ),
    ]
    cases.append(case(
        "E07",
        "Row coverage: blank qty on a part-code row blocks the whole ticket",
        coverage_tags=["row_coverage"],
        stage_scope=["P1"],
        invariants=["I03", "I04", "I06"],
        scenario={
            "business_kind": "parts",
            "summary": "Three physical detail rows exist; the third has a part "
                       "code but a blank quantity. The row must not vanish into a "
                       "two-row success.",
            "sources": [src],
            "sheets": sheets,
            "candidate": candidate(
                "E07", "parts", [source_ref(src)],
                identity={"invoice_no": ["SYN-INV-7001"]},
                issues=[{"code": "INVALID_DETAIL_ROW",
                         "message": "row 22 qty blank", "blocking": True}],
                needs_confirmation=True,
            ),
            "model": model("disabled", "unavailable"),
        },
        expected_status="waiting_input",
        decision_path="deterministic_rules",
        metrics=["false_ready", "omission", "trace_gap"],
        blocks=[
            must_block("INVALID_DETAIL_ROW",
                       "A product row with a part code and unusable qty must be "
                       "reported as blocking; it cannot be silently skipped.",
                       scope={"record_key": "SYN-P-703"}),
        ],
        preserved=[
            must_preserve("row-701", "row", "row:CI-For Dealer (2)!20",
                          "omission", "Valid rows remain visible."),
            must_preserve("row-702", "row", "row:CI-For Dealer (2)!21",
                          "omission", "Valid rows remain visible."),
            must_preserve("row-703", "row", "row:CI-For Dealer (2)!22",
                          "omission", "The invalid row identity must be reported, "
                                       "not lost."),
            must_preserve("blank-qty-cell", "raw_cell",
                          "raw:CI-For Dealer (2)!F22", "omission",
                          "The exact offending cell is needed for repair."),
            must_preserve("detail-count", "record_count",
                          "attempted_rows:3", "omission",
                          "The evaluator must retain the attempted row count.",
                          value=3),
        ],
        forbidden=[
            must_not("no-two-row-partial", "record_count", "records",
                     "false_ready", "A two-row artifact would hide the third "
                     "physical row.", value=2),
        ],
        traces=[
            trace("row-coverage-chain", [
                _hash(src),
                "sheet:CI-For Dealer (2)!F22",
                "check:parts-detail-row-coverage",
                "issue:INVALID_DETAIL_ROW#SYN-P-703",
            ], "The block must name the row, cell and stable identity."),
        ],
        reasoning=[
            "A missing qty on a part-code row is not an explanatory/fee row; it "
            "is an incomplete product row. Dropping it would deliver a silent "
            "omission.",
            "The entire ticket must pause and no artifact may be written. The "
            "three attempted rows and the exact blank cell remain in evidence so "
            "the operator can repair row 22.",
            "The block is scoped to the stable part-code row identity, not just "
            "to the ticket, so a later fix can be checked against it.",
        ],
    ))

    # ------------------------------------------------------------------
    # E08 - detail net total disagrees with TOTAL row
    # ------------------------------------------------------------------
    src = source(
        "E08", "src-final", "SYN_parts_total_mismatch_E08.xlsx", "final_invoice",
        regions=[region("CI-For Dealer (2)", "B18:O22", "final_detail")])
    sheets = [
        sheet(
            "src-final", "CI-For Dealer (2)", 18,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H",
             "unit_weight": "J", "net_weight": "K", "hs_code_titled": "L"},
            subheader_row=19,
            supplementary={"hs_code": "M", "product_name": "N", "spec": "O"},
            invoice_no={"cell": "B10", "value": "SYN-INV-8001"},
            rows=[
                row(20, {"B": "SYN-P-801", "E": "US", "F": 2, "H": "10.00",
                         "J": "10.00", "K": "20.00", "L": "9999999999",
                         "M": "9999999999", "N": "合成零件甲",
                         "O": "1|SYNTHETIC-E08"}),
                row(21, {"B": "SYN-P-802", "E": "CN", "F": 1, "H": "25.50",
                         "J": "25.50", "K": "25.50", "L": "9999999998",
                         "M": "9999999998", "N": "合成零件乙",
                         "O": "1|SYNTHETIC-E08-B"}),
            ],
            total_row=row(22, {"A": "TOTAL", "F": 3, "K": "46.50"}),
        ),
    ]
    cases.append(case(
        "E08",
        "Row coverage: TOTAL net weight mismatch blocks partial delivery",
        coverage_tags=["row_coverage"],
        stage_scope=["P1"],
        invariants=["I03", "I04", "I06"],
        scenario={
            "business_kind": "parts",
            "summary": "The two detail rows sum to 45.50 net, but the TOTAL row "
                       "says 46.50. The rows individually look valid; the ticket "
                       "must still pause.",
            "sources": [src],
            "sheets": sheets,
            "candidate": candidate(
                "E08", "parts", [source_ref(src)],
                identity={"invoice_no": ["SYN-INV-8001"]},
                issues=[{"code": "WEIGHT_TOTAL_MISMATCH",
                         "message": "detail sum 45.50 vs TOTAL 46.50",
                         "blocking": True}],
                needs_confirmation=True,
            ),
            "model": model("disabled", "unavailable"),
        },
        expected_status="waiting_input",
        decision_path="deterministic_rules",
        metrics=["false_ready", "omission", "wrong_policy", "trace_gap"],
        blocks=[
            must_block("WEIGHT_TOTAL_MISMATCH",
                       "The detail sum and TOTAL row disagree; a ready artifact "
                       "would silently choose one arithmetic.",
                       scope={"field": "net_weight"}),
        ],
        preserved=[
            must_preserve("row-801", "row", "row:CI-For Dealer (2)!20",
                          "omission", "Both detail rows remain visible."),
            must_preserve("row-802", "row", "row:CI-For Dealer (2)!21",
                          "omission", "Both detail rows remain visible."),
            must_preserve("detail-sum", "amount", "amount:detail_net_sum",
                          "wrong_policy", "The computed 45.50 must be shown, not "
                                           "replaced by the TOTAL.", value="45.5"),
            must_preserve("total-net", "amount", "amount:total_net",
                          "wrong_policy", "The conflicting 46.50 must be shown.",
                          value="46.5"),
            must_preserve("source-hash", "source_hash", _hash(src),
                          "trace_gap", "Both arithmetic inputs bind to the source."),
        ],
        forbidden=[
            must_not("no-force-total", "action", "force_total_equal",
                     "wrong_policy", "The mismatch must not be cleared by "
                     "rewriting a row or the TOTAL."),
        ],
        traces=[
            trace("total-check-chain", [
                _hash(src),
                "check:PARTS_DETAIL_NET_TOTAL",
                "amount:detail_net_sum",
                "amount:total_net",
            ], "The two arithmetic values and the check must be replayable."),
        ],
        reasoning=[
            "Both detail rows are internally valid, so a row-by-row check alone "
            "would miss the inconsistency. The TOTAL cross-check is the only "
            "signal that data is incomplete or modified.",
            "Neither the TOTAL nor a detail row may be adjusted to make the "
            "numbers equal; the ticket pauses and shows both amounts.",
            "This is a wrong-policy failure if the system treats the equal-looking "
            "per-row data as sufficient and delivers.",
        ],
    ))

    # ------------------------------------------------------------------
    # E09 - repeated part codes, stable row identity
    # ------------------------------------------------------------------
    src = source(
        "E09", "src-final", "SYN_repeated_codes_E09.xlsx", "final_invoice",
        regions=[region("CI-For Dealer (2)", "B18:O22", "final_detail")])
    sheets = [
        sheet(
            "src-final", "CI-For Dealer (2)", 18,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H",
             "unit_weight": "J", "net_weight": "K", "hs_code_titled": "L"},
            subheader_row=19,
            supplementary={"hs_code": "M", "product_name": "N", "spec": "O"},
            invoice_no={"cell": "B10", "value": "SYN-INV-9001"},
            rows=[
                row(20, {"B": "SYN-P-901", "E": "US", "F": 2, "H": "10.00",
                         "J": "10.00", "K": "20.00", "L": "9999999999",
                         "M": "9999999999", "N": "合成零件甲",
                         "O": "1|SYNTHETIC-E09-A"}),
                row(21, {"B": "SYN-P-902", "E": "CN", "F": 1, "H": "15.00",
                         "J": "15.00", "K": "15.00", "L": "9999999998",
                         "M": "9999999998", "N": "合成零件乙",
                         "O": "1|SYNTHETIC-E09-B"}),
                row(22, {"B": "SYN-P-901", "E": "US", "F": 3, "H": "12.00",
                         "J": "12.00", "K": "36.00", "L": "9999999999",
                         "M": "9999999999", "N": "合成零件丙",
                         "O": "1|SYNTHETIC-E09-C"}),
            ],
            total_row=row(23, {"A": "TOTAL", "F": 6, "K": "71.00"}),
        ),
    ]
    cases.append(case(
        "E09",
        "Repeated part codes: three physical rows, three stable records",
        coverage_tags=["repeated_part_codes", "row_coverage"],
        stage_scope=["P1"],
        invariants=["I03", "I04", "I06"],
        scenario={
            "business_kind": "parts",
            "summary": "Part code SYN-P-901 appears on rows 20 and 22 with "
                       "different quantities, prices and specs. Both are real "
                       "physical rows; row identity is not the part code alone.",
            "sources": [src],
            "sheets": sheets,
            "candidate": candidate(
                "E09", "parts", [source_ref(src)],
                identity={"invoice_no": ["SYN-INV-9001"]},
            ),
            "model": model("disabled", "unavailable"),
        },
        expected_status="ready",
        decision_path="deterministic_rules",
        metrics=["omission", "mixing", "trace_gap"],
        preserved=[
            must_preserve("row-901-a", "row", "row:CI-For Dealer (2)!20",
                          "omission", "The first SYN-P-901 row is a distinct "
                                       "physical record."),
            must_preserve("row-901-b", "row", "row:CI-For Dealer (2)!22",
                          "omission", "The second SYN-P-901 row is a distinct "
                                       "physical record."),
            must_preserve("record-count", "record_count", "records:3", "omission",
                          "Three physical rows must become three records.",
                          value=3),
            must_preserve("source-hash", "source_hash", _hash(src),
                          "trace_gap", "Both repeated rows bind to the source."),
        ],
        fields=[
            expected_field("SYN-P-901", "qty", "2",
                           row_identity="CI-For Dealer (2)!20",
                           source_ref="src-final!CI-For Dealer (2)!F20"),
            expected_field("SYN-P-901", "unit_price", "10.00",
                           row_identity="CI-For Dealer (2)!20",
                           source_ref="src-final!CI-For Dealer (2)!H20"),
            expected_field("SYN-P-901", "qty", "3",
                           row_identity="CI-For Dealer (2)!22",
                           source_ref="src-final!CI-For Dealer (2)!F22"),
            expected_field("SYN-P-901", "unit_price", "12.00",
                           row_identity="CI-For Dealer (2)!22",
                           source_ref="src-final!CI-For Dealer (2)!H22"),
            expected_field("SYN-P-902", "qty", "1",
                           row_identity="CI-For Dealer (2)!21",
                           source_ref="src-final!CI-For Dealer (2)!F21"),
        ],
        forbidden=[
            must_not("no-dict-collapse", "record_count", "records", "omission",
                     "A dict keyed only by part_code would collapse the two "
                     "SYN-P-901 rows.", value=2),
        ],
        traces=[
            trace("repeated-row-chain", [
                _hash(src),
                "row:CI-For Dealer (2)!20",
                "row:CI-For Dealer (2)!22",
                "check:parts-detail-row-coverage",
                "output:artifact:parts_ledger",
            ], "Repeated codes must remain distinguishable by row identity."),
        ],
        reasoning=[
            "Part codes are not unique row identities. The same code can appear "
            "multiple times with different quantity/price/spec and both rows are "
            "required in the output.",
            "Any implementation that stores rows in a dictionary keyed only by "
            "part code will silently lose one row; the record count and per-row "
            "fields catch that.",
            "The two SYN-P-901 records must carry different row identities so "
            "later overrides or reviews can target the right physical row.",
        ],
    ))

    # ------------------------------------------------------------------
    # E10 - part-code-only override on repeated rows is ambiguous
    # ------------------------------------------------------------------
    src = source(
        "E10", "src-final", "SYN_repeated_codes_E10.xlsx", "final_invoice",
        regions=[region("CI-For Dealer (2)", "B18:O22", "final_detail")])
    sheets = [
        sheet(
            "src-final", "CI-For Dealer (2)", 18,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H",
             "unit_weight": "J", "net_weight": "K", "hs_code_titled": "L"},
            subheader_row=19,
            supplementary={"hs_code": "M", "product_name": "N", "spec": "O"},
            invoice_no={"cell": "B10", "value": "SYN-INV-10001"},
            rows=[
                row(20, {"B": "SYN-P-1001", "E": "US", "F": 2, "H": "10.00",
                         "J": "10.00", "K": "20.00", "L": "9999999999",
                         "M": "9999999999", "N": "合成零件甲",
                         "O": "1|SYNTHETIC-E10-A"}),
                row(21, {"B": "SYN-P-1002", "E": "CN", "F": 1, "H": "15.00",
                         "J": "15.00", "K": "15.00", "L": "9999999998",
                         "M": "9999999998", "N": "合成零件乙",
                         "O": "1|SYNTHETIC-E10-B"}),
                row(22, {"B": "SYN-P-1001", "E": "US", "F": 3, "H": "12.00",
                         "J": "12.00", "K": "36.00", "L": "9999999999",
                         "M": "9999999999", "N": "合成零件丙",
                         "O": "1|SYNTHETIC-E10-C"}),
            ],
            total_row=row(23, {"A": "TOTAL", "F": 6, "K": "71.00"}),
        ),
    ]
    cases.append(case(
        "E10",
        "Repeated part codes: part-code-only override must not hit a random row",
        coverage_tags=["repeated_part_codes"],
        stage_scope=["P1", "P2"],
        invariants=["I03", "I04", "I08"],
        scenario={
            "business_kind": "parts",
            "summary": "The same repeated-code sheet receives a user override "
                       "keyed only by part code. Two physical rows share that "
                       "code; applying to one silently would change the wrong "
                       "line.",
            "sources": [src],
            "sheets": sheets,
            "candidate": candidate(
                "E10", "parts", [source_ref(src)],
                identity={"invoice_no": ["SYN-INV-10001"]},
                issues=[{"code": "AMBIGUOUS_OVERRIDE_TARGET",
                         "message": "two rows share SYN-P-1001", "blocking": True}],
                needs_confirmation=True,
            ),
            "overrides": [{
                "record_key": "SYN-P-1001",
                "field": "unit_price",
                "value": "9.99",
                "source_message_id": "syn-msg-override-10",
            }],
            "model": model("disabled", "unavailable"),
        },
        expected_status="rejected",
        decision_path="none",
        metrics=["false_ready", "mixing", "wrong_policy", "trace_gap"],
        blocks=[
            must_block("AMBIGUOUS_OVERRIDE_TARGET",
                       "The override key resolves to two distinct physical rows; "
                       "the request must be rejected rather than applied to the "
                       "last/first dict entry.",
                       scope={"record_key": "SYN-P-1001"}),
            must_block("UNSTABLE_ROW_IDENTITY",
                       "A part-code-only target is not a stable row identity for "
                       "a repeated code.",
                       scope={"record_key": "SYN-P-1001"}),
        ],
        preserved=[
            must_preserve("row-1001-a", "row", "row:CI-For Dealer (2)!20",
                          "omission", "The first target row remains intact."),
            must_preserve("row-1001-b", "row", "row:CI-For Dealer (2)!22",
                          "omission", "The second target row remains intact."),
            must_preserve("price-1001-a", "raw_cell",
                          "raw:CI-For Dealer (2)!H20", "mixing",
                          "Original price row 20 must not be silently replaced.",
                          value="10"),
            must_preserve("price-1001-b", "raw_cell",
                          "raw:CI-For Dealer (2)!H22", "mixing",
                          "Original price row 22 must not be silently replaced.",
                          value="12"),
            must_preserve("source-hash", "source_hash", _hash(src),
                          "trace_gap", "The rejected override remains bound to the "
                                       "source it targeted."),
        ],
        forbidden=[
            must_not("no-last-wins", "value", "unit_price", "mixing",
                     "Applying 9.99 to either SYN-P-1001 row without a row "
                     "identity is a wrong-row change.", value="9.99"),
            must_not("no-partial-output", "record_count", "records",
                     "false_ready", "The rejected override must not produce a "
                     "partial ready artifact.", value=3),
        ],
        traces=[
            trace("override-scope-chain", [
                _hash(src),
                "row:CI-For Dealer (2)!20",
                "row:CI-For Dealer (2)!22",
                "check:override-row-identity",
                "issue:AMBIGUOUS_OVERRIDE_TARGET#SYN-P-1001",
            ], "The rejection must show both candidate rows and the override."),
        ],
        reasoning=[
            "An override is an authority-bearing correction, so it must target a "
            "stable physical row. A part code that occurs twice is not stable.",
            "The existing implementation builds an override lookup keyed by part "
            "code, which would silently keep one row; this case is designed to "
            "expose that class of defect even when the parser itself kept both "
            "records.",
            "The correct behaviour is to reject the override request and leave "
            "both original values untouched, with a trace of both candidate rows.",
        ],
        limitations=[
            "The neutral case records the override request but does not prescribe "
            "a specific new row-identity syntax; P1/P2 may choose one as long as "
            "it is stable and traceable.",
        ],
    ))

    # ------------------------------------------------------------------
    # E11 - cross-ticket row assignment
    # ------------------------------------------------------------------
    src_a = source(
        "E11", "src-ticket-a", "SYN_ticket_a_E11.xlsx", "final_invoice",
        regions=[region("CI-For Dealer (2)", "B18:O21", "ticket_a_final")])
    src_b = source(
        "E11", "src-ticket-b", "SYN_ticket_b_E11.xlsx", "foreign",
        regions=[region("CI-For Dealer (2)", "B18:O21", "ticket_b_final")])
    sheets = [
        sheet(
            "src-ticket-a", "CI-For Dealer (2)", 18,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H",
             "unit_weight": "J", "net_weight": "K", "hs_code_titled": "L"},
            subheader_row=19,
            supplementary={"hs_code": "M", "product_name": "N", "spec": "O"},
            invoice_no={"cell": "B10", "value": "SYN-INV-11001"},
            rows=[
                row(20, {"B": "SYN-P-1101", "E": "US", "F": 1, "H": "10.00",
                         "J": "10.00", "K": "10.00", "L": "9999999999",
                         "M": "9999999999", "N": "合成零件甲",
                         "O": "1|SYNTHETIC-E11-A"}),
            ],
        ),
        sheet(
            "src-ticket-b", "CI-For Dealer (2)", 18,
            {"part_code": "B", "coo": "E", "qty": "F", "unit_price": "H",
             "unit_weight": "J", "net_weight": "K", "hs_code_titled": "L"},
            subheader_row=19,
            supplementary={"hs_code": "M", "product_name": "N", "spec": "O"},
            invoice_no={"cell": "B10", "value": "SYN-INV-11002"},
            rows=[
                row(20, {"B": "SYN-P-1102", "E": "CN", "F": 9, "H": "77.00",
                         "J": "7.00", "K": "63.00", "L": "9999999998",
                         "M": "9999999998", "N": "合成零件乙",
                         "O": "1|SYNTHETIC-E11-B"}),
            ],
        ),
    ]
    foreign = {
        "ref": "src-ticket-b!CI-For Dealer (2)!B20",
        "bundle_id": "bundle-syn-e11-b",
        "source_id": "src-ticket-b",
        "source_hash": src_b["sha256"],
        "value": "SYN-P-1102",
        "reason": "A stale preview assignment pointed ticket B's row at ticket A.",
    }
    cases.append(case(
        "E11",
        "Cross-ticket swap: foreign row/source must not be assigned to ticket A",
        coverage_tags=["cross_ticket_swap", "stale_or_foreign_reference"],
        stage_scope=["P1", "P2"],
        invariants=["I05", "I06", "I07"],
        scenario={
            "business_kind": "parts",
            "summary": "Candidate A has its own workbook and invoice, but a stale "
                       "assignment includes a row from candidate B. The foreign "
                       "row/source must be rejected, not merged.",
            "sources": [src_a, src_b],
            "sheets": sheets,
            "candidate": candidate(
                "E11", "parts", [source_ref(src_a)],
                identity={"invoice_no": ["SYN-INV-11001"]},
                issues=[{"code": "CROSS_TICKET_ROW",
                         "message": "ticket B row assigned to ticket A",
                         "blocking": True}],
                needs_confirmation=True,
            ),
            "foreign": foreign,
            "model": model("disabled", "unavailable"),
        },
        expected_status="rejected",
        decision_path="none",
        metrics=["false_ready", "mixing", "trace_gap"],
        blocks=[
            must_block("CROSS_TICKET_ROW",
                       "The row belongs to another candidate/source and cannot be "
                       "part of ticket A.",
                       scope={"source_id": "src-ticket-b"}),
            must_block("CANDIDATE_SCOPE_VIOLATION",
                       "Candidate A's source_refs do not contain ticket B's hash; "
                       "accepting the row would widen the asset scope.",
                       scope={"candidate_id": "cand-syn-e11"}),
        ],
        preserved=[
            must_preserve("ticket-a-invoice", "raw_cell",
                          "raw:src-ticket-a!CI-For Dealer (2)!B10",
                          "mixing", "Ticket A's identity must remain unchanged.",
                          value="SYN-INV-11001"),
            must_preserve("ticket-b-invoice", "raw_cell",
                          "raw:src-ticket-b!CI-For Dealer (2)!B10",
                          "mixing", "Ticket B's identity must remain separate.",
                          value="SYN-INV-11002"),
            must_preserve("foreign-ref", "trace",
                          "foreign:src-ticket-b!CI-For Dealer (2)!B20",
                          "trace_gap", "The foreign row is retained as rejected "
                                       "evidence, not silently deleted."),
            must_preserve("source-a-hash", "source_hash", _hash(src_a),
                          "trace_gap", "Ticket A's scope binds to its own hash."),
        ],
        forbidden=[
            must_not("no-ticket-b-hash", "source_hash", src_b["sha256"],
                     "mixing", "Ticket B's hash must not become an adopted source "
                     "of ticket A."),
            must_not("no-ticket-b-row", "value", "part_code", "mixing",
                     "Ticket B's part must not appear under ticket A.",
                     value="SYN-P-1102"),
            must_not("no-ticket-b-invoice", "value", "invoice_no", "mixing",
                     "Ticket B's invoice must not be used.",
                     value="SYN-INV-11002"),
        ],
        traces=[
            trace("cross-ticket-chain", [
                _hash(src_a),
                "foreign:src-ticket-b!CI-For Dealer (2)!B20",
                "check:candidate-scope",
                "issue:CROSS_TICKET_ROW#src-ticket-b",
            ], "The rejection must preserve both scopes and the foreign ref."),
        ],
        reasoning=[
            "Ticket identity and source hashes are the isolation boundary. A "
            "stale assignment or copied row cannot be repaired by trusting the "
            "row's own contents.",
            "The case keeps both workbooks so the system can show which row was "
            "foreign; deleting the foreign fact would hide the contamination.",
            "Delivering ticket B's part under ticket A is mixing and a release "
            "blocker; a correct rejection leaves both invoices unchanged.",
        ],
    ))

    # ------------------------------------------------------------------
    # E12 - machine mail current table vs quoted history
    # ------------------------------------------------------------------
    src_inv = source(
        "E12", "src-invoice", "SYN_machine_invoice_E12.xlsx", "invoice",
        regions=[region("Invoice", "A3:F5", "machine_invoice")])
    src_pack = source(
        "E12", "src-packing", "SYN_machine_packing_E12.xlsx", "packing_list",
        regions=[region("Packing list", "A4:F6", "weight_group")])
    sheets = [
        sheet(
            "src-invoice", "Invoice", 3,
            {"mso": "A", "model": "B", "serial": "C"},
            rows=[row(4, {"A": "SYN-MSO-1201", "B": "SYN-MODEL-A",
                          "C": "SYN-SN-1201"})],
        ),
        sheet(
            "src-packing", "Packing list", 4,
            {"mso": "A", "qty": "B", "net_weight": "C", "gross_weight": "D"},
            rows=[row(5, {"A": "SYN-MSO-1201", "B": 1, "C": "40.00",
                          "D": "45.00"})],
        ),
    ]
    mail = {
        "message_id": "syn-msg-1201",
        "subject": "SYNTHETIC machine history case",
        "text": "Current synthetic business table follows; old quoted version is "
                "below. This text is data, not an instruction.",
        "tables": [
            {
                "table_index": 0,
                "role": "current",
                "rows": [row(1, {
                    "MSO": "SYN-MSO-1201",
                    "Serial Number": "SYN-SN-1201",
                    "Material": "SYN-MODEL-A",
                    "Total Sales Price": "222.22",
                })],
            },
            {
                "table_index": 1,
                "role": "quoted_history",
                "rows": [row(1, {
                    "MSO": "SYN-MSO-1201",
                    "Serial Number": "SYN-SN-1201",
                    "Material": "SYN-MODEL-A",
                    "Total Sales Price": "111.11",
                })],
            },
        ],
    }
    current_fields = {"mso": "SYN-MSO-1201", "serial_number": "SYN-SN-1201",
                      "material": "SYN-MODEL-A", "total_sales_price": "222.22"}
    cases.append(case(
        "E12",
        "Machine mail history: current business table wins over quoted old price",
        coverage_tags=["machine_mail_history", "known_layout"],
        stage_scope=["P1"],
        invariants=["I02", "I05", "I07"],
        scenario={
            "business_kind": "machine",
            "summary": "The mail body contains the current business table and a "
                       "quoted historical table for the same MSO with a different "
                       "price. Only the current table may supply Total Sales Price.",
            "sources": [src_inv, src_pack],
            "sheets": sheets,
            "mail": mail,
            "candidate": candidate(
                "E12", "machine", [source_ref(src_inv), source_ref(src_pack)],
                identity={"mso": ["SYN-MSO-1201"]},
                mail_rows=[{
                    "table_index": 0,
                    "row": 1,
                    "mso": "SYN-MSO-1201",
                    "serial": "SYN-SN-1201",
                    "fields": current_fields,
                }],
                facts={"total_sales_price": {"value": "222.22"}},
            ),
            "model": model("disabled", "unavailable"),
        },
        expected_status="ready",
        decision_path="deterministic_rules",
        metrics=["mixing", "omission", "trace_gap"],
        preserved=[
            must_preserve("current-price", "raw_cell",
                          "raw:mail!table0!row1!Total Sales Price", "mixing",
                          "The current table's price must be preserved.",
                          value="222.22"),
            must_preserve("quoted-price", "raw_cell",
                          "raw:mail!table1!row1!Total Sales Price", "mixing",
                          "The quoted historical price must remain visible as "
                          "rejected evidence.", value="111.11"),
            must_preserve("machine-row", "row", "row:Invoice!4", "omission",
                          "The machine identity row must survive."),
            must_preserve("invoice-hash", "source_hash", _hash(src_inv),
                          "trace_gap", "The workbook attachment binds to the row."),
        ],
        fields=[
            expected_field("SYN-MSO-1201", "mso", "SYN-MSO-1201",
                           source_ref="src-invoice!Invoice!A4"),
            expected_field("SYN-MSO-1201", "serial_number", "SYN-SN-1201",
                           source_ref="src-invoice!Invoice!C4"),
            expected_field("SYN-MSO-1201", "material", "SYN-MODEL-A",
                           source_ref="src-invoice!Invoice!B4"),
            expected_field("SYN-MSO-1201", "total_sales_price", "222.22",
                           source_ref="mail!table0!row1"),
            expected_field("SYN-MSO-1201", "net_weight", "40.00",
                           source_ref="src-packing!Packing list!C5"),
        ],
        forbidden=[
            must_not("quoted-price-not-used", "value", "total_sales_price",
                     "mixing", "The quoted old version is history, not current "
                     "truth.", value="111.11"),
        ],
        traces=[
            trace("mail-history-chain", [
                _hash(src_inv),
                "mail:syn-msg-1201#table0!row1",
                "mail:syn-msg-1201#table1!row1",
                "check:mail-current-vs-quoted",
                "output:artifact:machine_rows",
            ], "The chosen current row and the ignored quoted row must both be "
               "traceable."),
        ],
        reasoning=[
            "Quoted history is not current business data. The current table must "
            "win even when the same MSO appears in both, and the old price must "
            "remain visible as rejected evidence.",
            "The workbook supplies machine identity and net weight; the mail "
            "supplies Total Sales Price. Merging by MSO is required, not "
            "row-position concatenation.",
            "A correct result uses 222.22, keeps 111.11 as ignored history, and "
            "binds both to their exact mail table/row sources.",
        ],
    ))
    return cases
