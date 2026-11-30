"""Find unquoted uses of MariaDB-reserved words in stored-code bodies.

Routine, trigger and event bodies are dumped exactly as written, so a reserved
word used as an identifier stops the load with error 1064 on MariaDB. This
module reads the rows written by sql/checks/reserved_word_bodies.sql and turns
them into load-failure object rows.

The SQL is only a prefilter. The decisions are made here, by tokenising the
body the way the server would, so that these are NOT reported:

  - words inside comments, string literals and `quoted` names
  - a word after a dot (NEW.offset, t.offset) or an @ (@offset, @@offset)
  - OFFSET in LIMIT <n> OFFSET <m>
  - CURRENT_ROLE followed by (
  - STATS_* table options (CREATE/ALTER TABLE ... STATS_PERSISTENT=1)

Known gaps. Words inside dynamic SQL strings (PREPARE ... 'SELECT offset') are
not found; they fail when the statement runs, not at load. A body written under
ANSI_QUOTES has its "double quoted" names treated as string literals.

Pure functions, standard library only: tests/unit exercises them directly.
"""

from typing import Dict, Iterable, List, Optional, Sequence

from . import reserved_words

FEATURE = "reserved_word_in_code"
ERROR = "1064"


def _is_id_char(c: str) -> bool:
    return c.isalnum() or c in "_$"


def tokenize(sql: str) -> List[str]:
    """Split SQL into tokens, dropping comments and whitespace.

    String literals and `quoted` names each become a single placeholder token
    (' and `), so their contents are never mistaken for words but their
    position still counts for neighbour checks.
    """
    toks: List[str] = []
    i, n = 0, len(sql)
    exec_depth = 0
    while i < n:
        c = sql[i]
        if c.isspace():
            i += 1
            continue
        if sql.startswith("/*", i):
            # /*!50000 ... */ and /*M! ... */ are executable: keep the inside.
            if sql.startswith("/*!", i) or sql.startswith("/*M!", i):
                i += 4 if sql.startswith("/*M!", i) else 3
                while i < n and sql[i].isdigit():
                    i += 1
                exec_depth += 1
                continue
            end = sql.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if exec_depth and sql.startswith("*/", i):
            exec_depth -= 1
            i += 2
            continue
        # '-- ' needs whitespace or a control character after the dashes.
        if c == "#" or (sql.startswith("--", i)
                        and (i + 2 >= n or sql[i + 2].isspace() or ord(sql[i + 2]) < 32)):
            end = sql.find("\n", i)
            i = n if end < 0 else end + 1
            continue
        if c in ("'", '"'):
            j = i + 1
            while j < n:
                if sql[j] == "\\":
                    j += 2
                    continue
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            toks.append("'")
            i = j + 1
            continue
        if c == "`":
            j = i + 1
            while j < n:
                if sql[j] == "`":
                    if j + 1 < n and sql[j + 1] == "`":
                        j += 2
                        continue
                    break
                j += 1
            toks.append("`")
            i = j + 1
            continue
        if _is_id_char(c):
            j = i + 1
            while j < n and _is_id_char(sql[j]):
                j += 1
            toks.append(sql[i:j])
            i = j
            continue
        toks.append(c)
        i += 1
    return toks


def _is_limit_operand_of_offset(up: Sequence[str], i: int) -> bool:
    """True when up[i] (OFFSET) sits in LIMIT <operand> OFFSET.

    The operand is one token: a number, a variable name, or ?. A user variable
    contributes its @ signs as well. LIMIT OFFSET, 10 is not this pattern: there
    OFFSET is the identifier.
    """
    j = i - 1
    if j < 0:
        return False
    operand = up[j]
    if not (operand == "?" or operand[0].isalnum() or operand[0] in "_$"):
        return False
    k = j - 1
    while k >= 0 and up[k] == "@":
        k -= 1
    return k >= 0 and up[k] == "LIMIT"


def find_uses(sql: str, words: Iterable[str]) -> Dict[str, int]:
    """Count unquoted identifier uses of each listed word in one body."""
    wanted = {w.upper() for w in words}
    up = [t.upper() for t in tokenize(sql)]
    found: Dict[str, int] = {}
    in_ddl = False
    for i, t in enumerate(up):
        if t == ";":
            in_ddl = False
            continue
        if t in ("CREATE", "ALTER"):
            in_ddl = True
            continue
        if t not in wanted:
            continue
        prev = up[i - 1] if i else ""
        nxt = up[i + 1] if i + 1 < len(up) else ""
        if prev in (".", "@"):
            continue
        if t == "OFFSET" and _is_limit_operand_of_offset(up, i):
            continue
        if t == "CURRENT_ROLE" and nxt == "(":
            continue
        if t.startswith("STATS_") and nxt == "=" and in_ddl:
            continue
        found[t] = found.get(t, 0) + 1
    return found


def decode_body(payload: str) -> Optional[str]:
    """Decode the HEX() payload of a BODY row; None if it is not valid hex."""
    try:
        return bytes.fromhex(payload.strip()).decode("utf-8", errors="replace")
    except ValueError:
        return None


def scan_rows(rows: Sequence[Sequence[str]], words: Iterable[str]) -> List[List[str]]:
    """Turn reserved_word_bodies.tsv rows into load-failure object rows.

    Input rows are (schema, kind, type, name, payload) with kind BODY (payload
    is HEX of the body) or PARAM (payload is the parameter name). Output rows
    have the six columns load_fail_objects.tsv uses: schema, feature, error,
    object_type, object_name, detail -- one per object and word, so a routine
    with a bad parameter and a bad body reports once.
    """
    wanted = {w.upper() for w in words}
    hits: Dict[tuple, List[str]] = {}
    for row in rows:
        if len(row) < 5:
            continue
        schema, kind, otype, name, payload = (c.strip() for c in row[:5])
        if kind == "BODY":
            body = decode_body(payload)
            if body is None:
                continue
            found = sorted(find_uses(body, wanted))
        elif kind == "PARAM":
            found = [payload.upper()] if payload.upper() in wanted else []
        else:
            continue
        for word in found:
            seen = hits.setdefault((schema, otype, name), [])
            if word not in seen:
                seen.append(word)
    out: List[List[str]] = []
    for (schema, otype, name), found in sorted(hits.items()):
        for word in sorted(found):
            out.append([schema, FEATURE, ERROR, otype, name, word])
    return out


def label(word: str) -> str:
    """The word, plus the MariaDB release that first reserves it when that varies.

    Words reserved on every tested target are returned as they are. The others
    carry a note, so a finding on a target older than that release reads as the
    caution it is: that object loads there, and fails from the named release.
    """
    try:
        if reserved_words.is_version_dependent(word):
            return "%s (reserved on MariaDB %s and later)" % (word, reserved_words.since(word))
    except KeyError:
        pass
    return word
