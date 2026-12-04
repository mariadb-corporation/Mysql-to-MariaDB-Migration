# Check classes

Every finding the assessment emits, and what it means for a migration.

`class` answers one question: what happens when the dump is loaded into
MariaDB.

| Class | Meaning |
|---|---|
| `LOAD_FAIL` | The load stops. The client reports the error and the target is left partly migrated. |
| `RUNTIME_FAIL` | Loads clean and the migration reports success. Fails the first time something calls it, possibly long after anyone is watching. |
| `SIGN_OFF` | Loads clean, then behaves differently. Nothing errors; someone needs to see the change and accept it. |
| `INFO` | Resolved on this target. Recorded for completeness. |

`severity` (HIGH/MEDIUM/LOW) is a separate axis, kept from before 1.6.0 so
existing consumers of `report.json` keep working. The two are not
interchangeable: a HIGH `SIGN_OFF` is silent, a MEDIUM `LOAD_FAIL` stops the
load.

**On evidence.** Where a row cites a load, the class was confirmed by
dumping a `gap_zoo` object from MySQL 8.4.7 and loading it against MariaDB
11.8.9, 12.3.3 and 13.1.1. Where it does not, the class is reasoned from the
dump or the documented behaviour and has not been loaded. Both are recorded
the same way on purpose — the Notes column is where the difference lives,
and reasoning has lost to a real load more than once on this project.

---

## Classed findings

These carry a `class` in `report.json` and render in
`load_failure_report.txt`. Defined in `FEATURES` in
`orchestrator/load_failures.py`.

| Finding | Severity | Class | Error | Notes |
|---|---|---|---|---|
| `unknown_charset` | HIGH | LOAD_FAIL | 1115 | Decided against the target's catalog, not its version. |
| `unknown_collation` | HIGH | LOAD_FAIL | 1273 | Same. Target-decided, so a collation can be LOAD_FAIL on one target and INFO on another — visible on 12.3.3 vs 13.1.1. |
| `gb18030_charset` | HIGH | LOAD_FAIL | 1115 | MariaDB has no gb18030. |
| `lang_0900_collation` | HIGH | LOAD_FAIL | 1273 | Not in MariaDB's `mysql_0900_mapping`. `ja` loaded on 11.8.9; `ru`, `zh` listed unsupported in `ctype-uca0900.c`. |
| `table_encryption` | HIGH | LOAD_FAIL | 1911 | Arrives bare and parses on every version tested, then fails at execution. Parsing proves nothing here, so it is not probed. |
| `lateral_in_object` | HIGH | LOAD_FAIL | 1064 | Routine and view bodies arrive bare; probed against the target. |
| `json_arrow_operator` | HIGH | LOAD_FAIL | 1064 | Probed. Parses on 13.1.1, not on 11.8.9 or 12.3.3 (MDEV-13594). |
| `mysql_only_operator` | HIGH | LOAD_FAIL | 1064 | `MEMBER OF`. `JSON_CONTAINS` is the usual substitute (MDEV-38591). |
| `functional_indexes` | HIGH | LOAD_FAIL | 1064 | Key part emitted bare, no version comment. Loaded on all three targets: every one aborts at the `CREATE TABLE` and leaves the schema empty, so the index is never silently dropped. Not probed — the probe needs a writable database, and the target schema does not exist at assess time. |
| `not_enforced_check` | HIGH | LOAD_FAIL | 4025 | Only where rows violate the predicate. Decided by a `COUNT` per constraint against the source, not by the constraint's existence. |
| `reserved_word_in_code` | HIGH | LOAD_FAIL | 1064 | Routine, trigger and event bodies are dumped as written, so an unquoted reserved word stops the load. Loaded on 11.4.14, 11.8.9, 12.3.3 and 13.1.1: the five failing `zoo` objects abort with 1064 on 11.8.9 and later, and on 11.4.14 all but `p_local` (`vector`, reserved from 11.8) do, while `LIMIT ... OFFSET`, `t.offset`, `@offset`, `CURRENT_ROLE()` and words inside comments or literals load clean. Found by tokenising the body (`orchestrator/reserved_scan.py`), not by pattern, so views are excluded (the server stores them quoted). Not probed: a word reserved only from a later release (`vector`, 11.8+; `to_date`, 12.3+) is reported with a version note, since support moves between releases. Words inside dynamic SQL strings are not found; they fail when run, not at load. |
| `mysql_only_function` | HIGH | RUNTIME_FAIL | 1305 | Function names resolve at execution, not parse. Verified on 12.3.3: loads, migration reports success, first call raises 1305. |
| `schema_default_encryption` | HIGH | SIGN_OFF | — | Nothing errors: MariaDB drops the clause and tables created afterwards land unencrypted. HIGH severity because the loss is silent and ongoing, but the load itself completes, so it gates on sign-off rather than blocking. |
| `invisible_columns` | HIGH | SIGN_OFF | — | Clause sits inside `/*!80023 */`, which MariaDB skips (MDEV-5009), so it cannot be probed and is dropped on every version. |
| `invisible_indexes` | MEDIUM | SIGN_OFF | — | Same mechanism, `/*!80000 */`. Index becomes visible and the optimizer starts using it. |
| `srid_columns` | MEDIUM | SIGN_OFF | — | `/*!80003 */`. `SRS_ID 0` is excluded — it means no reference system was declared, so there is no constraint to lose. |
| `not_enforced_check_clean` | HIGH | SIGN_OFF | — | Loads today; enforcement switches on for future writes. |
| `general_tablespace` | MEDIUM | SIGN_OFF | — | `/*!50100 */`. Reading it needs `PROCESS` on the source; see `tablespace_check_unprivileged`. |
| `autoextend_size` | LOW | SIGN_OFF | — | `/*!80023 */`. Parses on 12.3+, but the dump hides it there too, which is why probing it would mislead. |
| `reserved_word_table` | MEDIUM | SIGN_OFF | — | The dump quotes every name, so the table or view loads. Application SQL that uses the name without backticks fails afterwards. Version note on words reserved only from a later release. |
| `reserved_word_column` | MEDIUM | SIGN_OFF | — | Same. Loaded on 11.4.14, 11.8.9, 12.3.3 and 13.1.1 (`zoo.rw`, `zoo3.emp`); the failure is in the application's unquoted SQL, not the load. |
| `aliased_0900_collation` | LOW | INFO | — | Untagged `_0900_` collations alias to `uca1400` on the target. Loads and sorts; UCA 9.0.0 vs 14.0.0 weights can still differ. |

---

## Unclassed warnings

These emit a `WarningItem` with severity only. Defined in
`run_assessment_checks` in `orchestrator/checks.py`.

Several are already reported by the classed path under a different name. They
are left in place deliberately — removing them would change `report.json` for
anything consuming it — but a consumer counting findings will count those
objects twice. The overlap is recorded per row.

### Covered by a classed finding

| Check | Severity | Also reported as | Notes |
|---|---|---|---|
| `functional_indexes_present` | HIGH | `load_fail_functional_indexes` | Same rows, now classed. |
| `invisible_columns_present` | LOW | `sign_off_invisible_columns` | Severity disagrees with the classed finding's HIGH. |
| `gis_srid_columns_present` | MEDIUM | `sign_off_srid_columns` | The warning does not exclude `SRS_ID 0`; the classed finding does, so the counts differ by design. |
| `check_constraints_present` | MEDIUM | `load_fail_not_enforced_check`, `sign_off_not_enforced_check_clean` | The classed path splits by violating rows; the warning does not. |
| `encryption_or_compression_detected` | HIGH | `load_fail_table_encryption` | The warning also covers compression, which the classed path does not. Not a pure duplicate. |
| `server_collation_0900` | HIGH | `info_aliased_0900_collation` | Resolves as an alias on targets carrying `uca1400`, so the HIGH overstates it there. |
| `mysql8_table_collations_present` | MEDIUM | collation findings | Inventory-shaped; the classed path reports only what the target lacks. |
| `mysql8_column_collations_present` | MEDIUM | collation findings | Same. |
| `mysql_only_syntax_in_views_routines` | HIGH | `load_fail_lateral_in_object` and the other body findings | Broader net; catches syntax the classed checks do not name individually. |

### Not object-level findings

No class applies. They describe the server, the run, or the assessment
itself rather than something in the dump.

| Check | Severity | Notes |
|---|---|---|
| `sql_mode_review_recommended` | MEDIUM | Source server variable. |
| `lower_case_table_names_nonzero` | MEDIUM | Must match on the target or object resolution changes. A target configuration task, not a dump finding. |
| `event_scheduler_active` | MEDIUM | Source server setting; events migrate separately. |
| `active_plugins_review_recommended` | LOW | Inventory of loaded plugins. |
| `innodb_fast_shutdown_not_0` | MEDIUM | Precondition for inplace mode only. Procedural, not a property of the data. |
| `tablespace_check_unprivileged` | MEDIUM | Fires when the assessment user lacks `PROCESS`, meaning the general-tablespace check could not confirm its own result. A statement about the assessment, not the source. |

### Classed from documented behaviour

Settled without a load, on the same footing as the version-comment rows
above: MariaDB documents the behaviour, with a version where one applies,
and the mechanism leaves nothing for a sandbox to add. Checked against
MariaDB's documentation on 2026-11-02.

| Check | Severity | Class | Notes |
|---|---|---|---|
| `mysql_sha_or_caching_auth_users` | HIGH | INFO | Only reachable when application users are migrated. MariaDB ships a MySQL-compatible `caching_sha2_password` plugin from 11.4, as `auth_mysql_sha2`, added specifically to aid migrations. It needs `INSTALL SONAME 'auth_mysql_sha2'` on the target, after which the MySQL `authentication_string` from `mysql.user` transfers as-is, with no password reset. `sha256_password` is a separate plugin and is not covered by this. Severity HIGH overstates a one-command prerequisite; left unchanged to avoid touching the existing axis. |
| `json_columns_present` | MEDIUM | SIGN_OFF | Loads: `mariadb-dump` writes JSON columns and MariaDB stores them as `LONGTEXT`. Confirmed in migration testing. Gated separately for mode 4 — `_binlog_source_compatibility_gate` blocks binlog replication when JSON columns are present, so that path stops before it starts rather than producing a finding. |
| `multiple_triggers_per_event` | MEDIUM | INFO | MariaDB has supported multiple triggers per action time since 10.2, with `FOLLOWS`/`PRECEDES`. The clauses are not stored in the trigger definition, but trigger order is guaranteed stable and `mariadb-dump` does not change it, so ordering survives the migration. Verify with `ACTION_ORDER` in `information_schema.TRIGGERS` if it matters. |
| `partitioned_tables_present` | MEDIUM | INFO | MariaDB's documented partitioning limits match MySQL's on every point that would affect a migrated table: 8192 partitions maximum, subpartitioning restricted to HASH and KEY, no foreign keys on or referencing a partitioned table, and every column in the partitioning expression must appear in every unique key. A table legal on the source is therefore legal on the target. One version-dependent exception: before 11.3.2 MariaDB could not partition tables containing GEOMETRY columns. |

### Not yet classed

These are the remaining scope: neither loaded against a target nor settled
by documentation. The class column is left empty rather than filled with a
guess.

| Check | Severity | Class | Notes |
|---|---|---|---|
| `partial_revokes_detected` | HIGH | — | Same precondition. MariaDB has no partial revokes, so the privilege set cannot be reproduced; what the load actually does is unverified. |
| `mysql_roles_in_use` | HIGH | — | Same precondition. MariaDB has roles, so this is a semantic difference rather than an absence: MariaDB allows one active role at a time where MySQL allows several. `mysql.role_edges` does not transfer either way. Untested. |
| `definer_objects_present` | MEDIUM | — | Same precondition in practice: whether a `DEFINER` clause fails depends on whether that user exists on the target and on the restoring account's privileges. `ER_NO_SUCH_USER` (1449) exists on both servers; which path the load takes is not documented and has not been tested. |
| `generated_columns_present` | HIGH | — | The column itself is not the risk: MariaDB accepts both `STORED` and `PERSISTENT`, so the DDL arrives intact. The risk is the expression — a MySQL-only function inside one would behave like `mysql_only_function`, RUNTIME_FAIL rather than LOAD_FAIL — which has not been confirmed for generated columns specifically. |
| `functional_defaults_present` | MEDIUM | — | `DEFAULT (expression)`. MariaDB supports expression defaults; whether the dump's form parses is untested. |
| `long_fk_names_detected` | MEDIUM | — | Foreign key names over 60 characters. MariaDB's identifier limit is 64 (`ER_TOO_LONG_IDENT`, 1059), so the check's 60-character threshold implies a suffix or an engine-level limit the documentation does not describe. Worth recovering the reason before classing it; a single `CREATE TABLE` settles the behaviour either way. |
| `resource_groups_in_use` | MEDIUM | — | No MariaDB equivalent. Not in 1.6.0 scope and never tested. This is the check the original ticket proposed a fourth class (`DECISION`) for; whether one is needed depends on what a load actually does. |
| `xplugin_active` | HIGH | — | X Protocol on port 33060. Nothing in the dump carries it — the finding is about applications connecting over it, which no class describes well. May belong with the server-level checks above rather than here. |

---

## Adding a check

A class is a claim about what MariaDB does with the dump, so it needs the
dump to answer it. The sequence that settled `functional_indexes`:

1. `SHOW CREATE TABLE` on the source. If the construct is inside a
   `/*!8xxxx */` comment, MariaDB skips it (MDEV-5009) and the class is
   `SIGN_OFF` on every version — target support is irrelevant and probing
   would mislead. If it is bare, the parser sees it and the target decides.
2. Add an object to `tests/fixtures/gap_zoo.sql` with the expected class in
   a comment above it. Isolate it in its own schema first if the zoo's
   existing failures would stop the load before reaching it.
3. Load against each sandbox. Record the error number and whether anything
   landed on the target.
4. Where the construct is bare and the target could legitimately differ, add
   a probe in `orchestrator/probes.py` so the class follows the target
   rather than a version table.
5. Add the entry to `FEATURES`, and to `SIGN_OFF_LAYOUT` if the finding
   comes from its own TSV.

Step 3 is the one that cannot be skipped. On this project it has overturned
the predicted answer often enough to be worth the sandbox time: `SRS_ID 0`
turned out not to be a finding at all, three functions assumed missing were
present, and a collation expected to fail everywhere resolved as an alias.
