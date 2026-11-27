"""Turns an error into something a user can act on, and writes every error to the log.

All errors pass through here (dialogs, status lines, the Report, the command line, rejected rows), so a rule added to
RULES helps everywhere. Rules match the text of the error, including what the database sent."""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

log = logging.getLogger("tdg")

_SECRET = re.compile(r"""\b(pwd|password|passwd)(\s*[=:]\s*)(\{[^}]*\}|"[^"]*"|'[^']*'|[^\s;,]+)""", re.IGNORECASE)
_ROW_VALUE = re.compile(r"(duplicate key value is |Truncated value: ?|column value: ?)('[^']*'|\([^)]*\)|\S+)",
                        re.IGNORECASE)
_SAME_ERROR_SECONDS = 5  # a task's failure is logged where it happens, then again when its dialog opens
_MAX_MATCHES = 3
_REASON_LENGTH = 200
_DRIVERS = ("oracledb", "pyodbc", "ibm_db", "ibm_db_dbi", "sqlite3")


@dataclass
class Explanation:
    why: str
    fixes: tuple[str, ...]


def _rule(pattern: str, why: str, *fixes: str) -> tuple[re.Pattern, Explanation]:
    return re.compile(pattern, re.IGNORECASE), Explanation(why, fixes)


_REACH = ("Check the host and port.", "Check that the database is running, and that a VPN or firewall is not blocking "
                                      "the port.")
_UNIQUE = ("Clear the table first, or use a higher sequence start.",
           "Start = auto continues numbering above the existing rows.")
_NOT_NULL = ("Include that column on the Columns step, and set its Null % to 0.",)
_MISSING_COLUMN = ("Go back to the Tables step so the tool reads the table again.",)

RULES = [
    # --- values and columns -------------------------------------------------------------------------------------
    _rule(r"overflowed \d+ digits",
          "A {{SEQ:n}} pattern counts up to n digits, so {{SEQ:5}} stops at 99,999. The job needs more rows than that.",
          "Lower the row count or file size so it fits.",
          "Or use a wider {{SEQ}}, if the column is long enough to hold it.",
          "Or, if the column length is fixed, use letters as well as digits, such as [A-Z0-9]{5}."),
    _rule(r"removes the end of the sequence",
          "A value longer than the column is cut from the right. A sequence such as 00000001 in 5 characters becomes "
          "00000 on every row, so the values cannot be unique.",
          "Shorten the pattern to the column length, or make the column longer in the database."),
    _rule(r"no new unique value|value space is exhausted|unique value space|can make only",
          "This column must not repeat, but it cannot make enough different values. Common causes: a short pattern, a "
          "small value list, a fixed value, or a pattern longer than the column, which is cut until values match.",
          "On the Columns step, look at this column's pattern, list or fixed value.",
          "Make sure the pattern is not longer than the Length shown for the column.",
          "Allow more values, for example [A-Z0-9]{5} instead of [0-9]{3}, or lower the row count."),
    _rule(r"no valid row after",
          "The tool tried many times and could not build a row. Unique values ran out, a combination of columns kept "
          "repeating, or a NOT NULL column received an empty value.",
          "Check the unique and NOT NULL columns of this table on the Columns step.",
          "Set Null % to 0 on NOT NULL columns, and allow more values on unique ones.",
          "Lower the row count to see whether the table then works."),
    _rule(r"does not fit (INTEGER|DECIMAL|precision|NUMBER)|(integer|decimal) range .* does not fit",
          "The generated number is larger than the column allows. DECIMAL(7,2), for example, holds at most 99999.99.",
          "Lower the Maximum, or change the expression so the result is smaller.",
          "Or make the column larger in the database."),
    _rule(r"do not fit length|will be trimmed",
          "The values can be longer than the column. With Trim to column length on they are cut from the right, and "
          "with it off the job stops.",
          "Shorten the pattern or format so it fits the column length.",
          "Or make the column longer in the database."),
    _rule(r"is NOT NULL with no default",
          "The database requires a value here and has no default of its own, so the column cannot be left out.",
          "On the Columns step, tick Include for this column and choose a policy."),
    _rule(r"cannot be stored as",
          "The value made by the policy does not suit the column type, such as text in a number or date column.",
          "Choose a policy that matches the column type shown on the Columns step.",
          "For an expression, make sure the result has the right type."),
    _rule(r"column .* does not exist in the table|has no column|is not in the existing target|unknown column|"
          r"refers to unknown",
          "The job names a column that is not in the table or file. It may have been renamed, or the job was made for "
          "another table.",
          "Check the spelling against the columns listed on the Columns step.",
          "If the table has changed, go back to the Tables step and read it again."),
    _rule(r"cannot be generated",
          "This column type, such as XML or a spatial type, cannot be generated by the tool.",
          "Untick Include if the column allows NULL or has a default.",
          "Or use the constant or default policy."),
    _rule(r"is filled by the database",
          "The database fills this column itself, for example an identity or computed column, so it rejects a value "
          "from the tool.",
          "Untick Include for this column on the Columns step."),
    _rule(r"depends on |dependency cycle",
          "A column uses the value of another column that is not being generated, or columns depend on each other in a "
          "circle, so there is no order to fill them in.",
          "Include the column it depends on, or change the expression or {{COL:...}} token so the circle is broken."),
    _rule(r"circular foreign keys",
          "These tables refer to each other, so no table can be loaded first.",
          "Leave one table out of the job, or make one of the foreign key columns optional and generate it as NULL."),
    _rule(r"no parent keys found|existing parent keys need",
          "This foreign key needs values from its parent table, but none were found there.",
          "Add the parent table to the job, using Select related tables on the Tables step.",
          "Or load rows into the parent table first, and connect to that database."),
    _rule(r"driving_parent|children_per_parent",
          "A table generated per parent row needs a column that refers to that parent, and a number of children.",
          "On the Columns step, give the foreign key column the foreign_key policy, and set children min and max."),
    # --- patterns, expressions, rules ---------------------------------------------------------------------------
    _rule(r"invalid regular expression|regex segment|could not be satisfied|unsupported regex|look-ahead|"
          r"anchors and word|unknown token|unclosed '|Pattern is empty|conditional groups|Character class|"
          r"Unsupported (item|character)|Date tokens|Unknown check algorithm|"
          r"\{\{[A-Z]+[^}]*\}+ (needs|is empty|mode|has nothing)",
          "The pattern has a mistake, or uses something the generator does not support.",
          "Open the Regex editor on the Columns step: it shows sample values and the problem as you type.",
          "Example of a valid pattern: CIF[0-9]{3}{{SEQ:7}}. Curly brackets repeat: write [A-Z]{5}, not [A-Z](5)."),
    _rule(r"invalid expression|cannot parse expression|is not allowed|only these functions|keyword arguments|"
          r"Expression is empty|Exponent \S+ is larger|Result would be too long|\(\): cannot convert|\(\) failed in",
          "The expression could not be read. Expressions allow column names, numbers, text in quotes, + - * / and a "
          "fixed list of functions.",
          "Check the brackets and quotes.",
          "Example: decimal(QTY * UNIT_PRICE, 2), or CITY = 'Chennai' AND AMOUNT > 100."),
    _rule(r"is text, not a number",
          "An expression tried arithmetic on a value that is not a number.",
          "Check which values that column holds, or use the expression only on numeric columns."),
    _rule(r"after THEN|a rule starts with WHEN|missing THEN|empty condition|expected key=value|USE needs policy|"
          r"unbalanced quotes|missing value after =|needs 'when'|^(\[ERROR\] )?\S*:? ?rule '|Fix the conditional rules",
          "A conditional rule on the Columns step is not written correctly.",
          "Write it like: WHEN STATUS = 'CLOSED' THEN CLOSED_DATE = NULL.",
          "Or: WHEN COUNTRY = 'IN' THEN PHONE USE policy=phone."),
    _rule(r"is not an ISO date|is not a date|(date|timestamp) range .* is empty|date_min .* is after",
          "A date is in the wrong format, or the From date is after the To date.",
          "Write dates as YYYY-MM-DD, such as 2026-11-04.",
          "A date field also accepts reference_date or an offset such as -5y."),
    _rule(r"integer: need|decimal: min is greater|dob: need|offset_min is greater",
          "The minimum is larger than the maximum, or a setting is out of range.",
          "On the Columns step, set the Minimum below the Maximum."),
    _rule(r"is not a whole number|must be a whole number|is not a valid int|must be integers|must be at least 1|"
          r"'rows' must be",
          "This field takes a whole number.",
          "Type digits only, with no commas or spaces, such as 100000."),
    _rule(r"must be JSON|invalid JSON",
          "Driver options are written in JSON, so names and text need double quotes.",
          'Example: {"mode": "thick"}. Leave the field as {} if you have no options.'),
    _rule(r"Port must be a number",
          "The port is the number the database listens on.",
          "Common ports: Oracle 1521, SQL Server 1433, Db2 50000."),
    _rule(r"sequence start=auto needs a numeric",
          "Start = auto continues from the highest value in the column, which only works when the values are numbers.",
          "Set a fixed Start number on the Columns step, or use a pattern with {{SEQ}}."),
    # --- files -----------------------------------------------------------------------------------------------------
    _rule(r"Permission denied|Errno 13|WinError 5\b|WinError 32",
          "Windows would not let the tool use this file or folder. The file is usually open in another program, such "
          "as Excel, or the folder is read-only.",
          "Close the file in other programs, then try again.",
          "Choose a folder you can write to, such as Documents. Program Files is usually read-only."),
    _rule(r"No space left|Errno 28|WinError 112|not enough space",
          "The disk is full.",
          "Free up space, choose an output folder on another drive, or use a smaller file size."),
    _rule(r"No such file|File not found|Errno 2\b|WinError [23]\b|Folder not found|No flat file for table",
          "The file or folder is not at that location. It may have been moved or renamed.",
          "Check the path, or use Browse to choose it again."),
    _rule(r"\.(csv|txt|dat|tsv|psv|del|asc) is empty|is empty, so its columns",
          "The file has no rows, so there is nothing to read.",
          "Check that this is the right file and that it holds data."),
    _rule(r"Check the delimiter|field larger than field limit|line contains NUL",
          "The file does not match the format settings, so its rows could not be split into columns.",
          "Open File format... and press Preview on the file.",
          "Try another delimiter or text qualifier until the columns look right."),
    _rule(r"codec can't|Unknown encoding",
          "The text holds characters this encoding cannot represent, or the file uses a different encoding.",
          "In File format..., choose utf-8, which can hold every character."),
    _rule(r"delimiter must be|text qualifier must|delimiter and the text qualifier",
          "The delimiter and qualifier are each a single character, and they must be different.",
          "Choose them from the lists in File format..., or type one character."),
    _rule(r"Cannot read template|Unsupported template_version|column config needs a 'policy'|Every table needs a name|"
          r"The job has no tables",
          "This job file is damaged, is not a job file, was made by a newer version of the tool, or has no tables yet.",
          "Open another copy of the job, or choose tables again from the Tables step."),
    _rule(r"No dictionary profile|Dictionary profile .* not found|has no rows to choose from|"
          r"missing mandatory column|no usable rows",
          "The tool needs names and addresses from a dictionary, and the selected one is missing or has no usable rows.",
          "Choose a Dictionary profile in Settings.",
          "Check it in Tools > Dictionary manager with Validate."),
    _rule(r"No country rules|no mobile_pattern|no id_pattern|has no IBAN rules|Country rules are not loaded|"
          r"country_rules\.csv|bban_pattern|Could not generate a .* for ",
          "This country has no phone, ID or IBAN format in config/country_rules.csv.",
          "Choose another country in Settings, or add a row for it to config/country_rules.csv."),
    _rule(r"No test card prefixes",
          "This card type has no test number prefixes configured.",
          "Add prefixes to config/test_bins.csv, or choose another card type."),
    # --- running the job -------------------------------------------------------------------------------------------
    _rule(r"tagged Production",
          "This connection is marked as Production, and the tool blocks loading into production by default.",
          "Use a test connection.",
          "If this really is intended, an administrator can allow it in config/policy.json."),
    _rule(r"max_rows_per_run",
          "The run is larger than the most rows one run may hold. The limit guards against loading far more rows "
          "than intended.",
          "Open Tools > Row limit and raise the limit, or choose No limit if you are not sure how many rows there are.",
          "Or lower the row count. When loading a file, rows up to the last commit are already in the table, so "
          "clear the table or skip those rows before loading again."),
    _rule(r"dependent table .* holds rows|referenced by a foreign key",
          "Another table has rows that refer to this one, so this table cannot be emptied first.",
          "Mark that other table for clearing too, or do not clear this table.",
          "Method auto uses DELETE when TRUNCATE is not allowed."),
    _rule(r"exceed max_errors|rejected rows exceed the limit",
          "Too many rows were rejected by the database, so the run stopped. The most common reason is in the message.",
          "Fix that reason, then purge this run from the Report step and run again.",
          "If some rejected rows are acceptable, raise the limit or choose Continue, no limit under On error in "
          "Settings."),
    _rule(r"extra processes stopped unexpectedly|Set Processes to 1",
          "Generating in parallel could not continue. Each process uses its own memory, and each table needs rows that "
          "can be built independently.",
          "In Settings, lower Processes, or set it to 1 to generate on one process.",
          "Close other programs if memory is low."),
    _rule(r"Loading the files after generating",
          "Bulk files write scripts for the database's own loader, so there is nothing for the tool to load.",
          "In Settings, choose another Load method, or untick Load the files into the database."),
    _rule(r"header does not match the columns|values, but \S+ has \d+ columns",
          "The files were changed, or were not written with the current format, after generation.",
          "Run the job again so that the files are written afresh."),
    _rule(r"the database cannot take more rows",
          "The database itself could not go on, for example because a tablespace or log is full or the connection was "
          "lost. Every further row would have failed the same way, so the run stopped instead of rejecting each one. "
          "The database's own message is in the text.",
          "Fix the cause first: a DBA can add space or restart the connection. The advice for the error code follows.",
          "Then load the remaining rows. Clear the table and load again, or use Purge this run when the table has "
          "a primary key."),
    _rule(r"stopped at the first rejected row",
          "On error is set to stop at the first rejected row. Rows already committed, and the good rows of this batch, "
          "stay in the table, and the tables after this one were not loaded.",
          "Fix the reason in the message, then purge this run from the Report step and run again.",
          "To load the good rows and collect the failed ones in a file, choose another On error in Settings."),
    _rule(r"confirm with --confirm-clear",
          "Clearing removes rows, so it must be confirmed.",
          "On the command line, add --confirm-clear."),
    _rule(r"check constraint .* could not be verified|violate check",
          "The table has a rule on its values (a check constraint), and the generated values break it or cannot be "
          "tested against it.",
          "Give the column a value list or range that satisfies the rule shown in the message.",
          "If you know the values are fine, add the constraint's name to Accepted checks on the Columns tab."),
    _rule(r"already exists on|is also the target",
          "The target table is already there, or two tables point at the same target.",
          "In Settings > Target..., choose Add the rows or Clear it, or give the table another name."),
    _rule(r"A different target works|Bulk files are for",
          "This option works only with certain databases.",
          "Use Oracle to Oracle or SQL Server to SQL Server for a target. Use another load method on other connections."),
    _rule(r"schema \S+ does not exist",
          "The tool creates tables, not schemas, so the target schema must already exist.",
          "Ask a DBA to create it, or choose an existing schema in Settings > Target..."),
    _rule(r"is not connected|^Not connected",
          "This action needs a live database connection.",
          "Press Test connection on the Connect step, or Connect in this window."),
    _rule(r"Table \S+ not found",
          "The table is not in this schema, or this login cannot see it.",
          "Check the schema on the Tables step, and that this login has been granted access to the table."),
    # --- repository and passwords ----------------------------------------------------------------------------------
    _rule(r"No password for|No repository password",
          "The password is not saved, on purpose. The tool looks for it where you type it, or in an environment "
          "variable or the Windows credential store.",
          "Type it in the Password field.",
          "On the command line, set the TDG_PASSWORD_<PROFILE> environment variable."),
    _rule(r"key file|saved password cannot be read",
          "The repository password is encrypted with config/repository.key, and that key is missing or different on "
          "this machine.",
          "Copy config/repository.key from the machine where the password was saved.",
          "Or type the password again in Tools > Repository and save."),
    _rule(r"Repository objects are missing|repository is missing",
          "The repository tables have not been created in this database yet.",
          "Open Tools > Repository and press Create repository tables."),
    _rule(r"repository is not enabled|connection is not set up",
          "No repository is active.",
          "Set one up in Tools > Repository, or choose one in Tools > Active repository."),
    _rule(r"already has version",
          "Someone saved a newer version of this job since you opened it.",
          "Open the latest version first, or save under a new name."),
    # --- Oracle ----------------------------------------------------------------------------------------------------
    _rule(r"ORA-00001\b", "A row has a value the table already holds in a primary key or unique column.", *_UNIQUE),
    _rule(r"ORA-01400\b", "A NOT NULL column received no value.", *_NOT_NULL),
    _rule(r"ORA-12899\b", "A value is longer than the column allows. The message names the column and both lengths.",
          "Shorten the pattern. If the column is measured in bytes, characters outside English can take more than one."),
    _rule(r"ORA-01438\b", "A number is larger than the column's precision allows.",
          "Lower the Maximum or change the expression."),
    _rule(r"ORA-02291\b", "A foreign key value has no matching row in the parent table.",
          "Add the parent table to the job so it loads first, or take the values from existing parent rows."),
    _rule(r"ORA-02292\b", "Other tables have rows that refer to the rows being removed.",
          "Clear those tables as well, children first."),
    _rule(r"ORA-02290\b", "A value breaks a check constraint on the table. The message names the constraint.",
          "Give the column values that satisfy that rule. A DBA can show you its definition."),
    _rule(r"ORA-0(1722|1858|1861|1843|1830)\b", "A value does not suit a number or date column.",
          "Choose a policy that matches the column type."),
    _rule(r"ORA-00942\b", "The table does not exist, or this login cannot see it.",
          "Check the schema, and ask a DBA to grant access to the table."),
    _rule(r"ORA-00904\b", "The statement names a column the table does not have.", *_MISSING_COLUMN),
    _rule(r"ORA-00955\b", "An object with this name already exists in the schema.",
          "Choose another target table name, or use the existing table."),
    _rule(r"ORA-0(1031|1950|1536)\b", "This login lacks a privilege or tablespace quota it needs.",
          "Ask a DBA for INSERT on the table. To create tables it also needs CREATE TABLE and a tablespace quota."),
    _rule(r"ORA-(01653|01654|30036)\b", "The database has run out of space in a tablespace.",
          "Ask a DBA to extend the tablespace, or generate fewer rows."),
    _rule(r"ORA-000(54|60)\b", "Another session is holding a lock on this table.",
          "Try again when that session has finished, or lower Connections in Settings."),
    _rule(r"ORA-01017\b", "The user name or password is wrong.", "Retype them. Oracle passwords can be case sensitive."),
    _rule(r"ORA-28000\b", "This account is locked.", "Ask a DBA to unlock it."),
    _rule(r"ORA-2800[12]\b", "The password has expired or is about to.", "Change it, or ask a DBA to reset it."),
    _rule(r"ORA-125(14|05)\b|DPY-600[13]\b", "The server was reached, but it does not know this service name.",
          "Check the service name in tnsnames.ora or with your DBA. It is often the PDB name, not the SID."),
    _rule(r"ORA-125(41|43|45)\b|ORA-12170\b|DPY-6005\b", "The tool could not reach the database server.", *_REACH),
    _rule(r"ORA-031(13|14|35)\b", "The connection to the database was lost.",
          "Press Test connection again, then repeat the action."),
    # --- SQL Server ------------------------------------------------------------------------------------------------
    _rule(r"\(18456\)|Login failed", "The user name or password is wrong, or this login has no access to the database.",
          "Retype them, and check the database name."),
    _rule(r"\(4060\)|Cannot open database", "This login cannot open that database, or it does not exist.",
          "Check the database name, and ask a DBA to add a user for this login."),
    _rule(r"\((2627|2601)\)|Violation of (PRIMARY|UNIQUE)|duplicate key",
          "A row has a value the table already holds in a primary key or unique column.", *_UNIQUE),
    _rule(r"conflicted with the (FOREIGN KEY|CHECK|REFERENCE)",
          "A value breaks a foreign key or check rule on the table. The message names the rule.",
          "Add the parent table to the job so it loads first, or give the column values that satisfy the check."),
    _rule(r"\(515\)|Cannot insert the value NULL", "A NOT NULL column received no value.", *_NOT_NULL),
    _rule(r"\((8152|2628)\)|would be truncated", "A value is longer than the column allows.",
          "Shorten the pattern, or make the column longer."),
    _rule(r"permission was denied", "This login lacks a permission it needs.",
          "Ask a DBA to grant INSERT on the table. To create tables it also needs CREATE TABLE and rights on the schema."),
    _rule(r"\(208\)|Invalid object name", "The table does not exist, or this login cannot see it.",
          "Check the schema and table name."),
    _rule(r"\(207\)|Invalid column name", "The statement names a column the table does not have.", *_MISSING_COLUMN),
    _rule(r"\(544\)|IDENTITY_INSERT", "Values cannot be inserted into an identity column unless that is switched on.",
          "Untick Include for that column, or set identity_insert to true in the driver options."),
    _rule(r"\(1205\)|deadlock", "Two connections blocked each other, and the database stopped one.",
          "Lower Connections in Settings, or use Standard insert."),
    _rule(r"\(9002\)|transaction log .* is full", "The database's transaction log is full.",
          "Ask a DBA to free log space, or set a smaller Commit every N batches."),
    _rule(r"IM002|Data source name not found|Can't open lib",
          "The ODBC driver or data source named here is not installed on this machine.",
          "Install Microsoft ODBC Driver 18 for SQL Server, or check the name in the Windows ODBC Data Sources tool."),
    _rule(r"certificate verify|SSL Provider|SSL Security",
          "The server's security certificate could not be trusted.",
          'For a test server, add "trust_server_certificate": true to the driver options.',
          "Otherwise, ask a DBA for a certificate this machine trusts."),
    _rule(r"\b08001\b|Named Pipes|server was not found|Connection refused|actively refused|timed out|Login timeout",
          "The tool could not reach the database server.", *_REACH),
    # --- Db2 -------------------------------------------------------------------------------------------------------
    _rule(r"SQL0803N", "A row has a value the table already holds in a primary key or unique column.", *_UNIQUE),
    _rule(r"SQL0530N", "A foreign key value has no matching row in the parent table.",
          "Add the parent table to the job so it loads first."),
    _rule(r"SQL0532N", "Other tables have rows that refer to the rows being removed.", "Clear those tables first."),
    _rule(r"SQL0407N", "A NOT NULL column received no value.", *_NOT_NULL),
    _rule(r"SQL0(433|302|413)N", "A value is too long or too large for its column.",
          "Shorten the pattern or lower the Maximum."),
    _rule(r"SQL0204N", "The table or schema does not exist, or the name is wrong.", "Check the schema and table name."),
    _rule(r"SQL0206N", "The statement names a column the table does not have.", *_MISSING_COLUMN),
    _rule(r"SQL055[12]N", "This login lacks a privilege it needs.", "Ask a DBA to grant it."),
    _rule(r"SQL30082N", "The user name or password is wrong.", "Retype them."),
    _rule(r"SQL30081N|SQL1336N", "The tool could not reach the Db2 server.", *_REACH),
    _rule(r"SQL1013N", "The database name is not known to this server.", "Check the database name."),
    _rule(r"SQL0289N|SQL0968C", "The database or tablespace is out of space.", "Ask a DBA to add space."),
    _rule(r"SQL0911N", "Two connections blocked each other, and the database stopped one.",
          "Lower Connections in Settings, or use Standard insert."),
    _rule(r"SQL0668N", "The table is waiting for an integrity check after a load.",
          "Run SET INTEGRITY FOR the table IMMEDIATE CHECKED, or ask a DBA."),
    # --- general: after the specific rules above, so those come first --------------------------------------------
    _rule(r"could not be loaded|is not installed|No Microsoft ODBC driver|thick mode could not start",
          "A database driver or client that this connection needs is not installed or cannot start.",
          "Open the Prerequisites step: it shows what is missing and how to install it."),
    _rule(r"connection failed",
          "The tool could not open a connection to the database. The database's own reason is in the message.",
          "Check the host, port, service or database name, user and password on the Connect step.",
          "Then press Test connection."),
    _rule(r"cannot read metadata",
          "The tool could not read this table's definition from the database.",
          "Check that the table exists and that this login can see it, then go back to the Tables step."),
    _rule(r"not in the database|changed type|shorter in the database",
          "The table in the database has changed since this job was saved.",
          "Go back to the Tables step so the tool reads the table again, then check its columns."),
    _rule(r"may change or reject rows",
          "A database trigger runs on each inserted row. It can change the row or refuse it, and the tool cannot "
          "predict this.",
          "If rows are rejected or look different, ask a DBA what the trigger does, or disable it for the load."),
    _rule(r"needs '|needs ref\b",
          "The policy chosen for this column needs a setting that is empty.",
          "On the Columns step, select the column and fill in the settings of its policy."),
    _rule(r"value list is empty|value_list file|is missing or empty",
          "The value list has nothing to choose from.",
          "Type values such as A:70,B:30, or choose a file that holds one value per line."),
    _rule(r"must be one of|Unknown (policy|card type|database type)|unknown policy|unknown parameter|"
          r"is not a valid \w+$",
          "A setting has a value the tool does not accept. The message lists what is allowed, when there is a list.",
          "Choose one of the allowed values.",
          "If the job file was edited by hand, correct it there, or set the job up again on screen."),
    _rule(r"is not a number|is not true/false|null_pct",
          "This field holds something other than the kind of value it takes.",
          "Correct the value on the Columns step. Null % is a number from 0 to 100, with no % sign.",
          "Type numbers without commas or spaces."),
    _rule(r"is unique but has a fixed value",
          "A column that must not repeat cannot hold the same fixed value on every row.",
          "Clear its Fixed value on the Columns step, or remove Unique from this column."),
    _rule(r"contains a password",
          "Passwords are never kept in connection profiles, so the tool refuses a file that has one.",
          "Remove the password line from the file, and type the password when connecting."),
    _rule(r"self-referencing key",
          "This column refers to its own table and cannot be empty, so the first row has no row to refer to.",
          "Allow NULL in the column, or load the first row some other way before this job."),
    _rule(r"no policy can build a",
          "Another column reads from a person or address that no column in this table creates.",
          "Add a name or address column to the same Entity group, or use the group of a parent table."),
    _rule(r"file size is for|File size \S+: use",
          "A file size works only on a table with its own row count. Write it as a number and a unit.",
          "Set it on the parent table, and write it like 500 MB, 64 KB or 1.5 GB."),
    _rule(r"targets \S+, which is not generated",
          "A conditional rule sets a column that is not part of the job.",
          "Tick Include for that column on the Columns step, or change the rule."),
    _rule(r"appears twice|is not in the job",
          "The job's list of tables does not match the table named here.",
          "Check the tables on the Tables step, and remove the duplicate if there is one."),
    _rule(r"Cannot (read|write|open|create) ",
          "A file or folder could not be used. The reason is at the end of the message.",
          "Check the path, that the file is not open in another program, and that you may write to the folder."),
]

# When no rule matches: by the kind of error.
_BY_TYPE = {
    "MemoryError": Explanation("This machine ran out of memory.",
                               ("Close other programs, and lower the row count or file size.",
                                "Keep the unique setting only on columns that need it: each one remembers its values.")),
    "ConnectionError": Explanation("The connection was lost.", ("Check the network, then press Test connection.",)),
    "TimeoutError": Explanation("The other side did not answer in time.",
                                ("Check the network and that the database is running.",)),
    "OSError": Explanation("Windows reported a problem with a file, folder or network connection.",
                           ("Check the path in the message, that the file is not open elsewhere, and free disk space.",)),
    "ImportError": Explanation("A component the tool needs is not installed.",
                               ("Open the Prerequisites step: it shows what is missing and how to install it.",)),
}
_FROM_DATABASE = Explanation("The database refused this action. Its own message is shown above.",
                             ("Search for the error code in the message, or show it to a DBA.",))
_UNEXPECTED = Explanation("This is an unexpected problem inside the tool, not something you did wrong.",
                          ("Press Copy and send the text to whoever supports the tool.",
                           "The same details are in logs/tdg.log."))


def scrub(text: str) -> str:
    """Passwords never reach the screen or a log, even if a driver repeats its connection string."""
    return _SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)


def hide_values(text: str) -> str:
    """Some databases quote the row's value in their message; generated row data stays out of the logs."""
    return _ROW_VALUE.sub(r"\1(value hidden)", text)


def reject_reason(message: str) -> str:
    """One database message as a short reason, so rows rejected for the same reason count together."""
    lines = hide_values(scrub(str(message))).strip().splitlines()
    reason = lines[0] if lines else "Unknown reason"
    return reason if len(reason) <= _REASON_LENGTH else reason[:_REASON_LENGTH] + "..."


def explain(error) -> list[Explanation]:
    """Explanations for an error or message, best first. Empty when there is nothing useful to add."""
    text = str(error)
    found: list[Explanation] = []
    for pattern, explanation in RULES:
        if pattern.search(text) and explanation not in found:
            found.append(explanation)
            if len(found) == _MAX_MATCHES:
                break
    if found or not isinstance(error, BaseException):
        return found
    for kind in type(error).__mro__:
        if kind.__name__ == "TdgError":
            return []  # the tool's own message, written for the user
        if kind.__name__ in _BY_TYPE:
            return [_BY_TYPE[kind.__name__]]
    if type(error).__module__.split(".")[0] in _DRIVERS:
        return [_FROM_DATABASE]
    return [_UNEXPECTED]


def guidance(error) -> str:
    """The advice alone: why it happened, then numbered steps."""
    parts = []
    for explanation in explain(error):
        steps = [f"  {i}. {fix}" for i, fix in enumerate(explanation.fixes, start=1)]
        parts.append("Why this happened:\n  " + explanation.why + "\n\nWhat to do:\n" + "\n".join(steps))
    return "\n\n".join(parts)


def describe(error) -> str:
    """The message followed by the advice."""
    advice = guidance(error)
    text = scrub(str(error))
    return f"{text}\n\n{advice}" if advice else text


def short_advice(error) -> str:
    """One sentence or two, for a summary line: the reason and the first step."""
    found = explain(error)
    return f"{found[0].why} {found[0].fixes[0]}" if found else ""


_last_logged: tuple[str, float] = ("", 0.0)


def log_error(where: str, error, details: str = "") -> None:
    """Write an error to logs/tdg.log (and the run's log during a run): where, message, advice, technical details."""
    global _last_logged
    message = hide_values(scrub(str(error)))
    now = time.monotonic()
    if message == _last_logged[0] and now - _last_logged[1] < _SAME_ERROR_SECONDS:
        return
    _last_logged = (message, now)
    sections = [f"[{where}] {message}", guidance(error), hide_values(scrub(details)).rstrip()]
    log.error("%s", "\n".join(s for s in sections if s))
