/*
reserved_word_identifiers.sql  (MIGTK-52)

Tables, views and columns named after a word MariaDB reserves as an
identifier but MySQL does not. The dump quotes every name, so these objects
LOAD fine. The risk is the application's own SQL after cutover: an unquoted
use of the name is a syntax error on MariaDB.

Columns (keep in sync with orchestrator/load_failures.py):
  1 schema   schema name -- MUST stay first: _filter_by_schema() scopes on it
  2 kind     TABLE / VIEW / COLUMN
  3 table    table or view name
  4 column   column name ('' for TABLE and VIEW rows)
  5 word     the matched word, upper-case; the key the target probes use

The word list is a candidate set. It is written into the markers below by
build/sync_reserved_sql.py from orchestrator/reserved_words.py; do not edit it
here. Whether the actual target reserves a word is decided later, by probing.
*/

SELECT TABLE_SCHEMA, IF(TABLE_TYPE = 'VIEW', 'VIEW', 'TABLE'), TABLE_NAME,
       '', UPPER(TABLE_NAME)
  FROM INFORMATION_SCHEMA.TABLES
 WHERE TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys')
   AND UPPER(TABLE_NAME) IN (
-- BEGIN reserved-words in-list
       'CONVERSION','CURRENT_PATH','CURRENT_ROLE','DELETE_DOMAIN_ID','DENY',
       'DO_DOMAIN_IDS','IGNORE_DOMAIN_IDS','MASTER_DEMOTE_TO_REPLICA',
       'MASTER_DEMOTE_TO_SLAVE','OFFSET','PAGE_CHECKSUM','PARSE_VCOL_EXPR',
       'PORTION','REF_SYSTEM_ID','RETURNING','SQL_AFTER_GTIDS',
       'SQL_BEFORE_GTIDS','STATS_AUTO_RECALC','STATS_PERSISTENT',
       'STATS_SAMPLE_PAGES','TO_DATE','VECTOR'
-- END reserved-words
       )
UNION ALL
SELECT TABLE_SCHEMA, 'COLUMN', TABLE_NAME, COLUMN_NAME, UPPER(COLUMN_NAME)
  FROM INFORMATION_SCHEMA.COLUMNS
 WHERE TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys')
   AND UPPER(COLUMN_NAME) IN (
-- BEGIN reserved-words in-list
       'CONVERSION','CURRENT_PATH','CURRENT_ROLE','DELETE_DOMAIN_ID','DENY',
       'DO_DOMAIN_IDS','IGNORE_DOMAIN_IDS','MASTER_DEMOTE_TO_REPLICA',
       'MASTER_DEMOTE_TO_SLAVE','OFFSET','PAGE_CHECKSUM','PARSE_VCOL_EXPR',
       'PORTION','REF_SYSTEM_ID','RETURNING','SQL_AFTER_GTIDS',
       'SQL_BEFORE_GTIDS','STATS_AUTO_RECALC','STATS_PERSISTENT',
       'STATS_SAMPLE_PAGES','TO_DATE','VECTOR'
-- END reserved-words
       )
ORDER BY 1, 2, 3, 4;
