"""Derive a ticket's destination country from its own original documents.

Only explicit, labelled mentions are considered — never a free scan for any
country name, so an origin like "from China to TZ" contributes TZ alone.
The result is auto-usable only when every piece of evidence attributed to
that one ticket resolves to a single alpha3 code; missing or conflicting
evidence falls back to asking. Mail-level evidence (subject/body) belongs
to the whole mail and may only be used when the mail holds exactly one
ticket; per-workbook evidence is located inside each ticket's own file.
"""
import re

from cater.core.references import CountryIndex

# 目的国：坦桑尼亚 / 目的国: 肯尼亚 / 运抵国 等中文标签；值必须与标签同处一行，
# 否则正文"……目的国"末尾后接签名（如 "Best Regards"）会被误当取值
_LABEL_ZH = re.compile(r"(?:目的国|运抵国|到达国)[ \t]*[:：]?[ \t]*([^\s，。；;,、（()【】\[\]]{2,20})")
# Destination: Tanzania / Destination country: KENYA
_LABEL_EN = re.compile(r"(?i)\bdestination(?:\s+country)?[ \t]*[:：][ \t]*([A-Za-z][A-Za-z .]{1,30})")
# 工作簿单元格锚定标签：整格以标签开头，避免命中出口管制长句
_LABEL_CELL = re.compile(
    r"^\s*(?:目的国|运抵国|到达国|(?:Final\s+)?Destination(?:\s+country)?)\s*[:：]?\s*(.*)$",
    re.I)
# from China to TZ / FROM QINGDAO TO DAR ES SALAAM：只取 to 之后的一段
_ROUTE = re.compile(r"(?i)\bfrom\s+[A-Za-z一-鿿 ]{1,40}?\s+to\s+"
                    r"([A-Za-z]{2,3}|[A-Za-z]+(?:\s[A-Za-z]+){0,2})(?=$|[\s,;，。；0-9])")
_PREFIX = re.compile(r"^(?:转发|回复|答复|Re|Fwd?|FW|AW)[:：]?\s*", re.I)
_LEADING_RUN = re.compile(r"^[一-鿿]{2,10}")


def _resolve_shrinking(token, index):
    """Resolve a mention, tolerating a trailing port/word: try the full text,
    then drop trailing words, then trailing characters."""
    alpha3 = index.resolve(token)
    if alpha3:
        return alpha3, token
    words = token.split()
    while len(words) > 1:
        words.pop()
        alpha3 = index.resolve(" ".join(words))
        if alpha3:
            return alpha3, " ".join(words)
    compact = token.replace(" ", "")
    if compact.isascii():
        # ASCII tokens resolve whole-word above; char-by-char prefix fallback
        # only invents matches ("Best" -> "Be" -> Belgium).
        return None, token
    for size in range(len(compact) - 1, 1, -1):
        alpha3 = index.resolve(compact[:size])
        if alpha3:
            return alpha3, compact[:size]
    return None, token


def _candidates(text, source, index):
    found = []

    def add(rule, token):
        token = token.strip(" .,;，。；")
        if not token:
            return
        alpha3, used = _resolve_shrinking(token, index)
        if alpha3:
            found.append({"rule": rule, "text": used, "alpha3": alpha3, "source": source})

    for match in _LABEL_ZH.finditer(text):
        add("label_zh", match.group(1))
    for match in _LABEL_EN.finditer(text):
        add("label_en", match.group(1))
    for match in _ROUTE.finditer(text):
        add("route", match.group(1))
    return found


def _subject_leading(subject, index):
    text = (subject or "").strip()
    while True:
        stripped = _PREFIX.sub("", text)
        if stripped == text:
            break
        text = stripped
    run = _LEADING_RUN.match(text)
    if not run:
        return None
    alpha3, used = _resolve_shrinking(run.group(0), index)
    if alpha3:
        return {"rule": "subject_leading", "text": used, "alpha3": alpha3, "source": "subject"}
    return None


def derive_destination(subject, body_text, *, index=None):
    """Return {"alpha3", "name", "evidence"} or {"conflict": [...]} or None.

    ``subject`` and ``body_text`` come from the ticket's own original mail;
    a leading country name in the subject counts as one more explicit
    mention. None means no explicit destination was found (ask the business).
    """
    index = index or CountryIndex()
    evidence = _candidates(subject or "", "subject", index)
    evidence += _candidates(body_text or "", "body", index)
    leading = _subject_leading(subject, index)
    if leading:
        evidence.append(leading)
    return decide(evidence, index)


def _is_strong(item):
    """Strong evidence is an explicit destination label in the ticket's own
    content (workbook cell or body text). Subject mentions and route phrases
    ("from China to TZ") anywhere only nominate a candidate: the business
    confirms those in Feishu before tables are produced."""
    if item["rule"] == "workbook_label":
        return True
    return item["rule"] in {"label_zh", "label_en"} and item["source"] != "subject"


def decide(evidence, index=None):
    """Fold evidence items into one destination, a conflict, or None.

    A consistent result carries ``confirmation_needed``: True when no strong
    (explicit content label) evidence supports it, so callers ask the
    business to confirm the candidate instead of writing tables directly.
    """
    if not evidence:
        return None
    codes = {item["alpha3"] for item in evidence}
    if len(codes) > 1:
        return {"conflict": evidence}
    index = index or CountryIndex()
    alpha3 = codes.pop()
    return {"alpha3": alpha3, "name": index.name_of(alpha3) or alpha3,
            "evidence": evidence,
            "confirmation_needed": not any(_is_strong(item) for item in evidence)}


def workbook_destination(path, *, index=None, max_rows=120, max_cols=40):
    """Labelled destination evidence inside one ticket's own workbook.

    A cell counts only when it *starts* with a destination label, so export
    boilerplate mentioning destinations mid-sentence is ignored. The value
    is the rest of the label cell or, for a bare label, the next non-empty
    cell to its right.
    """
    from openpyxl import load_workbook

    index = index or CountryIndex()
    evidence = []
    book = load_workbook(path, data_only=True, read_only=True)
    try:
        for sheet in book.worksheets:
            rows = sheet.iter_rows(max_row=min(sheet.max_row or 1, max_rows),
                                   max_col=min(sheet.max_column or 1, max_cols))
            for row in rows:
                for position, cell in enumerate(row):
                    if not isinstance(cell.value, str):
                        continue
                    match = _LABEL_CELL.match(cell.value)
                    if not match:
                        continue
                    value = match.group(1).strip()
                    if not value:
                        for neighbour in row[position + 1:position + 4]:
                            if isinstance(neighbour.value, str) and neighbour.value.strip():
                                value = neighbour.value.strip()
                                break
                    alpha3, used = _resolve_shrinking(value, index) if value else (None, value)
                    if alpha3:
                        evidence.append({"rule": "workbook_label", "text": used,
                                         "alpha3": alpha3,
                                         "source": f"{sheet.title}!{cell.coordinate}"})
    finally:
        book.close()
    return evidence


def ticket_destination(mail_derived, workbook_evidence, *, index=None):
    """Per-ticket decision: workbook evidence plus, when attributable,
    mail-level evidence. Cross-source disagreement becomes a conflict."""
    evidence = list(workbook_evidence or [])
    if mail_derived:
        if "conflict" in mail_derived:
            evidence += mail_derived["conflict"]
        else:
            evidence += mail_derived.get("evidence", [])
    return decide(evidence, index)
