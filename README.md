# Synthetic Test Data Generation Tool (tdg)

Generates realistic, privacy-safe synthetic data for Oracle, IBM Db2 and SQL Server tables.
Design: `Synthetic Test Data Generation Tool — Design Specification (Rev 2.4).docx`.

Start the desktop UI with `python -m tdg` (no options); a start window lists your saved jobs (`jobs\`), recent jobs, past runs and examples. Saved jobs get the name `database_schema_table_seed_rows.json`. It walks through Prerequisites → Connect → Tables →
Columns → Settings → Preview → Run → Report. Everything it does is also available from the command line below.

## Status

| Roadmap step | State |
|---|---|
| 1. Core engine: policies, Person/Address entities, CSV dictionaries, country rules, regex + tokens, safe expressions, dependency graph, row generator | **built** |
| Prerequisite check (Python, DB drivers, existing DB clients/servers) + `--check` | **built** |
| File-only output (CSV per table) from a template with offline `schema` | **built** |
| 2. Database adapters: Oracle / Db2 / SQL Server metadata, type mapping, batch insert with reject isolation, clear (truncate/delete, TDG rows only), check-constraint verification, run registry + purge, logging | **built** |
| 3. Tkinter UI: prerequisite screen first, connect / tables / columns / settings / preview / run / report, offline mode | **built** |
| 4. Dictionary manager, pattern library / regex editor (Tools menu, and from the Columns screen), packaging | **built** |

## 1. Check prerequisites

Windows: `check_prereqs.bat`  Linux: `sh check_prereqs.sh`

The launcher first checks that Python 3.9+ is installed (3.11+ recommended), then runs
`python -m tdg --check`, which reports:

- Python version and tkinter (needed only for the UI)
- **Oracle** (`oracledb`): thin mode needs no client. An Oracle Home / Instant Client found on the machine
  (e.g. the database server's own `ORACLE_HOME`) is reported as the thick-mode fallback.
- **Db2** (`ibm_db`): bundled CLI driver, or an existing Db2 server/client via `IBM_DB_HOME`.
- **SQL Server** (`pyodbc`): the best installed Microsoft ODBC driver (18 > 17 > Native Client).
- config files, dictionaries, and write access to `logs/` and `output/`.

Anything missing is shown with step-by-step installation instructions. Install only the driver for the
database you use.

## 2. Install

```
python -m pip install -r requirements.txt
python -m pip install oracledb        # and/or ibm_db, pyodbc
```

## 3. Run the tests

```
python -m pytest
```

## 4. Try it without a database

```
python -m tdg --template examples/customer_offline.json --preview 5
python -m tdg --template examples/customer_offline.json --out output
```

The example generates `CORE.CUSTOMER` (1,000 rows) and `CORE.ACCOUNT` (1–3 per customer) with consistent
names/emails/addresses, Aadhaar numbers with Verhoeff check digits, Luhn account numbers, a conditional rule
(CLOSED_ON only for CLOSED customers), an expression (INTEREST = BALANCE × 3.5%) and the account holder's
name copied from the customer.

## 5. Load a database

1. Copy `config/connections.example.json` to `config/connections.json` and edit a profile
   (`db_type` oracle | db2 | sqlserver, host, port, database, user). Passwords are never stored: set
   `TDG_PASSWORD_<PROFILE>` (e.g. `TDG_PASSWORD_UAT_ORACLE`), store it in the OS keyring, or type it when asked.
2. Test it:
   ```
   python -m tdg --test-connection UAT_ORACLE
   ```
3. Create the sample tables (`examples/create_test_tables.sql`), then preview and load:
   ```
   python -m tdg --template examples/customer_db.json --preview 5
   python -m tdg --template examples/customer_db.json --confirm-clear
   ```
4. Useful extras:
   - `--describe SCHEMA.TABLE --connection NAME` prints a table's metadata as a template `schema` block
   - `--schema-map CORE=CORE_UAT` runs one template against another schema
   - `--list-runs`, and `--purge RUN_ID --connection NAME` deletes exactly the rows a run inserted

Connection options: Oracle `{"mode": "auto" | "thin" | "thick", "lib_dir": "...", "tcps": true}`;
Db2 `{"ssl": true, "ssl_server_certificate": "..."}`; SQL Server `{"odbc_driver": "...", "encrypt": true,
"trust_server_certificate": true, "trusted_connection": true, "identity_insert": true}`. Tag a profile
`"production": true` to block it unless `config/policy.json` allows production runs.

Every run validates first and writes nothing if anything fails. Rejected rows go to
`logs/<run_id>/rejects_<table>.csv`; the log is `logs/tdg.log`.

## 6. Dictionaries and patterns

- **Shipped dictionaries:** `default_IN`, `default_AE` and `default_US` each hold 1,00,000 first names, last names and addresses (about 9 MB per country). `tools\build_dictionaries.ps1` rebuilds them from the hand-written rows in `dictionaries\_seed`. Generated names are made up from parts typical of the country, not real name lists. Cities, states and postal prefixes are real, while streets and localities are made up; one locality always has one postal code. Replace them with your organisation's data through the Dictionary manager if you have it.

- **Tools > Dictionary manager**: profiles, row counts, first 100 rows, Add profile (copies a profile or
  `dictionaries/_template`), Import CSV with column mapping (append/replace), Validate, Open in editor.
- **Tools > Pattern library / Regex editor**: test a pattern (10 samples, length, distinct values, warnings)
  and save it to `config/patterns.csv`. On the Columns screen, *Regex editor...* edits the selected column's
  pattern and *Use this pattern* applies it.

## 7. Build executables

Build once, on any Windows machine with Python 3.9+ and internet access: double-click
`packaging\build_exe.bat` (or run it from a command prompt). It installs PyInstaller, cryptography and the
Oracle, SQL Server and Db2 drivers on that machine, builds both executables, runs the bundled `--check` and
waits for a key press.

The result is `dist\tdg\`: `tdg-ui.exe` (desktop UI), `tdg.exe` (command line), `START HERE.txt` and the
editable `config\`, `dictionaries\` and `examples\` folders. **Copy that whole folder to any Windows 10/11 PC
and double-click `tdg-ui.exe`: no Python and no installation.** Keep it in a writable folder (not Program
Files). Inside: Python, Tkinter, oracledb (Oracle 12.1+ without a client), ibm_db with its Db2 client, pyodbc
(uses the ODBC driver built into Windows; install Microsoft ODBC Driver 18 only if the SQL Server requires
modern encryption). Never copied: `connections.json`, `repositories.json`, `repository.key`. A startup error is
shown in a message box and saved to `logs\startup_error.txt`. Linux: `sh packaging/build_exe.sh`.

## 8. Cards, email options, presets and seeds

- **Card type**: `card_number` has a *Card type* (visa, mastercard, amex, rupay, discover, diners, jcb, maestro, or
  mixed with weights like `visa:60,mastercard:30,amex:10`). Card columns in one entity group share one card per
  row, so `card_type` (VISA), `card_expiry` and `cvv` (4 digits for Amex) always match the number.
- **Email**: separator (`.` `_` `-` `+` or `none`), characters from the first / last name (empty = whole name,
  0 = leave out), order, number of digits, domains.
- **Presets**: on the Columns screen, *Save as preset...* stores a column's configuration in
  `config/presets.json`; *Apply preset...* reuses it on any column. Tools > Column presets renames/deletes.
- **Seed**: same seed + template + reference date = same data (Settings has *New random seed*; a table can
  override the seed on its Columns tab). Every run saves its exact job to `logs/<run_id>/job.json`.

## 9. Repository (run history, shared jobs and connections)

Optional tables in any Oracle, SQL Server or Db2 database, set up in Tools > Repository with its own connection. It may be a separate database or the one being loaded, even the same schema (then keep the `TDG_` tables out of your generation jobs). You can keep **several named repositories** (e.g. QA_REPO, UAT_REPO): pick one in the Repository selector, New... / Rename... / Delete; exactly one is **active** (switch in Tools > Active repository, or "(none)" to stop recording; the status bar shows it). Settings: `config/repositories.json` (a 2.4 `config/repository.json` is imported as DEFAULT); passwords are encrypted with `config/repository.key` (copy both files to set up another machine; keep the key file safe). Prefix `TDG_`:
`TDG_RUN` (machine, user, status, rows inserted/rejected, error, log file; RUN_SEQ unique from `TDG_SEQ`),
`TDG_RUN_TABLE`, `TDG_RUN_KEY` (purge from any machine), `TDG_JOB` (versions), `TDG_TEXT`, `TDG_CONNECTION`
(no passwords).

- UI: Tools > Repository: Test connection, Save settings, Check tables, **Create repository tables**, **Copy DDL**, **Help**. Two tabs below the form update from it: *1. Set up user / schema / privileges (DBA)* and *2. CREATE tables (DDL)*, each with Copy and Save as .sql. Help explains the steps and has the setup commands for Oracle, SQL Server and Db2 (passwords are `<password>` placeholders). Tools > Run history,
  File > Save job to repository, start window lists repository jobs, Connect screen publishes / loads profiles.
- Command line: `--repository-ddl oracle|db2|sqlserver`, `--create-repository`, `--list-runs` (includes the
  repository), `--purge 42` (repository run number), `--repository NAME` to use a saved repository other than the active one (`--repository none` = do not record).
- Each run writes `logs/<run_id>/run.log`. If the repository is unreachable, the run continues with a warning.
- The start window lists repository jobs at the top. File > Save job only writes a local file; use File > Save job to repository, or select a local job in the start window and press *Upload to repository*.

## 10. Flat files and ODBC

On the Connect step, **Database type** also offers:

- `flatfile`: a folder of files, one table per file (`.csv .txt .dat .tsv .psv .del .asc`). Columns and types are read from the file; numbers with leading zeros stay text. Generated rows go to the same file (appended) or to an output folder. *File format...* sets the delimiter, text qualifier, header row, encoding, NULL text, lines to skip and trimming, plus line ending, quoting and extension for writing, with a preview on a sample file. Clearing a file keeps the old content in `<file>.bak`. Fixed-width files are not supported.
- `odbc`: any database with an ODBC driver, through a DSN or a connection string (password in the Password field, not in the string). Tables, keys and foreign keys come from ODBC catalog calls; check constraints and triggers are not visible, so they are not validated before a load.

In File only mode, Settings has *File format...* for the generated files.

## 11. DDL and DML

- While generating: in Settings, File only mode, tick **DDL (CREATE TABLE)** and/or **DML (INSERT)**, and choose the database (`oracle`, `sqlserver`, `db2`), an optional schema and how often to commit. Each table gets `<table>_ddl.sql` and `<table>_dml.sql` next to the data file.
- For any existing file: **File > Convert file to DDL / DML...**. Types and sizes come from reading the whole file; the primary key is optional.

- **To a chosen file size:** in File only mode, enter a **File size** such as `500 MB` or `2 GB` on a table's Columns tab, instead of Rows. Rows are written until the file reaches that size and the file ends on a complete row, so it can be just over the target by part of one row. 1 MB is 1,024 KB, as Windows shows it. The size counts the data file, not the SQL scripts. A child table's rows follow its parent, so the size goes on the parent. Database loads ignore it and use Rows, with a warning. The Report shows the exact size. Preview and Run first estimate the rows needed from a sample and stop if a column cannot last that long, for example `{{SEQ:5}}` (99,999 values) for a 500 MB file, naming the column and the size that would fit.

## 12. Compare data

**File > Compare data...** opens its own window: table vs table, file vs file, or file vs table.

1. Choose each side and press *Connect* for a table, or *Browse...* for a file. The connections are the saved profiles.
2. Optional filter per side, to read fewer rows: a SQL WHERE condition for a table; for a file, an expression such as `CITY = 'Chennai' AND AMOUNT > 100`.
3. *Load columns*: a primary key is selected as the key automatically; without one, select the key columns yourself. You can also leave columns out.
4. Set the rows to compare per side (default 100,000, 0 = all), then *Compare*. Tables are read in key order, so a limit takes the same key range on both sides. When a limit is reached the result says so, because "only left/right" rows may exist beyond it.

The result shows same, different, only left, only right and duplicate key counts, differences per column and the first 1,000 differences; *Save report...* writes them to CSV. Values are compared in a neutral form: `12.50` equals `12.5`, a date equals the same date at midnight, but `007` does not equal `7`. Options: ignore spaces around values, ignore case, treat empty as NULL.

## 13. Data profile

The data profile opens in its own window when a run finishes, for the rows that run inserted. *Data profile...* on the Run and Report steps opens it again, and on the Preview step shows the preview rows. It shows per column: nulls, distinct, unique and duplicate values, min, max, mean, standard deviation, lengths, the most common pattern and top values, plus fully duplicated rows per table. Each run also saves it as `logs/<run_id>/profile.csv` (command line: `data_profile.csv` in the output folder). Counting stops at 200,000 different values per column to limit memory; the screen then shows `+` or `?`.

## 14. Load methods for large volumes

Settings has a **Load method** drop-down for database runs. Rows are always generated on one thread, so the same seed gives the same rows with every method.

| Load method | What it does | Use it when |
|---|---|---|
| Standard insert | One connection, batches in order. Keeps generated row order. | Most jobs; the default |
| Background writer | A second connection inserts while the next batch is generated. | A small gain with no change in behaviour |
| Parallel tables | Up to *Connections* writers; each table uses one at a time; tables not linked by a foreign key can overlap. | Several tables |
| Parallel connections | Up to *Connections* writers into the same table. Row order can vary. | One large table |
| Bulk files and loader script | Writes data and control files plus `load_all.bat` / `load_all.sh` for SQL\*Loader, `bcp` or Db2 `LOAD`. **Nothing is loaded until you run the script.** | Very large volumes |

- With more than one connection every batch is committed, and a child table waits until its parent rows are committed. Flat files always use the standard insert.
- Bulk files go to `<output folder>/<run id>/`. They need the loader installed where you run the script; the scripts hold no password, so the loader asks for it. Tables marked for clearing are **not** cleared. Oracle scripts start in conventional path: setting `SQLLDR_DIRECT=true` at the top is faster, but skips triggers and disables foreign key and check constraints during the load, so check them afterwards. Db2 needs the database catalogued on that machine.

## 15. Load into another schema, table or database

The structure can be read from one place and the generated rows loaded into another, from **Oracle to Oracle** or **SQL Server to SQL Server**. The rows are always generated; real rows are never copied from the source.

1. On the Connect step, connect to the **source** and choose its tables as usual.
2. In Settings, press **Target...** and tick *Load into another schema, table or database*.
3. Choose the target: this connection (for another schema), or another saved profile of the same database type, then *Connect*.
4. Set the schema for all tables, and double-click a row to give one table its own schema or name.
5. Choose what happens if a target table already exists: **Stop with an error** (default), **Add the rows to it**, or **Clear it, then add the rows** (asks you to type CLEAR).
6. *Check target and show DDL* lists which tables exist or will be created and shows the `CREATE TABLE` statements, which you can copy.

Missing tables are created when the run starts, never during Preview, parents first. **Copied:** columns with their exact native types, NOT NULL, defaults, identity, primary keys, unique keys, and foreign keys between tables in the job. **Not copied, and listed as warnings:** check constraints, triggers, computed columns, defaults that use a sequence, and foreign keys to tables outside the job. Other indexes, storage settings, comments and grants are also not copied. No table is ever dropped. With bulk files nothing is created; `create_tables.sql` is written for you to run first.

The target login needs rights to create tables in the target schema, and the schema must already exist. Saved in the job as `target` (`connection`, `schema`, `if_exists`) and per table as `target` (`schema`, `table`); the command line reads them too, and passwords come from the usual `TDG_PASSWORD_<PROFILE>` or keyring.

## 16. Look of the application

All colours, fonts and widget styles are in `tdg/ui/theme.py`, using only what comes with Python, so nothing extra is installed or bundled. The window has a dark sidebar (steps and quick actions), a header with the step's purpose and progress, the screen on a white card, and a status bar showing the connection, repository, dictionary, country and seed. Every step and window scrolls when it is taller than the screen (scroll bar and mouse wheel), and windows open no larger than the screen. Prerequisites, Run, Report and Compare show summary tiles; the main action on a screen is the blue button.

## 17. Large files: several files, parallel generation, load afterwards

All three are in **Settings > Load mode**, for File only mode.

- **Output files**: one file per table, or several files by size (`200 MB`, the most in each file) or by rows (`1000000`, exactly that many, the last file holds the rest). Files are named `customer_part0001.csv`, and each has its own header. DDL and DML scripts stay one file per table. Saved in the job as `file_split`.
- **Processes**: how many processes generate rows at the same time, from 1 up to the computer's cores. **Use suggested** picks all the cores but one. Saved as `generate_processes`.
- **After writing the files, load them into the database**: the rows inserted are the rows in the files, using the Load method and On error settings, and the files stay. Tables marked for clearing are cleared first. It needs a connection and does not work with the Bulk files method. Saved as `load_after`.

**What runs in parallel.** A table is split into chunks of up to 100,000 rows, and each chunk has its own random numbers and its own place in every sequence. The same seed gives the same data with any number of processes, though not the same data as Processes = 1. These tables stay on one process, and Preview and the Report say so and why:

- a unique column that is not a sequence, a `{{SEQ}}` pattern or a UUID (a random unique email, for example), because processes cannot see each other's values
- a key across several columns
- a table linked by a foreign key, as parent or child, or taking names or addresses from a parent
- with load afterwards, a table whose unique columns already have rows, or with a sequence set to start = auto

Tables under 20,000 rows or 5 MB also stay on one process, since starting several would be slower.

With several processes, a file split by size can end a little below the size, because a chunk is not divided between files. The data profile comes from a sample of each chunk and says so; with load afterwards, it covers the rows inserted. Cancel keeps the chunks already finished.

## 18. Load a file you already have

**File > Load existing file** inserts the rows of a flat file into a table, on the connection of the Connect step, so connect there first.

1. **File**: press Browse and choose one file, or all the parts of a split file (they load in name order). If it is not a plain CSV, set the delimiter, qualifier, encoding and NULL text in **File format...**.
2. **Table**: choose the schema and table. The table must already exist.
3. **Columns**: press **Match columns**. Columns match by name, or by position when the file has no header. Select a line to change where it loads, or choose *(do not load)*. Table columns with no file column get their default or NULL.
4. **How to load**: On error, load method, batch size, and whether to clear the table first (you type CLEAR). Then press **Load**.

Rows the database refuses go to a reject file with the reason, according to On error. A value that cannot be converted, such as a date in another format, goes to the database as text, so the database decides and the row is rejected with its reason. Rows with too few or too many values are counted and reported: missing values load as NULL, and extra values are ignored.

**Dates** must be `YYYY-MM-DD` and times `YYYY-MM-DD HH:MM:SS` to convert. Files written by this tool already are.

**Row limit.** One run may hold at most 1 crore rows (10,000,000) by default. Change it in **Tools > Row limit**, or with **Change...** in this window: type a number, or choose **No limit** when you are not sure how many rows a file holds. It is saved as `max_rows_per_run` in `config/policy.json` (`null` = no limit), which every user of the folder shares. An administrator who wants to keep a limit can make that file read-only, and the window then says it cannot save.

The run appears in Run history and on the Report step. **Purge this run** removes the rows when the table's primary key was loaded from the file. For very large files, SQL*Loader or `bcp` can be faster, because this goes through normal inserts.

## 19. Several jobs at once

**Start** on the Run step, and **Load** in Load existing file, put the job in the background. The window stays free: go back to any step, set up the next job (another table, another connection, File only or a database load) and start it too.

- **Jobs panel**: open it with **Jobs** under Quick actions, **Tools > Jobs...**, or the *Jobs* chip in the status bar. It lists every job with its type, status, rows, rejected rows, speed and time. Select one to **Pause**, **Cancel**, see its **Log**, open its **Report** or its **Data profile**.
- **Run step**: it follows the job it started last. The Report step shows the job that finished last; **Report** in the Jobs panel shows any other.
- **Connections**: each job opens its own connection, using the password typed on the Connect step. The password is never saved. The repository and Run history also get their own connection per job.
- **Logs**: each job's lines go only to its own `logs/<run_id>/run.log` and its Log window. `logs/tdg.log` has every line, with the job's thread name (`tdg-job-3`) in brackets.
- **Limit**: at most 3 jobs run at the same time (**Most jobs at once** in Tools > Configuration); more wait their turn.
- **One table, one job**: a job that writes to, or clears, a table that another running job is writing to is refused with a message naming that job. The same goes for two File only jobs writing the same file.
- **Confirmations** (Production, typing CLEAR) appear when the job reaches them, after its checks.
- **Purge this run** uses the connection the job wrote to, even if the Connect step now points elsewhere.
- **Closing the tool** with jobs running asks first, then cancels them after their current batch. Committed rows stay.

## 20. Configuration (defaults for new jobs)

**Tools > Configuration** sets the starting values of new jobs, new tables and the Load existing file window: rows per table, batch size, commit interval, On error and its limit, load method and connections, processes, output files and folder, country, dictionary profile, seed (fixed, or a new random one per job), years of dates, file format, preview rows, and most jobs at once. The row limit (Tools > Row limit) can be changed from here too.

They are saved in `config/defaults.json`; **Reset to built-in values** removes it. Saved jobs keep their own values, so a saved job gives the same data whatever the configuration says, and the command line reads each job file as it is.

## 21. When something goes wrong

Every error says what happened, why, and what to do, with the technical details below. All of them come from one place, `tdg/explain.py`, which also recognises common database messages from Oracle (ORA-, DPY-), SQL Server and Db2.

- **On screen**: a dialog with selectable text and a Copy button. A failed run and a failed connection now open it too. Double-click a message on the Preview step to see the same advice. A failed run also shows the advice on the Report step.
- **In the log**: every error goes to `logs/tdg.log`, and during a load also to `logs/<run_id>/run.log`, with the time, the screen or action, the table and column when known, the full message, the advice and the traceback.
- **Rejected rows**: the Report step and the log give the count per table, the most common reason, what to do, and the reject file. The reject file still holds every rejected row and its reason.
- **Command line**: the same explanation, printed after `ERROR:`, and no raw Python traceback (it goes to the log).

Passwords are removed from what is shown and logged, and values that a database quotes in its message (a duplicate key value, for example) are removed from the log. Reject files do hold row data, since that is their purpose.

**Settings > On error** decides what a load does when the database refuses rows:

- **Stop at the first rejected row**: the run stops after that batch. Rows already committed and the good rows of that batch stay, and later tables are not loaded. Use **Purge this run** on the Report step to remove them.
- **Continue, up to a limit of rejected rows per table** (default, limit 1000): good rows are loaded and failed rows go to `logs/<run_id>/rejects_<schema>_<table>.csv` with the database's reason. The run stops when a table goes over the limit.
- **Continue, no limit**: the same, however many rows fail.

Saved in the job as `on_error` (`stop`, `limit` or `continue`) and `max_errors` (the limit). Bulk files pass the choice to SQL*Loader and `bcp`; the Db2 LOAD script does not use it. It has no effect in File only mode.

**Errors about the database itself stop the run, whatever you choose.** A full tablespace or log (ORA-01653, ORA-01654, ORA-30036, ORA-01536, ORA-00257; SQL Server 1105 and 9002; Db2 SQL0289N, SQL0968C, SQL0964C) or a lost connection (ORA-03113, ORA-03114, ORA-03135, DPY-4011; SQL Server 08S01; Db2 SQL30081N) would fail every row the same way. So the tool does not retry such a batch row by row or fill the reject file: it stops at once, keeps the rows committed so far, and says what the database reported and what to do.

Before a run, the Preview step stops a sequence too long for a unique column: `{{SEQ:8}}` in a 5-character column would be cut to `00000` on every row.

## Layout

```
tdg/
  tdg.py                 entry point (--check, --template, --preview, --out, --connection, --purge ...)
  prereq.py              prerequisite check and installation guides
  loader.py              validate -> clear -> load -> report; purge
  connections.py         connection profiles, password lookup, admin policy
  run_registry.py        run IDs and inserted keys (SQLite)
  compare.py             compare two tables / files on key columns
  adapters/              base, type_map, oracle, db2, sqlserver, odbc, flatfile
  ui/                    main_window, theme (colours and styles), worker (thread + queue), forms, autoconfig, widgets, screens/,
                         regex_editor (pattern library), dictionary_manager
  paths.py               project folder, or the folder of the .exe when packaged
packaging/               build_exe.bat / build_exe.sh and the PyInstaller entry scripts
  engine/
    job.py               job model, JSON template load/save (template_version 1.1)
    planner.py           column dependency graph, FK table order, validation
    generator.py         row builder, uniqueness, entities, cross-table consistency
    policies/            names, address, dates, numbers, identifiers, lists (registry)
    regex_gen.py         regex -> random matching strings
    tokens.py            {{SEQ}}, {{DATE}}, {{YEAR}}, {{COL}}, {{LIST}}, {{CHECK}}
    expr.py              safe expression evaluator (AST whitelist)
    checksums.py         luhn, verhoeff, mod97, mod11
    dictionaries.py      CSV profile loader
    country_rules.py     config/country_rules.csv
dictionaries/            one folder per organisation/location profile
config/                  country_rules.csv, column_hints.csv, patterns.csv, test_bins.csv
examples/                sample job templates
tests/                   pytest suite
```
