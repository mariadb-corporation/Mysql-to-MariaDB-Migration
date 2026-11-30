# Gap zoo

`gap_zoo.sql` creates one object per known-risk feature, so a migration can be
tested end to end and each check confirmed against what actually happens.

Expected classification is in a comment above each object: `LOAD_FAIL`,
`SIGN_OFF` or `INFO`, matching the `class` field in `report.json` and the
section it should land in within `load_failure_report.txt`.

## Running it

```bash
mysql --force < gap_zoo.sql          # --force: one failure should not stop the rest
mariadb-migrator --assess            # read load_failure_report.txt
mariadb-migrator                     # migrate, and see whether the prediction held
```

A disagreement between the report and the migration is the interesting result.
It means a check is wrong, not the test — that is how the `_0900_` split was
settled (see `collation_support.sql`).

## Setup this file cannot do on its own

Three objects need more than DDL. Without the setup below those statements
fail on MySQL and the corresponding checks go untested.

**Encryption (`z_table_encrypted`, and the schema-level case).** MySQL needs a
keyring component loaded before `ENCRYPTION='Y'` is accepted. With
`component_keyring_file`, create `$MYSQL_HOME/component_keyring_file.cnf`
pointing at a writable data file, add the component to
`mysqld.my`, restart, and confirm with
`SELECT * FROM performance_schema.keyring_component_status;`.

The schema-level case is a separate statement, deliberately not in the main
file because it creates a second database:

```sql
CREATE DATABASE gap_zoo_enc DEFAULT ENCRYPTION='Y';
CREATE TABLE gap_zoo_enc.inherits_encryption (id INT PRIMARY KEY);
CREATE DATABASE empty_enc DEFAULT ENCRYPTION='Y';   -- no tables
```

Expected: two findings, one per layer. `inherits_encryption` carries a bare
`ENCRYPTION='Y'` in its own DDL, so it is `LOAD_FAIL` (1911) like any other
encrypted table. Each database is `SIGN_OFF`: MariaDB drops the clause, the
database loses its encryption default, and tables created in it afterwards
land unencrypted with no error. `empty_enc` covers the database with no tables
yet, which no per-table check can see.

**General tablespace (`z_tablespace_general`).** Create the tablespace first:

```sql
CREATE TABLESPACE zoo_ts1 ADD DATAFILE 'zoo_ts1.ibd' ENGINE=InnoDB;
```

`CREATE TABLESPACE` is a global privilege, so grant it to the loading user if it
is not an admin account:

```sql
GRANT CREATE TABLESPACE ON *.* TO 'mig_native'@'%';
```

The datafile is created relative to the data directory. Without the tablespace,
`CREATE TABLE ... TABLESPACE zoo_ts1` fails with 3510 and the general-tablespace
check goes untested.

Reading it back during assessment needs `PROCESS` on the source. Without that
privilege `information_schema.INNODB_TABLESPACES` returns empty rather than
erroring, and the check would report clean on a source that has tablespaces —
the assessment warns separately when it detects this. Worth running the
assessment once as a restricted user to confirm that warning fires.

**Generated invisible primary key (`z_invisible_generated_pk`).** Needs
`SET sql_generate_invisible_primary_key = ON;` in the session before the
`CREATE TABLE`, or `sql_generate_invisible_primary_key=ON` in the server
config (8.0.30+).

**Routine-level collation.** A procedure carries the session's
`collation_connection` from creation time, and the dump restores it before
`CREATE PROCEDURE`, so an unsupported collation fails the load even when no
column uses it:

```sql
SET collation_connection = 'utf8mb4_ja_0900_as_cs';
CREATE PROCEDURE gap_zoo.z_routine_collation() BEGIN SELECT 1; END;
SET collation_connection = DEFAULT;
```

Expected: `LOAD_FAIL` (1273), reported against the routine rather than a
column.

## Confirmed on 8.4.7

`AUTOEXTEND_SIZE` does not appear in `TABLES.CREATE_OPTIONS` — that column is
empty for such tables. The value is on
`information_schema.INNODB_TABLESPACES.AUTOEXTEND_SIZE`, which is what the
check reads. `SHOW CREATE TABLE` shows it inside a `/*!80023 ... */` version
comment, which MariaDB skips, hence `SIGN_OFF` rather than a load failure.

Likewise a table's general tablespace is not visible in `CREATE_OPTIONS`;
it takes a join from `INNODB_TABLES` to `INNODB_TABLESPACES`.

`SCHEMATA_EXTENSIONS.OPTIONS` is empty for a database created with
`DEFAULT ENCRYPTION='Y'` — identical to a database with no encryption, so it
cannot be used to detect the case. `SCHEMATA.DEFAULT_ENCRYPTION` reports it
directly (8.0.16+) and needs no `PROCESS`, which is what
`schema_default_encryption.sql` reads.

A table that inherited encryption cannot be told apart from one carrying the
attribute itself: both show `ENCRYPTION='Y'` in `CREATE_OPTIONS` and in
`SHOW CREATE TABLE`, and both fail the load with 1911. The distinction that
matters is between the table (loud) and the database default (silent), not
between explicit and inherited tables.

## How findings are classified

Whether a construct actually breaks depends on whether it reaches the target's
parser, and that is decided by the dump rather than by either server. Reading
the dump settles it:

```bash
mariadb-dump -h <src> -u <user> -p --ssl-verify-server-cert=OFF --no-data \
  --databases gap_zoo gap_zoo_enc > /tmp/gap_zoo_schema.sql
grep -nE "INVISIBLE|NOT ENFORCED|AUTOEXTEND|TABLESPACE|SRID|ENCRYPTION|KEY \(\(" \
  /tmp/gap_zoo_schema.sql
```

Confirmed against MySQL 8.4.7:

| Construct | In the dump | Consequence |
|---|---|---|
| `AUTOEXTEND_SIZE` | `/*!80023 */` | skipped, dropped |
| `NOT ENFORCED` | `/*!80016 */` | skipped; constraint arrives enforced |
| column `INVISIBLE` | `/*!80023 */` | skipped, column visible (MDEV-41696) |
| index `INVISIBLE` | `/*!80000 */` | skipped, index visible |
| `SRID` | `/*!80003 */` | skipped, restriction gone |
| `TABLESPACE` | `/*!50100 */` | skipped, file-per-table |
| database `DEFAULT ENCRYPTION` | `/*!80016 */` | skipped; future tables unencrypted |
| table `ENCRYPTION='Y'` | **bare** | reaches parser, fails 1911 |
| functional index key part | **bare** | reaches parser, fails 1064 |

MariaDB skips version comments numbered 50700-99999 (MDEV-5009), so everything
wrapped is dropped on every MariaDB version regardless of what that version
supports. Probing those would mislead: `AUTOEXTEND_SIZE` parses on 12.3+, yet
the dump hides it there too.

A table that inherits encryption from its database gets a **bare**
`ENCRYPTION='Y'` written into its own DDL, so it fails with 1911 like any
other encrypted table. Only the database's own clause is silently dropped,
which affects tables created after the migration.

Constructs that do reach the parser -- routine and view bodies, collations,
character sets -- are probed against the target at assess time rather than
assumed. Support varies by build: `ST_IsValid` resolves on 12.3.3 and 13.1.1
but not 11.8.9; `->>` parses on 13.1.1 but not 11.8.9 or 12.3.3.
`collation_support.sql` and the probe set in `orchestrator/probes.py` are how
those answers were obtained.

## Spatial columns

Only a column with a declared SRID is a sign-off item. `SRS_ID = 0` means no
reference system was specified, which is what every plain `GEOMETRY` column
gets, so there is no constraint to lose. Stock schemas are full of these --
`sakila.address.location` is SRS_ID 0 -- and listing them buries the columns
that really are constrained.

`gis_srid_usage.sql` also matches only `geometry`, `point`, `linestring` and
`polygon`. A constrained `multipoint`, `multipolygon` or `geometrycollection`
column would not be found; worth adding a zoo case before relying on it.

## Reserved words

`reserved_words.sql` is separate from `gap_zoo.sql` because its stored-code
objects are meant to fail the load on MariaDB, which would stop `gap_zoo` before
it reached its other objects. Load it on the MySQL source, then assess with
`SRC_DBS=zoo,zoo2,zoo3`:

```bash
mariadb < reserved_words.sql         # uses DELIMITER; run it with the client, not a driver
```

Expected: 6 `LOAD_FAIL` (`zoo.e_rw`, `zoo.p_local`, `zoo.p_param`, `zoo.p_rw`,
`zoo.rw.t_rw`, `zoo3.p_dt`) and 5 `SIGN_OFF` columns (`zoo.rw.offset`,
`zoo.rw.vector`, `zoo.v_rw.offset`, `zoo2.t.offset`, `zoo3.emp.to_date`).
`zoo2` is the negative control: nothing in stored code is reported, which is
the test of the scanner's skip rules (`LIMIT ... OFFSET`, `t.offset`,
`@offset`, `CURRENT_ROLE()`, comments and literals). `zoo.p_ok` is the same
control inside `zoo`.

`zoo3` and `zoo.p_local` show why version-dependent words are annotated and
not dropped. `p_dt` (`to_date`, reserved from 12.3) loads on 11.4.14 and
11.8.9 and fails with 1064 on 12.3.3 and 13.1.1. `p_local` (`vector`, reserved
from 11.8) loads on 11.4.14 and fails on 11.8.9 and later. The report lists
all six LOAD_FAIL objects whatever the target; on 11.4.14 four of them fail
(`p_rw`, `p_param`, `e_rw` and `rw.t_rw`), so the count is an upper bound.

The scanner's rules are also covered without a database:
`python3 -m unittest discover tests/unit`. The word list in
`orchestrator/reserved_words.py` is generated by `build/gen_reserved_words.sh`
from live servers; rerun it when a new MariaDB release needs covering.

To exercise the run-phase gate, `run` stops at the "Proceed with the load
anyway?" prompt; answer `n`. Drop `zoo`, `zoo2` and `zoo3` from the target
first -- the preflight refuses a target that already has them.

## Known gaps

Not yet represented, to add as the related tickets land: roles,
resource groups, partial revokes.

Functional indexes are represented (`z_fn_idx_*`) but one case is not: a
target that accepts them. All three sandboxes reject the syntax, so the
INFO path has never run. The class is fixed rather than probed -- the probe
would need a writable database, and the target schema does not exist at
assess time -- so if a future MariaDB adds expression indexes, this check
keeps reporting LOAD_FAIL until someone retests it. Worth rechecking on any
new major version.

A composite expression index (`z_fn_idx_multi`) reports only its first key
part's expression. The remedy -- rewriting as a stored generated column --
needs all of them, so the operator has to read the rest off the source.

Unicode weight differences are not covered either. MySQL's `_0900_` collations
use UCA 9.0.0 and MariaDB's `uca1400` aliases use 14.0.0, so strings that
compare equal on one may not on the other. On a unique index that changes which
rows collide — a load can fail on a duplicate key for data MySQL accepted, or
succeed while uniqueness quietly means something different. A case for that
would need a table whose unique key holds strings that differ between the two
weight tables.
