"""Mutation check for the guard tables: does each table entry have a test that needs it?

Line and branch coverage cannot see these tables: a regex list is data, so coverage stays the
same whatever it holds. This script removes or weakens one entry at a time (a "mutant") and runs
the guard tests against it. A mutant that no test kills is an entry whose loss would ship with a
green suite, and each such entry blocks a false pass, the verifier's worst failure.

It needs nothing beyond the dev dependencies: each mutant is applied at run time by this same
file loaded as a pytest plugin (``-p guard_mutants``), which patches the module global the guard
code reads at call time. The source files are never edited.

Usage, from the tool directory::

    .venv/bin/python scripts/guard_mutants.py            # every mutant, 8 at a time
    .venv/bin/python scripts/guard_mutants.py --list     # names only
    .venv/bin/python scripts/guard_mutants.py -k html    # names containing "html"

Exit 0 when every mutant is killed and the unmutated control run passes, 1 otherwise. It is not
part of the default ``pytest`` run (it is not under ``tests/`` and not named ``test_*``).
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import re
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ENV = "DOCUMENT_REPO_MUTANT"
TOOL_DIR = Path(__file__).resolve().parents[1]
#: The tests that own the guard tables. ``test_verify`` drives the guards end to end.
TESTS = [
    "tests/test_guard_tables.py",
    "tests/test_guards.py",
    "tests/test_verify.py",
    "tests/test_inventory.py",
]
_NEVER = re.compile(r"(?!x)x")

#: Mutants that cannot change any answer, with the reason. They are run and reported, but a
#: survivor here is not a gap. Keep this list short and argued; re-check it when the code moves.
EQUIVALENT = {
    # At a "$" the scanner tries _CS_RAW; without "[$]*" it steps past each "$" and the
    # '"""' that follows matches the same rule with the same closing delimiter.
    "cs-raw-no-dollar": "the following quote run is matched by the same rule",
    **{
        f"lock-file-drop {name}": "skip_reason also skips any name ending in .lock"
        for name in (
            "Cargo.lock",
            "Gemfile.lock",
            "Pipfile.lock",
            "composer.lock",
            "poetry.lock",
            "uv.lock",
            "yarn.lock",
        )
    },
}


def _without(regex: re.Pattern[str], old: str, new: str) -> Callable[[], re.Pattern[str]]:
    def make() -> re.Pattern[str]:
        assert old in regex.pattern, (old, regex.pattern)
        return re.compile(regex.pattern.replace(old, new, 1), regex.flags)

    return make


def mutants() -> dict[str, Callable[[], None]]:
    """Every mutant by name. Each callable patches the modules in place."""
    from document_repo import commit, guards, inventory

    out: dict[str, Callable[[], None]] = {}

    def setter(module: object, name: str, value: Callable[[], object]) -> Callable[[], None]:
        return lambda: setattr(module, name, value())

    # 1. Directive patterns: drop each one, and drop each language from a multi-language scope.
    scopes = guards.DIRECTIVE_SCOPES

    def set_scopes(new: tuple[tuple[re.Pattern[str], frozenset[str] | None], ...]) -> None:
        guards.DIRECTIVE_SCOPES = new
        guards.DIRECTIVE_PATTERNS = tuple(p for p, _ in new)

    for k, (pattern, langs) in enumerate(scopes):
        rest = scopes[:k] + scopes[k + 1 :]
        out[f"directive-drop[{k}] {pattern.pattern}"] = lambda rest=rest: set_scopes(rest)
        if langs is not None and len(langs) > 1:
            for lang in sorted(langs):
                narrowed = (*scopes[:k], (pattern, langs - {lang}), *scopes[k + 1 :])
                out[f"directive-scope[{k}]-{lang} {pattern.pattern}"] = (
                    lambda narrowed=narrowed: set_scopes(narrowed)
                )

    # 2. HTML raw-text elements.
    for tag in sorted(guards._HTML_RAW):
        out[f"html-raw-drop {tag}"] = setter(
            guards, "_HTML_RAW", lambda t=tag: guards._HTML_RAW - {t}
        )

    # 3. Raw-string syntaxes.
    for prefix in ("u8|", "u|", "U|", "|L"):
        out[f"cpp-raw-prefix-drop {prefix.strip('|')}"] = setter(
            guards, "_CPP_RAW", _without(guards._CPP_RAW, prefix, "")
        )
    out["cpp-raw-never"] = setter(guards, "_CPP_RAW", lambda: _NEVER)
    out["rust-raw-no-b"] = setter(guards, "_RUST_RAW", _without(guards._RUST_RAW, "[bc]", "c"))
    out["rust-raw-no-c"] = setter(guards, "_RUST_RAW", _without(guards._RUST_RAW, "[bc]", "b"))
    out["rust-raw-no-hashes"] = setter(guards, "_RUST_RAW", _without(guards._RUST_RAW, "#*", ""))
    out["cs-raw-no-dollar"] = setter(guards, "_CS_RAW", _without(guards._CS_RAW, "[$]*", ""))
    out["cs-raw-four-quotes"] = setter(guards, "_CS_RAW", _without(guards._CS_RAW, "{3,}", "{4,}"))

    # 4. Make define prefixes.
    for word in ("override|", "export|", "private|", "|unexport"):
        out[f"make-define-prefix-drop {word.strip('|')}"] = setter(
            guards, "_MAKE_DEFINE", _without(guards._MAKE_DEFINE, word, "")
        )

    # 5. Protected headers and single-regex guards.
    for name in (
        "CODING_COOKIE",
        "EMACS_COOKIE",
        "_DOCKER_DIRECTIVE",
        "_GO_OUTPUT",
        "TEMPLATE_PATTERN",
        "_TEMPLATE_BASE",
    ):
        out[f"regex-never {name}"] = setter(guards, name, lambda: _NEVER)
    for alt in (r"\{\{|", r"\{%|", r"|\{#"):
        out[f"template-alt-drop {alt.strip('|')}"] = setter(
            guards, "TEMPLATE_PATTERN", _without(guards.TEMPLATE_PATTERN, alt, "")
        )

    # 6. Scanners: a scanner that finds nothing (removing one is stricter: no scanner = unsafe).
    for lang in sorted(guards._SCANNERS):
        out[f"scanner-blind {lang}"] = lambda lang=lang: guards._SCANNERS.__setitem__(
            lang, lambda lines: set()
        )

    # 7. C-like syntax features: switch each one a language has off.
    for lang, syn in sorted(guards._SYNTAX.items()):
        for field in dataclasses.fields(syn):
            if getattr(syn, field.name) is True:
                weaker = dataclasses.replace(syn, **{field.name: False})
                out[f"syntax-off {lang}.{field.name}"] = (
                    lambda lang=lang, weaker=weaker: guards._SYNTAX.__setitem__(lang, weaker)
                )

    # 8. Migration and skip predicates (inventory).
    for name in sorted(inventory.MIGRATION_DIRS):
        out[f"migration-dir-drop {name}"] = setter(
            inventory, "MIGRATION_DIRS", lambda n=name: inventory.MIGRATION_DIRS - {n}
        )
    for part in ("V", "U", "B"):
        out[f"flyway-prefix-drop {part}"] = setter(
            inventory,
            "_FLYWAY_NAME",
            _without(inventory._FLYWAY_NAME, "[VUB]", "[VUB]".replace(part, "")),
        )
    out["flyway-repeatable-drop R"] = setter(
        inventory, "_FLYWAY_NAME", _without(inventory._FLYWAY_NAME, "|R)", ")")
    )
    for word in ("up|", "|down"):
        out[f"updown-drop {word.strip('|')}"] = setter(
            inventory, "_UP_DOWN_NAME", _without(inventory._UP_DOWN_NAME, word, "")
        )
    for reason in sorted(inventory.SKIP_REASONS):
        out[f"skip-reason-drop {reason}"] = setter(
            inventory, "SKIP_REASONS", lambda r=reason: inventory.SKIP_REASONS - {r}
        )
    for name in sorted(inventory.SKIP_DIRS):

        def drop_dir(name: str = name) -> None:
            smaller = inventory.SKIP_DIRS - {name}
            inventory.SKIP_DIRS = smaller
            commit.SKIP_DIRS = smaller

        out[f"skip-dir-drop {name}"] = drop_dir
    for name in sorted(inventory.LOCK_FILES):
        out[f"lock-file-drop {name}"] = setter(
            inventory, "LOCK_FILES", lambda n=name: inventory.LOCK_FILES - {n}
        )
    for suffix in inventory.MINIFIED_SUFFIXES:
        out[f"minified-drop {suffix}"] = setter(
            inventory,
            "MINIFIED_SUFFIXES",
            lambda s=suffix: tuple(x for x in inventory.MINIFIED_SUFFIXES if x != s),
        )
    for marker in inventory.GENERATED_MARKERS:
        out[f"generated-marker-drop {marker}"] = setter(
            inventory,
            "GENERATED_MARKERS",
            lambda m=marker: tuple(x for x in inventory.GENERATED_MARKERS if x != m),
        )
    return out


# --- pytest plugin side ---------------------------------------------------------------------------


def pytest_configure(config: object) -> None:
    name = os.environ.get(ENV)
    if not name:
        return
    table = mutants()
    if name not in table:
        raise SystemExit(f"unknown mutant {name!r}")
    table[name]()


# --- runner side ---------------------------------------------------------------------------------


def _run(name: str | None) -> tuple[str | None, bool, str]:
    env = {**os.environ, "PYTHONPATH": f"{TOOL_DIR / 'src'}{os.pathsep}{TOOL_DIR / 'scripts'}"}
    env.pop(ENV, None)
    if name is not None:
        env[ENV] = name
    cmd = [sys.executable, "-m", "pytest", "-p", "guard_mutants", "-x", "-q", "--no-cov"]
    cmd += ["-p", "no:cacheprovider", "-p", "no:xdist"]
    cmd += [t for t in TESTS if (TOOL_DIR / t).exists()]
    proc = subprocess.run(cmd, cwd=TOOL_DIR, env=env, capture_output=True, text=True)
    tail = (proc.stdout.strip().splitlines() or [""])[-1]
    return name, proc.returncode == 0, tail


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-k", default="", help="only mutants whose name contains this")
    parser.add_argument("-j", type=int, default=8, help="mutants run at once (default 8)")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    sys.path[:0] = [str(TOOL_DIR / "src")]
    names = [n for n in mutants() if args.k in n]
    if args.list:
        print("\n".join(names))
        return 0
    _, ok, tail = _run(None)
    print(f"control (no mutant): {'pass' if ok else 'FAIL'}  {tail}")
    if not ok:
        return 1
    with ThreadPoolExecutor(max_workers=args.j) as pool:
        results = list(pool.map(_run, names))
    survived = [name for name, ok, _ in results if ok]
    survivors = [name for name in survived if name not in EQUIVALENT]
    for name in survived:
        note = f"  (equivalent: {EQUIVALENT[name]})" if name in EQUIVALENT else ""
        print(f"SURVIVED  {name}{note}")
    for name in [name for name, ok, _ in results if not ok and name in EQUIVALENT]:
        print(f"KILLED but listed as equivalent, re-check: {name}")
    print(
        f"{len(results) - len(survived)} of {len(results)} mutants killed, {len(survived)} "
        f"survived ({len(survived) - len(survivors)} equivalent, {len(survivors)} real)"
    )
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main())
