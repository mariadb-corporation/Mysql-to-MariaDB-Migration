/*
reserved_word_bodies.sql  (MIGTK-52)

Stored code that may use a MariaDB-reserved word as an unquoted identifier.
Routine, trigger and event bodies are dumped exactly as written, so an unquoted
use stops the load with error 1064. Views are deliberately excluded: the server
re-renders them with every name quoted.

Columns (keep in sync with orchestrator/load_failures.py):
  1 schema   schema name -- MUST stay first: _filter_by_schema() scopes on it
  2 kind     BODY or PARAM
  3 type     PROCEDURE / FUNCTION / TRIGGER / EVENT
  4 name     object name (triggers are table.trigger)
  5 payload  BODY: HEX() of the body text; PARAM: the parameter name

Bodies are hex-encoded because the precheck runs the client with --raw, which
leaves newlines and tabs unescaped and would split one body across TSV rows.
The Python scanner decodes them.

The SQL below is only a coarse prefilter: it keeps bodies that mention a
candidate word anywhere, including in comments, string literals, after a dot or
after LIMIT. The scanner decides what is a real use. Parameter names never
appear in the body text, so they come from PARAMETERS; a reserved-word
parameter is a certain load failure.

The word lists are written into the markers by build/sync_reserved_sql.py.
*/

SELECT o.obj_schema, 'BODY', o.object_type, o.object_name, HEX(o.body)
FROM (
    SELECT ROUTINE_SCHEMA AS obj_schema, ROUTINE_TYPE AS object_type,
           ROUTINE_NAME AS object_name, ROUTINE_DEFINITION AS body
      FROM INFORMATION_SCHEMA.ROUTINES
     WHERE ROUTINE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys')
       AND ROUTINE_DEFINITION IS NOT NULL
  UNION ALL
    SELECT TRIGGER_SCHEMA, 'TRIGGER',
           CONCAT(EVENT_OBJECT_TABLE, '.', TRIGGER_NAME), ACTION_STATEMENT
      FROM INFORMATION_SCHEMA.TRIGGERS
     WHERE TRIGGER_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys')
       AND ACTION_STATEMENT IS NOT NULL
  UNION ALL
    SELECT EVENT_SCHEMA, 'EVENT', EVENT_NAME, EVENT_DEFINITION
      FROM INFORMATION_SCHEMA.EVENTS
     WHERE EVENT_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys')
       AND EVENT_DEFINITION IS NOT NULL
) o
WHERE UPPER(o.body) REGEXP
-- BEGIN reserved-words regex
'(^|[^A-Za-z0-9_])(CONVERSION|CURRENT_PATH|CURRENT_ROLE|DELETE_DOMAIN_ID|DENY|DO_DOMAIN_IDS|IGNORE_DOMAIN_IDS|MASTER_DEMOTE_TO_REPLICA|MASTER_DEMOTE_TO_SLAVE|OFFSET|PAGE_CHECKSUM|PARSE_VCOL_EXPR|PORTION|REF_SYSTEM_ID|RETURNING|SQL_AFTER_GTIDS|SQL_BEFORE_GTIDS|STATS_AUTO_RECALC|STATS_PERSISTENT|STATS_SAMPLE_PAGES|TO_DATE|VECTOR)([^A-Za-z0-9_]|$)'
-- END reserved-words
UNION ALL
SELECT SPECIFIC_SCHEMA, 'PARAM', ROUTINE_TYPE, SPECIFIC_NAME, PARAMETER_NAME
  FROM INFORMATION_SCHEMA.PARAMETERS
 WHERE SPECIFIC_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys')
   AND PARAMETER_NAME IS NOT NULL
   AND UPPER(PARAMETER_NAME) IN (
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
