"""Repository: DDL per database, runs / keys / jobs / shared connections, and the loader writing to it.
The repository logic runs on SQLite here; only the sequence and the vendor DDL are replaced for the test."""
import json
import itertools

import pytest

from tdg.adapters.base import ConnectionProfile
from tdg.engine.errors import ConfigError
from tdg.loader import purge_repository_run
from tdg.repository import COLUMNS, Repository, RepoSettings, RepoStore, ddl_statements, fit, target_id
from tdg.run_registry import RunRegistry

from .fake_adapter import SqliteAdapter
from .test_loader import CUSTOMER, example, make_loader, specs_from

_SQLITE = {"id": "INTEGER", "int": "INTEGER", "num": "REAL", "ts": "TIMESTAMP", "str": "TEXT"}


class SqliteRepoAdapter(SqliteAdapter):
    def table_exists(self, schema, table):
        return bool(self.query("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                               (f"{schema}_{table}".upper(),)))


class SqliteRepository(Repository):
    """Same logic; SQLite has no sequences, so ids come from a counter and tables from COLUMNS."""
    _ids = itertools.count(1)

    def next_id(self):
        return next(self._ids)

    def missing_objects(self):
        return [self.prefix + t for t in COLUMNS if not self.a.table_exists(self.schema, self.prefix + t)]

    def create(self):
        created = []
        for table in self.missing_objects():
            cols = ", ".join(f'"{c}" {_SQLITE[k]}' for c, k, _, _ in COLUMNS[table[len(self.prefix):]])
            self.a.execute(f"CREATE TABLE {self.a.qualified(self.schema, table)} ({cols})")
            created.append(table)
        self.a.commit()
        return created


@pytest.fixture
def repo():
    adapter = SqliteRepoAdapter({})
    adapter.connect()
    r = SqliteRepository(adapter, "REPO", "TDG_")
    assert r.create() and r.missing_objects() == []
    yield r
    adapter.close()


TARGET = ConnectionProfile("IICS_DB", "oracle", "DbHost", 1521, "orclpdb1", "aravind")


# --- DDL -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("db_type", ["oracle", "db2", "sqlserver"])
def test_ddl_for_every_database(db_type):
    stmts = ddl_statements(db_type, "APPREPO", "TDG_")
    kinds = [k for k, _, _ in stmts]
    assert kinds[0] == "sequence" and kinds.count("table") == len(COLUMNS) and kinds.count("index") == 2
    sql = "\n".join(s for _, _, s in stmts)
    assert "TDG_RUN_PK" in sql and "TDG_JOB_UK1" in sql and "PASSWORD" not in sql.upper()
    assert all(len(name) <= 30 for _, name, _ in stmts)  # Oracle 12.1 identifier limit
    if db_type == "oracle":
        assert '"APPREPO"."TDG_RUN"' in sql and "VARCHAR2(2000)" in sql and "NUMBER(19)" in sql
    if db_type == "sqlserver":
        assert "[APPREPO].[TDG_RUN]" in sql and "DATETIME2" in sql and "CREATE INDEX [TDG_RUN_KEY_IX1]" in sql
    if db_type == "db2":
        assert "BIGINT" in sql and "NO CYCLE" in sql
    with pytest.raises(ConfigError):
        ddl_statements("mysql", "X")


def test_setup_script_per_database():
    from tdg.repository import repository_owner, setup_script
    ora = setup_script("oracle", "", "tdg_repo")
    assert "CREATE USER TDG_REPO" in ora and "GRANT CREATE SESSION, CREATE TABLE, CREATE SEQUENCE TO TDG_REPO" in ora
    assert "QUOTA" in ora and "TO TDG_APP" not in ora and '"<password>"' in ora  # one user owns and uses them
    two = setup_script("oracle", "tdg_repo", "tdg_app", "QA_")
    assert 'ON "TDG_REPO"."QA_RUN" TO TDG_APP' in two and 'GRANT SELECT ON "TDG_REPO"."QA_SEQ" TO TDG_APP' in two
    mss = setup_script("sqlserver", "", "repo_login", database="TDGREPO")
    assert "CREATE LOGIN [repo_login]" in mss and "CREATE SCHEMA [TDG] AUTHORIZATION [repo_login]" in mss
    assert "USE [TDGREPO]" in mss and "GO" in mss and "SCHEMA::" not in mss
    mss2 = setup_script("sqlserver", "TDG", "app_login", database="TDGREPO")
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::[TDG] TO [app_login]" in mss2
    db2 = setup_script("db2", "TDGREPO", "tdgapp", database="REPODB")
    assert "GRANT CONNECT, CREATETAB ON DATABASE TO USER TDGREPO" in db2 and "CONNECT TO REPODB" in db2
    assert 'GRANT USAGE ON SEQUENCE "TDGREPO"."TDG_SEQ" TO USER TDGAPP' in db2 and "USE OF TABLESPACE" in db2
    assert repository_owner("oracle", "", "scott") == "SCOTT" and repository_owner("sqlserver") == "TDG"
    with pytest.raises(ConfigError):
        setup_script("mysql")


def test_fit_counts_bytes():
    assert fit("abc", 5) == "abc"
    assert fit("ééé", 4) == "éé"  # 2 bytes each
    assert fit(None, 3) is None


def test_settings_round_trip(tmp_path):
    RepoSettings(True, "sqlserver", "repohost", 1433, "TDGREPO", "tdg", {"encrypt": True}, "", "TOOLS",
                 "QA_").save(tmp_path)
    s = RepoSettings.load(tmp_path)
    assert (s.enabled, s.db_type, s.host, s.port, s.database, s.schema, s.prefix) == (
        True, "sqlserver", "repohost", 1433, "TDGREPO", "TOOLS", "QA_")
    assert s.profile(tmp_path).password == "" and s.profile(tmp_path).options == {"encrypt": True}
    assert s.name == "DEFAULT" and RepoSettings.load(tmp_path / "missing").enabled is False
    with pytest.raises(ConfigError):
        RepoSettings().profile(tmp_path)


def test_several_named_repositories(tmp_path):
    RepoSettings(True, "oracle", "qahost", 1521, "QAPDB", "repo", name="QA").save(tmp_path)
    RepoSettings(False, "sqlserver", "uathost", 1433, "UATREPO", "repo", name="UAT").save(tmp_path)
    store = RepoStore(tmp_path)
    assert store.names() == ["QA", "UAT"] and store.active == "QA"
    assert RepoSettings.load(tmp_path).host == "qahost"  # the active one
    uat = RepoSettings.load(tmp_path, "UAT")  # named explicitly (e.g. --repository UAT): used though not active
    assert uat.enabled and uat.host == "uathost" and RepoStore(tmp_path).active == "QA"
    store.set_active("UAT")
    store.save()
    assert RepoSettings.load(tmp_path).name == "UAT" and not RepoStore(tmp_path).get("QA").enabled
    with pytest.raises(ConfigError):
        store.set_active("PROD")
    store.rename("UAT", "UAT2")
    with pytest.raises(ConfigError):
        store.rename("QA", "UAT2")
    assert store.active == "UAT2"
    store.remove("UAT2")
    store.save()
    assert RepoStore(tmp_path).names() == ["QA"] and RepoSettings.load(tmp_path).enabled is False
    store.set_active("")  # (none): runs are not recorded
    assert RepoStore(tmp_path).active == ""


def test_single_repository_file_is_imported(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "repository.json").write_text(json.dumps(  # Revision 2.4 format
        {"enabled": True, "db_type": "db2", "host": "db2host", "port": 50000, "database": "REPO", "user": "u"}))
    s = RepoSettings.load(tmp_path)
    assert (s.name, s.enabled, s.db_type, s.host) == ("DEFAULT", True, "db2", "db2host")
    (tmp_path / "config" / "repository.json").write_text('{"enabled": true, "profile": "OLD"}')  # 2.3 format
    assert RepoSettings.load(tmp_path).enabled is False  # no connection in it: nothing to import


def test_password_is_encrypted_and_portable(tmp_path):
    pytest.importorskip("cryptography")
    import shutil
    machine_a, machine_b, machine_c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    s = RepoSettings(True, "oracle", "repohost", 1521, "REPOPDB", "tdg_repo")
    s.set_password("S3cret!", machine_a)
    s.save(machine_a)
    saved = (machine_a / "config" / "repositories.json").read_text()
    assert "S3cret!" not in saved and s.password_enc
    assert RepoSettings.load(machine_a).profile(machine_a).password == "S3cret!"
    shutil.copytree(machine_a / "config", machine_b / "config")  # copy json + key: works at once
    assert RepoSettings.load(machine_b).profile(machine_b).password == "S3cret!"
    (machine_c / "config").mkdir(parents=True)  # copy only the json: the password cannot be read
    shutil.copy(machine_a / "config" / "repositories.json", machine_c / "config")
    with pytest.raises(ConfigError, match="key file"):
        RepoSettings.load(machine_c).profile(machine_c)
    assert RepoSettings.load(machine_c).profile(machine_c, with_password=False).user == "tdg_repo"


def test_repository_may_share_the_target_database_and_schema(tmp_path, monkeypatch):
    """Revision 2.7: the repository may be the database (and schema) being loaded."""
    import tdg.adapters
    from tdg.repository import open_repository
    opened = []

    class FakeAdapter:
        def __init__(self, profile):
            self.profile = profile

        def connect(self):
            opened.append(self.profile)

    monkeypatch.setattr(tdg.adapters, "create_adapter", FakeAdapter)
    same = RepoSettings(True, TARGET.db_type, TARGET.host, TARGET.port, TARGET.database, TARGET.user,
                        schema="aravind")
    repo = open_repository(same, tmp_path, lambda p: "x")
    assert opened[0].host == "DbHost" and opened[0].password == "x"
    assert repo.schema == "ARAVIND" and repo.prefix == "TDG_"


# --- runs and keys ----------------------------------------------------------------------------------------

def test_run_lifecycle_and_keys(repo):
    seq = repo.start_run("20261028-x", "CUSTOMERS", 2, "jobs/c.json", TARGET, 42, {"seed": 42, "tables": []},
                         "logs/20261028-x/run.log")
    repo.record_keys(seq, "ARAVIND.CUSTOMERS", ["ID"], [(1,), (2,), (3,)])
    repo.finish_run(seq, "failed", [{"table": "ARAVIND.CUSTOMERS", "inserted": 3, "rejected": 1, "cleared": None,
                                     "seconds": 1.25, "reject_file": "r.csv"}], "ORA-00001 unique constraint")
    run = repo.runs()[0]
    assert run["RUN_SEQ"] == seq and run["STATUS"] == "failed" and run["ROWS_INSERTED"] == 3
    assert run["ROWS_REJECTED"] == 1 and run["ERROR_MESSAGE"].startswith("ORA-00001")
    assert run["MACHINE"] and run["OS_USER"] and run["DB_USER"] == "aravind" and run["LOG_FILE"].endswith("run.log")
    assert repo.last_runs_by_job()["CUSTOMERS"]["RUN_SEQ"] == seq
    assert repo.run_job(seq) == {"seed": 42, "tables": []}
    assert repo.run_tables(seq)[0]["REJECT_FILE"] == "r.csv"
    tid = target_id(TARGET)
    assert repo.keys(tid, "aravind.customers") == (["ID"], [(1,), (2,), (3,)])
    assert repo.keys("oracle://other:1521/X", "ARAVIND.CUSTOMERS") == ([], [])  # another database
    assert repo.tables_for_run(seq) == ["ARAVIND.CUSTOMERS"]
    repo.forget(tid, "ARAVIND.CUSTOMERS", seq)
    assert repo.keys(tid, "ARAVIND.CUSTOMERS") == ([], [])


def test_long_job_text_is_split_and_joined(repo):
    big = {"seed": 1, "tables": [{"name": f"S.T{i}", "rows": i, "columns": {"C": {"policy": "uuid"}}}
                                 for i in range(400)]}
    assert len(json.dumps(big)) > 3 * 3000
    seq = repo.start_run("r", "big", None, "", TARGET, 1, big, "")
    assert repo.run_job(seq) == big


# --- jobs ---------------------------------------------------------------------------------------------------

def test_job_versions_and_conflicts(repo):
    v1 = repo.save_job("Customers", {"seed": 1, "tables": [{"name": "S.A"}]}, "first")
    assert v1 == 1
    with pytest.raises(ConfigError, match="already has version 1"):
        repo.save_job("Customers", {"seed": 2, "tables": []})  # someone edited without loading v1
    assert repo.save_job("Customers", {"seed": 2, "tables": [{"name": "S.A"}, {"name": "S.B"}]}, "", 1) == 2
    template, version = repo.load_job("Customers")
    assert version == 2 and template["seed"] == 2
    assert repo.load_job("Customers", 1)[0]["seed"] == 1
    jobs = repo.list_jobs()
    assert len(jobs) == 1 and jobs[0]["VERSION"] == 2 and jobs[0]["TABLES"] == "S.A, S.B"
    assert [v["VERSION"] for v in repo.job_versions("Customers")] == [2, 1]
    with pytest.raises(ConfigError):
        repo.load_job("Nope")


def test_shared_connections_never_store_passwords(repo):
    profile = ConnectionProfile("UAT", "oracle", "h", 1521, "svc", "u", password="secret", options={"mode": "thin"})
    repo.publish_connection(profile)
    repo.publish_connection(profile)  # publishing again replaces it
    shared = repo.list_connections()
    assert list(shared) == ["UAT"] and shared["UAT"].password == "" and shared["UAT"].options == {"mode": "thin"}
    assert "secret" not in json.dumps(repo.a.query(f"SELECT * FROM {repo.t('CONNECTION')}"), default=str)


# --- loader writes to the repository -------------------------------------------------------------------------

def test_loader_records_run_and_purges_from_repository(repo, tmp_path):
    data = example(rows=60)
    target = SqliteAdapter(specs_from(data))
    target.connect()
    loader = make_loader(data, target, tmp_path)
    loader.repository = repo
    loader.job_name = "customers_job"
    assert not [i for i in loader.prepare() if i.is_error]
    report = loader.run()
    assert report.status == "done" and report.run_seq is not None
    assert report.log_file.endswith("run.log") and "run" in open(report.log_file, encoding="utf-8").read()
    run = repo.runs("customers_job")[0]
    assert run["STATUS"] == "done" and run["ROWS_INSERTED"] == sum(t.inserted for t in report.tables.values())
    assert {t["TABLE_NAME"] for t in repo.run_tables(report.run_seq)} == {"CORE.CUSTOMER", "CORE.ACCOUNT"}
    # a fresh local registry (another machine) can still purge through the repository
    loader.registry = RunRegistry(tmp_path / "other_machine.sqlite")
    removed = purge_repository_run(report.run_seq, target, repo)
    assert removed[CUSTOMER] == 60 and target.count(CUSTOMER) == 0


def test_repository_failure_never_stops_the_load(tmp_path):
    class Broken:
        def start_run(self, *a, **k):
            raise RuntimeError("repository down")

    data = example(rows=20)
    target = SqliteAdapter(specs_from(data))
    target.connect()
    loader = make_loader(data, target, tmp_path)
    loader.repository = Broken()
    loader.prepare()
    report = loader.run()
    assert report.status == "done" and report.run_seq is None
    assert any("repository not updated" in str(i) for i in report.issues)
