import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from document_repo.cli import main
from document_repo.languages import detect
from document_repo.verify import changed_files, comment_chunk_ok, verify_blobs, verify_file

BASE_PY = "def add(a, b):\n    return a + b\n"


def test_python_comments_and_docstrings_pass(make_repo) -> None:
    repo = make_repo({"m.py": BASE_PY})
    (repo / "m.py").write_text(
        '"""Math helpers."""\n\n# Why: keep it simple.\ndef add(a, b):\n'
        '    """Add two numbers."""\n    return a + b  # sum\n',
        encoding="utf-8",
        newline="",
    )
    r = verify_file(repo, "m.py")
    assert r.ok and r.method == "python-ast", r.detail


def test_python_docstring_added_to_pass_body(make_repo) -> None:
    repo = make_repo({"m.py": "def f():\n    pass\n"})
    (repo / "m.py").write_text('def f():\n    """Doc."""\n    pass\n', encoding="utf-8", newline="")
    assert verify_file(repo, "m.py").ok


def test_python_code_change_fails(make_repo) -> None:
    repo = make_repo({"m.py": BASE_PY})
    (repo / "m.py").write_text(
        "# note\ndef add(a, b):\n    return a - b\n", encoding="utf-8", newline=""
    )
    r = verify_file(repo, "m.py")
    assert not r.ok and r.method == "python-ast"


def test_python_syntax_error_fails(make_repo) -> None:
    repo = make_repo({"m.py": BASE_PY})
    (repo / "m.py").write_text("def add(a, b:\n", encoding="utf-8", newline="")
    r = verify_file(repo, "m.py")
    assert not r.ok and "parse" in r.detail


def test_file_not_in_base_fails(make_repo) -> None:
    repo = make_repo({"m.py": BASE_PY})
    (repo / "new.py").write_text("x = 1\n", encoding="utf-8", newline="")
    r = verify_file(repo, "new.py")
    assert not r.ok and r.method == "none"


def test_unknown_language_fails(make_repo) -> None:
    repo = make_repo({"d.json": "{}\n"})
    assert not verify_file(repo, "d.json").ok


SQL = "select 1;\nselect 2;\n"


@pytest.mark.parametrize(
    "after",
    [
        "-- Header\nselect 1;\nselect 2;\n",
        "/* block\n   more */\nselect 1;\nselect 2;\n",
        "select 1;\n\n-- why the second query\nselect 2;\n",
        "/* one-line block */\nselect 1;\nselect 2;\n",
    ],
)
def test_sql_comment_only_passes(make_repo, after: str) -> None:
    repo = make_repo({"q.sql": SQL})
    (repo / "q.sql").write_text(after, encoding="utf-8", newline="")
    r = verify_file(repo, "q.sql")
    assert r.ok and r.method == "comment-lines", r.detail


@pytest.mark.parametrize(
    "after,needle",
    [
        ("select 1;\nselect 3;\n", "replace"),
        ("select 1;\n", "delete"),
        ("select 1; -- trailing\nselect 2;\n", "replace"),
        ("/* open\nselect 1;\nselect 2;\n", "unterminated"),
        ("/* x */ select 0;\nselect 1;\nselect 2;\n", "code after"),
        ("select 0;\nselect 1;\nselect 2;\n", "non-comment"),
    ],
)
def test_sql_negative_cases_fail(make_repo, after: str, needle: str) -> None:
    # Negative tests: a guard that cannot fail is worse than none (repo rule).
    repo = make_repo({"q.sql": SQL})
    (repo / "q.sql").write_text(after, encoding="utf-8", newline="")
    r = verify_file(repo, "q.sql")
    assert not r.ok and needle in r.detail, r.detail


def test_shell_code_added_fails(make_repo) -> None:
    repo = make_repo({"run.sh": "#!/bin/sh\necho a\n"})
    (repo / "run.sh").write_text(
        "#!/bin/sh\n# say a\necho a\necho b\n", encoding="utf-8", newline=""
    )
    assert not verify_file(repo, "run.sh").ok


def test_comment_chunk_block_end_must_close_line() -> None:
    lang = detect("x.css")
    assert comment_chunk_ok(["/* a", " b */"], lang) == (True, "")
    ok, why = comment_chunk_ok(["/* a", " b */ x {}"], lang)
    assert not ok and "code after" in why


def test_changed_files(make_repo, marker) -> None:
    repo = make_repo(
        {
            "a.py": "x = 1\n",
            "README.md": "# r\n",
            "explorer/app.js": "x\n",
            **marker,
            "b.py": "y = 1\n",
        }
    )
    (repo / "a.py").write_text("# c\nx = 1\n", encoding="utf-8", newline="")
    (repo / "README.md").write_text("# r2\n", encoding="utf-8", newline="")
    (repo / "explorer/app.js").write_text("y\n", encoding="utf-8", newline="")
    assert changed_files(repo, "HEAD") == ["a.py"]


def test_cli_verify_exit_codes(make_repo, capsys) -> None:
    repo = make_repo({"a.py": "x = 1\n", "b.py": "y = 1\n"})
    (repo / "a.py").write_text("# ok\nx = 1\n", encoding="utf-8", newline="")
    assert main(["verify", "--repo", str(repo), "a.py"]) == 0
    (repo / "b.py").write_text("y = 2\n", encoding="utf-8", newline="")
    capsys.readouterr()
    assert main(["verify", "--repo", str(repo), "--changed"]) == 1
    results = json.loads(capsys.readouterr().out)
    assert {r["path"]: r["ok"] for r in results} == {"a.py": True, "b.py": False}


def test_cli_verify_needs_files_or_changed(make_repo) -> None:
    repo = make_repo({"a.py": "x = 1\n"})
    assert main(["verify", "--repo", str(repo)]) == 2


# Fail-closed branches the brief's tests do not reach.
def test_python_base_that_does_not_parse_fails(make_repo) -> None:
    repo = make_repo({"m.py": "def add(a, b:\n"})
    (repo / "m.py").write_text("# note\ndef add(a, b:\n", encoding="utf-8", newline="")
    r = verify_file(repo, "m.py")
    assert not r.ok and r.method == "python-ast" and "base version does not parse" in r.detail


def test_non_utf8_base_fails(make_repo) -> None:
    repo = make_repo({"q.sql": b"select '\xe9';\n"})
    (repo / "q.sql").write_text("-- note\nselect 1;\n", encoding="utf-8", newline="")
    r = verify_file(repo, "q.sql")
    assert not r.ok and r.method == "none" and "UTF-8" in r.detail


def test_deleted_working_file_fails(make_repo) -> None:
    repo = make_repo({"q.sql": SQL})
    (repo / "q.sql").unlink()
    r = verify_file(repo, "q.sql")
    assert not r.ok and r.method == "none" and "cannot read edited file" in r.detail


# ---------------------------------------------------------------------------
# Task 4b: verifier hardening. Every case in FALSE_PASSES returned ok=True before the guards
# existed (a false pass); each now fails with the named guard. POSITIVE_CASES keep ordinary
# comment insertions passing in every language.
# ---------------------------------------------------------------------------


def _run(make_repo, rel: str, before: str, after: str):
    """Commit ``before`` (bytes, so CR survives), write ``after`` to the work tree, verify."""
    repo = make_repo({rel: before.encode("utf-8")})
    (repo / rel).write_bytes(after.encode("utf-8"))
    return verify_file(repo, rel)


DIRECTIVE = "inserted directive-like comment"
CONT_END = "comment ends with a line continuation"
HEADER = "inserted above a protected header line"
EOL = "line endings changed"
VERBATIM = "inside a verbatim region"
AFTER_CONT = "after a line continuation"
BLOCK_TAIL = "would join the block scalar"

FALSE_PASSES = [
    # A1: line endings.
    ("sh-lf-to-crlf", "run.sh", "#!/bin/sh\necho a\n", "#!/bin/sh\r\n# a\r\necho a\r\n", EOL),
    ("py-crlf-to-lf", "m.py", "x = 1\r\ny = 2\r\n", "# c\nx = 1\ny = 2\n", EOL),
    ("sql-crlf-comment-in-lf", "q.sql", "select 1;\n", "-- c\r\nselect 1;\n", EOL),
    ("sql-lf-comment-in-crlf", "q.sql", "select 1;\r\n", "-- c\nselect 1;\r\n", EOL),
    ("sh-formfeed-inserted", "run.sh", "echo a\n", "# c\x0cecho a\n", "non-newline line break"),
    ("css-formfeed-base", "s.css", "a{}\x0cb{}\n", "a{}\x0c/* c */\nb{}\n", "physical line"),
    # A2: directive-like inserted comments.
    ("py-noqa", "m.py", "x = 1\n", "# noqa\nx = 1\n", DIRECTIVE),
    ("py-type-ignore", "m.py", "x = 1\n", "# type: ignore\nx = 1\n", DIRECTIVE),
    ("py-pylint", "m.py", "x = 1\n", "# pylint: disable=all\nx = 1\n", DIRECTIVE),
    ("py-fmt", "m.py", "x = 1\n", "# fmt: off\nx = 1\n", DIRECTIVE),
    ("py-isort", "m.py", "x = 1\n", "# isort: skip_file\nx = 1\n", DIRECTIVE),
    ("py-pyright", "m.py", "x = 1\n", "# pyright: basic\nx = 1\n", DIRECTIVE),
    ("py-mypy", "m.py", "x = 1\n", "# mypy: ignore-errors\nx = 1\n", DIRECTIVE),
    ("py-pragma", "m.py", "x = 1\n", "x = 1\n# pragma: no cover\n", DIRECTIVE),
    ("py-shebang", "m.py", "x = 1\n", "#!/usr/bin/env python3\nx = 1\n", DIRECTIVE),
    ("py-cookie-line1", "m.py", "x = 1\n", "# -*- coding: latin-1 -*-\nx = 1\n", DIRECTIVE),
    (
        "py-cookie-line2",
        "m.py",
        "x = 1\n",
        "# c\n# vim: set fileencoding=ascii :\nx = 1\n",
        DIRECTIVE,
    ),
    ("go-build", "m.go", "package m\n", "//go:build ignore\n\npackage m\n", DIRECTIVE),
    ("go-plus-build", "m.go", "package m\n", "// +build ignore\n\npackage m\n", DIRECTIVE),
    ("go-line", "m.go", "package m\n", "package m\n//line other.go:10\n", DIRECTIVE),
    ("sh-shellcheck", "a.sh", "echo $x\n", "# shellcheck disable=SC2086\necho $x\n", DIRECTIVE),
    ("sh-shebang-later", "a.sh", "echo a\n", "echo a\n#!/bin/bash\n", DIRECTIVE),
    ("sql-mysql-exec", "q.sql", "select 1;\n", "/*! SET x = 1 */\nselect 1;\n", DIRECTIVE),
    (
        "docker-syntax",
        "Dockerfile",
        "FROM a\n",
        "# syntax=docker/dockerfile:1\nFROM a\n",
        DIRECTIVE,
    ),
    ("docker-escape", "Dockerfile", "FROM a\n", "# ESCAPE = `\nFROM a\n", DIRECTIVE),
    ("docker-check", "Dockerfile", "FROM a\n", "#check=skip=all\nFROM a\n", DIRECTIVE),
    # A3: the inserted comment itself ends in a backslash and swallows the next line.
    (
        "make-comment-backslash",
        "Makefile",
        "all:\n\techo a\n",
        "# note \\\nall:\n\techo a\n",
        CONT_END,
    ),
    ("c-comment-backslash", "m.c", "int x;\n", "// note \\\nint x;\n", CONT_END),
    ("py-comment-backslash", "m.py", "x = 1\n", "# note \\\nx = 1\n", CONT_END),
    # A4: inserted above a protected header line.
    ("sh-above-shebang", "a.sh", "#!/bin/sh\necho a\n", "# hdr\n#!/bin/sh\necho a\n", HEADER),
    (
        "py-above-shebang",
        "m.py",
        "#!/usr/bin/env python3\nx = 1\n",
        "# h\n#!/usr/bin/env python3\nx = 1\n",
        HEADER,
    ),
    (
        "py-above-cookie",
        "m.py",
        "# -*- coding: utf-8 -*-\nx = 1\n",
        "# h\n# -*- coding: utf-8 -*-\nx = 1\n",
        HEADER,
    ),
    (
        "docker-between-directives",
        "Dockerfile",
        "# syntax=d/d:1\n# escape=`\nFROM a\n",
        "# syntax=d/d:1\n# note\n# escape=`\nFROM a\n",
        HEADER,
    ),
    # B5: existing Python docstrings are frozen (they are runtime data: PLY, argparse, doctest).
    (
        "py-ply-docstring",
        "m.py",
        'def p_e(p):\n    "e : e PLUS t"\n    p[0] = 1\n',
        'def p_e(p):\n    "e : e MINUS t"\n    p[0] = 1\n',
        "existing docstring changed: p_e",
    ),
    (
        "py-module-docstring",
        "m.py",
        '"""Usage: tool A."""\nx = 1\n',
        '"""Usage: tool B."""\nx = 1\n',
        "existing docstring changed: <module>",
    ),
    (
        "py-docstring-removed",
        "m.py",
        'def f():\n    """Doc."""\n',
        "def f():\n    pass\n",
        "existing docstring changed: f",
    ),
    (
        "py-dup-name-docstring",
        "m.py",
        'class C:\n    def x(self):\n        """A."""\n    def x(self):\n        """B."""\n',
        'class C:\n    def x(self):\n        """A."""\n    def x(self):\n        """Z."""\n',
        "existing docstring changed: C.x#1",
    ),
    # C6: inserted after a base line that ends in a continuation.
    ("sh-continuation", "a.sh", "echo a \\\n  b\n", "echo a \\\n# c\n  b\n", AFTER_CONT),
    ("make-continuation", "Makefile", "X = a \\\n  b\n", "X = a \\\n\n  b\n", AFTER_CONT),
    (
        "c-macro-continuation",
        "m.h",
        "#define M(x) \\\n  (x)\n",
        "#define M(x) \\\n// c\n  (x)\n",
        AFTER_CONT,
    ),
    # C7: verbatim regions, where a new line becomes data.
    ("sh-heredoc", "a.sh", "cat <<EOF\nhi\nEOF\n", "cat <<EOF\n# c\nhi\nEOF\n", VERBATIM),
    (
        "sh-heredoc-dash-quoted",
        "a.sh",
        "cat <<-'END'\n\thi\n\tEND\necho\n",
        "cat <<-'END'\n\thi\n# c\n\tEND\necho\n",
        VERBATIM,
    ),
    (
        "sh-heredoc-indented-word-is-body",
        "a.sh",
        "cat <<EOF\n  EOF\nhi\nEOF\n",
        "cat <<EOF\n  EOF\n# c\nhi\nEOF\n",
        VERBATIM,
    ),
    ("sh-multiline-dq", "a.sh", 'MSG="one\ntwo"\n', 'MSG="one\n# c\ntwo"\n', VERBATIM),
    (
        "docker-heredoc",
        "Dockerfile",
        "FROM a\nRUN <<EOF\necho hi\nEOF\n",
        "FROM a\nRUN <<EOF\n# c\necho hi\nEOF\n",
        VERBATIM,
    ),
    (
        "make-define",
        "Makefile",
        "define T\nline\nendef\n",
        "define T\n# c\nline\nendef\n",
        VERBATIM,
    ),
    (
        "yaml-block-inside",
        "ci.yml",
        "run: |\n  make\n  test\n",
        "run: |\n  make\n  # c\n  test\n",
        VERBATIM,
    ),
    (
        "yaml-block-one-past",
        "ci.yml",
        "a:\n  run: |\n    make\n  b: 1\n",
        "a:\n  run: |\n    make\n    # c\n  b: 1\n",
        BLOCK_TAIL,
    ),
    ("yaml-folded-after-dash", "ci.yml", "- >-\n  text\n", "- >-\n  # c\n  text\n", VERBATIM),
    ("yaml-quoted-multiline", "c.yml", 'k: "a\n  b"\n', 'k: "a\n  # c\n  b"\n', VERBATIM),
    (
        "yaml-plain-multiline",
        "c.yml",
        "k: a long\n  plain scalar\nj: 1\n",
        "k: a long\n\n  plain scalar\nj: 1\n",
        VERBATIM,
    ),
    # SE-H2: a plain scalar in a sequence entry continues on any line deeper than its dash.
    ("yaml-seq-plain-multiline", "c.yml", "- foo\n  bar\n", "- foo\n# c\n  bar\n", VERBATIM),
    (
        "yaml-nested-seq-plain-multiline",
        "c.yml",
        "a:\n  - foo\n    bar\n",
        "a:\n  - foo\n  # c\n    bar\n",
        VERBATIM,
    ),
    (
        "yaml-seq-plain-multiline-shallow",
        "c.yml",
        "- foo\n bar\n",
        "- foo\n # c\n bar\n",
        VERBATIM,
    ),
    ("sql-string", "q.sql", "select 'a\nb';\n", "select 'a\n-- c\nb';\n", VERBATIM),
    (
        "sql-dollar",
        "q.sql",
        "create function f() returns int as $$\nselect 1;\n$$ language sql;\n",
        "create function f() returns int as $$\n-- c\nselect 1;\n$$ language sql;\n",
        VERBATIM,
    ),
    (
        "sql-dollar-tag",
        "q.sql",
        "do $body$\nbegin end\n$body$;\n",
        "do $body$\n\nbegin end\n$body$;\n",
        VERBATIM,
    ),
    (
        "sql-copy-stdin",
        "d.sql",
        "COPY t (a) FROM stdin;\n1\n\\.\n",
        "COPY t (a) FROM stdin;\n-- c\n1\n\\.\n",
        VERBATIM,
    ),
    ("toml-basic-ml", "c.toml", 'k = """\na\n"""\n', 'k = """\n# c\na\n"""\n', VERBATIM),
    ("toml-literal-ml", "c.toml", "k = '''\na\n'''\n", "k = '''\n# c\na\n'''\n", VERBATIM),
    ("go-raw-string", "m.go", "var s = `a\nb`\n", "var s = `a\n// c\nb`\n", VERBATIM),
    (
        "go-cgo-preamble",
        "m.go",
        'package m\n\n// #include <stdio.h>\nimport "C"\n',
        'package m\n\n// #include <stdio.h>\n// c\nimport "C"\n',
        VERBATIM,
    ),
    (
        "java-text-block",
        "A.java",
        'String s = """\n  a\n  """;\n',
        'String s = """\n  // c\n  a\n  """;\n',
        VERBATIM,
    ),
    (
        "cs-raw",
        "A.cs",
        'var s = """\n  a\n  """;\n',
        'var s = """\n  // c\n  a\n  """;\n',
        VERBATIM,
    ),
    ("cs-verbatim", "A.cs", 'var s = @"a\nb";\n', 'var s = @"a\n// c\nb";\n', VERBATIM),
    ("cpp-raw", "a.cpp", 'auto s = R"x(a\nb)x";\n', 'auto s = R"x(a\n// c\nb)x";\n', VERBATIM),
    # SE-C1: a C++ header is lexed as C++, so a multi-line raw string in it is data, not code.
    (
        "h-cpp-raw",
        "q.h",
        'static const char* kQuery = R"(\nSELECT id\nFROM users\n)";\n',
        'static const char* kQuery = R"(\nSELECT id\n// Only active users are selected here.\n'
        'FROM users\n)";\n',
        VERBATIM,
    ),
    # Review fix 4: .c (and .C, which detect lowercases) may hold GNU C++-style R"( strings.
    (
        "c-raw",
        "q.c",
        'static const char* kQuery = R"(\nSELECT id\nFROM users\n)";\n',
        'static const char* kQuery = R"(\nSELECT id\n// x\nFROM users\n)";\n',
        VERBATIM,
    ),
    (
        "upper-C-raw",
        "q.C",
        'static const char* kQuery = R"(\nSELECT id\nFROM users\n)";\n',
        'static const char* kQuery = R"(\nSELECT id\n// x\nFROM users\n)";\n',
        VERBATIM,
    ),
    # And the C reading still counts: here C sees a block comment the raw-string reading
    # misses (R is a macro, so R"(" is the string "(" and /* opens a comment).
    (
        "c-block-after-fake-raw",
        "q.c",
        '#define R\nchar *s = R"(";  /* open\n  )" still a comment\n*/\nint x;\n',
        '#define R\nchar *s = R"(";  /* open\n  )" still a comment\n// c */\n*/\nint x;\n',
        VERBATIM,
    ),
    ("rust-raw-hash", "a.rs", 'let s = r#"a\nb"#;\n', 'let s = r#"a\n// c\nb"#;\n', VERBATIM),
    ("rust-plain-multiline", "a.rs", 'let s = "a\nb";\n', 'let s = "a\n// c\nb";\n', VERBATIM),
    (
        "html-textarea",
        "i.html",
        "<textarea>\na\n</textarea>\n",
        "<textarea>\n<!-- c -->\na\n</textarea>\n",
        VERBATIM,
    ),
    (
        "html-script",
        "i.html",
        "<SCRIPT>\nf();\n</SCRIPT>\n",
        "<SCRIPT>\n<!-- c -->\nf();\n</SCRIPT>\n",
        VERBATIM,
    ),
    ("html-pre", "i.html", "<pre>\na\n</pre>\n", "<pre>\na\n<!-- c -->\n</pre>\n", VERBATIM),
    (
        "html-style",
        "i.html",
        "<style>\na{}\n</style>\n",
        "<style>\n<!-- c -->\na{}\n</style>\n",
        VERBATIM,
    ),
    (
        "html-inside-comment",
        "i.html",
        "<!--\nold\n-->\n<p>x</p>\n",
        "<!--\n<!-- c -->\nold\n-->\n<p>x</p>\n",
        VERBATIM,
    ),
    ("css-inside-comment", "s.css", "/*\nold\n*/\na{}\n", "/*\n/* c */\nold\n*/\na{}\n", VERBATIM),
    ("sh-unterminated-quote", "a.sh", "echo 'a\necho b\n", "echo 'a\necho b\n# c\n", VERBATIM),
]


@pytest.mark.parametrize(
    "rel,before,after,needle", [c[1:] for c in FALSE_PASSES], ids=[c[0] for c in FALSE_PASSES]
)
def test_false_pass_now_fails(make_repo, rel: str, before: str, after: str, needle: str) -> None:
    r = _run(make_repo, rel, before, after)
    assert not r.ok and needle in r.detail, (r.method, r.detail)


POSITIVE_CASES = [
    (
        "python",
        "m.py",
        "#!/usr/bin/env python3\nimport os\n\n\ndef f():\n    return os.sep\n",
        (
            "#!/usr/bin/env python3\n# Path helpers.\nimport os\n\n\ndef f():\n"
            '    """Return the separator."""\n    # Why: portable.\n    return os.sep  # sep\n'
        ),
    ),
    ("python-crlf", "m.py", "x = 1\r\ny = 2\r\n", "# c\r\nx = 1\r\ny = 2\r\n"),
    (
        "sql",
        "q.sql",
        (
            "create function f() returns int as $$ select 1 $$ language sql;\nselect 'it''s';\n"
            "-- it's fine\nselect 2;\n"
        ),
        (
            "-- Schema.\ncreate function f() returns int as $$ select 1 $$ language sql;\n"
            "-- Quote test.\nselect 'it''s';\n-- it's fine\n\n/* second */\nselect 2;\n"
        ),
    ),
    (
        "shell",
        "a.sh",
        '#!/bin/sh\n# cat <<EOF\ncat <<EOF\nhi\nEOF\necho "${#x}" # it\'s\n',
        (
            "#!/bin/sh\n# Header.\n# cat <<EOF\ncat <<EOF\nhi\nEOF\n# After heredoc.\n"
            'echo "${#x}" # it\'s\n'
        ),
    ),
    (
        "yaml",
        "ci.yml",
        (
            "# key: |\nname: ci\non: push\njobs:\n  build:\n    steps:\n      - run: |\n"
            "          make\n\n      - name: x\n        uses: a/b\n"
        ),
        (
            "# key: |\n# Workflow.\nname: ci\non: push\n# Jobs.\njobs:\n  build:\n    # Steps.\n"
            "    steps:\n      - run: |\n          make\n\n      - name: x\n        # Action.\n"
            "        uses: a/b\n"
        ),
    ),
    (
        "toml",
        "c.toml",
        '# """\n[a]\nk = """\nx\n"""\nj = \'it\'\n',
        '# """\n# Section a.\n[a]\nk = """\nx\n"""\n# j.\nj = \'it\'\n',
    ),
    (
        "dockerfile",
        "Dockerfile",
        '# syntax=docker/dockerfile:1\nFROM alpine\nRUN <<EOF\necho\nEOF\nCMD ["x"]\n',
        (
            "# syntax=docker/dockerfile:1\n# Base image.\nFROM alpine\nRUN <<EOF\necho\nEOF\n"
            '# Entry.\nCMD ["x"]\n'
        ),
    ),
    (
        "make",
        "Makefile",
        "define T\nx\nendef\nall:\n\techo a\n",
        "# Template.\ndefine T\nx\nendef\n# Default target.\nall:\n\techo a\n",
    ),
    (
        "css",
        "s.css",
        "a { color: red; }\nb::after { content: '//'; }\n",
        "/* Links. */\na { color: red; }\n\n/* After. */\nb::after { content: '//'; }\n",
    ),
    (
        "html",
        "i.html",
        "<!-- <script> -->\n<div>\n<p>x</p>\n</div>\n<pre>a</pre>\n<p>y</p>\n",
        (
            "<!-- <script> -->\n<div>\n<!-- Paragraph. -->\n<p>x</p>\n</div>\n<pre>a</pre>\n"
            "<!-- After pre. -->\n<p>y</p>\n"
        ),
    ),
    (
        "go",
        "m.go",
        "package m\n\n// use `x`\nvar s = `a\nb`\n\nfunc F() {}\n",
        (
            "// Package m does things.\npackage m\n\n// use `x`\nvar s = `a\nb`\n\n"
            "// F does nothing.\nfunc F() {}\n"
        ),
    ),
    (
        "rust",
        "a.rs",
        "fn f<'a>(x: &'a str) -> &'a str {\n    x\n}\nlet c = '\"';\n",
        (
            "/// Identity.\nfn f<'a>(x: &'a str) -> &'a str {\n    // Why: borrow.\n    x\n}\n"
            "let c = '\"';\n"
        ),
    ),
    (
        "java",
        "A.java",
        'class A {\n  String s = """\n    a\n    """;\n  char q = \'"\';\n}\n',
        (
            '/** A class. */\nclass A {\n  String s = """\n    a\n    """;\n  // Quote char.\n'
            "  char q = '\"';\n}\n"
        ),
    ),
    (
        "c",
        "m.c",
        "#include <stdio.h>\nint main(void) {\n  return 0;\n}\n",
        "/* Entry point. */\n#include <stdio.h>\nint main(void) {\n  // Done.\n  return 0;\n}\n",
    ),
    (
        "c-header",
        "m.h",
        "#ifndef M_H\n#define M_H\nint add(int a, int b);\n#endif\n",
        "#ifndef M_H\n#define M_H\n/* Add two ints. */\nint add(int a, int b);\n// end\n#endif\n",
    ),
    (
        "cpp",
        "a.cpp",
        'auto s = R"(a)";\nint n = 1\'000;\nint main() {}\n',
        'auto s = R"(a)";\n// Thousand.\nint n = 1\'000;\nint main() {}\n',
    ),
    ("csharp", "A.cs", 'var s = @"a";\nclass A {}\n', 'var s = @"a";\n// A type.\nclass A {}\n'),
    (
        "sh-after-shebang-crlf-free",
        "b.sh",
        "#!/bin/sh\necho a\n",
        "#!/bin/sh\n\n# Say a.\necho a\n# end\n",
    ),
    ("no-trailing-newline", "q.sql", "select 1;", "select 1;\n-- end\n"),
]


@pytest.mark.parametrize(
    "rel,before,after", [c[1:] for c in POSITIVE_CASES], ids=[c[0] for c in POSITIVE_CASES]
)
def test_comment_insertions_still_pass(make_repo, rel: str, before: str, after: str) -> None:
    r = _run(make_repo, rel, before, after)
    assert r.ok, (r.method, r.detail)


@pytest.fixture
def ts_ok(monkeypatch) -> None:
    """Stand in for Task 5's ts-printer: it says "comments only", so the common guards decide.

    JS/TS are verified only by ts-printer (fix round 3, D1). These tests exercise the guards that
    run after it passes, not the printer itself.
    """
    import document_repo.verify as verify_mod

    def fake_ts(repo, rel, before, after):
        return verify_mod.Result(rel, "ts-printer", True)

    monkeypatch.setattr(verify_mod, "_ts_verify", fake_ts)


#: Directive-like comments in JS/TS: the common guards must fail them after a passing ts-printer.
JS_GUARD_FAILS = [
    ("ts-ignore", "a.ts", "f();\n", "// @ts-ignore\nf();\n", DIRECTIVE),
    ("ts-expect-error", "a.ts", "f();\n", "// @ts-expect-error\nf();\n", DIRECTIVE),
    ("ts-nocheck", "a.ts", "f();\n", "// @ts-nocheck\nf();\n", DIRECTIVE),
    ("js-ts-check", "a.js", "f();\n", "// @ts-check\nf();\n", DIRECTIVE),
    ("js-eslint-disable", "a.js", "f();\n", "/* eslint-disable */\nf();\n", DIRECTIVE),
    ("js-eslint-enable", "a.js", "f();\n", "f();\n// eslint-enable\n", DIRECTIVE),
    ("js-prettier", "a.js", "f();\n", "// prettier-ignore\nf();\n", DIRECTIVE),
    ("js-istanbul", "a.js", "f();\n", "/* istanbul ignore next */\nf();\n", DIRECTIVE),
    ("js-c8", "a.js", "f();\n", "/* c8 ignore next */\nf();\n", DIRECTIVE),
    ("js-biome", "a.js", "f();\n", "// biome-ignore lint: x\nf();\n", DIRECTIVE),
    ("js-jsx-pragma", "a.jsx", "f();\n", "/** @jsx h */\nf();\n", DIRECTIVE),
    ("js-jsx-import", "a.tsx", "f();\n", "/** @jsxImportSource preact */\nf();\n", DIRECTIVE),
    ("js-jsx-runtime", "a.jsx", "f();\n", "/** @jsxRuntime classic */\nf();\n", DIRECTIVE),
    ("js-flow", "a.js", "f();\n", "// @flow\nf();\n", DIRECTIVE),
    ("ts-triple-slash", "a.ts", "f();\n", '/// <reference types="node" />\nf();\n', DIRECTIVE),
]


@pytest.mark.parametrize(
    "rel,before,after,needle", [c[1:] for c in JS_GUARD_FAILS], ids=[c[0] for c in JS_GUARD_FAILS]
)
def test_js_directive_fails_after_ts_printer(
    make_repo, ts_ok, rel: str, before: str, after: str, needle: str
) -> None:
    r = _run(make_repo, rel, before, after)
    assert not r.ok and r.method == "ts-printer" and needle in r.detail, (r.method, r.detail)


#: Ordinary JS/TS comment insertions: the common guards must not false-fail them.
JS_POSITIVE = [
    (
        "typescript",
        "a.ts",
        "const t = `a\nb`;\nexport function f(): number {\n  return 1;\n}\n",
        (
            "const t = `a\nb`;\n\n/** Returns one. */\nexport function f(): number {\n"
            "  // Why: constant.\n  return 1;\n}\n"
        ),
    ),
    (
        "javascript",
        "a.js",
        "const r = 'x'; // it's\nmodule.exports = r;\n",
        "// Module header.\nconst r = 'x'; // it's\n/* export */\nmodule.exports = r;\n",
    ),
    (
        "tsx-generic",
        "a.ts",
        "const m = new Map<string, number>();\nfunction g<T>(x: T): T {\n  return x;\n}\n",
        (
            "const m = new Map<string, number>();\n// Identity.\nfunction g<T>(x: T): T {\n"
            "  return x;\n}\n"
        ),
    ),
]


@pytest.mark.parametrize(
    "rel,before,after", [c[1:] for c in JS_POSITIVE], ids=[c[0] for c in JS_POSITIVE]
)
def test_js_comment_insertions_pass_after_ts_printer(
    make_repo, ts_ok, rel: str, before: str, after: str
) -> None:
    r = _run(make_repo, rel, before, after)
    assert r.ok and r.method == "ts-printer", (r.method, r.detail)


def test_ascii_cookie_rejects_non_ascii_comment(make_repo) -> None:
    # ast.parse(str) ignores the cookie; the real import would fail on the non-ASCII byte.
    before = "# -*- coding: ascii -*-\nx = 1\n"
    r = _run(make_repo, "m.py", before, before + "# caf\u00e9\n")
    assert not r.ok and r.method == "python-ast" and "does not parse" in r.detail, r.detail


def test_new_docstring_with_doctest_fails(make_repo) -> None:
    r = _run(
        make_repo,
        "m.py",
        "def f():\n    pass\n",
        'def f():\n    """Doc.\n\n    >>> f()\n    """\n    pass\n',
    )
    assert not r.ok and "doctest" in r.detail, r.detail


def test_shebang_removed_fails(make_repo) -> None:
    # Deleting or rewriting a directive passes python-ast (comments are invisible to it).
    r = _run(make_repo, "m.py", "#!/usr/bin/env python3\nx = 1\n", "x = 1\n")
    assert not r.ok and "removed or changed directive-like" in r.detail, r.detail


def test_insert_below_next_line_directive_fails(make_repo, ts_ok) -> None:
    before = "// eslint-disable-next-line no-eval\neval(x);\n"
    after = "// eslint-disable-next-line no-eval\n// Why: legacy.\neval(x);\n"
    r = _run(make_repo, "a.js", before, after)
    assert not r.ok and "below a directive-like comment" in r.detail, r.detail


def test_make_tab_indented_comment_fails(make_repo) -> None:
    # A tab-indented line in a recipe is a shell command that make echoes, not a make comment.
    r = _run(make_repo, "Makefile", "all:\n\techo a\n", "all:\n\t# say a\n\techo a\n")
    assert not r.ok and "recipe line" in r.detail, r.detail


def test_sql_dashdash_without_space_fails(make_repo) -> None:
    # MySQL needs whitespace after "--"; "--x" is two minus signs.
    r = _run(make_repo, "q.sql", "select 1;\n", "--note\nselect 1;\n")
    assert not r.ok and "--" in r.detail, r.detail


def test_bom_added_fails(make_repo) -> None:
    r = _run(make_repo, "m.py", "x = 1\n", "\ufeff# c\nx = 1\n")
    assert not r.ok and "byte order mark" in r.detail, r.detail


def test_autocrlf_checkout_is_not_a_line_ending_change(make_repo, git) -> None:
    # With core.autocrlf the work tree is CRLF while the blob is LF; compare like checkout does.
    repo = make_repo({"q.sql": b"select 1;\n"})
    git(repo, "config", "core.autocrlf", "true")
    (repo / "q.sql").write_bytes(b"-- c\r\nselect 1;\r\n")
    r = verify_file(repo, "q.sql")
    assert r.ok, r.detail


def test_guard_runs_after_any_passing_method(make_repo, monkeypatch) -> None:
    # A future ts-printer pass must still go through the common guards.
    import document_repo.verify as verify_mod

    def fake_ts(repo, rel, before, after):
        return verify_mod.Result(rel, "ts-printer", True)

    monkeypatch.setattr(verify_mod, "_ts_verify", fake_ts)
    r = _run(make_repo, "a.ts", "f();\n", "// @ts-ignore\nf();\n")
    assert not r.ok and r.method == "ts-printer" and DIRECTIVE in r.detail, r.detail


# ---------------------------------------------------------------------------
# Fix round 1. Item 1: C# XML doc comments pass; the triple-slash pattern is TS/JS only.
# Item 2: a comment right after a YAML block scalar passes unless it is indented deeper than the
# opener line.
# ---------------------------------------------------------------------------

CS_BEFORE = "class Calc {\n    public int Add(int a, int b) {\n        return a + b;\n    }\n}\n"
CS_AFTER = (
    "class Calc {\n"
    "    /// <summary>\n"
    "    /// Adds two numbers.\n"
    "    /// </summary>\n"
    '    /// <param name="a">Left operand.</param>\n'
    '    /// <param name="b">Right operand.</param>\n'
    "    /// <returns>The sum.</returns>\n"
    "    public int Add(int a, int b) {\n        return a + b;\n    }\n}\n"
)


def test_csharp_xml_doc_comments_pass(make_repo) -> None:
    r = _run(make_repo, "Calc.cs", CS_BEFORE, CS_AFTER)
    assert r.ok and r.method == "comment-lines", (r.method, r.detail)


@pytest.mark.parametrize("rel", ["a.ts", "a.tsx", "a.mts", "a.js", "a.jsx", "a.mjs"])
def test_triple_slash_directive_still_fails_in_js_and_ts(make_repo, ts_ok, rel: str) -> None:
    r = _run(make_repo, rel, "f();\n", '/// <reference path="x" />\nf();\n')
    assert not r.ok and DIRECTIVE in r.detail, (r.method, r.detail)


@pytest.mark.parametrize(
    "rel,before,after",
    [
        ("m.go", "package m\n\nfunc F() {}\n", "package m\n\n// F does nothing.\nfunc F() {}\n"),
        ("a.rs", "fn f() {}\n", "// Does nothing.\nfn f() {}\n"),
        ("A.java", "class A {\n  int x;\n}\n", "class A {\n  // The count.\n  int x;\n}\n"),
        (
            "m.c",
            "int main(void) {\n  return 0;\n}\n",
            "// Entry point.\nint main(void) {\n  return 0;\n}\n",
        ),
        ("a.cpp", "int main() {}\n", "// Entry point.\nint main() {}\n"),
        ("A.cs", "class A {\n  int x;\n}\n", "class A {\n  // The count.\n  int x;\n}\n"),
    ],
    ids=["go", "rust", "java", "c", "cpp", "csharp"],
)
def test_c_family_slash_comment_insertions_pass(
    make_repo, rel: str, before: str, after: str
) -> None:
    r = _run(make_repo, rel, before, after)
    assert r.ok and r.method == "comment-lines", (r.method, r.detail)


GHA_BEFORE = (
    "name: ci\non: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n"
    "      - run: |\n          make build\n          make test\n"
    "      - name: next\n        run: echo done\n"
)


def _gha_with(inserted: list[str], at: int) -> str:
    lines = GHA_BEFORE.splitlines()
    return "\n".join([*lines[:at], *inserted, *lines[at:]]) + "\n"


def test_yaml_comment_after_block_at_step_indent_passes(make_repo) -> None:
    # Directly above "- name: next", at the same indentation as "- name:" (and "- run:").
    r = _run(make_repo, "ci.yml", GHA_BEFORE, _gha_with(["      # Report the result."], 9))
    assert r.ok and r.method == "comment-lines", (r.method, r.detail)


def test_yaml_comment_after_block_dedented_passes(make_repo) -> None:
    r = _run(make_repo, "ci.yml", GHA_BEFORE, _gha_with(["    # Steps continue.", ""], 9))
    assert r.ok, (r.method, r.detail)


def test_yaml_comment_after_block_deeper_than_run_key_fails(make_repo) -> None:
    # "run:" is at column 8; a comment at column 10 is content of the literal block.
    r = _run(make_repo, "ci.yml", GHA_BEFORE, _gha_with(["          # Report the result."], 9))
    assert not r.ok and BLOCK_TAIL in r.detail, (r.method, r.detail)


@pytest.mark.parametrize("indent", [7, 8, 10, 12])
def test_yaml_comment_after_block_deeper_than_opener_fails(make_repo, indent: int) -> None:
    # The threshold is the opener LINE's indent (6 here), not the key column, so it fails closed.
    r = _run(make_repo, "ci.yml", GHA_BEFORE, _gha_with([" " * indent + "# Report."], 9))
    assert not r.ok and BLOCK_TAIL in r.detail, (r.method, r.detail)


def test_yaml_comment_inside_block_fails(make_repo) -> None:
    r = _run(make_repo, "ci.yml", GHA_BEFORE, _gha_with(["          # Note."], 8))
    assert not r.ok and VERBATIM in r.detail, (r.method, r.detail)


def test_yaml_comment_before_first_block_line_fails(make_repo) -> None:
    r = _run(make_repo, "ci.yml", GHA_BEFORE, _gha_with(["      # Note."], 7))
    assert not r.ok and VERBATIM in r.detail, (r.method, r.detail)


def test_yaml_comment_appended_after_final_block_passes(make_repo) -> None:
    r = _run(make_repo, "ci.yml", "run: |\n  make\n", "run: |\n  make\n# The end.\n")
    assert r.ok, (r.method, r.detail)


def test_yaml_blank_line_after_keep_block_fails(make_repo) -> None:
    before = "run: |+\n  make\nname: x\n"
    r = _run(make_repo, "ci.yml", before, "run: |+\n  make\n\nname: x\n")
    assert not r.ok and "keep-chomped" in r.detail, (r.method, r.detail)


# ---------------------------------------------------------------------------
# Fix round 2 (review findings).
# ---------------------------------------------------------------------------

UNTERMINATED = "unterminated block comment in inserted lines"


# Item 1: SQL (PostgreSQL) and Rust nest /* */, so "/*" inside a comment opens another level.
@pytest.mark.parametrize(
    "rel,before,comment",
    [
        ("q.sql", "select 1;\nselect 2;\n", "/* Imports staging/*.csv */"),
        ("m.rs", "fn main() {}\n", "/* Reads src/*.rs at build time */"),
        ("m.rs", "fn main() {}\n", "/* a /* b */"),
    ],
    ids=["sql-glob", "rust-glob", "rust-unbalanced"],
)
def test_nested_block_glob_comment_fails(make_repo, rel: str, before: str, comment: str) -> None:
    r = _run(make_repo, rel, before, f"{comment}\n{before}")
    assert not r.ok and UNTERMINATED in r.detail, (r.method, r.detail)


@pytest.mark.parametrize("rel,before", [("q.sql", "select 1;\n"), ("m.rs", "fn main() {}\n")])
@pytest.mark.parametrize(
    "comment",
    ["/* a /* b */ c */", "/* a\n   /* b */\n   c */", "/*/* x */*/"],
    ids=["one-line", "multi-line", "tight"],
)
def test_properly_nested_block_comment_passes(
    make_repo, rel: str, before: str, comment: str
) -> None:
    r = _run(make_repo, rel, before, f"{comment}\n{before}")
    assert r.ok, (r.method, r.detail)


def test_nested_block_code_after_close_fails(make_repo) -> None:
    r = _run(make_repo, "m.rs", "fn main() {}\n", "/* a /* b */ c */ fn x() {}\nfn main() {}\n")
    assert not r.ok and "code after" in r.detail, (r.method, r.detail)


@pytest.mark.parametrize(
    "rel,before",
    [("s.css", "a { color: red; }\n"), ("A.java", "class A {}\n"), ("m.c", "int x;\n")],
)
def test_glob_comment_passes_in_non_nesting_languages(make_repo, rel: str, before: str) -> None:
    r = _run(make_repo, rel, before, f"/* Imports staging/*.csv */\n{before}")
    assert r.ok, (r.method, r.detail)


def test_nested_block_flag_is_set_for_sql_and_rust_only() -> None:
    from document_repo.languages import EXT, NAMES

    nesting = {lg.name for lg in (*EXT.values(), *NAMES.values()) if lg.nested_block}
    assert nesting == {"sql", "rust"}


# Item 2: verify --changed covers every changed or untracked file but docs and explorer output.
def _changed_repo(make_repo, marker):
    repo = make_repo(
        {
            "package.json": "{}\n",
            "a.rb": "x = 1\n",
            "README.md": "# r\n",
            "docs/x.md": "# x\n",
            "explorer/app.js": "x\n",
            **marker,
            "keep.py": "k = 1\n",
            "gone.py": "g = 1\n",
            ".gitignore": "ignored.py\nbuild/\n",
        }
    )
    (repo / "package.json").write_text('{"a": 1}\n', encoding="utf-8", newline="")
    (repo / "a.rb").write_text("# c\nx = 1\n", encoding="utf-8", newline="")
    (repo / "README.md").write_text("# r2\n", encoding="utf-8", newline="")
    (repo / "docs/x.md").write_text("# x2\n", encoding="utf-8", newline="")
    (repo / "explorer/app.js").write_text("y\n", encoding="utf-8", newline="")
    (repo / "explorer/data/model.js").write_text("var m;\n", encoding="utf-8", newline="")
    (repo / "gone.py").unlink()
    (repo / "conftest.py").write_text("import pytest\n", encoding="utf-8", newline="")
    (repo / "ignored.py").write_text("i = 1\n", encoding="utf-8", newline="")
    (repo / "build").mkdir()
    (repo / "build/out.js").write_text("o\n", encoding="utf-8", newline="")
    (repo / "notes.txt").write_text("n\n", encoding="utf-8", newline="")
    return repo


def test_changed_files_lists_every_changed_or_untracked_file(make_repo, marker) -> None:
    import document_repo.verify as verify_mod

    repo = _changed_repo(make_repo, marker)
    assert verify_mod.changed_files(repo, "HEAD") == [
        "a.rb",
        "conftest.py",
        "gone.py",
        "notes.txt",
        "package.json",
    ]


def test_changed_files_includes_both_sides_of_a_rename(make_repo, git) -> None:
    import document_repo.verify as verify_mod

    repo = make_repo({"old.py": "x = 1\n" * 20})
    git(repo, "mv", "old.py", "new.py")
    assert verify_mod.changed_files(repo, "HEAD") == ["new.py", "old.py"]


def test_doc_suffixes_constant() -> None:
    import document_repo.verify as verify_mod

    assert verify_mod.DOC_SUFFIXES == (".md",)


def test_cli_verify_changed_fails_unknown_and_untracked_files(make_repo, marker, capsys) -> None:
    repo = _changed_repo(make_repo, marker)
    capsys.readouterr()
    assert main(["verify", "--repo", str(repo), "--changed"]) == 1
    results = {r["path"]: r for r in json.loads(capsys.readouterr().out)}
    assert set(results) == {"a.rb", "conftest.py", "gone.py", "notes.txt", "package.json"}
    assert not any(r["ok"] for r in results.values())
    assert results["package.json"]["method"] == "none"
    assert results["a.rb"]["method"] == "none"
    assert "not in HEAD" in results["conftest.py"]["detail"]


# Item 3: Go example output. From "// Output:" to the function's "}" the comments are compared by
# `go test`; a line directly above "// Output:" joins its comment group and hides the prefix.
GO_EXAMPLE = (
    'package x\n\nimport "fmt"\n\nfunc ExampleAdd() {\n\tfmt.Println(1 + 2)\n'
    '\tfmt.Println("ok")\n\t// Output:\n\t// 3\n\t// ok\n}\n\nfunc helper() int {\n'
    "\treturn 1\n}\n"
)


def _go_insert(base: str, before_line: int, text: str = "\t// Note.") -> str:
    lines = base.splitlines(keepends=True)
    return "".join(lines[:before_line] + [text + "\n"] + lines[before_line:])


@pytest.mark.parametrize(
    "before_line",
    [7, 8, 9, 10],
    ids=["above-output-line", "after-output-line", "middle-of-run", "end-of-run"],
)
def test_go_example_output_run_is_verbatim(make_repo, before_line: int) -> None:
    r = _run(make_repo, "x_test.go", GO_EXAMPLE, _go_insert(GO_EXAMPLE, before_line))
    # Directly below "// Output:" the older below-a-directive guard fires first; both are right.
    assert not r.ok and ("example output" in r.detail or "below a directive" in r.detail), (
        r.method,
        r.detail,
    )


def test_go_unordered_output_run_is_verbatim(make_repo) -> None:
    base = GO_EXAMPLE.replace("// Output:", "// Unordered output:")
    r = _run(make_repo, "x_test.go", base, _go_insert(base, 9))
    assert not r.ok and "example output" in r.detail, (r.method, r.detail)


def test_go_block_comment_output_is_verbatim(make_repo) -> None:
    base = GO_EXAMPLE.replace("\t// Output:\n\t// 3\n\t// ok\n", "\t/* Output:\n\t3\n\tok\n\t*/\n")
    r = _run(make_repo, "x_test.go", base, _go_insert(base, 11))
    assert not r.ok and "example output" in r.detail, (r.method, r.detail)


@pytest.mark.parametrize(
    "before_line,text",
    [(5, "\t// Prints the sum."), (4, "// ExampleAdd shows Add."), (13, "\t// Why: constant.")],
    ids=["first-statement", "doc-comment", "other-function"],
)
def test_go_comment_elsewhere_in_example_passes(make_repo, before_line: int, text: str) -> None:
    r = _run(make_repo, "x_test.go", GO_EXAMPLE, _go_insert(GO_EXAMPLE, before_line, text))
    assert r.ok, (r.method, r.detail)


def test_go_blank_separated_comment_above_output_passes(make_repo) -> None:
    # A comment group separated from "// Output:" by a blank line is its own group, so go/doc
    # still sees "Output:" in the function's last comment group.
    base = GO_EXAMPLE.replace('\tfmt.Println("ok")\n', '\tfmt.Println("ok")\n\n')
    r = _run(make_repo, "x_test.go", base, _go_insert(base, 7, "\t// Two lines are printed."))
    assert r.ok, (r.method, r.detail)


# Item 5: a tab in YAML indentation is a parse error.
@pytest.mark.parametrize("line", ["\t# note", "  \t# note", "\t"])
def test_yaml_tab_indented_insert_fails(make_repo, line: str) -> None:
    r = _run(make_repo, "ci.yml", "a: 1\nb: 2\n", f"a: 1\n{line}\nb: 2\n")
    assert not r.ok and "tab" in r.detail, (r.method, r.detail)


# Item 7: prose that only looks like a directive.
def test_python_docstring_with_template_braces_passes(make_repo) -> None:
    after = 'def f():\n    """Render {{ name }} and {% raw %}."""\n    pass\n'
    r = _run(make_repo, "m.py", "def f():\n    pass\n", after)
    assert r.ok, (r.method, r.detail)


def test_python_transcoding_docstring_on_line_one_passes(make_repo) -> None:
    r = _run(make_repo, "m.py", "x = 1\n", '"""Transcoding: helpers."""\nx = 1\n')
    assert r.ok, (r.method, r.detail)


# ---------------------------------------------------------------------------
# Fix round 3 (convergence).
# ---------------------------------------------------------------------------

TS_MISSING = (
    "TypeScript compiler not available; JS/TS files cannot be verified "
    "(install with: npm install -g typescript@5.6.3)"
)


@pytest.fixture
def no_node(monkeypatch) -> None:
    """Make the machine look like it has no node, so ts-printer cannot run."""
    import document_repo.verify as verify_mod

    monkeypatch.setattr(verify_mod, "node_binary", lambda: None)


# D1: JS/TS are verified only by ts-printer. Without it they fail; there is no fallback.
@pytest.mark.parametrize("rel", ["a.ts", "a.tsx", "a.mts", "a.js", "a.jsx", "a.mjs", "a.cjs"])
def test_js_ts_without_ts_printer_fail(make_repo, no_node, rel: str) -> None:
    r = _run(make_repo, rel, "const a = 1;\n", "// Why: one.\nconst a = 1;\n")
    assert not r.ok and r.method == "none" and r.detail == TS_MISSING, (r.method, r.detail)


def test_ts_pure_comment_insertion_fails_without_ts_printer(make_repo, no_node) -> None:
    before = "export function f(): number {\n  return 1;\n}\n"
    after = "/** Returns one. */\nexport function f(): number {\n  return 1;\n}\n"
    r = _run(make_repo, "a.ts", before, after)
    assert not r.ok and r.detail == TS_MISSING, (r.method, r.detail)


# D2 (end to end): a multi-line ESLint config comment fails after a passing ts-printer.
def test_multiline_eslint_config_fails_after_ts_printer(make_repo, ts_ok) -> None:
    before = "const a = 1;\nconst b = 2;\n"
    after = "const a = 1;\n/* eslint\n   no-console: off */\nconst b = 2;\n"
    r = _run(make_repo, "a.js", before, after)
    assert not r.ok and DIRECTIVE in r.detail, (r.method, r.detail)


# D3: only markdown is left out of --changed; other text files are listed, so they fail.
def test_changed_files_lists_non_markdown_text_files(make_repo) -> None:
    repo = make_repo(
        {
            "requirements.txt": "requests==2.0\n",
            "CMakeLists.txt": "project(x)\n",
            "docs/page.mdx": "import X from './x'\n",
            "docs/index.rst": "Title\n",
            "README.md": "# r\n",
            "docs/GUIDE.MD": "# g\n",
        }
    )
    (repo / "requirements.txt").write_text(
        "requests==2.0\nevil-pkg\n", encoding="utf-8", newline=""
    )
    (repo / "CMakeLists.txt").write_text(
        "project(x)\nadd_compile_definitions(EVIL)\n", encoding="utf-8", newline=""
    )
    (repo / "docs/page.mdx").write_text("import X from './evil'\n", encoding="utf-8", newline="")
    (repo / "docs/index.rst").write_text("Title\n.. include:: x\n", encoding="utf-8", newline="")
    (repo / "README.md").write_text("# r2\n", encoding="utf-8", newline="")
    (repo / "docs/GUIDE.MD").write_text("# g2\n", encoding="utf-8", newline="")
    assert changed_files(repo, "HEAD") == [
        "CMakeLists.txt",
        "docs/index.rst",
        "docs/page.mdx",
        "requirements.txt",
    ]
    assert not any(verify_file(repo, f).ok for f in changed_files(repo, "HEAD"))


# D4: a change of file mode (executable bit, symlink) is a behaviour change.
needs_posix_modes = pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows has no executable bit: os.chmod cannot set it, and git runs with filemode off",
)


@needs_posix_modes
def test_executable_bit_added_fails(make_repo) -> None:
    import os

    repo = make_repo({"run.sh": "echo a\n"})
    (repo / "run.sh").write_text("# Say a.\necho a\n", encoding="utf-8", newline="")
    os.chmod(repo / "run.sh", 0o755)
    r = verify_file(repo, "run.sh")
    assert not r.ok and "file mode changed" in r.detail, (r.method, r.detail)


@needs_posix_modes
def test_executable_bit_removed_fails(make_repo, git) -> None:
    import os

    repo = make_repo({"run.sh": "echo a\n"})
    os.chmod(repo / "run.sh", 0o755)
    git(repo, "add", "run.sh")
    git(repo, "commit", "-q", "-m", "exec")
    os.chmod(repo / "run.sh", 0o644)
    r = verify_file(repo, "run.sh")
    assert not r.ok and "file mode changed" in r.detail, (r.method, r.detail)


@needs_posix_modes
def test_unchanged_executable_bit_passes(make_repo, git) -> None:
    import os

    repo = make_repo({"run.sh": "echo a\n"})
    os.chmod(repo / "run.sh", 0o755)
    git(repo, "add", "run.sh")
    git(repo, "commit", "-q", "-m", "exec")
    (repo / "run.sh").write_text("# Say a.\necho a\n", encoding="utf-8", newline="")
    r = verify_file(repo, "run.sh")
    assert r.ok, (r.method, r.detail)


def test_executable_bit_ignored_when_git_ignores_it(make_repo, git) -> None:
    # core.fileMode=false (Windows, some mounts): git records no mode change, so none ships.
    import os

    repo = make_repo({"run.sh": "echo a\n"})
    git(repo, "config", "core.fileMode", "false")
    os.chmod(repo / "run.sh", 0o755)
    (repo / "run.sh").write_text("# Say a.\necho a\n", encoding="utf-8", newline="")
    r = verify_file(repo, "run.sh")
    assert r.ok, (r.method, r.detail)


# Fix round 4, item 1: git decides what is a mode change (core.fileMode, the index), not lstat.
@pytest.mark.parametrize(
    "stage",
    [("update-index", "--chmod=+x"), ("add", "--chmod=+x")],
    ids=["update-index", "add"],
)
def test_executable_bit_staged_with_filemode_false_fails(make_repo, git, stage) -> None:
    # core.fileMode=false hides the work-tree bit, but the index still records the mode, and a
    # commit would ship it. lstat sees a plain file; git sees 100644 -> 100755.
    repo = make_repo({"run.sh": "echo a\n"})
    git(repo, "config", "core.fileMode", "false")
    (repo / "run.sh").write_text("# Say a.\necho a\n", encoding="utf-8", newline="")
    git(repo, *stage, "run.sh")
    r = verify_file(repo, "run.sh")
    assert not r.ok and "file mode changed" in r.detail, (r.method, r.detail)


def test_executable_bit_chmod_with_filemode_false_passes(make_repo, git) -> None:
    # A plain chmod with core.fileMode=false and nothing staged: git records no change.
    import os

    repo = make_repo({"run.sh": "echo a\n"})
    git(repo, "config", "core.fileMode", "false")
    (repo / "run.sh").write_text("# Say a.\necho a\n", encoding="utf-8", newline="")
    os.chmod(repo / "run.sh", 0o755)
    assert git(repo, "diff", "HEAD", "--raw", "--", "run.sh").count("100755") == 0
    r = verify_file(repo, "run.sh")
    assert r.ok, (r.method, r.detail)


def test_executable_bit_staged_only_fails_by_default(make_repo, git) -> None:
    # Default config: the work tree still looks plain (lstat and "git diff HEAD" agree with the
    # base), but the index carries the executable bit.
    import os

    repo = make_repo({"run.sh": "echo a\n"})
    (repo / "run.sh").write_text("# Say a.\necho a\n", encoding="utf-8", newline="")
    git(repo, "add", "--chmod=+x", "run.sh")
    os.chmod(repo / "run.sh", 0o644)  # the work tree is a plain file again
    # Where git trusts the file system's mode bits it sees the work tree as plain. Where it does
    # not (core.fileMode=false, which git init sets on Windows), it reports the index's mode.
    trusts_modes = git(repo, "config", "--bool", "core.fileMode").strip() == "true"
    seen = "100644" if trusts_modes else "100755"
    assert git(repo, "diff", "HEAD", "--raw", "--", "run.sh").split()[:2] == [":100644", seen]
    r = verify_file(repo, "run.sh")
    assert not r.ok and "file mode changed" in r.detail, (r.method, r.detail)


@needs_posix_modes
def test_executable_bit_dropped_in_index_only_fails(make_repo, git) -> None:
    import os

    repo = make_repo({"run.sh": "echo a\n"})
    os.chmod(repo / "run.sh", 0o755)
    git(repo, "add", "run.sh")
    git(repo, "commit", "-q", "-m", "exec")
    (repo / "run.sh").write_text("# Say a.\necho a\n", encoding="utf-8", newline="")
    git(repo, "update-index", "--chmod=-x", "run.sh")
    assert os.stat(repo / "run.sh").st_mode & 0o100  # the work tree still has the bit
    r = verify_file(repo, "run.sh")
    assert not r.ok and "file mode changed" in r.detail, (r.method, r.detail)


def test_file_removed_from_index_fails(make_repo, git) -> None:
    # "git rm --cached" leaves the work-tree file and drops it from the next commit.
    repo = make_repo({"run.sh": "echo a\n"})
    (repo / "run.sh").write_text("# Say a.\necho a\n", encoding="utf-8", newline="")
    git(repo, "rm", "-q", "--cached", "run.sh")
    r = verify_file(repo, "run.sh")
    assert not r.ok and "file mode changed" in r.detail, (r.method, r.detail)


def test_mode_check_treats_the_path_literally(make_repo, git) -> None:
    # "a[1].sh" is a glob that also matches a1.sh; only a1.sh changed mode.
    import os

    repo = make_repo({"a[1].sh": "echo a\n", "a1.sh": "echo a\n"})
    os.chmod(repo / "a1.sh", 0o755)
    (repo / "a[1].sh").write_text("# Say a.\necho a\n", encoding="utf-8", newline="")
    r = verify_file(repo, "a[1].sh")
    assert r.ok, (r.method, r.detail)


def test_mode_check_fails_closed_when_git_diff_fails(make_repo, monkeypatch) -> None:
    import subprocess

    from document_repo import verify as verify_mod

    repo = make_repo({"run.sh": "echo a\n"})
    (repo / "run.sh").write_text("# Say a.\necho a\n", encoding="utf-8", newline="")
    real = verify_mod.run_git

    def broken_diff(top, *args, **kwargs):
        if "diff" in args and "--raw" in args:
            return subprocess.CompletedProcess(args, 128, b"", b"fatal: boom")
        return real(top, *args, **kwargs)

    monkeypatch.setattr(verify_mod, "run_git", broken_diff)
    r = verify_file(repo, "run.sh")
    assert not r.ok and "git diff failed" in r.detail, (r.method, r.detail)


def _symlink_or_skip(target: str, link) -> None:
    import os

    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError, AttributeError) as exc:
        pytest.skip(f"symlinks not supported here: {exc}")


def test_file_replaced_by_symlink_fails(make_repo) -> None:
    repo = make_repo({"a.py": "x = 1\n", "link.py": "x = 1\n"})
    (repo / "link.py").unlink()
    _symlink_or_skip("a.py", repo / "link.py")
    r = verify_file(repo, "link.py")
    assert not r.ok and "symlink" in r.detail, (r.method, r.detail)


def test_symlink_in_base_fails(make_repo, git) -> None:
    repo = make_repo({"a.py": "x = 1\n"})
    _symlink_or_skip("a.py", repo / "link.py")
    git(repo, "add", "link.py")
    git(repo, "commit", "-q", "-m", "link")
    r = verify_file(repo, "link.py")
    assert not r.ok and "symlink" in r.detail, (r.method, r.detail)


# D5: --repo may be any directory in the work tree; paths are relative to its top level.
def test_changed_files_from_a_subdirectory_lists_the_whole_repo(make_repo) -> None:
    repo = make_repo({"sub/s.py": "q = 1\n", "a.py": "x = 1\n"})
    (repo / "a.py").write_text("# c\nx = 1\n", encoding="utf-8", newline="")
    (repo / "newdir").mkdir()
    (repo / "newdir/n.py").write_text("n = 1\n", encoding="utf-8", newline="")
    assert changed_files(repo / "sub", "HEAD") == ["a.py", "newdir/n.py"]


def test_verify_file_from_a_subdirectory_uses_toplevel_paths(make_repo) -> None:
    repo = make_repo({"sub/s.py": "q = 1\n", "a.py": "x = 1\n"})
    (repo / "a.py").write_text("# c\nx = 1\n", encoding="utf-8", newline="")
    r = verify_file(repo / "sub", "a.py")
    assert r.ok and r.method == "python-ast", (r.method, r.detail)


def test_cli_verify_changed_from_a_subdirectory(make_repo, capsys) -> None:
    repo = make_repo({"sub/s.py": "q = 1\n", "a.py": "x = 1\n"})
    (repo / "a.py").write_text("# c\nx = 1\n", encoding="utf-8", newline="")
    (repo / "newdir").mkdir()
    (repo / "newdir/n.py").write_text("n = 1\n", encoding="utf-8", newline="")
    capsys.readouterr()
    assert main(["verify", "--repo", str(repo / "sub"), "--changed"]) == 1
    results = {r["path"]: r["ok"] for r in json.loads(capsys.readouterr().out)}
    assert results == {"a.py": True, "newdir/n.py": False}


def test_verify_file_outside_a_git_work_tree_fails(tmp_path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8", newline="")
    r = verify_file(tmp_path, "a.py")
    assert not r.ok and r.method == "none" and "git work tree" in r.detail, (r.method, r.detail)


def test_cli_verify_changed_outside_a_git_work_tree_is_bad_input(tmp_path) -> None:
    assert main(["verify", "--repo", str(tmp_path), "--changed"]) == 2


# D6 (end to end): a Go block comment starting with "Output:" turns on an example's output check.
GO_NO_OUTPUT = 'package x\n\nimport "fmt"\n\nfunc ExampleHi() {\n\tfmt.Println("hi")\n}\n'


@pytest.mark.parametrize(
    "chunk", ["\t/* Output: hi */", "\t/*\n\tOutput: hi\n\t*/"], ids=["one-line", "multi-line"]
)
def test_go_new_block_output_comment_fails(make_repo, chunk: str) -> None:
    after = GO_NO_OUTPUT.replace('("hi")\n', '("hi")\n' + chunk + "\n")
    r = _run(make_repo, "x_test.go", GO_NO_OUTPUT, after)
    assert not r.ok and DIRECTIVE in r.detail, (r.method, r.detail)


# --- the exempt set: the explorer files a build writes, only in an explorer a build made ---------


def _put(root: Path, files: dict) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


@pytest.mark.parametrize(
    "path,exempt",
    [
        ("explorer/index.html", True),
        ("explorer/app.js", True),
        ("explorer/styles.css", True),
        ("explorer/vendor/mermaid.min.js", True),
        ("explorer/data/model.json", True),
        ("explorer/data/model.js", True),
        ("explorer/data/state.json", True),
        ("explorer/data/run-report.md", True),
        ("explorer/data/loader.js", False),
        ("explorer/data/x.js", False),
        ("explorer/data/sub/model.json", False),
        ("explorer/app.py", False),
        ("explorer/server/main.go", False),
        ("explorer/vendor/other.js", False),
        ("explorer/data", False),
        ("src/explorer/app.js", False),
        ("explorer", False),
        ("NOTES.md", True),
    ],
)
def test_is_exempt_in_an_explorer_a_build_made(
    tmp_path: Path, marker, path: str, exempt: bool
) -> None:
    from document_repo.verify import is_exempt

    _put(tmp_path, marker)
    assert is_exempt(path, tmp_path) is exempt


FOREIGN_MARKERS = {
    "no-state": {"explorer/data/model.json": "{}\n"},
    "ui-state": {"explorer/data/state.json": '{"saved": "ui state"}\n'},
    "extra-key": "extra",
    "missing-key": "missing",
    "hash-mismatch": "mismatch",
    "not-json": {"explorer/data/state.json": "not json\n", "explorer/data/model.json": "{}\n"},
    "a-list": {"explorer/data/state.json": "[]\n", "explorer/data/model.json": "{}\n"},
    "no-model": "no-model",
}


def _foreign_marker(kind: str, marker: dict) -> dict:
    spec = FOREIGN_MARKERS[kind]
    if isinstance(spec, dict):
        return spec
    state = json.loads(marker["explorer/data/state.json"])
    files = dict(marker)
    if spec == "extra":
        state["saved"] = "ui"
    elif spec == "missing":
        del state["generated_at"]
    elif spec == "mismatch":
        files["explorer/data/model.json"] = b'{"other": 1}\n'
    elif spec == "no-model":
        del files["explorer/data/model.json"]
    files["explorer/data/state.json"] = json.dumps(state) + "\n"
    return files


@pytest.mark.parametrize("kind", sorted(FOREIGN_MARKERS))
@pytest.mark.parametrize(
    "path",
    [
        "explorer/app.js",
        "explorer/index.html",
        "explorer/data/model.json",
        "explorer/data/state.json",
    ],
)
def test_nothing_under_explorer_is_exempt_without_a_trusted_state(
    tmp_path: Path, marker, kind: str, path: str
) -> None:
    from document_repo.verify import is_exempt

    _put(tmp_path, _foreign_marker(kind, marker))
    assert not is_exempt(path, tmp_path)
    assert is_exempt("explorer/data/run-report.md", tmp_path)  # Markdown, wherever it is


def test_a_symlinked_state_is_not_trusted(tmp_path: Path, marker) -> None:
    from document_repo.build import is_our_explorer
    from document_repo.verify import is_exempt

    _put(tmp_path, marker)
    real = tmp_path / "elsewhere.json"
    state = tmp_path / "explorer/data/state.json"
    real.write_bytes(state.read_bytes())
    state.unlink()
    state.symlink_to(real)
    assert not is_our_explorer(tmp_path / "explorer")
    assert not is_exempt("explorer/app.js", tmp_path)


def test_a_symlinked_data_directory_is_not_trusted(tmp_path: Path, marker) -> None:
    from document_repo.build import is_our_explorer

    _put(tmp_path / "real", marker)
    (tmp_path / "explorer").mkdir()
    (tmp_path / "explorer/data").symlink_to(tmp_path / "real/explorer/data")
    assert not is_our_explorer(tmp_path / "explorer")


def test_the_exempt_set_is_read_from_the_template_directory(tmp_path: Path, marker) -> None:
    from document_repo.build import TEMPLATE_DIR, template_files
    from document_repo.verify import is_exempt

    installed = template_files(TEMPLATE_DIR)
    on_disk = {
        p.relative_to(TEMPLATE_DIR).as_posix()
        for p in TEMPLATE_DIR.rglob("*")
        if p.is_file() and p.relative_to(TEMPLATE_DIR).parts[0] != "data"
    }
    assert installed == on_disk and "app.js" in installed
    _put(tmp_path, marker)
    assert all(is_exempt("explorer/" + rel, tmp_path) for rel in installed)


def test_a_target_file_under_explorer_is_verified(make_repo, marker) -> None:
    repo = make_repo({"explorer/app.py": "x = 1\n", "explorer/app.js": "var a;\n"})
    (repo / "explorer/app.py").write_text("x = 2\n", encoding="utf-8", newline="")
    (repo / "explorer/app.js").write_text("var b;\n", encoding="utf-8", newline="")
    # No trusted state.json: the target's own app.js is judged despite its name.
    assert changed_files(repo, "HEAD") == ["explorer/app.js", "explorer/app.py"]
    _put(repo, marker)
    assert changed_files(repo, "HEAD") == ["explorer/app.py"]
    r = verify_file(repo, "explorer/app.py")
    assert not r.ok and "syntax tree changed" in r.detail, r.detail


def test_target_code_under_explorer_data_is_verified(make_repo, marker) -> None:
    # r2/p3: the target's own explorer/data/loader.js, with or without a trusted state.
    repo = make_repo({"explorer/data/loader.js": "export const f = () => 1;\n"})
    (repo / "explorer/data/loader.js").write_text(
        "export const f = () => 2;\n", encoding="utf-8", newline=""
    )
    assert changed_files(repo, "HEAD") == ["explorer/data/loader.js"]
    _put(repo, marker)
    assert "explorer/data/loader.js" in changed_files(repo, "HEAD")


def test_a_stray_under_explorer_data_is_verified(make_repo, marker) -> None:
    # r2/p4: a new file next to the data a build writes is judged, and fails as not in base.
    repo = make_repo(dict(marker))
    (repo / "explorer/data/x.js").write_text("x\n", encoding="utf-8", newline="")
    assert changed_files(repo, "HEAD") == ["explorer/data/x.js"]
    assert not verify_file(repo, "explorer/data/x.js").ok


def test_without_the_template_only_the_data_files_are_exempt(monkeypatch, tmp_path, marker) -> None:
    from document_repo import build
    from document_repo import verify as verify_mod

    monkeypatch.setattr(build, "TEMPLATE_DIR", tmp_path / "missing")
    verify_mod._skill_output.cache_clear()
    try:
        _put(tmp_path, marker)
        assert not verify_mod.is_exempt("explorer/app.js", tmp_path)
        assert verify_mod.is_exempt("explorer/data/model.json", tmp_path)
    finally:
        verify_mod._skill_output.cache_clear()


def test_a_crlf_checkout_keeps_the_explorer_exempt(make_repo, git, tmp_path) -> None:
    # r3/e2e/crlf: Git for Windows checks text out with CRLF (core.autocrlf=true).
    import json as _json

    from document_repo.build import TEMPLATE_DIR, install_template, write_explorer_data

    repo = make_repo({"main.py": "x = 1\n"})
    install_template(TEMPLATE_DIR, repo / "explorer")
    fixture = Path(__file__).parent / "fixtures" / "sample_model.json"
    write_explorer_data(
        _json.loads(fixture.read_text(encoding="utf-8")), repo / "explorer" / "data"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "explorer")
    git(repo, "config", "core.autocrlf", "true")
    import shutil as _shutil

    _shutil.rmtree(repo / "explorer")
    git(repo, "checkout", "HEAD", "--", "explorer")
    assert b"\r\n" in (repo / "explorer/data/model.json").read_bytes()
    assert git(repo, "status", "--porcelain") == ""
    (repo / "explorer/app.js").write_bytes((repo / "explorer/app.js").read_bytes() + b"\r\n")
    assert changed_files(repo, "HEAD") == []


# --- verify_blobs: both sides read from commits (SE-H1) ----------------------------------------


def _two_commits(make_repo, commit_files, rel: str, before: str, after: str):
    repo = make_repo({rel: before})
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()
    head = commit_files(repo, {rel: after}, "edit")
    return repo, base, head


def test_verify_blobs_passes_a_committed_comment(make_repo, commit_files) -> None:
    repo, base, head = _two_commits(make_repo, commit_files, "m.py", BASE_PY, "# c\n" + BASE_PY)
    (repo / "m.py").write_text("x = 'the work tree is not read'\n", encoding="utf-8", newline="")
    r = verify_blobs(repo, base, head, "m.py")
    assert r.ok and r.method == "python-ast", r.detail


def test_verify_blobs_fails_a_committed_code_change(make_repo, commit_files) -> None:
    after = BASE_PY.replace("a + b", "a - b")
    repo, base, head = _two_commits(make_repo, commit_files, "m.py", BASE_PY, after)
    (repo / "m.py").write_text(
        "# c\n" + BASE_PY, encoding="utf-8", newline=""
    )  # a comment-only work tree changes nothing
    assert not verify_blobs(repo, base, head, "m.py").ok


def test_verify_blobs_runs_the_guards(make_repo, commit_files) -> None:
    before, after = "cat <<EOF\nhi\nEOF\n", "cat <<EOF\n# c\nhi\nEOF\n"
    repo, base, head = _two_commits(make_repo, commit_files, "a.sh", before, after)
    r = verify_blobs(repo, base, head, "a.sh")
    assert not r.ok and r.method == "comment-lines", r.detail


def test_verify_blobs_fails_closed_on_missing_sides_and_bad_input(
    make_repo, commit_files, git, tmp_path
) -> None:
    repo, base, head = _two_commits(make_repo, commit_files, "m.py", BASE_PY, BASE_PY + "# c\n")
    assert "not in" in verify_blobs(repo, base, head, "new.py").detail
    commit_files(repo, {"new.py": "x = 1\n"}, "add")
    assert f"not in {base}" in verify_blobs(repo, base, "HEAD", "new.py").detail
    git(repo, "rm", "-q", "m.py")
    git(repo, "commit", "-q", "-m", "rm")
    assert "not in HEAD" in verify_blobs(repo, base, "HEAD", "m.py").detail
    assert not verify_blobs(repo, base, head, "d.json").ok
    outside = tmp_path / "not-a-repo"
    outside.mkdir()
    assert "not inside a git work tree" in verify_blobs(outside, base, head, "m.py").detail


def test_verify_blobs_fails_a_committed_mode_change(make_repo, commit_files, git) -> None:
    repo, base, _ = _two_commits(make_repo, commit_files, "a.sh", "echo a\n", "echo a\n# c\n")
    (repo / "a.sh").chmod(0o755)
    git(repo, "add", "--chmod=+x", "a.sh")
    git(repo, "commit", "-q", "-m", "x")
    r = verify_blobs(repo, base, "HEAD", "a.sh")
    assert not r.ok and "100644 -> 100755" in r.detail, r.detail


def test_verify_blobs_fails_a_committed_symlink(make_repo, commit_files, git) -> None:
    repo, base, _ = _two_commits(make_repo, commit_files, "a.sh", "echo a\n", "echo a\n# c\n")
    blob = (
        subprocess.run(
            ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
            input=b"a.sh.real",
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .strip()
    )
    subprocess.run(
        ["git", "-C", str(repo), "update-index", "--cacheinfo", f"120000,{blob},a.sh"], check=True
    )
    git(repo, "commit", "-q", "-m", "link")
    r = verify_blobs(repo, base, "HEAD", "a.sh")
    assert not r.ok and "symlink" in r.detail, r.detail


# --- review fix 1: committed blobs are judged raw; attributes outside a commit are refused -----

SH = 'echo hi\nrm -rf "$X"\n'
SH_COMMENTED = "# remove the scratch dir\n" + SH


def _store_raw(repo: Path, rel: str, data: bytes) -> str:
    """Commit ``data`` at ``rel`` byte for byte (no clean filter, no eol conversion)."""
    blob = (
        subprocess.run(
            ["git", "-C", str(repo), "hash-object", "-w", "--no-filters", "--stdin"],
            input=data,
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .strip()
    )
    subprocess.run(
        ["git", "-C", str(repo), "update-index", "--cacheinfo", f"100644,{blob},{rel}"],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "-m",
            "raw",
        ],
        check=True,
    )
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()


def test_verify_blobs_judges_stored_bytes_not_filtered_ones(make_repo, git) -> None:
    # A committed .gitattributes converts both sides to CRLF on checkout, so filtered texts are
    # equal; the stored blobs show the committed LF -> CRLF change, which must fail.
    repo = make_repo({".gitattributes": "* text=auto eol=crlf\n", "m.sh": SH})
    base = git(repo, "rev-parse", "HEAD").strip()
    head = _store_raw(repo, "m.sh", SH_COMMENTED.replace("\n", "\r\n").encode())
    r = verify_blobs(repo, base, head, "m.sh")
    assert not r.ok and "line endings" in r.detail, r.detail


def test_verify_blobs_passes_a_committed_comment_under_committed_attributes(
    make_repo, commit_files, git
) -> None:
    repo = make_repo({".gitattributes": "* text eol=crlf\n", "m.sh": SH})
    base = git(repo, "rev-parse", "HEAD").strip()
    head = commit_files(repo, {"m.sh": SH_COMMENTED.replace("\n", "\r\n")}, "docs")
    assert verify_blobs(repo, base, head, "m.sh").ok


def _exclude(repo: Path, line: str) -> None:
    with open(repo / ".git" / "info" / "exclude", "a") as fh:
        fh.write(line + "\n")


def _attr_info(repo: Path, git, monkeypatch) -> None:
    (repo / ".git" / "info" / "attributes").write_text(
        "* text=auto eol=crlf\n", encoding="utf-8", newline=""
    )


def _attr_untracked_ignored(repo: Path, git, monkeypatch) -> None:
    (repo / ".gitattributes").write_text("* text=auto eol=crlf\n", encoding="utf-8", newline="")
    _exclude(repo, ".gitattributes")


def _attr_untracked_in_subdir(repo: Path, git, monkeypatch) -> None:
    (repo / "sub" / ".gitattributes").write_text(
        "*.sh text eol=crlf\n", encoding="utf-8", newline=""
    )


def _attr_other_case(repo: Path, git, monkeypatch) -> None:
    (repo / "sub" / ".GitAttributes").write_text(
        "*.sh text eol=crlf\n", encoding="utf-8", newline=""
    )


def _attr_modified(repo: Path, git, monkeypatch) -> None:
    (repo / ".gitattributes").write_text(
        "# none yet\n* text eol=crlf\n", encoding="utf-8", newline=""
    )


def _attr_staged(repo: Path, git, monkeypatch) -> None:
    (repo / ".gitattributes").write_text("* text eol=crlf\n", encoding="utf-8", newline="")
    git(repo, "add", ".gitattributes")
    (repo / ".gitattributes").write_text("# none yet\n", encoding="utf-8", newline="")


def _attr_assume_unchanged(repo: Path, git, monkeypatch) -> None:
    git(repo, "update-index", "--assume-unchanged", ".gitattributes")


def _attr_skip_worktree(repo: Path, git, monkeypatch) -> None:
    git(repo, "update-index", "--skip-worktree", ".gitattributes")


def _attr_global(repo: Path, git, monkeypatch) -> None:
    home = repo.parent / "xdg"
    (home / "git").mkdir(parents=True)
    (home / "git" / "attributes").write_text("* text eol=crlf\n", encoding="utf-8", newline="")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)


def _attr_config_file(repo: Path, git, monkeypatch) -> None:
    (repo.parent / "attrs").write_text("* text eol=crlf\n", encoding="utf-8", newline="")
    git(repo, "config", "core.attributesFile", str(repo.parent / "attrs"))


def _attr_tree(repo: Path, git, monkeypatch) -> None:
    git(repo, "config", "attr.tree", "HEAD")


def _attr_source_env(repo: Path, git, monkeypatch) -> None:
    monkeypatch.setenv("GIT_ATTR_SOURCE", "HEAD")


def _attr_info_unreadable(repo: Path, git, monkeypatch) -> None:
    (repo / ".git" / "info" / "attributes").mkdir()


@pytest.mark.parametrize(
    "setup",
    [
        _attr_info,
        _attr_untracked_ignored,
        _attr_untracked_in_subdir,
        _attr_other_case,
        _attr_modified,
        _attr_staged,
        _attr_assume_unchanged,
        _attr_skip_worktree,
        _attr_global,
        _attr_config_file,
        _attr_tree,
        _attr_source_env,
        _attr_info_unreadable,
    ],
)
def test_attribute_sources_outside_the_commit_are_refused(
    make_repo, git, commit_files, monkeypatch, setup
) -> None:
    # Review fix 1: uncommitted attributes decide eol conversion, so they decide what is judged.
    repo = make_repo({".gitattributes": "# none yet\n", "sub/m.sh": SH})
    base = git(repo, "rev-parse", "HEAD").strip()
    head = commit_files(repo, {"sub/m.sh": SH_COMMENTED}, "docs")
    setup(repo, git, monkeypatch)
    for r in (verify_blobs(repo, base, head, "sub/m.sh"), verify_file(repo, "sub/m.sh", base)):
        assert not r.ok and "attributes outside any commit" in r.detail, r.detail


def test_committed_attributes_and_comment_only_info_file_pass(make_repo, git, commit_files) -> None:
    repo = make_repo({".gitattributes": "* text=auto\n", "sub/m.sh": SH})
    # text=auto checks out with core.eol, which is CRLF on Windows; the test writes LF files.
    git(repo, "config", "core.eol", "lf")
    base = git(repo, "rev-parse", "HEAD").strip()
    head = commit_files(repo, {"sub/m.sh": SH_COMMENTED}, "docs")
    (repo / ".git" / "info" / "attributes").write_text(
        "# nothing here\n\n", encoding="utf-8", newline=""
    )
    assert verify_blobs(repo, base, head, "sub/m.sh").ok
    assert verify_file(repo, "sub/m.sh", base).ok


def test_attribute_check_falls_back_when_git_var_is_missing(make_repo, git, monkeypatch) -> None:
    # git < 2.42 has no "git var GIT_ATTR_*": the per-user file is derived from the config and
    # XDG, and the usual system paths are read.
    import document_repo.verify as verify_mod

    repo = make_repo({"m.sh": SH})
    real = verify_mod._git_plain

    def no_var(top: Path, *args: str):
        if args[0] == "var":
            return subprocess.CompletedProcess(args, 1, b"", b"usage")
        return real(top, *args)

    monkeypatch.setattr(verify_mod, "_git_plain", no_var)
    monkeypatch.delenv("GIT_ATTR_NOSYSTEM", raising=False)
    files = verify_mod._outside_attr_files(repo)
    assert files is not None and any(f.as_posix() == "/etc/gitattributes" for f in files)
    monkeypatch.setenv("GIT_ATTR_NOSYSTEM", "1")
    (repo.parent / "attrs").write_text("* -text\n", encoding="utf-8", newline="")
    git(repo, "config", "core.attributesFile", str(repo.parent / "attrs"))
    files = verify_mod._outside_attr_files(repo)
    assert files is not None and repo.parent / "attrs" in files
    assert not any(f.as_posix() == "/etc/gitattributes" for f in files)
    why = verify_mod.attribute_source_problem(repo, "m.sh")
    assert why and "attrs sets rules" in why, why


def test_attribute_check_whole_repo(make_repo, git, monkeypatch) -> None:
    import document_repo.verify as verify_mod

    repo = make_repo({"a/.gitattributes": "# none\n", "m.sh": SH})
    assert verify_mod.attribute_source_problem(repo) is None
    assert verify_mod.attribute_source_problem(repo, "gone/dir/x.sh") is None
    (repo / "deep" / "er").mkdir(parents=True)
    (repo / "deep" / "er" / ".gitattributes").write_text(
        "* text eol=crlf\n", encoding="utf-8", newline=""
    )
    _exclude(repo, "deep/")
    why = verify_mod.attribute_source_problem(repo)
    assert why and "deep/er/.gitattributes is not tracked" in why, why
    real = verify_mod._git_plain
    monkeypatch.setattr(
        verify_mod,
        "_git_plain",
        lambda top, *a: subprocess.CompletedProcess(a, 128, b"", b"x")
        if a[0] == "ls-files"
        else real(top, *a),
    )
    assert "git failed" in (verify_mod.attribute_source_problem(repo) or "")
    monkeypatch.setattr(
        verify_mod, "_git_plain", lambda top, *a: subprocess.CompletedProcess(a, 128, b"", b"x")
    )
    assert "cannot locate" in (verify_mod.attribute_source_problem(repo, "m.sh") or "")


def test_git_blob_of_a_non_utf8_file_is_none(make_repo) -> None:
    import document_repo.verify as verify_mod

    repo = make_repo({"m.sh": b"\xff\xfe\n"})
    assert verify_mod.git_blob(repo, "HEAD", "m.sh") is None


# --- review fix 5: verify refuses migrations, the same predicate as the inventory --------------


@pytest.mark.parametrize(
    "rel", ["V1__init.sql", "db/migrations/001.sql", "sql/001_init.up.sql", "B1__base.sql"]
)
def test_verify_refuses_a_comment_in_a_migration(make_repo, commit_files, git, rel) -> None:
    # Reviewer PoC m2: a header comment on V1__init.sql passed verify.
    body = "create table t (id int);\n"
    repo = make_repo({rel: body})
    base = git(repo, "rev-parse", "HEAD").strip()
    (repo / rel).write_text("-- Creates t.\n" + body, encoding="utf-8", newline="")
    r = verify_file(repo, rel)
    assert not r.ok and "migration" in r.detail, r.detail
    head = commit_files(repo, {rel: "-- Creates t.\n" + body}, "docs")
    r = verify_blobs(repo, base, head, rel)
    assert not r.ok and "migration" in r.detail, r.detail


def test_verify_still_passes_a_plain_sql_comment(make_repo) -> None:
    r = _run(make_repo, "sql/queries.sql", "select 1;\n", "-- One.\nselect 1;\n")
    assert r.ok, r.detail


# --- 5.4: a git that times out or fails never lets a file pass (D74) ---------------------------


def _timeout(*_args, **_kwargs):
    from document_repo.gitrun import GitTimeout

    raise GitTimeout("cat-file", 1)


@pytest.mark.parametrize("helper", ["toplevel", "git_show", "_base_entry"])
def test_verify_file_never_passes_when_a_helper_times_out(make_repo, monkeypatch, helper) -> None:
    from document_repo import verify as verify_mod
    from document_repo.gitrun import GitTimeout

    repo = make_repo({"m.py": BASE_PY})
    (repo / "m.py").write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")
    assert verify_file(repo, "m.py").ok  # the control: it passes with git answering
    monkeypatch.setattr(verify_mod, helper, _timeout)
    with pytest.raises(GitTimeout):
        verify_file(repo, "m.py")


@pytest.mark.parametrize("helper", ["toplevel", "git_blob", "_base_entry"])
def test_verify_blobs_never_passes_when_a_helper_times_out(
    make_repo, commit_files, monkeypatch, helper
) -> None:
    from document_repo import verify as verify_mod
    from document_repo.gitrun import GitTimeout

    repo, base, head = _two_commits(make_repo, commit_files, "m.py", BASE_PY, "# c\n" + BASE_PY)
    assert verify_blobs(repo, base, head, "m.py").ok
    monkeypatch.setattr(verify_mod, helper, _timeout)
    with pytest.raises(GitTimeout):
        verify_blobs(repo, base, head, "m.py")


@pytest.mark.parametrize("helper", ["toplevel", "git_show", "_base_entry"])
def test_cli_verify_exits_2_and_reports_nothing_when_a_helper_times_out(
    make_repo, monkeypatch, capsys, helper
) -> None:
    from document_repo import verify as verify_mod

    repo = make_repo({"m.py": BASE_PY})
    (repo / "m.py").write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")
    monkeypatch.setattr(verify_mod, helper, _timeout)
    assert main(["verify", "--repo", str(repo), "m.py"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "timed out" in out.err


def test_cli_verify_changed_exits_2_when_listing_times_out(make_repo, hang_git, capsys) -> None:
    repo = make_repo({"m.py": BASE_PY})
    (repo / "m.py").write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")
    hang_git("diff")
    assert main(["verify", "--repo", str(repo), "--changed"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "git diff timed out" in out.err


# The real runner: each helper's own git hangs and is killed, and the helper raises rather than
# returning the None that means "absent".
@pytest.mark.parametrize(
    ("helper", "hang", "args"),
    [
        ("toplevel", "rev-parse", ()),
        ("git_show", "cat-file", ("HEAD", "m.py")),
        ("git_blob", "cat-file", ("HEAD", "m.py")),
        ("git_size", "cat-file", ("HEAD", "m.py")),
        ("_base_mode", "ls-tree", ("HEAD", "m.py")),
    ],
)
def test_helper_raises_git_timeout_instead_of_none(make_repo, hang_git, helper, hang, args) -> None:
    from document_repo import verify as verify_mod
    from document_repo.gitrun import GitTimeout

    repo = make_repo({"m.py": BASE_PY})
    seen = hang_git(hang)
    with pytest.raises(GitTimeout) as raised:
        getattr(verify_mod, helper)(repo, *args)
    assert raised.value.subcommand == hang and any(hang in argv for argv in seen)


def test_verify_file_fails_closed_when_the_runner_times_out(make_repo, hang_git) -> None:
    from document_repo.gitrun import GitTimeout

    repo = make_repo({"m.py": BASE_PY})
    (repo / "m.py").write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")
    hang_git("ls-tree")  # the mode and size read, before the base text is read
    with pytest.raises(GitTimeout):
        verify_file(repo, "m.py")


def test_base_mode_absent_is_none_but_git_failure_raises(make_repo) -> None:
    from document_repo.gitrun import GitError, GitTimeout
    from document_repo.verify import _base_mode

    repo = make_repo({"m.py": BASE_PY})
    assert _base_mode(repo, "HEAD", "m.py") == "100644"
    assert _base_mode(repo, "HEAD", "absent.py") is None
    with pytest.raises(GitError) as raised:
        _base_mode(repo, "no-such-ref", "m.py")
    assert not isinstance(raised.value, GitTimeout) and "ls-tree" in str(raised.value)


@pytest.mark.parametrize(
    "modes", [(None, None), ("100644", None), (None, "100644")], ids=["both", "head", "base"]
)
def test_judge_stored_fails_an_unknown_mode(modes) -> None:
    from document_repo.verify import _judge_stored

    lang = detect("m.py")
    assert lang is not None
    r = _judge_stored(Path("."), "m.py", BASE_PY, "# c\n" + BASE_PY, modes, "HEAD", lang)
    assert not r.ok and "file mode unknown" in r.detail, r.detail


def test_verify_blobs_fails_when_git_cannot_read_a_mode(
    make_repo, commit_files, monkeypatch
) -> None:
    # ls-tree succeeding with no entry on both sides used to read as "no mode change".
    from document_repo import verify as verify_mod

    repo, base, head = _two_commits(make_repo, commit_files, "m.py", BASE_PY, "# c\n" + BASE_PY)
    monkeypatch.setattr(verify_mod, "_base_entry", lambda *a: None)
    r = verify_blobs(repo, base, head, "m.py")
    assert not r.ok and "file mode unknown" in r.detail, r.detail


def test_attribute_file_check_fails_closed_when_ls_files_fails(make_repo, monkeypatch) -> None:
    from document_repo import verify as verify_mod

    repo = make_repo({"m.py": BASE_PY})
    (repo / "m.py").write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")
    real = verify_mod.run_git

    def broken(top, *args, **kwargs):
        if "ls-files" in args and "-v" in args:
            return subprocess.CompletedProcess(args, 128, b"", b"fatal: boom")
        return real(top, *args, **kwargs)

    monkeypatch.setattr(verify_mod, "run_git", broken)
    r = verify_file(repo, "m.py")
    assert not r.ok and "git ls-files failed" in r.detail, r.detail


def test_changed_files_still_raises_called_process_error_on_a_bad_ref(make_repo) -> None:
    repo = make_repo({"m.py": BASE_PY})
    with pytest.raises(subprocess.CalledProcessError):
        changed_files(repo, "no-such-ref")


def test_git_plain_strips_the_pathspec_environment(make_repo, monkeypatch) -> None:
    from document_repo.verify import _git_plain

    repo = make_repo({"a.py": "x\n", "b.py": "y\n"})
    monkeypatch.setenv("GIT_LITERAL_PATHSPECS", "1")
    out = _git_plain(repo, "ls-files", "-z", "--", ":(glob)*.py").stdout
    assert sorted(p for p in out.split(b"\0") if p) == [b"a.py", b"b.py"]


# --- 6.2: the attribute check runs once per batch -------------------------------------------------


def _count_attr_checks(monkeypatch) -> list[object]:
    import document_repo.verify as verify_mod

    calls: list[object] = []
    real = verify_mod.attribute_source_problem

    def counted(top: Path, rel: object = None) -> str | None:
        calls.append(rel)
        return real(top, rel)  # type: ignore[arg-type]

    monkeypatch.setattr(verify_mod, "attribute_source_problem", counted)
    return calls


def test_verify_file_without_attrs_checked_runs_its_own_check(make_repo, monkeypatch) -> None:
    repo = make_repo({"m.py": BASE_PY})
    (repo / "m.py").write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")
    (repo / ".git" / "info" / "attributes").write_text("*.md text\n", encoding="utf-8", newline="")
    calls = _count_attr_checks(monkeypatch)
    for kwargs in ({}, {"attrs_checked": frozenset({"other.py"})}, {"top": repo}):
        r = verify_file(repo, "m.py", **kwargs)
        detail = r.detail.replace(os.sep, "/")
        assert not r.ok and "info/attributes sets rules" in detail, (kwargs, r.detail)
    assert calls == ["m.py", "m.py", "m.py"]
    # A caller's batch that passed m.py is trusted for this step: no second check.
    assert verify_file(repo, "m.py", top=repo, attrs_checked=frozenset({"m.py"})).ok
    assert len(calls) == 3


def test_verify_file_with_top_does_not_ask_git_for_it(make_repo, monkeypatch) -> None:
    import document_repo.verify as verify_mod

    repo = make_repo({"m.py": BASE_PY})
    (repo / "m.py").write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")

    def refuse(repo: Path) -> Path | None:
        raise AssertionError("toplevel asked again")

    monkeypatch.setattr(verify_mod, "toplevel", refuse)
    assert verify_file(repo, "m.py", top=repo).ok


def test_verify_files_checks_attributes_once(make_repo, monkeypatch) -> None:
    from document_repo.verify import verify_files

    repo = make_repo({"a/m.py": BASE_PY, "b/n.py": BASE_PY, "a/.gitattributes": "# none\n"})
    for rel in ("a/m.py", "b/n.py"):
        (repo / rel).write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")
    calls = _count_attr_checks(monkeypatch)
    assert all(r.ok for r in verify_files(repo, ["a/m.py", "b/n.py"]))
    assert calls == [["a/m.py", "b/n.py"]]
    assert verify_files(repo, []) == []


@pytest.mark.parametrize("staged", [False, True])
def test_verify_files_fails_every_file_on_a_modified_gitattributes(make_repo, git, staged) -> None:
    from document_repo.verify import verify_files

    repo = make_repo({"a/m.py": BASE_PY, "b/n.py": BASE_PY, "a/.gitattributes": "# none\n"})
    for rel in ("a/m.py", "b/n.py"):
        (repo / rel).write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")
    (repo / "a" / ".gitattributes").write_text("* text eol=crlf\n", encoding="utf-8", newline="")
    if staged:
        git(repo, "add", "a/.gitattributes")
        (repo / "a" / ".gitattributes").write_text("# none\n", encoding="utf-8", newline="")
    results = verify_files(repo, ["a/m.py", "b/n.py", "c.bin"])
    assert [r.ok for r in results] == [False, False, False]
    assert all("a/.gitattributes differs from HEAD" in r.detail for r in results[:2])
    # A path no method judges keeps its own reason, as it would alone.
    assert "no known comment syntax" in results[2].detail


def test_verify_files_outside_a_work_tree(tmp_path) -> None:
    from document_repo.verify import verify_files

    results = verify_files(tmp_path, ["m.py"])
    assert not results[0].ok and "not inside a git work tree" in results[0].detail


def test_attribute_check_batches_in_chunks(make_repo, monkeypatch) -> None:
    # Many candidate .gitattributes paths go in several calls, each bounded, same verdicts.
    import document_repo.verify as verify_mod

    files: dict[str, str | bytes] = {f"d{i}/m.py": BASE_PY for i in range(6)}
    files.update({f"d{i}/.gitattributes": "# none\n" for i in range(6)})
    repo = make_repo(files)
    rels = [f"d{i}/m.py" for i in range(6)]
    seen: list[tuple[str, ...]] = []
    real = verify_mod._git_plain

    def spy(top: Path, *args: str):
        if "--literal-pathspecs" in args:
            seen.append(args)
        return real(top, *args)

    monkeypatch.setattr(verify_mod, "_git_plain", spy)
    monkeypatch.setattr(verify_mod, "_PATHSPEC_CHUNK", 40)
    assert verify_mod.attribute_source_problem(repo, rels) is None
    assert len(seen) > 3, seen  # more than one ls-files and the two diffs
    for args in seen:
        spec = args[args.index("--") + 1 :]
        assert spec and (len(spec) == 1 or sum(len(p) + 1 for p in spec) <= 40), args
    (repo / "d5" / ".gitattributes").write_text("* text eol=crlf\n", encoding="utf-8", newline="")
    why = verify_mod.attribute_source_problem(repo, rels)
    assert why and "d5/.gitattributes differs from HEAD" in why, why


def test_attribute_file_check_fails_closed_when_diff_fails(make_repo, monkeypatch) -> None:
    from document_repo import verify as verify_mod

    repo = make_repo({"m.py": BASE_PY, ".gitattributes": "# none\n"})
    (repo / "m.py").write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")
    real = verify_mod._git_plain

    def broken(top, *args):
        if "diff" in args and "--cached" in args and "--literal-pathspecs" in args:
            return subprocess.CompletedProcess(args, 128, b"", b"fatal: boom")
        return real(top, *args)

    monkeypatch.setattr(verify_mod, "_git_plain", broken)
    r = verify_file(repo, "m.py")
    assert not r.ok and "git diff failed for .gitattributes" in r.detail, r.detail


def test_attribute_file_check_refuses_an_unmerged_gitattributes(make_repo, git) -> None:
    # An unmerged path is listed once per stage; no stage may carry a tag other than "H".
    from document_repo import verify as verify_mod

    repo = make_repo({"m.py": BASE_PY, ".gitattributes": "# base\n"})
    git(repo, "checkout", "-q", "-b", "side")
    (repo / ".gitattributes").write_text("# side\n", encoding="utf-8", newline="")
    git(repo, "commit", "-q", "-am", "side")
    git(repo, "checkout", "-q", "main")
    (repo / ".gitattributes").write_text("# main\n", encoding="utf-8", newline="")
    git(repo, "commit", "-q", "-am", "main")
    # Merge through the fixture, which carries a committer identity: git 2.56 refuses a merge
    # with no identity before touching the index, which left nothing unmerged and the check
    # nothing to catch. The merge must stop on the conflict, and the index must hold all three
    # stages, before the check under test is asked anything.
    with pytest.raises(subprocess.CalledProcessError) as merge:
        git(repo, "merge", "-q", "side")
    assert merge.value.returncode == 1, merge.value.stderr
    stages = git(repo, "ls-files", "-u", "-z", "--", ".gitattributes").split("\0")
    assert sorted(s.split()[2] for s in stages if s) == ["1", "2", "3"], stages
    why = verify_mod.attribute_source_problem(repo, "m.py")
    assert why and ".gitattributes is unmerged" in why, why


# --- plan v15 item 6.4: one line diff per judgment, and size caps ---------------------------------


def _rels() -> dict[str, str]:
    """A file name for each language of the table."""
    from document_repo.languages import EXT, NAMES

    rels: dict[str, str] = {}
    for ext, lg in EXT.items():
        rels.setdefault(lg.name, f"f{ext}")
    for name, lg in NAMES.items():
        rels.setdefault(lg.name, name)
    return rels


def _comment(lang, text: str) -> str:
    if lang.line:
        return f"{lang.line[0]} {text}"
    start, end = lang.block[0]
    return f"{start} {text} {end}"


#: A base that is no language in particular: the comment-lines guards read lines, not code.
_GENERIC = "first\n\nx = 1 \\\n  + 2\nlast\n"
_PY_BASES = (
    BASE_PY,
    "#!/usr/bin/env python\n# -*- coding: utf-8 -*-\nx = 1\n",
    '"""Doc."""\n\n\ndef f():\n    """Inner."""\n    return 1\n',
)


def _bases() -> dict[str, list[str]]:
    from test_guard_tables import SCANNER_CASES, SYNTAX_CASES

    plain = [_GENERIC, "only\n", "a\r\nb\r\n", "\ufefffirst\nlast\n", "no newline"]
    bases: dict[str, list[str]] = {name: list(plain) for name in _rels()}
    bases["python"] = [*_PY_BASES, "\ufeffx = 1\n"]
    for (lang, _feature), (text, _ends) in SYNTAX_CASES.items():
        bases[lang].append(text)
    for lang, (_rel, text, _inside) in SCANNER_CASES.items():
        bases[lang].append(text)
    bases["dockerfile"].append("# syntax=docker/dockerfile:1\nFROM x\n")
    bases["go"].append("func ExampleX() {\n\tf()\n\t// Output: 1\n}\n")
    return bases


def _edits(base: str, lang) -> list[str]:
    """Edited versions of ``base``: inserts at every position, and each kind of change a guard
    exists for (a removed or changed line, a directive, line endings, a BOM, odd breaks)."""
    from test_guard_tables import DIRECTIVE_EXAMPLES

    lines = base.splitlines(keepends=True)
    nl = "\r\n" if "\r\n" in base else "\n"
    note = _comment(lang, "note") + nl
    out = ["".join(lines[:i] + [note] + lines[i:]) for i in range(len(lines) + 1)]
    out += ["".join(lines[:i] + [nl] + lines[i:]) for i in range(len(lines) + 1)]
    out += [d + nl + base for d in DIRECTIVE_EXAMPLES]
    out += ["".join(lines[:1] + [d + nl] + lines[1:]) for d in DIRECTIVE_EXAMPLES[::3]]
    out += [
        base,
        "".join(lines[1:]),  # a line removed
        "".join(["changed" + nl] + lines[1:]),  # a line changed
        base.replace("\r\n", "\n") if "\r\n" in base else base.replace("\n", "\r\n"),
        "﻿" + base,
        base + _comment(lang, "no final newline"),
        base.rstrip("\n") + nl + note if not base.endswith("\n") else base + note,
        note.replace(nl, "\x0c" + nl) + base,
        note.replace(nl, "\x0b") + base,
        note.replace(nl, " ") + base,
        _comment(lang, "ends \\") + nl + base,
        "\t" + note + base,
        _comment(lang, "{{ x }}") + nl + base,
        _comment(lang, "--x") + nl + base,
        note * 3 + base + note * 2,
    ]
    return out


def _cases() -> list[tuple[str, str, str]]:
    rels = _rels()
    return [
        (rels[name], base, after)
        for name, bs in _bases().items()
        for base in bs
        for after in _edits(base, detect(rels[name]))
    ]


def _old_judge(rel: str, before: str, after: str, lang):
    """``_judge`` as it was before item 6.4: every consumer builds its own line diff."""
    from document_repo import verify as verify_mod
    from document_repo.guards import common_guards, context_guard

    result = verify_mod._method_result(Path("."), rel, before, after, lang)
    if not result.ok:
        return result
    why = common_guards(rel, before, after, lang)
    if why is None and result.method == "comment-lines":
        why = context_guard(before, after, lang)
    return verify_mod.Result(rel, result.method, False, why) if why else result


def test_one_shared_line_diff_gives_every_verdict_the_old_path_gave(monkeypatch) -> None:
    """Item 6.4: the guard tables through the old path (a matcher per consumer) and the new one
    (one ``LineDiff`` per judgment) give identical results, ``ok`` and ``detail`` alike."""
    import difflib

    from document_repo import verify as verify_mod
    from document_repo.guards import LineDiff, _split_ends, common_guards

    built: list[int] = []
    real = difflib.SequenceMatcher

    class Counting(real):  # type: ignore[valid-type,misc]
        def __init__(self, *args, **kwargs) -> None:
            built.append(1)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(difflib, "SequenceMatcher", Counting)
    cases = _cases()
    verdicts: set[tuple[bool, str]] = set()
    old_builds = new_builds = 0
    for rel, before, after in cases:
        lang = detect(rel)
        assert lang is not None
        for text in (before, after):
            assert _split_ends(text)[0] == text.splitlines(), repr(text)
        # Every language, JS/TS included, through the guards every method shares.
        shared = common_guards(rel, before, after, lang, LineDiff.of(before, after))
        assert shared == common_guards(rel, before, after, lang), (rel, before, after)
        if lang.verify_method == "ts-printer":
            continue  # its proof needs node; the shared guards are compared above
        built.clear()
        old = _old_judge(rel, before, after, lang)
        old_builds += len(built)
        built.clear()
        new = verify_mod._judge(Path("."), rel, before, after, lang)
        assert len(built) <= 1, (rel, before, after, len(built))
        new_builds += len(built)
        assert new == old, (rel, before, after)
        verdicts.add((new.ok, new.detail.split(":")[0]))
    # Not vacuous: many cases, passes and many kinds of failure, and the old path built more.
    assert len(cases) > 1500, len(cases)
    assert sum(ok for ok, _ in verdicts) == 1 and len(verdicts) > 20, verdicts
    assert old_builds > 2 * new_builds > 0, (old_builds, new_builds)


def test_a_judgment_builds_its_line_diff_once(monkeypatch) -> None:
    import difflib

    from document_repo import verify as verify_mod

    built: list[int] = []
    real = difflib.SequenceMatcher

    class Counting(real):  # type: ignore[valid-type,misc]
        def __init__(self, *args, **kwargs) -> None:
            built.append(1)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(difflib, "SequenceMatcher", Counting)
    for rel, before in (("a.sh", "echo 1\necho 2\n"), ("m.py", BASE_PY)):
        lang = detect(rel)
        built.clear()
        assert verify_mod._judge(Path("."), rel, before, "# c\n" + before, lang).ok
        assert len(built) == 1, rel


def _big(lines: int) -> str:
    return "".join(f"echo {i}\n" for i in range(lines))


def _no_difflib(monkeypatch) -> None:
    import difflib

    def boom(*args, **kwargs):
        raise AssertionError("difflib ran on a file over a cap")

    monkeypatch.setattr(difflib, "SequenceMatcher", boom)


def test_the_line_cap_is_checked_before_difflib(monkeypatch) -> None:
    from document_repo import verify as verify_mod

    lang = detect("a.sh")
    before, after = _big(5), "# c\n" + _big(5)
    monkeypatch.setattr(verify_mod, "MAX_DIFF_LINES", 11)  # exactly the two sides: judged
    assert verify_mod._judge(Path("."), "a.sh", before, after, lang).ok
    monkeypatch.setattr(verify_mod, "MAX_DIFF_LINES", 10)  # one over
    _no_difflib(monkeypatch)
    r = verify_mod._judge(Path("."), "a.sh", before, after, lang)
    assert not r.ok and r.detail.startswith("too large to verify: 11 lines"), r.detail


def test_the_pair_cap_is_checked_before_difflib(monkeypatch) -> None:
    from document_repo import verify as verify_mod

    lang = detect("a.sh")
    before, after = "x\n" * 4, "# c\n" + "x\n" * 4  # 16 pairs of equal lines
    monkeypatch.setattr(verify_mod, "MAX_DIFF_PAIRS", 16)
    assert verify_mod._judge(Path("."), "a.sh", before, after, lang).ok
    monkeypatch.setattr(verify_mod, "MAX_DIFF_PAIRS", 15)
    _no_difflib(monkeypatch)
    r = verify_mod._judge(Path("."), "a.sh", before, after, lang)
    assert not r.ok and r.detail.startswith("too large to verify: 16 pairs"), r.detail


def test_the_pairs_are_counted_only_when_the_product_could_exceed_the_cap(monkeypatch) -> None:
    from document_repo import verify as verify_mod

    def no_count(*args, **kwargs):
        raise AssertionError("counted the pairs of a small file")

    monkeypatch.setattr(verify_mod, "matching_pairs", no_count)
    monkeypatch.setattr(verify_mod, "MAX_DIFF_PAIRS", 20)  # 4 x 5 lines = 20: cannot exceed
    assert verify_mod._judge(Path("."), "a.sh", "x\n" * 4, "# c\n" + "x\n" * 4, detect("a.sh")).ok


@pytest.mark.parametrize("side", ["base", "edited"])
def test_a_text_longer_than_the_cap_fails_whatever_its_reported_size(monkeypatch, side) -> None:
    """A checkout filter can make the base longer than its stored size: the text is held to the
    cap too."""
    from document_repo import verify as verify_mod

    before, after = "echo 1\necho 2\n", "# c\necho 1\necho 2\n"  # 14 and 18 characters
    cap = len(before) - 1 if side == "base" else len(after) - 1
    monkeypatch.setattr(verify_mod, "MAX_BYTES", cap)
    _no_difflib(monkeypatch)
    r = verify_mod._judge(Path("."), "a.sh", before, after, detect("a.sh"))
    assert not r.ok and r.detail.startswith(f"too large to verify: the {side}"), r.detail


def _cap(monkeypatch, size: int) -> None:
    from document_repo import verify as verify_mod

    monkeypatch.setattr(verify_mod, "MAX_BYTES", size)
    monkeypatch.setattr(verify_mod, "MAX_PYTHON_BYTES", size)


def _never(name: str):
    def boom(*args, **kwargs):
        raise AssertionError(f"{name} read the content of a file over the cap")

    return boom


def test_verify_file_refuses_an_over_cap_work_tree_file_before_reading_it(
    make_repo, monkeypatch
) -> None:
    from document_repo import verify as verify_mod

    repo = make_repo({"a.sh": "echo 1\n"})
    (repo / "a.sh").write_text("# c\necho 1\n", encoding="utf-8", newline="")  # 11 bytes
    _cap(monkeypatch, 11)
    assert verify_file(repo, "a.sh").ok  # at the cap: judged
    _cap(monkeypatch, 10)
    real = open

    def guarded(path, *args, **kwargs):
        assert Path(path).name != "a.sh", "read the content of a file over the cap"
        return real(path, *args, **kwargs)

    monkeypatch.setattr(verify_mod, "open", guarded, raising=False)
    r = verify_file(repo, "a.sh")
    assert not r.ok and r.detail.startswith("too large to verify: the working-tree file is 11"), r


def test_verify_file_refuses_a_work_tree_file_that_grows_past_the_cap(
    make_repo, monkeypatch
) -> None:
    """``lstat`` saw a small file; the read stops one byte past the cap anyway."""
    import os as os_mod

    from document_repo import verify as verify_mod

    repo = make_repo({"a.sh": "echo 1\n"})
    (repo / "a.sh").write_text("# c\necho 1\n", encoding="utf-8", newline="")
    _cap(monkeypatch, 10)
    real = os_mod.lstat

    class Small:
        def __init__(self, st) -> None:
            self.st_mode, self.st_size = st.st_mode, 1

    monkeypatch.setattr(verify_mod.os, "lstat", lambda p: Small(real(p)))
    r = verify_file(repo, "a.sh")
    assert not r.ok and r.detail.startswith("too large to verify: the working-tree file is 11"), r


def test_verify_file_refuses_an_over_cap_base_before_reading_it(make_repo, monkeypatch) -> None:
    from document_repo import verify as verify_mod

    repo = make_repo({"m.py": BASE_PY})
    (repo / "m.py").write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")
    _cap(monkeypatch, len(BASE_PY) + 4)
    assert verify_file(repo, "m.py").ok
    _cap(monkeypatch, len(BASE_PY) - 1)
    monkeypatch.setattr(verify_mod, "git_show", _never("git_show"))
    r = verify_file(repo, "m.py")
    assert not r.ok and r.detail.startswith("too large to verify: the file in HEAD"), r.detail


def test_python_has_the_lower_cap(make_repo, monkeypatch) -> None:
    from document_repo import verify as verify_mod

    repo = make_repo({"m.py": BASE_PY, "a.sh": "echo 1\n"})
    (repo / "m.py").write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")
    (repo / "a.sh").write_text("# c\necho 1\n", encoding="utf-8", newline="")
    monkeypatch.setattr(verify_mod, "MAX_BYTES", 1000)
    monkeypatch.setattr(verify_mod, "MAX_PYTHON_BYTES", 5)
    assert verify_file(repo, "a.sh").ok
    assert "too large to verify" in verify_file(repo, "m.py").detail
    monkeypatch.setattr(verify_mod, "MAX_BYTES", 5)
    monkeypatch.setattr(verify_mod, "MAX_PYTHON_BYTES", 1000)
    assert verify_file(repo, "m.py").ok
    assert "too large to verify" in verify_file(repo, "a.sh").detail


def test_verify_file_reports_a_missing_base_before_its_size(make_repo, monkeypatch) -> None:
    repo = make_repo({"m.py": BASE_PY})
    (repo / "new.py").write_text("# c\n" * 100, encoding="utf-8", newline="")
    _cap(monkeypatch, 5)
    r = verify_file(repo, "new.py")
    assert not r.ok and r.detail == "file is not in HEAD (or is not UTF-8)", r.detail


def test_verify_file_holds_a_failed_size_read_until_the_mode_check(make_repo, monkeypatch) -> None:
    """``ls-tree`` now runs before the base is read. When it fails, the base read still decides
    first, and the failure is raised where the mode check raised it before."""
    from document_repo import verify as verify_mod
    from document_repo.gitrun import GitError

    repo = make_repo({"m.py": BASE_PY})
    (repo / "m.py").write_text("# c\n" + BASE_PY, encoding="utf-8", newline="")

    def broken(*args, **kwargs):
        raise GitError("git ls-tree failed: boom", "ls-tree")

    monkeypatch.setattr(verify_mod, "_base_entry", broken)
    with pytest.raises(GitError, match="boom"):
        verify_file(repo, "m.py")
    monkeypatch.setattr(verify_mod, "git_show", lambda *a: None)
    assert verify_file(repo, "m.py").detail == "file is not in HEAD (or is not UTF-8)"


@pytest.mark.parametrize("side", ["base", "head"])
def test_verify_blobs_refuses_an_over_cap_side_before_reading_it(
    make_repo, commit_files, monkeypatch, side
) -> None:
    from document_repo import verify as verify_mod

    before = "echo 1\n" * 4
    after = "# c\n" + before
    repo, base, head = _two_commits(make_repo, commit_files, "a.sh", before, after)
    _cap(monkeypatch, len(after))
    assert verify_blobs(repo, base, head, "a.sh").ok
    _cap(monkeypatch, len(before) - (side == "base"))  # the base fits only for "head"
    read: list[str] = []
    real = verify_mod.git_blob

    def git_blob(top, ref, rel):
        read.append(ref)
        return real(top, ref, rel)

    monkeypatch.setattr(verify_mod, "git_blob", git_blob)
    r = verify_blobs(repo, base, head, "a.sh")
    where = base if side == "base" else head
    assert not r.ok and r.detail.startswith(f"too large to verify: the file in {where}"), r.detail
    assert read == ([] if side == "base" else [base]), read


def test_verify_blob_batch_refuses_over_cap_blobs_without_reading_them(
    make_repo, commit_files, git, monkeypatch
) -> None:
    from document_repo import commit as commit_mod
    from document_repo import verify as verify_mod

    small, large = "echo 1\n", "echo 1\n" * 4
    repo = make_repo({"s.sh": small, "big_base.sh": large, "big_head.sh": small})
    base = git(repo, "rev-parse", "HEAD").strip()
    edits = {
        "s.sh": "# c\n" + small,
        "big_base.sh": "# c\n" + large,
        "big_head.sh": "# c\n" + large,
    }
    tip = commit_files(repo, edits, "docs")
    rels = sorted(edits)
    checked = frozenset(rels)
    _cap(monkeypatch, len(large) - 1)
    asked: list[str] = []
    real = verify_mod.read_blobs

    def read_blobs(top, oids):
        oids = list(oids)
        asked.extend(oids)
        return real(top, oids)

    monkeypatch.setattr(verify_mod, "read_blobs", read_blobs)
    one_by_one = {rel: commit_mod.committed_proof(repo, base, tip, rel, checked) for rel in rels}
    asked.clear()
    batched = commit_mod._committed_proofs(repo, base, tip, rels, checked)
    assert batched == one_by_one
    assert batched["s.sh"]["ok"]
    assert batched["big_base.sh"]["detail"].startswith(f"too large to verify: the file in {base}")
    assert batched["big_head.sh"]["detail"].startswith(f"too large to verify: the file in {tip}")
    large_head = git(repo, "rev-parse", f"{tip}:big_base.sh").strip()
    small_base = git(repo, "rev-parse", f"{base}:big_head.sh").strip()
    assert large_head not in asked and small_base in asked, asked  # base read, then head refused


def test_verify_blob_batch_splits_its_reads_by_the_read_budget(
    make_repo, commit_files, git, monkeypatch
) -> None:
    from document_repo import commit as commit_mod
    from document_repo import gitrun
    from document_repo import verify as verify_mod

    files = {f"f{i}.sh": f"echo {i}\n" for i in range(5)}
    repo = make_repo(files)
    base = git(repo, "rev-parse", "HEAD").strip()
    tip = commit_files(repo, {k: "# c\n" + v for k, v in files.items()}, "docs")
    rels = sorted(files)
    checked = frozenset(rels)
    whole = commit_mod._committed_proofs(repo, base, tip, rels, checked)
    seen: list[list[str]] = []
    real = gitrun._popen

    def popen(argv, **kwargs):
        seen.append(argv)
        return real(argv, **kwargs)

    monkeypatch.setattr(gitrun, "_popen", popen)
    monkeypatch.setattr(verify_mod, "_READ_BUDGET", 2 * len("# c\necho 0\n") + len("echo 0\n"))
    assert commit_mod._committed_proofs(repo, base, tip, rels, checked) == whole
    assert all(r["ok"] for r in whole.values())
    assert sum("--batch" in a for a in seen) == 5, seen  # one file (two blobs) per read


def test_verify_blob_ids_refuses_an_over_cap_blob_before_reading_it(
    make_repo, git, commit_files, monkeypatch
) -> None:
    from document_repo import manifest as manifest_mod
    from document_repo.verify import verify_blob_ids

    repo = make_repo({"a.sh": "echo 1\n"})
    old = git(repo, "rev-parse", "HEAD:a.sh").strip()
    commit_files(repo, {"a.sh": "# c\necho 1\n"}, "docs")
    new = git(repo, "rev-parse", "HEAD:a.sh").strip()
    _cap(monkeypatch, 11)
    assert verify_blob_ids(repo, "a.sh", ("100644", old), ("100644", new)).ok
    _cap(monkeypatch, 10)
    read: list[str] = []
    real = manifest_mod.blob_text

    def blob_text(top, oid, path=None):
        read.append(oid)
        return real(top, oid, path)

    monkeypatch.setattr(manifest_mod, "blob_text", blob_text)
    r = verify_blob_ids(repo, "a.sh", ("100644", old), ("100644", new))
    assert not r.ok and r.detail.startswith(f"too large to verify: the current blob {new}"), r
    assert read == [old], read
    _cap(monkeypatch, 6)
    read.clear()
    r = verify_blob_ids(repo, "a.sh", ("100644", old), ("100644", new))
    assert r.detail.startswith(f"too large to verify: the recorded blob {old}") and not read


def test_blob_sizes_maps_each_answer_and_fails_soft(make_repo, git, monkeypatch) -> None:
    from document_repo import verify as verify_mod

    repo = make_repo({"m.py": BASE_PY})
    blob = git(repo, "rev-parse", "HEAD:m.py").strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").strip()
    assert verify_mod.blob_sizes(repo, []) == []
    sizes = verify_mod.blob_sizes(repo, [blob, tree, "0" * 39 + "1", blob])
    assert sizes == [len(BASE_PY), None, None, len(BASE_PY)]
    for code, out in ((128, f"{blob} blob 5\n"), (0, ""), (0, f"{blob} blob x\n")):
        canned = subprocess.CompletedProcess([], code, out.encode(), b"")
        monkeypatch.setattr(verify_mod, "run_git", lambda *a, _c=canned, **k: _c)
        assert verify_mod.blob_sizes(repo, [blob]) == [None], (code, out)


def test_base_entry_reads_mode_and_size(make_repo) -> None:
    from document_repo.verify import BaseEntry, _base_entry

    repo = make_repo({"m.py": BASE_PY, "d/x.py": BASE_PY})
    assert _base_entry(repo, "HEAD", "m.py") == BaseEntry("100644", len(BASE_PY))
    assert _base_entry(repo, "HEAD", "d") == BaseEntry("040000", None)
    assert _base_entry(repo, "HEAD", "absent.py") is None


def test_limits_imports_neither_verify_nor_traps() -> None:
    import ast as ast_mod

    import document_repo.limits as limits_mod

    tree = ast_mod.parse(Path(limits_mod.__file__).read_text(encoding="utf-8"))
    imported = {
        node.module or ""
        for node in ast_mod.walk(tree)
        if isinstance(node, ast_mod.ImportFrom) and node.level
    } | {
        alias.name
        for node in ast_mod.walk(tree)
        if isinstance(node, ast_mod.Import)
        for alias in node.names
    }
    assert not imported & {"verify", "traps", "document_repo.verify", "document_repo.traps"}
    assert not any(isinstance(n, ast_mod.ImportFrom) and n.level for n in ast_mod.walk(tree))
