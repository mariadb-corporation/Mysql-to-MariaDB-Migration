"""Unit tests for orchestrator/reserved_scan.py. No database needed.

Run from the repo root:  python3 -m unittest discover tests/unit
"""
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from orchestrator import reserved_scan as rs  # noqa: E402
from orchestrator import load_failures as lf  # noqa: E402

WORDS = {"OFFSET", "VECTOR", "CURRENT_ROLE", "STATS_PERSISTENT", "TO_DATE", "RETURNING"}


def uses(sql):
    return rs.find_uses(sql, WORDS)


def hexed(text):
    return text.encode("utf-8").hex().upper()


class NotFlagged(unittest.TestCase):
    """Legal MariaDB. Flagging any of these would block a good migration."""

    def check(self, sql):
        self.assertEqual(uses(sql), {}, sql)

    def test_limit_offset(self):
        self.check("SELECT id FROM t LIMIT 10 OFFSET 5")
        self.check("SELECT id FROM t LIMIT ? OFFSET ?")
        self.check("SELECT id FROM t LIMIT @a OFFSET @b")
        self.check("SELECT id FROM t LIMIT n OFFSET m")
        self.check("select id from t limit 10 offset 5")

    def test_qualified_names(self):
        self.check("SELECT t.offset FROM t")
        self.check("SET NEW.offset = OLD.offset + 1")
        self.check("SELECT db.tbl.vector FROM db.tbl")
        self.check("SELECT t . offset FROM t")

    def test_variables(self):
        self.check("SELECT 1 INTO @offset")
        self.check("SELECT @@offset, @@global.vector")

    def test_current_role_call(self):
        self.check("SELECT CURRENT_ROLE()")
        self.check("SELECT current_role ( )")

    def test_comments(self):
        self.check("SELECT 1 -- offset here\n")
        self.check("SELECT 1 # offset here\n")
        self.check("SELECT /* offset vector */ 1")

    def test_literals_and_quoted_names(self):
        self.check("SELECT 'offset vector' AS x")
        self.check('SELECT "offset" AS x')
        self.check("SELECT 'it''s offset' AS x")
        self.check("SELECT 'a\\'offset' AS x")
        self.check("SELECT `offset`, `vector` FROM `to_date`")
        self.check("SELECT `we``ird offset` FROM t")

    def test_table_options(self):
        self.check("CREATE TABLE t (id INT) STATS_PERSISTENT=1")
        self.check("BEGIN ALTER TABLE t STATS_PERSISTENT = 0; END")

    def test_longer_names(self):
        self.check("SELECT offsets, my_offset, offset1, vectors FROM t")


class Flagged(unittest.TestCase):
    """Real uses that stop the load on MariaDB."""

    def test_plain_column_or_alias(self):
        self.assertEqual(uses("SELECT offset FROM t"), {"OFFSET": 1})
        self.assertEqual(uses("SELECT 1 AS to_date"), {"TO_DATE": 1})
        self.assertEqual(uses("select Offset from t"), {"OFFSET": 1})

    def test_declare_and_set(self):
        sql = "BEGIN DECLARE vector INT; SET vector = 1; SELECT vector; END"
        self.assertEqual(uses(sql), {"VECTOR": 3})

    def test_label_and_cursor(self):
        self.assertEqual(uses("offset: LOOP LEAVE offset; END LOOP offset"), {"OFFSET": 3})

    def test_offset_as_identifier_near_limit(self):
        self.assertEqual(uses("SELECT 1 LIMIT offset, 10"), {"OFFSET": 1})
        self.assertEqual(uses("SELECT 1 LIMIT 10 OFFSET offset"), {"OFFSET": 1})
        self.assertEqual(uses("SELECT 1 LIMIT offset OFFSET 5"), {"OFFSET": 1})

    def test_bare_current_role(self):
        self.assertEqual(uses("SELECT current_role FROM t"), {"CURRENT_ROLE": 1})

    def test_stats_word_outside_table_ddl(self):
        self.assertEqual(uses("SELECT stats_persistent FROM t"), {"STATS_PERSISTENT": 1})
        self.assertEqual(uses("SET STATS_PERSISTENT = 1"), {"STATS_PERSISTENT": 1})

    def test_ddl_flag_resets_at_semicolon(self):
        sql = "CREATE TABLE t (id INT); SET STATS_PERSISTENT = 1"
        self.assertEqual(uses(sql), {"STATS_PERSISTENT": 1})

    def test_executable_comment_is_code(self):
        self.assertEqual(uses("/*!50000 SELECT offset */"), {"OFFSET": 1})
        self.assertEqual(uses("/*M! SELECT offset */"), {"OFFSET": 1})

    def test_double_dash_needs_a_space(self):
        self.assertEqual(uses("SELECT 1 --offset"), {"OFFSET": 1})

    def test_word_after_closed_comment_or_literal(self):
        self.assertEqual(uses("SELECT 'x' offset"), {"OFFSET": 1})
        self.assertEqual(uses("SELECT /* c */ offset"), {"OFFSET": 1})


class ScanRows(unittest.TestCase):
    def body(self, schema, otype, name, text):
        return [schema, "BODY", otype, name, hexed(text)]

    def test_matches_the_zoo_fixtures(self):
        rows = [
            self.body("zoo", "EVENT", "e_rw", "UPDATE zoo.rw SET offset = offset + 1"),
            self.body("zoo", "PROCEDURE", "p_local",
                      "BEGIN DECLARE vector INT; SET vector = 1; SELECT vector; END"),
            self.body("zoo", "PROCEDURE", "p_ok", "SELECT id FROM zoo.rw LIMIT 10 OFFSET 5"),
            self.body("zoo", "PROCEDURE", "p_param", "SELECT offset"),
            ["zoo", "PARAM", "PROCEDURE", "p_param", "offset"],
            self.body("zoo", "PROCEDURE", "p_rw", "SELECT offset FROM zoo.rw"),
            self.body("zoo", "TRIGGER", "rw.t_rw",
                      "BEGIN DECLARE x INT; SELECT offset INTO x FROM zoo.rw LIMIT 1; END"),
            # zoo2 is the negative control: every one of these is legal.
            self.body("zoo2", "PROCEDURE", "p_lit",
                      "BEGIN\n  \n  SELECT 'offset vector' AS x;\nEND"),
            self.body("zoo2", "PROCEDURE", "p_page", "SELECT id FROM zoo2.t LIMIT 10 OFFSET 5"),
            self.body("zoo2", "PROCEDURE", "p_qual", "SELECT t.offset FROM zoo2.t t"),
            self.body("zoo2", "PROCEDURE", "p_role", "SELECT CURRENT_ROLE()"),
            self.body("zoo2", "PROCEDURE", "p_var", "SELECT 1 INTO @offset"),
            self.body("zoo2", "TRIGGER", "t.t_upd", "BEGIN SET NEW.offset = OLD.offset + 1; END"),
        ]
        got = rs.scan_rows(rows, WORDS)
        self.assertEqual(got, [
            ["zoo", "reserved_word_in_code", "1064", "EVENT", "e_rw", "OFFSET"],
            ["zoo", "reserved_word_in_code", "1064", "PROCEDURE", "p_local", "VECTOR"],
            ["zoo", "reserved_word_in_code", "1064", "PROCEDURE", "p_param", "OFFSET"],
            ["zoo", "reserved_word_in_code", "1064", "PROCEDURE", "p_rw", "OFFSET"],
            ["zoo", "reserved_word_in_code", "1064", "TRIGGER", "rw.t_rw", "OFFSET"],
        ])

    def test_parameter_alone_is_a_finding(self):
        got = rs.scan_rows([["s", "PARAM", "FUNCTION", "f", "Vector"]], WORDS)
        self.assertEqual(got, [["s", "reserved_word_in_code", "1064", "FUNCTION", "f", "VECTOR"]])

    def test_non_listed_parameter_is_ignored(self):
        self.assertEqual(rs.scan_rows([["s", "PARAM", "PROCEDURE", "p", "limit_n"]], WORDS), [])

    def test_one_finding_per_object_and_word(self):
        rows = [self.body("s", "PROCEDURE", "p", "SELECT offset, offset FROM t")]
        self.assertEqual(len(rs.scan_rows(rows, WORDS)), 1)

    def test_bad_hex_and_short_rows_are_skipped(self):
        rows = [["s", "BODY", "PROCEDURE", "p", "ZZ"], ["s", "BODY"], ["s", "OTHER", "x", "y", "z"]]
        self.assertEqual(rs.scan_rows(rows, WORDS), [])

    def test_multibyte_text_survives_the_hex_round_trip(self):
        rows = [self.body("s", "PROCEDURE", "p", "SELECT 'caf\u00e9 \u2603' AS x, offset FROM t")]
        self.assertEqual(rs.scan_rows(rows, WORDS)[0][-1], "OFFSET")


class Label(unittest.TestCase):
    def test_version_dependent_word_is_annotated(self):
        self.assertIn("12.3", rs.label("TO_DATE"))

    def test_word_reserved_everywhere_is_plain(self):
        self.assertEqual(rs.label("OFFSET"), "OFFSET")

    def test_unknown_word_is_plain(self):
        self.assertEqual(rs.label("NOT_A_WORD"), "NOT_A_WORD")


class ReportsThroughTheFramework(unittest.TestCase):
    """The new features are wired into load_failures: class, count, report text."""

    def setUp(self):
        self.result = lf.collect(
            [["zoo", "reserved_word_in_code", "1064", "PROCEDURE", "p_rw", rs.label("OFFSET")],
             ["zoo", "reserved_word_in_code", "1064", "PROCEDURE", "p_dt", rs.label("TO_DATE")]],
            [],
            sign_off_rows={
                "reserved_word_table": [["zoo", "offset", "OFFSET"]],
                "reserved_word_column": [["zoo", "rw", "vector", "VECTOR"]],
            },
        )

    def test_classes_and_counts(self):
        self.assertEqual(self.result.count, 2)
        self.assertEqual(self.result.sign_off_count, 2)
        self.assertEqual(lf.feature_class("reserved_word_in_code"), lf.CLASS_LOAD_FAIL)
        self.assertEqual(lf.feature_class("reserved_word_column"), lf.CLASS_SIGN_OFF)

    def test_report_names_the_objects_and_the_version_note(self):
        text = lf.render_report(self.result, ["zoo"])
        self.assertIn("MariaDB-reserved word used as an identifier in stored code", text)
        self.assertIn("zoo.p_rw", text)
        self.assertIn("TO_DATE (reserved on MariaDB 12.3 and later)", text)
        self.assertIn("zoo.rw.vector", text)
        self.assertIn("Table or view named after a MariaDB-reserved word", text)


class SqlListsInSync(unittest.TestCase):
    """sql/checks/reserved_word_*.sql carry a copy of the word list; it must match."""

    def test_sync_check_passes(self):
        root = Path(__file__).resolve().parents[2]
        p = subprocess.run([sys.executable, str(root / "build" / "sync_reserved_sql.py"), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)


if __name__ == "__main__":
    unittest.main()
