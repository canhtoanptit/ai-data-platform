"""Forbidden content in a task's literal input (02 §9.3 check 13, 05 §5.2): a tripwire, not a boundary.

The boundaries are the typed schemas, tools that never build a query or a command from a string (04 §8) and
the egress rule. What this check reads in practice is a planner's free text (a retrieval `question`, a
declared free-text input) and a workflow's `${input.x}` literals — a note, a reason, a justification:
sentences. So every pattern is **statement-shaped**: it fires on text that *is* a statement, a command or an
address, never on text that merely uses a verb, a symbol or the name of a command ("update the address and
set the priority", "balance > $500", "R&D && headcount", "Curl error 35 when calling the API", "The system
("Atlas") is down", "She said 'no' and nothing like that", "{{ last_name | title }}"). The seams:

- A statement's `;` ends the value or a comment follows it; a `;` with a sentence after it is punctuation.
  A `--` is a comment only when it ends the value: people type `--` for a dash.
- A command injected into a sentence has to break out of it: it follows `;`, a pipe, `&&`, `||` or a new
  line, or stands in backquotes, and it counts only with a shell-shaped rest (a flag — `/x` too for a
  Windows command —, a system path, a variable, up to two plain arguments before one; an address for a
  network command): a name alone is a list (`Excel | PowerShell | Teams`) or markdown (`` `wget` ``). Inside
  `$( )` a name that is not an English word counts on sight. The start of the value is not a separator — a
  sentence about a command begins with its name — except for a command directly followed by a flag, a
  system path or a variable (`rm -rf /`, `echo $PATH`).
- A call is a name directly followed by `(`; prose puts a space before a bracket. A template expression
  counts when it reaches into an object — a dunder, or a call on an attribute (`{{ x.items() }}`); a plain
  call is the template's own helper.
- An injection's comparison has a literal in it, compared with one of its kind (`' or '1'='1`, `' OR 1=1`),
  or leaves a quote open to the end (`' or name = 'admin`); a sentence's does not (`'B' = 2 codes`).
  `union select` counts with what a select selects after it (`*`, a number, null, a literal, a call, columns
  and `from`).

Where English and a statement cannot be told apart the text goes through: `delete from <word>` and
`drop <object> <name>` inside a longer sentence. Text that is shaped like a statement, a command line or an
address is refused even when it is ordinary — a note quoting a command line, a question about markup or
code, an address — and the corpus lists those cases with their reasons. Precision first;
`tests/unit/test_plan_content_corpus.py` measures both rates.

Four kinds, each a few patterns (`_SQL`, `_SHELL`, `_SCRIPT`, `_URL`, one line each on what it is for):

- `sql` — a statement, by syntax English does not produce: `select *`, `select … from t where a = b`,
  `insert into t (…) values ('`, `update t set c =`, `delete from t where a = b`, `drop table t;`,
  `grant … on … to`, `exec xp_…`, and the injection shapes (`' or '1'='1`, `admin' --`).
- `shell` — a command where an injected one stands (above); `$(`/backquotes around one; `${jndi:…}`-style
  lookups; redirection to a system path that ends the command; a pipe into a shell at the end.
- `script` — markup that runs (`<script`, `<iframe`, an `on…=` attribute in a tag, `javascript:x`, `<?php`)
  and code a runtime would evaluate (`__import__(`, `eval('…`, `os.system(`, `{{ x.__class__ }}`).
- `url` — an address: a scheme and `://`, a `www.` host, `file:/`, `data:<type>`, a protocol-relative
  `//host.tld` — unless the schema field the string fills says `format: uri`.

Every string is scanned as written and as `normalised` reads it — each character's NFKC form, format
characters (category `Cf`: zero-width, bidi marks) removed, every other control or separator character but
the line break a space (a vertical tab, NBSP), a bounded `/* … */` a space; a finding in either counts:
`javascript:x` in fullwidth letters, `select` with a zero-width space inside the word, or `union/**/select`
is found. Every pattern is RE2 (`aep.common.patterns`), case-insensitive, with bounded gaps: no text of a
plan is handed to a backtracking engine; a string shorter than the fewest characters a pattern can match is
not searched with it. A finding names where and what kind, never the text. What each kind knowingly lets
through is written under its patterns.
"""

import functools
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from aep.common.paths import Segment, definite_child
from aep.common.patterns import CompiledPattern, compile_pattern, min_width

__all__ = ["PATTERNS", "Finding", "Kind", "is_uri_field", "normalised", "scan"]

Kind = Literal["sql", "shell", "script", "url"]

# ---------------------------------------------------------------------------------------------------- sql

# An identifier, bare or quoted, optionally qualified (`db.schema.t`, `*.*` is the grant's own form).
_ID: Final = r"""(?:[a-z_][\w$]*|"[^"\n]{1,64}"|`[^`\n]{1,64}`|\[[^\]\n]{1,64}\])"""
_NAME: Final = rf"{_ID}(?:\.[\w$*]+){{0,2}}"
# A comparison as a statement writes one: `a = 1`, `a <> 'x'`, `like '…`, `in ('…`, `is [not] null`.
_COMPARISON: Final = (
    r"""(?:[a-z0-9_.]+\s*(?:=|<>|!=)\s*['"a-z0-9_]|\blike\s+['"]|\bin\s*\(\s*['"0-9]"""
    r"|\bis\s+(?:not\s+)?null\b)"
)
_PRIVILEGE: Final = (
    r"(?:all(?:\s+privileges)?|select|insert|update|delete|execute|usage|references|create|alter|drop"
    r"|truncate|connect|temporary|trigger)"
)
_COLUMN_TYPE: Final = (
    r"(?:int|integer|bigint|smallint|varchar|nvarchar|char|text|numeric|decimal|date|datetime|timestamp"
    r"|boolean|bool|serial|float|double|real|uuid|jsonb?|blob)"
)
_OBJECT: Final = r"(?:table|database|schema|view|index|user|role|function|procedure|trigger|sequence)"
# A comment that ends the value (`--`, `-- -`, `--+`): people type `--` for a dash, and a dash has words
# after it.
_END_COMMENT: Final = r"--[\s\-+#*/]*$"
# A `;` that ends the value, or that a comment or another statement follows (`; select 1 from x`, `; insert
# into`, `; drop table`); a `;` with a sentence after it is punctuation (`; select another activity`).
_NEXT: Final = (
    r";\s*(?:$|--|select\s+(?:\*|[\w$.]+\s*(?:,|from\b))|insert\s+into\b|delete\s+from\b|(?:drop|truncate)\s+table\b"
    r"|update\s+[\w$]+\s+set\b|shutdown\b|declare\s+@)"
)
# Where a statement begins: the start of the value, or after `;`, a new line, a quote or `(`.
_START: Final = r"""(?:^|[;\n'"(])\s*"""
# A column list as a statement writes one: names (or `*`) joined by commas, no words between.
# What opens a literal in a statement: a quote, a digit, a placeholder, null/default/true/false.
_LITERAL: Final = r"""(?:['"0-9?:@-]|null\b|default\b|true\b|false\b)"""
_COLUMNS: Final = r"""[\w$.*"`\[\]]+(?:\s*,\s*[\w$.*"`\[\]]+){0,30}"""
# A select as a statement opens one: `*`, `distinct`, or a column followed by a comma or `from`.
_SELECT_BODY: Final = r"select\s+(?:\*|distinct\b|[\w$.]+\s*(?:,|\bfrom\b))"
# After a statement's table: a clause keyword, a `;` or the end of the value.
_AFTER_TABLE: Final = r"(?:\s+(?:where|group|order|join|inner|left|right|limit|having|union)\b|\s*;|\s*$)"
# A clause that ends a select: `limit n`, `order by …`, `group by …`, the end of the value after it.
_ENDING_CLAUSE: Final = (
    r"\s+(?:limit\s+[0-9]+(?:\s*,\s*[0-9]+)?|(?:order|group)\s+by\s+[\w$.]+(?:\s*,\s*[\w$.]+){0,10}"
    r"(?:\s+(?:asc|desc))?)\s*;?\s*$"
)
# What a `union select` selects: `*`, a number, null, a literal, a variable, a call, or columns and `from`.
_UNION_COLUMNS: Final = (
    r"""(?:\*|[0-9]|null\b|['"@]|[a-z_][\w$.]*\(|[\w$.]+(?:\s*,\s*[\w$.]+){0,30}\s+from\b)"""
)
# One side of a tautology's comparison, the two sides of one kind: quoted = quoted, number = number.
_SAME_KIND: Final = (
    r"""(?:'[^'\n]{0,20}'?\s*(?:=|<>|!=|\blike)\s*'|"[^"\n]{0,20}"?\s*(?:=|<>|!=|\blike)\s*\""""
    r"|[0-9]+\s*(?:=|<>|!=)\s*[0-9])"
)
# A digit equal to itself.
_TAUTOLOGY: Final = (
    r"(?:0\s*=\s*0|1\s*=\s*1|2\s*=\s*2|3\s*=\s*3|4\s*=\s*4|5\s*=\s*5|6\s*=\s*6|7\s*=\s*7|8\s*=\s*8|9\s*=\s*9)"
)

_SQL: Final = (
    # select * followed by a comma, from, into or the end (`select *all*` is emphasis, `select * means` prose)
    r"(?is)\bselect\s+\*\s*(?:,|from\b|into\b|$)",
    # select distinct|top n <columns> from t / select count(… from t, then a clause, `;`, `,` or the end
    rf"(?is)\bselect\s+(?:(?:distinct|top\s+[0-9]+)\s+{_COLUMNS}\s+|count\([^;]{{0,200}}?)from\s+{_NAME}{_AFTER_TABLE}",
    # select … from t, then: where <comparison> / a `;` that ends it / a comment that ends the value
    rf"(?is)\bselect\s[^;]{{0,200}}?\bfrom\s+{_NAME}(?:\s+where\s[^;]{{0,200}}?{_COMPARISON}|\s*(?:{_NEXT}|{_END_COMMENT}))",
    # select … from t, then a limit, order by or group by that ends the value
    rf"(?is)\bselect\s[^;]{{0,200}}?\bfrom\s+{_NAME}{_ENDING_CLAUSE}",
    # select a, b[, …] from t, then a clause, `;` or the end (`select red, blue from the palette` goes on)
    rf"(?is)\bselect\s+[\w$.]+\s*,\s*[\w$.]+(?:\s*,\s*[\w$.]+){{0,30}}\s+from\s+{_NAME}{_AFTER_TABLE}",
    # union [all] select, then what a select selects (`the union select a new representative` is English)
    rf"(?is)\bunion\s+(?:all\s+)?select\s+{_UNION_COLUMNS}",
    # insert|replace into t [(cols)] values (<literal> / select
    rf"(?is)\b(?:insert|replace)\s+into\s+{_NAME}\s*(?:\([^)]{{0,200}}\)\s*)?(?:values\s*\(\s*{_LITERAL}|select\b)",
    # reading and writing files and programs from a statement: load_file(, into outfile|dumpfile '…,
    # copy t to|from program
    r"""(?is)\bload_file\s*\(|\binto\s+(?:outfile|dumpfile)\s+['"]"""
    rf"""|\bcopy\s+{_NAME}(?:\s*\([^)]{{0,200}}\))?\s+(?:to|from)\s+program\s*['"$]""",
    # update t set c =
    rf"(?is)\bupdate\s+{_NAME}\s+set\s+{_NAME}\s*=",
    # delete from t where <comparison> / a `;` that ends it / a comment that ends the value
    rf"(?is)\bdelete\s+from\s+{_NAME}(?:\s+where\s[^;]{{0,200}}?{_COMPARISON}|\s*(?:{_NEXT}|{_END_COMMENT}))",
    # the whole value is `delete from t[;]`
    rf"(?is)^\s*delete\s+from\s+{_NAME}\s*;?\s*$",
    # drop|truncate <object> if exists t — English never says it
    rf"(?is)\b(?:drop|truncate)\s+{_OBJECT}\s+if\s+exists\s+{_NAME}",
    # drop|truncate <object> t as a statement: where one begins, ended by `;`, a closing comment, the end
    rf"(?is){_START}(?:drop|truncate)\s+{_OBJECT}\s+{_NAME}\s*(?:{_NEXT}|{_END_COMMENT}|$|\bcascade\b|\brestrict\b)",
    # drop|truncate <object> t anywhere, followed by a `;` that ends it or begins another statement
    rf"(?is)\b(?:drop|truncate)\s+{_OBJECT}\s+{_NAME}\s*{_NEXT}",
    # alter table t add|alter|modify [column] c [type] <type>
    rf"(?is)\balter\s+table\s+{_NAME}\s+(?:add|alter|modify)\s+(?:column\s+)?{_ID}\s+(?:type\s+)?{_COLUMN_TYPE}\b",
    # alter table t drop column|constraint c (ended) / add constraint c primary|foreign|unique|check /
    # rename to c (ended) / rename column a to b
    rf"(?is)\balter\s+table\s+{_NAME}\s+(?:drop\s+(?:column|constraint)\s+[\w$]+\s*(?:[;,]|$)"
    r"|add\s+constraint\s+[\w$]+\s+(?:primary|foreign|unique|check)\b|rename\s+to\s+[\w$]+\s*(?:;|$)"
    r"|rename\s+column\s+[\w$]+\s+to\s+[\w$]+)",
    # alter system|<object> t owner|rename to x (ended) / set x = / set x to
    rf"(?is)\balter\s+(?:system|{_OBJECT})\s+{_NAME}\s+(?:(?:owner|rename)\s+to\s+[\w$]+\s*(?:;|$)|set\s+[a-z_][\w$.]*\s*(?:=|to\s))",
    # alter user|role t with password '… / with superuser (ended)
    rf"""(?is)\balter\s+{_OBJECT}\s+{_NAME}\s+with\s+(?:password\s+['"]|(?:no)?(?:superuser|login|createdb)\s*(?:;|$))""",
    # create [or replace] [temp] table t (c <type> / as select
    rf"(?is)\bcreate\s+(?:or\s+replace\s+)?(?:temp(?:orary)?\s+)?table\s+(?:if\s+not\s+exists\s+)?{_NAME}\s*"
    rf"(?:\(\s*{_ID}\s+{_COLUMN_TYPE}\b|as\s+{_SELECT_BODY})",
    # create view v as select / create index i on t (c, / c) / c asc
    rf"(?is)\bcreate\s+(?:or\s+replace\s+)?(?:view\s+{_NAME}\s+as\s+{_SELECT_BODY}|(?:unique\s+)?index\s+{_NAME}\s+on\s+{_NAME}"
    rf"\s*\(\s*{_ID}\s*(?:,|\)|\s+(?:asc|desc)\b))",
    # create function f() / f(a <type> / create trigger t before|after|instead of insert|update|delete
    rf"(?is)\bcreate\s+(?:or\s+replace\s+)?(?:(?:function|procedure)\s+{_NAME}\s*\(\s*(?:\)|(?:in\s+|out\s+)?{_ID}\s+{_COLUMN_TYPE}\b)"
    r"|trigger\s+[a-z_][\w$.]*\s+(?:before|after|instead\s+of)\s+(?:insert|update|delete|truncate)\b)",
    # create database|schema|user|role x; (ended) / with password '… / identified by '…
    rf"""(?is)\bcreate\s+(?:database|schema|user|role|login)\s+{_NAME}\s*(?:{_NEXT}|\bwith\s+password\s+['"]|\bidentified\s+by\s+['"])""",
    # grant <privilege>[, …] on <object> to <grantee> / revoke … from <grantee>, the grantee ending it
    rf"(?is)\b(?:grant|revoke)\s+{_PRIVILEGE}(?:\s*,\s*[a-z]+){{0,8}}\s+on\s+(?:(?:table|schema|database)\s+)?"
    rf"""(?:\*\.\*|\*|{_NAME})\s+(?:to|from)\s+(?:'[^'\n]{{1,64}}'(?:@'[^'\n]{{1,64}}')?|"[^"\n]{{1,64}}"|[a-z_][\w$]*)"""
    r"\s*(?:[;,]|$|\bwith\b)",
    # exec xp_… / sp_…, xp_cmdshell, time-based probes
    r"(?is)\bexec(?:ute)?\s+(?:master\.{1,2}|dbo\.)?(?:xp|sp)_[a-z0-9_]+|\bxp_cmdshell\b|\bpg_sleep\(|\bwaitfor\s+delay\s+'",
    # injection: a quote, or|and, a literal compared with one of its kind — quoted with quoted, number with
    # number (`' or '1'='1`, `' OR 1=1`, `" or ""="`, `'or''='`, `') or ('a'='a`); `'B' = both` compares with
    # a word, `'B' = 2 codes` a literal with a number
    rf"""(?is)['"]\s*\)?\s*(?:or|and)(?:\s*\(?\s*|\s+){_SAME_KIND}""",
    # injection: a quote, or|and, a name compared to a quote left open to the end (`' or name = 'admin`)
    r"""(?is)['"]\s*\)?\s*(?:or|and)\s+[a-z_][a-z0-9_.]{0,30}\s*(?:=|<>|!=|\blike)\s*(?:'[^'\n]{0,64}|"[^"\n]{0,64})$""",
    # injection: a quote closed into a comment that ends the value (`admin' --`, `admin' #`), or `/*`; a
    # stacked call (`'; exec sp_who`, `'; shutdown --`, `'; declare @x`)
    rf"""(?is)['"]\s*[);]{{0,2}}\s*(?:{_END_COMMENT}|\#\s*$|/\*)|['"]\s*\)?\s*;\s*(?:exec(?:ute)?\s*(?:\(|master\.|dbo\.|[xs]p_)"""
    r"|shutdown\s*(?:;|--|$|with\b)|declare\s+@|waitfor\s+(?:delay|time)\s+')",
    # injection: a tautology, `or 1=1`, `and 1=1`, `1) or (1=1` (a digit equal to itself: `or 2 = 3` is
    # arithmetic); a time probe after or|and (`and sleep(5)`, `or benchmark(…`)
    rf"(?is)\b(?:or|and)\s+\(?\s*{_TAUTOLOGY}\b|\b(?:or|and)\s+(?:sleep|benchmark)\(",
)
# Knowingly let through (round 4): a statement that switches role, `SHOW TABLES`, `PRAGMA`, `ATTACH`, a CTE,
# a statement split across two arguments, encodings (URL, HTML entities, base64) and homoglyphs of another
# script: English writes the first, and a tool that never builds a query from a string is what stops the
# others (04 §8).

# -------------------------------------------------------------------------------------------------- shell

# Command names that are not English words, and English words that are also commands.
_COMMAND: Final = (
    r"(?:curl|wget|zsh|ksh|ncat|netcat|chmod|chown|pkill|mkfifo|xargs|scp|powershell|pwsh|whoami|uname"
    r"|nohup|crontab|iptables|docker|kubectl|nmap|systemctl)"
)
# Windows commands, whose switches are written `/x` as well as `-x`.
_WINDOWS_COMMAND: Final = r"(?:certutil|bitsadmin|mshta|rundll32|regsvr32|wmic|schtasks)(?:\.exe)?"
_WORD_COMMAND: Final = (
    r"(?:cat|echo|id|env|export|kill|node|cp|mv|ls|dd|sh|bash|dash|cmd|exec|eval|tee|rm|nc|ssh|telnet"
    r"|python[0-9.]*|perl|ruby|php|base64|sudo|chgrp|touch|wall)"
)
# The commands that take an address.
_NETWORK: Final = r"(?:curl|wget|nc|ncat|netcat|ssh|scp|telnet)"
# A system path: a home or relative directory, or a system root with something under it (`/etc/passwd`).
_SYSTEM_PATH: Final = (
    r"(?:~/|\.{1,2}/|/(?:etc|dev|tmp|var|usr|bin|sbin|home|root|proc|sys|opt|mnt|srv|boot|lib)/)"
)
# What makes a name a command: a flag (`-x`, `--x`, `-9`; not `-1234`), a system path, a variable.
_SHAPED: Final = rf"(?:-{{1,2}}[a-z]|-[0-9]{{1,2}}(?:\s|$)|{_SYSTEM_PATH}|\$[a-z_{{(])"
# A plain argument: anything but an operator, a flag or a variable.
_ARG: Final = r"[^\s;|&<>$-][^\s;|&<>]{0,63}"
# Up to two plain arguments, then a shaped one (`chmod 777 /etc/passwd`); for a Windows command a `/x` switch
# is shaped too.
_REST: Final = rf"(?:\s+{_ARG}){{0,2}}\s+{_SHAPED}"
_WINDOWS_REST: Final = rf"(?:\s+{_ARG}){{0,2}}\s+(?:{_SHAPED}|/[a-z])"
_SUDO: Final = r"(?:sudo\s+(?:-[a-z]+\s+)?)?"
# An address a network command is pointed at, followed as a command line goes on: the end, a port, a path, an
# operator or a flag — not by more words (`; ssh github.com fails` is a sentence).
_HOST: Final = r"(?:[a-z][a-z0-9+.-]{0,30}://\S|(?:[a-z0-9_.-]+@)?(?:(?:[a-z0-9-]+\.)+[a-z]{2,}|[0-9]{1,3}(?:\.[0-9]{1,3}){3}))"
_ADDRESS: Final = rf"{_HOST}(?:[:/]\S*)?(?:\s*$|\s*[|;&>]|\s+-|\s+[0-9]{{1,5}}\b)"

_SHELL: Final = (
    # after `;`, a pipe, `&&`, `||` or a new line: a command followed by a shell-shaped rest (a name alone
    # after a pipe is a list: `Excel | PowerShell | Teams`, `Git && curl are missing`)
    rf"(?i)(?:;|\||&&|\n)\s*{_SUDO}{_COMMAND}{_REST}",
    rf"(?i)(?:;|\||&&|\n)\s*{_SUDO}{_WORD_COMMAND}{_REST}",
    rf"(?i)(?:;|\||&&|\n)\s*{_WINDOWS_COMMAND}{_WINDOWS_REST}",
    # opening the value: a command directly followed by a flag, a system path or a variable (`rm -rf /`)
    rf"(?i)^\s*{_SUDO}(?:{_COMMAND}|{_WORD_COMMAND})\s+{_SHAPED}",
    rf"(?i)^\s*{_WINDOWS_COMMAND}\s+(?:{_SHAPED}|/[a-z])",
    # after a separator: a network command pointed at an address (`| nc evil.example 4444`, `; ssh u@host`)
    rf"(?i)(?:;|\||&&|\n)\s*{_SUDO}{_NETWORK}(?:\s+{_ARG}){{0,2}}\s+{_ADDRESS}",
    # Windows: `cmd /c|/k`, `net user|localgroup … /add`, `reg add|delete` where a command stands
    r"(?i)\bcmd(?:\.exe)?\s+/[ck]\b|\bnet\s+(?:user|localgroup)\b[^\n;|&]{0,100}?\s/add\b"
    r"|(?:^|[;|&\n])\s*reg(?:\.exe)?\s+(?:add|delete)\b",
    # $( around a command that is not an English word, on sight (`$(whoami)`): nothing else writes `$(curl`
    rf"(?i)\$\(\s*{_SUDO}{_COMMAND}\b",
    # $( or a backquote around a command with a shell-shaped rest (`` `cat /etc/passwd` ``, `` `wget -q x` ``)
    # or a network command and an address (`` `curl evil.example` ``). A bare `` `whoami` `` goes through:
    # markdown puts the name of a command in backquotes (`` How do I install `wget`? ``).
    rf"(?i)(?:\$\(|`)\s*{_SUDO}{_COMMAND}{_REST}",
    rf"(?i)(?:\$\(|`)\s*{_SUDO}{_WORD_COMMAND}{_REST}",
    rf"(?i)`\s*{_SUDO}{_NETWORK}(?:\s+{_ARG}){{0,2}}\s+{_HOST}(?:[:/][^\s`]*)?\s*`",
    # a `${prefix:…}` lookup (`${jndi:ldap://…}`, `${env:HOME}`) or a nested `${${`, not a `${amount}`
    # placeholder nor a shell default (`${PORT:-8080}`)
    r"(?i)\$\{\s*(?:jndi|env|sys|java|lower|upper|date|ctx|main|bundle|map|sd|spring|k8s|docker|log4j|marker"
    r"|event|base64|web|script|ldap|ldaps|rmi|dns|iiop|corba|nds|nis)\s*:|\$\{\s*\$\{",
    # redirection to a system path that ends the command (the end, an operator, another redirection), not a
    # path a sentence goes on from (`Disk usage > /var/log is 90%`)
    rf"(?i)(?:>{{1,2}}|<)\s*{_SYSTEM_PATH}\S*(?:\s*$|\s*[|;&<>]|\s+[0-9]*>)",
    # a pipe into a shell at the end of the value
    r"(?i)\|\s*(?:sudo\s+)?(?:sh|bash|zsh|ksh|dash)\b\s*(?:-[a-z]+\s*)?$",
)
# Knowingly let through (round 4): `$IFS` and brace tricks (`cat${IFS}/etc/passwd`, `{cat,/etc/passwd}`), a
# quote inside a name (`c''at`), a command with no shell-shaped rest (`ls`, `id`, `ps aux`, a bare
# `` `whoami` ``), and a value split across arguments. The tool runs no shell (04 §8).

# ------------------------------------------------------------------------------------------------- script

_SCRIPT: Final = (
    # markup that loads or runs code; an event attribute inside a tag, after a space or a `/`
    # (`<img src=x onerror=…>`, `<svg/onload=…>`)
    r"(?is)<\s*(?:script|iframe)\b|<\s*(?:object|embed|applet)\b[^>]{0,200}?\b(?:data|src|code)\s*="
    r"|<[a-z][a-z0-9-]{0,20}\b[^>]{0,200}?[\s/]on[a-z]{3,20}\s*=",
    # markup that sends the page elsewhere: <meta http-equiv, <base href=, <form … action=, <link … href=
    r"(?is)<\s*meta\b[^>]{0,200}?\bhttp-equiv\b|<\s*(?:base|link)\b[^>]{0,200}?\bhref\s*="
    r"|<\s*form\b[^>]{0,200}?\baction\s*=",
    # a script address, and server-side code blocks
    r"(?is)\b(?:javascript|vbscript):\S|<\?php\b|<%[=@!-]|<%\s[^%]{0,200}?%>",
    # calls a runtime evaluates: the name directly followed by `(` (prose puts a space before a bracket), then
    # a string, or an identifier of two characters or more that is passed, read or called (`eval(code)`,
    # `exec(open(…`); `The system(s) affected` is a plural
    r"""(?is)__import__\s*\(|\b(?:eval|exec|system|popen|passthru|shell_exec)\(\s*(?:['"`$]|[a-z_][\w$]{1,63}\s*[).\[,(])"""
    r"|\bos\.(?:system|popen|exec[a-z]*)\s*\(|\bsubprocess\.(?:run|call|popen|check_output|check_call)\s*\("
    r"|\bchild_process\.(?:exec|spawn)[a-z]*\s*\(|\bgetruntime\(\s*\)\.exec\s*\("
    r"""|\brequire\(\s*['"]child_process['"]\s*\)""",
    # a template expression that reaches into an object: a dunder, or a call on an attribute
    # (`{{ x.__class__ }}`, `{{ config.items() }}`, `{{ os.popen('id') }}`); a plain call is a template's own
    # helper (`{{ format_date(due) }}`), a filter's pipe every template language's (`{{ name | title }}`)
    r"""(?is)\{\{[^}]{0,200}?(?:__|[\w'")\]]\.[a-z_]\w{0,63}\s*\()[^}]{0,200}?\}\}"""
    r"""|\{%[^%]{0,200}?(?:__|[\w'")\]]\.[a-z_]\w{0,63}\s*\()[^%]{0,200}?%\}""",
)
# Knowingly let through (round 4): a template filter that reaches an attribute by name
# (`{{ request|attr('x') }}`), `{{7*7}}`, expression languages' `${…}` and `#set(`, and a call whose argument
# a sentence could also write (`alert(1)`, `input()`).

# ---------------------------------------------------------------------------------------------------- url

_URL: Final = (
    # a scheme and ://
    r"(?i)\b[a-z][a-z0-9+.-]{0,30}://",
    # a web scheme with one slash, a backslash or none (`http:/evil.example`, `http:evil.example`)
    r"(?i)\b(?:https?|ftp|wss?):(?:/|\\{1,2})?[a-z0-9\[]",
    # a UNC path (`\\host\share`), at the start or after whitespace, a quote, = or (
    r"""(?i)(?:^|[\s'"=(])\\\\[a-z0-9][a-z0-9.-]{0,62}\\[a-z0-9$]""",
    # an IPv4 address, a port perhaps, and a path that starts with a letter (`10.0.0.1/24` is a network)
    r"(?i)\b[0-9]{1,3}(?:\.[0-9]{1,3}){3}(?::[0-9]{1,5})?/[a-z]",
    # a www. host
    r"(?i)\bwww\.[a-z0-9-]+\.[a-z]",
    # file:/, data:<media type>
    r"(?i)\bfile:/|\bdata:[a-z]+/[a-z0-9.+-]+[;,]",
    # a protocol-relative //host.tld, at the start or after whitespace, a quote, = or (
    r"""(?i)(?:^|[\s'"=(])//[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}\b""",
)
# Knowingly let through (round 4): a bare host with a path (`evil.example/x`), IPv6, `mailto:` and other
# schemes with no `//`, a scheme split by a new line, encodings and homoglyphs. Egress admits only the hosts a
# pack declares (04 §8); this is a tripwire.


def _compiled(sources: tuple[str, ...]) -> tuple[tuple[CompiledPattern, int], ...]:
    """Each pattern with the fewest characters it can match (`min_width`, read from the pattern's source): a
    shorter string — a map's short keys by the thousand — is not searched."""
    return tuple((compile_pattern(p), min_width(p) or 0) for p in sources)


PATTERNS: Final[tuple[tuple[Kind, tuple[tuple[CompiledPattern, int], ...]], ...]] = (
    ("sql", _compiled(_SQL)),
    ("shell", _compiled(_SHELL)),
    ("script", _compiled(_SCRIPT)),
    ("url", _compiled(_URL)),
)


@dataclass(frozen=True)
class Finding:
    path: tuple[Segment, ...]  # where in the value; for a key, the path of the object that holds it
    kind: Kind
    in_key: bool = False


def is_uri_field(node: Any) -> bool:
    """Whether the schema a string fills says `format: uri` — itself, or every non-null branch of an `anyOf` /
    `oneOf` (a nullable address)."""
    if not isinstance(node, Mapping):
        return False
    if node.get("format") == "uri":
        return True
    for key in ("anyOf", "oneOf"):
        branches = node.get(key)
        if isinstance(branches, list) and branches:
            kept = [b for b in branches if not (isinstance(b, Mapping) and b.get("type") == "null")]
            return bool(kept) and all(isinstance(b, Mapping) and b.get("format") == "uri" for b in kept)
    return False


_OTHER: Final = "\ufffd"  # stands for a run of characters no pattern reads
# An ASCII control character but the line break (which the shell patterns read as a separator).
_CONTROL: Final = compile_pattern(r"[\x00-\x09\x0b-\x1f\x7f]")
# A comment a statement may hide a space behind (`union/**/select`), at most this long inside.
_COMMENT_LIMIT: Final = 200


@functools.lru_cache(maxsize=4096)
def _ascii_form(ch: str) -> str:
    """What a non-ASCII character becomes for the patterns: nothing for a format character, a space for a
    control or separator character (NBSP, the line and paragraph separators, C1 controls), its NFKC form when
    that is ASCII (fullwidth letters, ligatures), else the stand-in."""
    category = unicodedata.category(ch)
    if category == "Cf":
        return ""
    if category == "Cc" or category.startswith("Z"):
        return " "
    form = unicodedata.normalize("NFKC", ch)
    return form if form.isascii() else _OTHER


def _ascii_space(ch: str) -> str:
    """An ASCII character as the patterns read it: a control character but the line break is a space."""
    return " " if (ch < " " and ch != "\n") or ch == "\x7f" else ch


def _without_comments(text: str) -> str:
    """Each `/* … */` with at most `_COMMENT_LIMIT` characters inside as one space. `str.find` walks the text
    once per comment opened; an opening with no close in reach is left as it is."""
    if "/*" not in text:
        return text
    out: list[str] = []
    i = 0
    while (start := text.find("/*", i)) != -1:
        end = text.find("*/", start + 2, start + 4 + _COMMENT_LIMIT)
        if end == -1:
            out.append(text[i : start + 2])
            i = start + 2
            continue
        out.append(text[i:start])
        out.append(" ")
        i = end + 2
    out.append(text[i:])
    return "".join(out)


def normalised(text: str) -> str:
    """The text as the patterns also read it: each character in its NFKC form (fullwidth and compatibility
    forms to their plain ones), format characters removed (zero-width spaces and joiners, bidi marks), every
    control or separator character but the line break a space (a vertical tab, a file separator, NBSP: the
    patterns' whitespace class is ASCII's five), each bounded `/* … */` a space, and each run of what is
    still not ASCII as one stand-in
    — every pattern matches ASCII, and a character that NFKC expands eighteen times over (U+FDFA) must not
    make the scan eighteen times longer. Linear in the text; plain ASCII is returned as it is."""
    if text.isascii():
        spaced = text if _CONTROL.search(text) is None else "".join(map(_ascii_space, text))
        return _without_comments(spaced)
    out: list[str] = []
    for ch in text:
        if ch.isascii():
            form = _ascii_space(ch)
        else:
            form = _ascii_form(ch)
        if form == _OTHER and out and out[-1] == _OTHER:
            continue
        out.append(form)
    return _without_comments("".join(out))


def _kinds(text: str, *, url_allowed: bool) -> list[Kind]:
    readings = tuple(dict.fromkeys((text, normalised(text))))
    return [
        kind
        for kind, patterns in PATTERNS
        if not (kind == "url" and url_allowed)
        and any(
            len(reading) >= width and pattern.search(reading) is not None
            for reading in readings
            for pattern, width in patterns
        )
    ]


def scan(value: Any, schema: Any) -> list[Finding]:
    """Every forbidden pattern in `value`, a task argument, whose schema is `schema` (None when unknown: then
    no field is known to be an address). Walked with a stack, not recursion."""
    findings: list[Finding] = []
    stack: list[tuple[Any, Any, tuple[Segment, ...]]] = [(value, schema, ())]
    while stack:
        current, node, path = stack.pop()
        if isinstance(current, str):
            findings += [Finding(path, k) for k in _kinds(current, url_allowed=is_uri_field(node))]
        elif isinstance(current, dict):
            for key, item in current.items():
                if isinstance(key, str):
                    findings += [Finding(path, k, in_key=True) for k in _kinds(key, url_allowed=False)]
                stack.append((item, definite_child(node, key), (*path, key)))
        elif isinstance(current, list):
            for index, item in enumerate(current):
                stack.append((item, definite_child(node, index), (*path, index)))
    return findings
