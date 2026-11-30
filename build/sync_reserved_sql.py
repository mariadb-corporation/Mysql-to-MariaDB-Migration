"""Keep the word lists inside sql/checks/reserved_word_*.sql in step with
orchestrator/reserved_words.py.

The SQL files cannot import Python, so each carries its list between marker
comments. This script rewrites those regions.

  python3 build/sync_reserved_sql.py           rewrite the files
  python3 build/sync_reserved_sql.py --check   exit 1 if any file is stale
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from orchestrator import reserved_words  # noqa: E402

WORDS = reserved_words.words()
MARK = re.compile(
    r"(?P<begin>^-- BEGIN reserved-words (?P<style>in-list|regex)[^\n]*\n)"
    r"(?P<body>.*?)"
    r"(?P<end>^-- END reserved-words[^\n]*\n)",
    re.S | re.M,
)


def render(style):
    if style == "regex":
        return "'(^|[^A-Za-z0-9_])(%s)([^A-Za-z0-9_]|$)'\n" % "|".join(WORDS)
    lines, cur = [], ""
    for w in WORDS:
        item = "'%s'," % w
        if cur and len(cur) + len(item) > 70:
            lines.append(cur)
            cur = ""
        cur += item
    lines.append(cur)
    lines[-1] = lines[-1].rstrip(",")
    return "".join("       %s\n" % ln for ln in lines)


def sync(path):
    text = path.read_text(encoding="utf-8")
    new = MARK.sub(lambda m: m.group("begin") + render(m.group("style")) + m.group("end"), text)
    return text, new


def main():
    check = "--check" in sys.argv[1:]
    files = sorted((ROOT / "sql" / "checks").glob("reserved_word_*.sql"))
    if not files:
        sys.exit("no sql/checks/reserved_word_*.sql files found")
    stale = []
    for f in files:
        old, new = sync(f)
        if "-- BEGIN reserved-words" not in old:
            sys.exit("%s has no reserved-words marker" % f.name)
        if old != new:
            stale.append(f.name)
            if not check:
                f.write_text(new, encoding="utf-8")
    if check:
        if stale:
            sys.exit("stale word list in: %s (run build/sync_reserved_sql.py)" % ", ".join(stale))
        print("word lists in sync (%d words)" % len(WORDS))
    else:
        print("updated: %s" % (", ".join(stale) or "nothing, already in sync"))


main()
