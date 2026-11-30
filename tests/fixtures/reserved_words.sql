-- reserved_words.sql  (MIGTK-52)
--
-- Fixtures for the reserved-word checks. Load on the MySQL SOURCE, with the
-- mariadb/mysql client (the file uses DELIMITER). Kept apart from gap_zoo.sql
-- because the stored-code objects here are meant to fail the load on MariaDB,
-- which would stop gap_zoo before it reached its other objects.
--
-- Assess with SRC_DBS=zoo,zoo2,zoo3. Expected: 6 LOAD_FAIL and 5 SIGN_OFF.
-- Each object has its expected class above it.

DROP DATABASE IF EXISTS zoo;
CREATE DATABASE zoo;

-- SIGN_OFF reserved_word_column: offset and vector. `position` is not
-- reserved on MariaDB and must not be reported. The table loads everywhere.
CREATE TABLE zoo.rw (id INT PRIMARY KEY, `offset` INT, `vector` INT, `position` INT,
  g INT AS (`offset` + 1) VIRTUAL, CHECK (`offset` >= 0));

-- SIGN_OFF reserved_word_column (zoo.v_rw.offset). No LOAD_FAIL: the server
-- stores the view with every name quoted.
CREATE VIEW zoo.v_rw AS SELECT offset FROM zoo.rw;

-- LOAD_FAIL reserved_word_in_code (1064), one per object below. p_local uses
-- vector, reserved from 11.8: it carries that note and loads on 11.4.14.
CREATE PROCEDURE zoo.p_rw() SELECT offset FROM zoo.rw;
CREATE PROCEDURE zoo.p_param(offset INT) SELECT offset;
CREATE EVENT zoo.e_rw ON SCHEDULE EVERY 1 DAY DO UPDATE zoo.rw SET offset = offset + 1;
DELIMITER //
CREATE PROCEDURE zoo.p_local() BEGIN DECLARE vector INT; SET vector = 1; SELECT vector; END//
CREATE TRIGGER zoo.t_rw BEFORE INSERT ON zoo.rw FOR EACH ROW
  BEGIN DECLARE x INT; SELECT offset INTO x FROM zoo.rw LIMIT 1; END//
DELIMITER ;

-- No finding. LIMIT ... OFFSET is the keyword and loads on every MariaDB.
CREATE PROCEDURE zoo.p_ok() SELECT id FROM zoo.rw LIMIT 10 OFFSET 5;

-- zoo2 is the negative control: every object is legal on MariaDB and loads
-- clean. Only the column name is reported (SIGN_OFF, zoo2.t.offset); nothing
-- in stored code.
DROP DATABASE IF EXISTS zoo2;
CREATE DATABASE zoo2;
CREATE TABLE zoo2.t (id INT PRIMARY KEY, `offset` INT);
CREATE PROCEDURE zoo2.p_page() SELECT id FROM zoo2.t LIMIT 10 OFFSET 5;
CREATE PROCEDURE zoo2.p_var() SELECT 1 INTO @offset;
CREATE PROCEDURE zoo2.p_qual() SELECT t.offset FROM zoo2.t t;
CREATE PROCEDURE zoo2.p_role() SELECT CURRENT_ROLE();
DELIMITER //
CREATE PROCEDURE zoo2.p_lit() BEGIN
  -- offset in a comment
  SELECT 'offset vector' AS x;
END//
CREATE TRIGGER zoo2.t_upd BEFORE UPDATE ON zoo2.t FOR EACH ROW
  BEGIN SET NEW.offset = OLD.offset + 1; END//
DELIMITER ;

-- zoo3: a word reserved only from a later MariaDB release. to_date is reserved
-- from 12.3. Both findings carry the note "(reserved on MariaDB 12.3 and
-- later)": SIGN_OFF for the column, LOAD_FAIL for p_dt. Loads on 11.4.14 and
-- 11.8.9, fails 1064 on 12.3.3 and 13.1.1.
DROP DATABASE IF EXISTS zoo3;
CREATE DATABASE zoo3;
CREATE TABLE zoo3.emp (id INT PRIMARY KEY, `to_date` DATE);
CREATE PROCEDURE zoo3.p_dt() SELECT to_date FROM zoo3.emp;
