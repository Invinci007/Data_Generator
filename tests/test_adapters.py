from tdg.adapters import adapter_class
from tdg.adapters.base import ConnectionProfile
from tdg.adapters.type_map import db2_column, is_system_not_null_check, oracle_column, sqlserver_column
from tdg.connections import load_profiles
from tdg.engine.checks import parse_check, translate


def test_oracle_type_mapping():
    c = oracle_column("NAME", "VARCHAR2", 160, 40, "C", None, None, "N", None)
    assert (c.type, c.length, c.char_semantics, c.nullable) == ("STRING", 40, True, False)
    c = oracle_column("CODE", "VARCHAR2", 10, 10, "B", None, None, "Y", None)
    assert (c.length, c.char_semantics) == (10, False)
    assert oracle_column("N", "NUMBER", 22, None, None, 10, 0, "Y", None).type == "INTEGER"
    assert oracle_column("N", "NUMBER", 22, None, None, 15, 2, "Y", None).type == "DECIMAL"
    assert oracle_column("N", "NUMBER", 22, None, None, None, None, "Y", None).type == "DECIMAL"
    assert oracle_column("D", "DATE", 7, None, None, None, None, "Y", None).type == "TIMESTAMP"
    assert oracle_column("T", "TIMESTAMP(6) WITH TIME ZONE", 13, None, None, None, 6, "Y", None).type == "TIMESTAMP_TZ"
    ident = oracle_column("ID", "NUMBER", 22, None, None, 10, 0, "N", None, "ALWAYS")
    assert ident.identity == "always" and not ident.insertable
    assert oracle_column("V", "NUMBER", 22, None, None, 10, 0, "Y", None, None, "YES").generated == "virtual"
    assert not oracle_column("X", "XMLTYPE", 2000, None, None, None, None, "Y", None).supported


def test_db2_type_mapping():
    assert db2_column("A", "VARCHAR", 20, 0, "Y", None, "N", " ", "N", 1208).char_semantics is False
    assert db2_column("A", "VARCHAR", 16, 0, "Y", None, "N", " ", "N", 0).type == "BINARY"  # FOR BIT DATA
    ident = db2_column("ID", "INTEGER", 4, 0, "N", None, "Y", "D", "N", 0)
    assert ident.type == "INTEGER" and ident.identity == "by_default"
    assert db2_column("ID", "BIGINT", 8, 0, "N", None, "Y", "A", "N", 0).identity == "always"
    assert db2_column("TS", "TIMESTAMP", 10, 6, "N", None, "N", "A", "Y", 0).generated == "row_change_timestamp"
    assert db2_column("P", "DECIMAL", 15, 2, "Y", None, "N", " ", "N", 0).type == "DECIMAL"


def test_sqlserver_type_mapping():
    c = sqlserver_column("N", "nvarchar", 80, 0, 0, 1, None, 0, 0, "SQL_Latin1_General_CP1_CI_AS")
    assert (c.type, c.length, c.ascii_only) == ("STRING", 40, False)
    c = sqlserver_column("V", "varchar", 40, 0, 0, 1, None, 0, 0, "SQL_Latin1_General_CP1_CI_AS")
    assert c.ascii_only and c.length == 40
    assert not sqlserver_column("V", "varchar", 40, 0, 0, 1, None, 0, 0, "Latin1_General_100_CI_AS_SC_UTF8").ascii_only
    assert sqlserver_column("R", "timestamp", 8, 0, 0, 0, None, 0, 0, None).generated == "rowversion"
    assert sqlserver_column("I", "int", 4, 10, 0, 0, None, 1, 0, None).identity == "always"
    assert sqlserver_column("I", "int", 4, 10, 0, 0, None, 1, 0, None, identity_insert=True).identity == "by_default"
    assert sqlserver_column("G", "uniqueidentifier", 16, 0, 0, 1, None, 0, 0, None).type == "UUID"
    assert sqlserver_column("M", "nvarchar", -1, 0, 0, 1, None, 0, 0, None).length is None


def test_system_not_null_checks_are_skipped():
    assert is_system_not_null_check('"FIRST_NAME" IS NOT NULL')
    assert not is_system_not_null_check("AMOUNT > 0")


def test_check_translation():
    assert translate("[STATUS]='A' OR [STATUS]='B'") == "STATUS=='A' or STATUS=='B'"
    assert translate("\"C\" IN ('IN', 'AND')") == "C in ('IN', 'AND',)"
    parsed = parse_check("ck", "AGE BETWEEN 18 AND 99", {"AGE"})
    assert parsed.parsed
    assert parsed.violated_by({"AGE": 17}) and not parsed.violated_by({"AGE": 18}) and not parsed.violated_by({"AGE": None})
    assert parse_check("ck", "X NOT IN (1, 2)", {"X"}).violated_by({"X": 1})
    assert parse_check("ck", "AMOUNT <> 0", {"AMOUNT"}).violated_by({"AMOUNT": 0})
    assert not parse_check("ck", "LENGTH(NAME) > 2", {"NAME"}).parsed
    assert not parse_check("ck", "D > DATE '2020-01-01'", {"D"}).parsed


def test_vendor_sql_helpers():
    oracle = adapter_class("oracle")(ConnectionProfile("o", "oracle", "h", None, "svc"))
    assert oracle.dsn() == "h:1521/svc"
    assert oracle.positional("a = ? AND b = ?") == "a = :1 AND b = :2"
    assert oracle.placeholders(3) == ":1, :2, :3"
    ss = adapter_class("sqlserver")(ConnectionProfile("s", "sqlserver"))
    assert ss.limit_sql("SELECT DISTINCT a FROM t ORDER BY a", 5) == "SELECT DISTINCT TOP (5) a FROM t ORDER BY a"
    assert ss.quote("we]ird") == "[we]]ird]"
    db2 = adapter_class("db2")(ConnectionProfile("d", "db2", "h", 50001, "DB", "u", "p;w", options={"ssl": True}))
    assert "PORT=50001" in db2.connect_string() and "SECURITY=SSL" in db2.connect_string()


def test_oracle_reads_nchar_columns_through_to_char():
    """Thin mode cannot read NCHAR data when NLS_NCHAR_CHARACTERSET is not AL16UTF16 (DPY-3012)."""
    oracle = adapter_class("oracle")(ConnectionProfile("o", "oracle", "h", None, "svc"))
    oracle._columns[("S", "T")] = {
        "NAME": oracle_column("NAME", "NVARCHAR2", 200, 100, "C", None, None, "Y", None),
        "CODE": oracle_column("CODE", "VARCHAR2", 10, 10, "B", None, None, "Y", None),
    }
    seen = []
    oracle.query = lambda sql, params=(): seen.append(sql) or [(None,)]
    oracle.fetch_existing_values("S", "T", ["NAME", "CODE"], limit=5)
    oracle.max_value("S", "T", "NAME")
    oracle.max_value("S", "T", "CODE")
    assert 'TO_CHAR("NAME") AS "V0"' in seen[0] and '"CODE" AS "V1"' in seen[0]
    assert '"NAME" IS NOT NULL' in seen[0] and "ROWNUM <= 5" in seen[0]
    assert seen[1].startswith('SELECT MAX(TO_CHAR("NAME"))') and seen[2].startswith('SELECT MAX("CODE")')


def test_dpy_3012_gets_a_hint():
    from tdg.prereq import connection_hint
    hint = connection_hint("oracle", Exception("DPY-3012: national character set id 871 is not supported by "
                                               "python-oracledb in thin mode")).lower()
    assert "thick" in hint or "instant client" in hint


def test_profiles_never_hold_passwords(tmp_path):
    path = tmp_path / "connections.json"
    path.write_text('{"X": {"db_type": "oracle", "password": "secret"}}', encoding="utf-8")
    import pytest
    from tdg.engine.errors import ConfigError
    with pytest.raises(ConfigError):
        load_profiles(path)
