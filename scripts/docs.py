"""Build and check the documentation site (ADR 0024).

Usage::

    python scripts/docs.py stage   # write the source tree under build/docs/src
    python scripts/docs.py build   # stage, then build the HTML with Sphinx
    python scripts/docs.py check   # build, then check the HTML against the site rules
    python scripts/docs.py serve   # build, then serve it on http://127.0.0.1:8000/
    python scripts/docs.py publish # check, then assemble the site under build/docs/site

Building needs the ``docs`` dependency group, which needs Python 3.13 or newer.
Staging and the checks need only the ``test`` group.

Every step runs and reports, whatever an earlier one found, and a failure in
one file or one step is reported, not raised, so one run lists every
problem: staging's, then Sphinx's, then the HTML rules'. The exit status is 1
exactly when a problem is found. ``--out`` may not be the repository or hold
it, and inside the repository must sit under ``build/``.

**Stage** writes a throwaway source tree:

- the pages under ``docs/site/``, written for the site;
- the repository documents in ``mirror_table``, word for word. Only link
  targets change: a link to a mirrored file points at its page, and a link to
  any other file of the repository points at it on GitHub at the built
  commit. markdown-it-py parses the source and the staged copy: every token
  but a link's target must be equal, and each staged target must be the one
  the source's target leads to, or the file is left out. A link to a path
  that does not exist is a problem;
- the API reference, one page per group of ``API_GROUPS``, which must name
  each name of ``neolith.__all__`` but ``__version__`` exactly once, and one
  for the modules of ``SERVER_MODULES``, whose source is read and never
  imported;
- the index of requirement IDs, read with ``scripts/spec_trace.py``, whose
  problems are reported too.

A staged page that holds an email address is a problem, and is left out.

**Build** runs Sphinx with ``-W -n --keep-going`` and reports each warning,
then copies each file of ``mirror_files``, the reference document and the
case files of ``spec/conformance/``, to the same path in the HTML, byte for
byte.
The extension ``docs/site/_ext/neolith_docs.py`` anchors requirements, links
and checks citations, refuses raw HTML in pages the site writes, and records
each ``{planned}`` block in ``planned.json``.

**Check** reads every built file as a reader gets it (``_Page.view``): the
whole page's text with character references decoded, joined across inline
elements such as highlighted code, the attributes a reader sees (``title``,
``alt``, ``aria-label``), and the decoded link targets, as well as the raw
file. On every page it refuses: no footer in the ``<footer>``, no
``noindex`` or no banner in the announcement on a development build, an
email address, something shaped like a secret (known token forms in any text
file; a high-entropy run on pages the site writes), a URL to another origin
in any attribute that loads (every attribute but a link's ``href``) or in
CSS, a link or anchor that leads nowhere, and a ``<main>`` without a heading
or text (the search page is exempt). On pages the site writes or generates,
it also refuses ``neolith._``, the word "official", the names and GitHub
handles of the people the repository records, words about how the code is
written, a command that installs the package or a requirement on it while
``__version__`` is a ``.dev`` one, a citation of an unknown or withdrawn
requirement, record or document, and words about planned behaviour outside
a ``{planned}`` block, which exempts its text from that rule only. The word
rules state forms, read case-insensitively, and are a backstop for review,
not a proof.

**Publish** is what Workers Builds runs for the ``neolith-docs`` Worker, whose
configuration is ``wrangler.json``: it checks a development build, whatever
``__version__`` says, since ``main`` carries a release's version (so a page
of ``main`` may show the command that installs that release), and
assembles the directory the Worker serves at ``BASE_PATH``. The HTML goes
under ``dev/``. Each release series ``X.Y`` goes under ``X.Y/``, built from
the sdist on PyPI of its newest final release (``releases_from`` says which),
whose sha256 must match PyPI's, with that release's own ``scripts/docs.py``
and ``docs`` group, as a release build. The newest is ``latest``. The files of
``root_files`` go at the top: ``_redirects`` (the URL contract of
``REDIRECTS``), ``versions.json``, ``llms.txt``, ``sitemap.xml`` and
``404.html``. It then checks them: each file is there, each redirect line is
valid, each URL of ``old_urls`` and each rule's source leads to a page, each
link of ``llms.txt``, ``versions.json`` and ``404.html`` leads to a page,
``sitemap.xml`` lists the pages of the newest release that search engines are
to index (``indexed_pages``) and no other, and ``404.html`` and ``llms.txt``
meet the rules of pages the site writes.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import functools
import hashlib
import importlib.metadata
import inspect
import io
import json
import math
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import textwrap
import tomllib
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Final

from markdown_it import MarkdownIt
from markdown_it.common.utils import unescapeAll
from markdown_it.token import Token

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "docs" / "site"
OUT = ROOT / "build" / "docs"
CACHE = ROOT / "build" / "docs-cache"

#: The API reference: one page per group, with its title, a line of
#: introduction and its names in order. Every public name is in one group.
API_GROUPS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "contracts": (
        "Contracts",
        "Declaring a contract and its actions, and implementing it (spec 01).",
        ("contract", "action", "implements", "Contract", "Action"),
    ),
    "apps": (
        "Apps and hosts",
        "Declaring an app, connecting to a contract (spec 05), and opening a "
        "command scope (spec 02).",
        ("NeolithAppConfig", "Provided", "connect", "Connector", "command_scope"),
    ),
    "call-context": (
        "Call context",
        "What an action knows about the call it serves (ADR 0017).",
        ("CallContext", "Principal"),
    ),
    "forms": (
        "Portable forms",
        "Types whose wire form differs from Pydantic's default (ADR 0020).",
        ("Binary", "Decimal128", "Duration"),
    ),
    "errors": (
        "Errors",
        "The exceptions neolith raises, the one a backend raises to refuse a "
        "credential (ADR 0027), and the warning a connector issues for a call "
        "that blocks an event loop (ADR 0040).",
        (
            "BlockingCallWarning",
            "ContractError",
            "ContractDefinitionError",
            "CredentialRefused",
            "DeclarationError",
            "UsageError",
        ),
    ),
}

#: The modules a WSGI or ASGI server imports (ADR 0041 Decision 2). Importing
#: one builds a host, so the reference describes each from its source: its
#: docstring, and the ``#:`` comment of its one name.
SERVER_MODULES = ("wsgi", "asgi")
_SERVED = "application"

#: Inventories for intersphinx: the docs each one belongs to, and its file.
INVENTORIES = {
    "python": ("https://docs.python.org/3/", "objects.inv"),
    "django": ("https://docs.djangoproject.com/en/5.2/", "_objects/"),
    "pydantic": ("https://docs.pydantic.dev/2.12/", "objects.inv"),
}

#: The footer every page carries.
FOOTER = "Neolith is not affiliated with or endorsed by the Django Software Foundation."
#: The banner every page of a development build carries.
BANNER = "Development version. Not released."
#: Where the Worker serves the site (``assets.base_path`` in ``wrangler.json``),
#: and the site's public address.
BASE_PATH = "/neolith"
SITE_URL = "https://docs.stack314.com/neolith/"
#: Where the development version is published, under ``BASE_PATH``.
DEV = "dev"
#: Set to "1", it makes a build a development build whatever the version is.
DEVELOPMENT_VARIABLE = "NEOLITH_DOCS_DEVELOPMENT"
#: The URL contract's redirects, in order: source, destination, status. A
#: rule fires whether or not a file matches, the first match wins, and static
#: rules come before splats. ``/neolith/`` and ``latest`` lead to the newest
#: release series, ``{latest}``, with a 302, since they move at each release.
#: The pages of the site this one replaces move with a 301 to ``latest``;
#: record 0011's old name among them. Each static source ending in a slash has
#: its twin without the slash just before it, with the same destination and
#: code: the old site answers both forms, and no file answers these paths, so
#: the Worker adds no slash first.
REDIRECTS: tuple[tuple[str, str, int], ...] = (
    ("/neolith", "/neolith/{latest}/", 302),
    ("/neolith/", "/neolith/{latest}/", 302),
    ("/neolith/latest", "/neolith/{latest}/", 302),
    ("/neolith/latest/", "/neolith/{latest}/", 302),
    (
        "/neolith/decisions/0011-django-ninja-for-contract-endpoints",
        "/neolith/latest/adr/0011-the-host-serves-contract-endpoints-itself/",
        301,
    ),
    (
        "/neolith/decisions/0011-django-ninja-for-contract-endpoints/",
        "/neolith/latest/adr/0011-the-host-serves-contract-endpoints-itself/",
        301,
    ),
    ("/neolith/decisions", "/neolith/latest/adr/", 301),
    ("/neolith/decisions/", "/neolith/latest/adr/", 301),
    ("/neolith/spec", "/neolith/latest/spec/", 301),
    ("/neolith/spec/", "/neolith/latest/spec/", 301),
    ("/neolith/reference", "/neolith/latest/reference/", 301),
    ("/neolith/reference/", "/neolith/latest/reference/", 301),
    (
        "/neolith/reference/django-host",
        "{repository}/blob/main/docs/django-host.md",
        301,
    ),
    (
        "/neolith/reference/django-host/",
        "{repository}/blob/main/docs/django-host.md",
        301,
    ),
    ("/neolith/tutorial", "/neolith/latest/", 301),
    ("/neolith/tutorial/", "/neolith/latest/", 301),
    ("/neolith/how-to", "/neolith/latest/", 301),
    ("/neolith/how-to/", "/neolith/latest/", 301),
    ("/neolith/latest/*", "/neolith/{latest}/:splat", 302),
    ("/neolith/decisions/*", "/neolith/latest/adr/:splat", 301),
    ("/neolith/spec/*", "/neolith/latest/spec/:splat", 301),
    ("/neolith/project/*", "/neolith/latest/project/:splat", 301),
)

_MARKDOWN = MarkdownIt("commonmark").enable(["table", "strikethrough"])
_EMAIL = re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)+")
# An inline link or image destination, after "](" and optional blanks: in
# angle brackets, or a run without blanks whose parentheses are balanced one
# level deep, as CommonMark reads it.
_INLINE = re.compile(r"\]\([ \t]*(?:<([^<>\n]*)>|((?:[^\s()<>\\]|\\.|\([^\s()]*\))+))")
# A link reference definition: "[label]: destination".
_DEFINITION = re.compile(
    r"^ {0,3}\[(?:[^\]\\]|\\.)+\]:[ \t]*(?:\n[ \t]*)?(?:<([^<>\n]*)>|(\S+))",
    re.MULTILINE,
)
_BACKTICKS = re.compile(r"(?<![`\\])`+")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
_SECRETS = re.compile(
    r"AKIA[0-9A-Z]{16}"  # AWS access key
    r"|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{22,}"  # GitHub tokens
    r"|xox[abposr]-[A-Za-z0-9-]{10,}"  # Slack tokens
    r"|sk-[A-Za-z0-9_-]{20,}"  # API keys in the sk- form
    r"|pypi-[A-Za-z0-9_-]{50,}"  # PyPI upload tokens
    r"|AIza[0-9A-Za-z_-]{35}"  # Google API keys
    r"|\b[MNO][A-Za-z0-9_-]{23,27}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}"  # Discord
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|https://hooks\.slack\.com/services/\S+"
    r"|https://discord(?:app)?\.com/api/webhooks/\S+"
    r"|https://api\.cloudflare\.com/client/v4/workers/builds/deploy_hooks/\S+"
    # A value given to a key, secret, token or password.
    r"""|(?i:\b(?:api[_-]?key|secret|token|password|passwd)\b\s*[:=]\s*['"]?"""
    r"[A-Za-z0-9_\-/+=.]{16,})"
)
# A run that may be a credential: judged by its mix of characters and entropy.
_TOKEN_RUN = re.compile(r"[A-Za-z0-9+/_=-]{32,}")
# The word rules are a backstop for review, not a proof: each states a form,
# not a list of spellings, and reads case-insensitively.
_OFFICIAL = re.compile(r"\bofficial(?:ly)?\b", re.IGNORECASE)
_PRIVATE = re.compile(r"\bneolith\._", re.IGNORECASE)
_HOW_WRITTEN = re.compile(
    r"\b(?:AI|LLMs?|Claude|ChatGPT|Copilot|Gemini|GPT(?:-\d+)?|vibe[- ]cod\w*"
    r"|hand-?written|machine-generated|AI-generated"
    r"|(?:written|generated|drafted) (?:by|with) (?:an? )?(?:model|agent|assistant))\b",
    re.IGNORECASE,
)
# Any command that installs this package, whatever the tool, and any
# requirement on a version of it.
_INSTALL = re.compile(
    r"(?:install|add)\b[^\n]{0,80}?\bdjango[-_.]?neolith\b"
    r"|\bdjango[-_.]?neolith\s*(?:===?|[<>!~]=|[<>]|@\s*\S)",
    re.IGNORECASE,
)
_PLANNED = re.compile(
    r"\b(?:will|shall|planned|plans? to|going to|upcoming|coming (?:soon|in|with)"
    r"|not (?:yet )?(?:implemented|supported|available|built|done|ready)"
    r"|(?:in|for|with) an? (?:future|later|coming|next) (?:release|version|step|update)"
    r"|scheduled (?:for|in)|yet to (?:be|come)|eventually|TBD"
    r"|(?:roadmap )?step \d+ (?:adds|brings|delivers|introduces|will))\b",
    re.IGNORECASE,
)


class DocsError(Exception):
    """The site cannot be staged, built or checked; the message lists why."""


# Mirroring


def mirror_table(root: Path) -> dict[str, str]:
    """Map each mirrored repository file to its page in the staged tree.

    Args:
        root: The repository root.

    Returns:
        Repository paths (POSIX, relative to ``root``) to staged paths.
    """
    table = {
        "spec/README.md": "spec/index.md",
        "docs/adr/README.md": "adr/index.md",
        "VISION.md": "project/vision.md",
        "docs/principles.md": "project/principles.md",
        "docs/roadmap.md": "project/roadmap.md",
        "docs/open-questions.md": "project/open-questions.md",
        "CONTRIBUTING.md": "project/contributing.md",
        "CHANGELOG.md": "project/changelog.md",
    }
    for path in sorted((root / "spec").glob("[0-9][0-9]-*.md")):
        table[f"spec/{path.name}"] = f"spec/{path.name}"
    for path in sorted((root / "docs" / "adr").glob("[0-9][0-9][0-9][0-9]-*.md")):
        table[f"docs/adr/{path.name}"] = f"adr/{path.name}"
    return table


def mirror_files(root: Path) -> dict[str, str]:
    """Map each file the site serves as it is to its path in the HTML.

    These are the files under ``spec/conformance/``, the reference document
    and the case files (ADR 0032 Decisions 3 and 7), each at the same path,
    beside the specification's pages. Every entry is listed, a symbolic link
    or a file that is not JSON among them, so ``copy_files`` can refuse it; a
    symbolic link is listed and never followed, and when ``spec`` or
    ``spec/conformance`` is one, it is the only entry.

    Args:
        root: The repository root.

    Returns:
        Repository paths (POSIX, relative to ``root``) to paths in the HTML.
    """
    base = root / "spec" / "conformance"
    for above in (base.parent, base):
        if above.is_symlink():
            rel = above.relative_to(root).as_posix()
            return {rel: rel}
    table: dict[str, str] = {}
    for directory, folders, files in os.walk(base, followlinks=False):
        for name in folders + files:
            path = Path(directory) / name
            if name in files or path.is_symlink():
                rel = path.relative_to(root).as_posix()
                table[rel] = rel
    return dict(sorted(table.items()))


# The integers every JSON reader holds exactly (RFC 7493, section 2.2).
_EXACT_INTEGER: Final = 2**53 - 1


def _strict_json(text: str) -> object:
    """Read I-JSON text (RFC 7493), refusing anything else.

    Refused: a repeated member name (section 2.3), so no member's value is
    dropped before it is checked; a string or member name holding a
    surrogate or a noncharacter (section 2.1); and a number no double holds:
    ``NaN``, ``Infinity``, a number that reads as infinite, such as
    ``1e400``, and an integer outside +/-(2**53 - 1) (section 2.2).

    Raises:
        ValueError: The text is not such JSON.
    """

    def pairs(found: list[tuple[str, object]]) -> dict[str, object]:
        names = [name for name, _ in found]
        if len(set(names)) != len(names):
            raise ValueError("a member name is repeated")
        return dict(found)

    def constant(name: str) -> object:
        raise ValueError(f"{name} is not JSON")

    def number(written: str) -> float:
        value = float(written)
        if not math.isfinite(value):
            raise ValueError(f"{written} is outside the range of a double")
        return value

    def integer(written: str) -> int:
        value = int(written)
        if abs(value) > _EXACT_INTEGER:
            raise ValueError("an integer is outside +/-(2**53 - 1)")
        return value

    value = json.loads(
        text,
        object_pairs_hook=pairs,
        parse_constant=constant,
        parse_float=number,
        parse_int=integer,
    )
    for string in _json_strings(value):
        for character in string:
            point = ord(character)
            if (
                0xD800 <= point <= 0xDFFF
                or 0xFDD0 <= point <= 0xFDEF
                or point & 0xFFFE == 0xFFFE
            ):
                raise ValueError(f"U+{point:04X} is a surrogate or a noncharacter")
    return value


def _json_strings(value: object) -> Iterator[str]:
    """Every string a JSON value holds, its object keys among them."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _json_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _json_strings(item)


def _copy_problem(root: Path, repo_path: str) -> tuple[str | None, bytes]:
    """Why a file of ``mirror_files`` is not copied, or ``None``, and its bytes."""
    path = root
    for part in PurePosixPath(repo_path).parts:
        path = path / part
        if path.is_symlink():
            return "a symbolic link", b""
    source = root / repo_path
    if not source.is_file():
        return "not a file", b""
    if source.suffix != ".json":
        return "not a JSON file", b""
    raw = source.read_bytes()
    try:
        text = raw.decode("utf-8")
        strings = [text, *_json_strings(_strict_json(text))]
    except ValueError:
        return "not I-JSON text in UTF-8", b""
    if any(_EMAIL.search(string) for string in strings):
        return "holds an email address", b""
    if _secrets(strings, seen=False):
        return "holds something shaped like a secret", b""
    return None, raw


def copy_files(root: Path, html: Path) -> list[str]:
    """Copy each file of ``mirror_files`` into ``html``, byte for byte.

    A file is not copied, and is a problem, when it or a folder above it in
    the repository is a symbolic link, when it is not a file whose name ends
    in ``.json`` and that holds I-JSON text in UTF-8, as ``_strict_json``
    reads it, or when its text or a
    string it holds, as a JSON reader decodes it, holds an email address or
    a known token form. So the site serves no file from outside the
    repository, and none that staging or the HTML check would refuse.

    Returns:
        One line per file that is not copied.
    """
    problems: list[str] = []
    for repo_path, site_path in mirror_files(root).items():
        try:
            problem, raw = _copy_problem(root, repo_path)
            if problem is not None:
                problems.append(f"{repo_path}: {problem}; it is not copied")
                continue
            target = html / site_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        except Exception as error:  # reported, and the rest copied
            problems.append(f"{repo_path}: cannot be copied: {error!r}")
    return problems


@dataclass
class Links:
    """Where the links of one mirrored file lead, and what is wrong with them.

    Attributes:
        root: The repository root.
        table: The mirror table.
        repo_url: The repository on GitHub.
        ref: The commit the GitHub links name.
        problems: What is wrong, one line each.
    """

    root: Path
    table: Mapping[str, str]
    repo_url: str
    ref: str
    problems: list[str] = field(default_factory=list)

    def target(self, destination: str, source: str) -> str:
        """The staged destination of a link written in ``source``."""
        if not destination or destination.startswith("#"):
            return destination
        if _SCHEME.match(destination):
            return destination
        path, hash_, fragment = destination.partition("#")
        path = urllib.parse.unquote(path)
        if path.startswith("/"):
            self.problems.append(f"{source}: links to {destination}, an absolute path")
            return destination
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
        if resolved == ".." or resolved.startswith("../"):
            self.problems.append(
                f"{source}: links to {destination}, outside the repository"
            )
            return destination
        on_disk = self.root / resolved
        if resolved not in self.table and on_disk.is_dir():
            readme = posixpath.join(resolved, "README.md")
            if readme in self.table:
                resolved = readme
        if resolved in self.table:
            here = posixpath.dirname(self.table[source])
            staged = posixpath.relpath(self.table[resolved], here or ".")
            return staged + hash_ + fragment
        if not on_disk.exists():
            self.problems.append(
                f"{source}: links to {destination}, which does not exist"
            )
            return destination
        kind = "tree" if on_disk.is_dir() else "blob"
        return f"{self.repo_url}/{kind}/{self.ref}/{resolved}" + hash_ + fragment


def _code_spans(text: str, tokens: Sequence[Token]) -> list[tuple[int, int]]:
    """Where ``text`` holds code: code blocks, HTML blocks and code spans."""
    starts = [0]
    for line in text.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    spans = [
        (starts[token.map[0]], starts[min(token.map[1], len(starts) - 1)])
        for token in tokens
        if token.type in ("fence", "code_block", "html_block") and token.map
    ]
    at = 0
    while (opening := _BACKTICKS.search(text, at)) is not None:
        closing = re.compile(rf"(?<![`]){opening[0]}(?![`])").search(
            text, opening.end()
        )
        if closing is None:
            at = opening.end()
            continue
        spans.append((opening.start(), closing.end()))
        at = closing.end()
    return spans


def rewrite_links(text: str, source: str, links: Links) -> str:
    """``text`` with each link destination replaced by its staged target.

    A destination is replaced where markdown-it-py reads a link to it, outside
    code. ``same_text`` then proves that nothing else changed.

    Args:
        text: The Markdown of a mirrored file.
        source: The file's repository path.
        links: Where links lead.

    Returns:
        The text, changed only in link destinations.
    """
    tokens = _MARKDOWN.parse(text)
    real = set(_destinations(tokens))
    code = _code_spans(text, tokens)
    edits = []
    for pattern in (_INLINE, _DEFINITION):
        for match in pattern.finditer(text):
            if any(start <= match.start() < end for start, end in code):
                continue
            group = 1 if match[1] is not None else 2
            old = unescapeAll(match[group])
            if _MARKDOWN.normalizeLink(old) not in real:
                continue
            new = links.target(old, source)
            if new == old:
                continue
            start, end = match.span(group)
            if group == 2 and re.search(r"[\s()<>\\]", new):
                new = "<" + new + ">"
            edits.append((start, end, new))
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return text


def _destinations(tokens: Sequence[Token]) -> Iterator[str]:
    for token in tokens:
        if token.type == "link_open":
            yield str(token.attrs.get("href", ""))
        elif token.type == "image":
            yield str(token.attrs.get("src", ""))
        yield from _destinations(token.children or [])


def _tokens_differ(
    old: Sequence[Token],
    new: Sequence[Token],
    where: str,
    expected: Callable[[str], str] | None,
) -> str | None:
    if len(old) != len(new):
        return f"{where}: {len(old)} tokens became {len(new)}"
    for index, (a, b) in enumerate(zip(old, new, strict=True)):
        place = f"{where}[{index}] ({a.type})"
        for name in ("type", "tag", "nesting", "markup", "info", "block", "hidden"):
            if getattr(a, name) != getattr(b, name):
                return f"{place}: {name} changed"
        if a.map != b.map:
            return f"{place}: lines changed"
        # An inline token's content is its raw source, links included; its
        # children hold the text.
        if a.type != "inline" and a.content != b.content:
            return f"{place}: text changed"
        target = {"link_open": "href", "image": "src"}.get(a.type)
        attrs_a = {k: v for k, v in a.attrs.items() if k != target}
        attrs_b = {k: v for k, v in b.attrs.items() if k != target}
        if attrs_a != attrs_b:
            return f"{place}: attributes changed"
        if target is not None and expected is not None:
            was, now = str(a.attrs.get(target, "")), str(b.attrs.get(target, ""))
            should = _MARKDOWN.normalizeLink(expected(was))
            if now != should:
                return f"{place}: {was!r} staged as {now!r}, expected {should!r}"
        changed = _tokens_differ(a.children or [], b.children or [], place, expected)
        if changed:
            return changed
    return None


def same_text(
    original: str, staged: str, expected: Callable[[str], str] | None = None
) -> str | None:
    """Say how ``staged`` differs from ``original``, if it does.

    markdown-it-py parses both: every token but a link's target must be
    equal, and with ``expected``, each staged target must be the one the
    source's target leads to, so a link the rewrite missed fails closed.

    Args:
        original: The source.
        staged: The staged copy.
        expected: The staged target of a source target, as ``Links.target``
            gives it; ``None`` leaves targets unchecked.
    """
    old_env: dict[str, object] = {}
    new_env: dict[str, object] = {}
    old = _MARKDOWN.parse(original, old_env)
    new = _MARKDOWN.parse(staged, new_env)
    if _definitions(old_env) != _definitions(new_env):
        return "link definitions changed"
    return _tokens_differ(old, new, "token", expected)


def _definitions(env: Mapping[str, object]) -> dict[str, object]:
    """Each link definition's label and title: everything but its target."""
    found = env.get("references")
    if not isinstance(found, dict):
        return {}
    return {label: entry.get("title") for label, entry in found.items()}


def email_lines(text: str) -> list[int]:
    """The lines of ``text`` that hold something shaped like an email address."""
    return [
        number
        for number, line in enumerate(text.splitlines(), start=1)
        if _EMAIL.search(line)
    ]


# Generated pages


def group_problems(public: Collection[str]) -> list[str]:
    """Say where ``API_GROUPS`` and the public names disagree.

    Args:
        public: The names the reference must document.

    Returns:
        One line per name in no group, in two groups, or not public.
    """
    problems = []
    seen: dict[str, str] = {}
    for slug, (_, _, names) in API_GROUPS.items():
        for name in names:
            if name in seen:
                problems.append(f"{name} is in groups {seen[name]} and {slug}")
            seen[name] = slug
            if name not in public:
                problems.append(f"group {slug} names {name}, which is not public")
    problems.extend(
        f"{name} is public and in no group of API_GROUPS"
        for name in sorted(set(public) - set(seen))
    )
    return problems


def public_names(package: object) -> tuple[list[str], list[str]]:
    """The names the reference documents: ``__all__`` but ``__version__``.

    Returns:
        The names, and a problem if ``__all__`` is not a list of strings.
    """
    names = getattr(package, "__all__", None)
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        return [], ["neolith.__all__ is not a list of names"]
    return [name for name in names if name != "__version__"], []


def _directive(package: object, name: str) -> str:
    found = getattr(package, name)
    if isinstance(found, type):
        kind = "autoexception" if issubclass(found, BaseException) else "autoclass"
        return f".. {kind}:: neolith.{name}\n   :members:\n"
    if inspect.isfunction(found):
        return f".. autofunction:: neolith.{name}\n"
    return f".. autodata:: neolith.{name}\n   :no-value:\n"


def api_pages(package: object) -> tuple[dict[str, str], list[str]]:
    """The reference pages: one per group, one for the server modules, then
    the index of them.

    A group page documents only the names that are public and that the
    package defines, so a problem with one name is reported and the rest of
    the reference still builds.

    Args:
        package: The ``neolith`` package.

    Returns:
        Staged paths to page text, and one line per problem.
    """
    public, problems = public_names(package)
    pages = {}
    for slug, (title, intro, names) in API_GROUPS.items():
        body = ""
        for name in names:
            if name not in public:
                continue
            try:
                body += "\n" + _directive(package, name)
            except Exception as error:  # reported, and the rest built
                problems.append(f"neolith.{name}: cannot be documented: {error!r}")
        pages[f"reference/api/{slug}.md"] = (
            f"# {title}\n\n{intro}\n\n```{{eval-rst}}{body}```\n"
        )
    pages["reference/api/serving.md"], unread = serving_page(package)
    problems += unread
    entries = "\n".join([*API_GROUPS, "serving"])
    pages["reference/api/index.md"] = (
        "# API\n\nEvery name the `neolith` package exports, by group, and the "
        "modules a WSGI or ASGI server imports.\n\n"
        f"```{{toctree}}\n:maxdepth: 1\n\n{entries}\n```\n"
    )
    return pages, problems + group_problems(public)


def serving_page(package: object) -> tuple[str, list[str]]:
    """The reference page of ``SERVER_MODULES``, read from their source.

    Args:
        package: The ``neolith`` package.

    Returns:
        The page, and one line per module that cannot be described.
    """
    page = (
        "# Serving\n\nThe modules a WSGI or ASGI server imports to serve a host "
        "named by its apps (ADR 0041).\n"
    )
    problems = []
    for name in SERVER_MODULES:
        path = f"neolith.{name}"
        try:
            source = Path(vars(package)["__file__"]).with_name(f"{name}.py")
            docstring, comment = _described(source.read_text(encoding="utf-8"))
        except Exception as error:  # reported, and the rest built
            problems.append(f"{path}: cannot be documented: {error!r}")
            continue
        page += (
            f"\n## `{path}`\n\n```{{eval-rst}}\n.. py:module:: {path}\n\n"
            f"{docstring}\n\n.. py:data:: {_SERVED}\n\n"
            f"{textwrap.indent(comment, '   ')}\n```\n"
        )
    return page, problems


def _described(source: str) -> tuple[str, str]:
    """A module's docstring, and the ``#:`` comment above ``application``.

    Raises:
        ValueError: The module has no docstring, or the name no comment.
    """
    docstring = ast.get_docstring(ast.parse(source))
    comment = re.search(rf"((?:^#:.*\n)+){_SERVED}\b", source, re.MULTILINE)
    if docstring is None or comment is None:
        raise ValueError(f"no docstring, or no #: comment above {_SERVED}")
    return docstring, re.sub(r"^#: ?", "", comment[1], flags=re.MULTILINE).rstrip()


def requirements_page(
    spec_dir: Path, table: Mapping[str, str]
) -> tuple[str, list[str]]:
    """The index of requirement IDs, with each one's document and level.

    Returns:
        The page, and each problem ``spec_trace`` reports in the specification.
    """
    from scripts import spec_trace

    trace = spec_trace.Trace()
    spec_trace.read_spec(spec_dir, trace)
    rows = []
    for rid, found in trace.requirements.items():
        page = posixpath.relpath(table[f"spec/{found.document}"], "reference")
        state = "Withdrawn" if found.withdrawn else (found.level or "")
        rows.append(
            f"| [{rid}]({page}#{rid.lower()}) | spec {found.document[:2]} | {state} |"
        )
    page = (
        "# Requirements\n\nEvery requirement ID in the specification, with its "
        "document and its level. A withdrawn ID keeps its place and its "
        "anchor.\n\n| ID | Document | Level |\n|---|---|---|\n" + "\n".join(rows) + "\n"
    )
    return page, [f"spec/{problem}" for problem in trace.problems]


# Staging


def repo_url(root: Path) -> str:
    """The repository on GitHub, from ``project.urls.Repository``."""
    with (root / "pyproject.toml").open("rb") as file:
        url = tomllib.load(file)["project"]["urls"]["Repository"]
    if not isinstance(url, str):
        raise DocsError("pyproject.toml: project.urls.Repository is not a string")
    return url.rstrip("/")


def commit(root: Path) -> str:
    """The commit being built, or ``main`` outside a git checkout."""
    try:
        done = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return "main"
    return done.stdout.strip()


def development(root: Path) -> bool:
    """Whether the source is a development version, as ``__version__`` says.

    Raises:
        DocsError: ``src/neolith/__init__.py`` cannot be read or has no
            ``__version__``.
    """
    return development_version(source_version(root))


def unreleased(root: Path) -> bool:
    """Whether the source's version is not a release: a ``.dev`` one.

    Unlike ``development``, ``DEVELOPMENT_VARIABLE`` does not change it, so a
    development build of ``main``, which carries a release's version, may
    show the command that installs that release.

    Raises:
        DocsError: ``src/neolith/__init__.py`` cannot be read or has no
            ``__version__``.
    """
    return ".dev" in source_version(root)


def source_version(root: Path) -> str:
    """``__version__`` as ``src/neolith/__init__.py`` sets it.

    Raises:
        DocsError: The file cannot be read or has no ``__version__``.
    """
    try:
        text = (root / "src" / "neolith" / "__init__.py").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise DocsError(f"src/neolith/__init__.py: {error}") from error
    found = re.search(r'^__version__ = "([^"]+)"$', text, re.MULTILINE)
    if found is None:
        raise DocsError("src/neolith/__init__.py: no __version__")
    return found[1]


def development_version(version: str) -> bool:
    """Whether a build of ``version`` is a development build.

    It is when ``version`` is a ``.dev`` one, or when ``DEVELOPMENT_VARIABLE``
    is "1", as ``publish`` sets it.
    """
    return ".dev" in version or os.environ.get(DEVELOPMENT_VARIABLE) == "1"


def inventory_file(name: str, cache: Path = CACHE) -> Path:
    """Where the inventory ``name`` is cached: one file per URL it comes from."""
    base, path = INVENTORIES[name]
    digest = hashlib.sha256((base + path).encode()).hexdigest()[:16]
    return cache / f"{name}-{digest}.inv"


def fetch_inventories(cache: Path = CACHE) -> list[str]:
    """Download each intersphinx inventory into ``cache`` unless it is there.

    The file is named by its URL, so a changed URL fetches anew. A cached
    inventory is a snapshot: it is not refreshed while it exists.

    Returns:
        One line per inventory that is neither cached nor downloadable.
    """
    problems = []
    cache.mkdir(parents=True, exist_ok=True)
    for name, (base, path) in INVENTORIES.items():
        target = inventory_file(name, cache)
        if target.exists():
            continue
        url = base + path
        try:
            # Some hosts refuse urllib's default User-Agent.
            request = urllib.request.Request(  # noqa: S310
                url, headers={"User-Agent": "docs-build"}
            )
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                target.write_bytes(response.read())
        except OSError as error:
            problems.append(f"cannot fetch the {name} inventory from {url}: {error}")
    return problems


@dataclass
class Result:
    """What a step produced, and every problem it found.

    Attributes:
        path: The staged source or the HTML directory.
        problems: One line per problem.
    """

    path: Path
    problems: list[str] = field(default_factory=list)


#: The file that marks a directory as one this script builds into.
MARKER = ".neolith-docs-build"


def prepare_out(root: Path, out: Path) -> Path:
    """Check that ``out`` is safe to build into, mark it, and return it.

    The build deletes ``out/src`` and ``out/html``, so ``out`` may not be the
    repository or hold it. Inside the repository it must sit under
    ``build/``, which git ignores; elsewhere it must be empty or already
    marked as a build directory.

    Raises:
        DocsError: ``out`` is not a safe place to build.
    """
    out = out.resolve()
    root = root.resolve()
    if out == root or out in root.parents:
        raise DocsError(f"{out}: holds the repository; build somewhere else")
    inside = root in out.parents
    if inside and (root / "build") not in out.parents:
        raise DocsError(f"{out}: inside the repository but not under build/")
    if (
        not inside
        and out.exists()
        and any(out.iterdir())
        and not (out / MARKER).exists()
    ):
        raise DocsError(f"{out}: not empty and not a docs build directory")
    out.mkdir(parents=True, exist_ok=True)
    (out / MARKER).touch()
    return out


def _mirror(
    root: Path, table: Mapping[str, str], problems: list[str]
) -> dict[str, str]:
    url, ref = repo_url(root), commit(root)
    # The rewrite edits where its regexes find a link; the proof reads each
    # link markdown-it-py finds, so its problems are the ones reported, and a
    # link the regexes missed is still judged.
    links = Links(root, table, url, ref)
    proof = Links(root, table, url, ref)
    pages: dict[str, str] = {}
    for repo_path, staged_path in table.items():
        try:
            original = (root / repo_path).read_text(encoding="utf-8")
            staged = rewrite_links(original, repo_path, links)
            differs = same_text(
                original, staged, functools.partial(_proved_target, proof, repo_path)
            )
        except Exception as error:  # reported, and the rest staged
            problems.append(f"{repo_path}: cannot be staged: {error!r}")
            continue
        if differs:
            problems.append(f"{repo_path}: staging changed more than links: {differs}")
        else:
            pages[staged_path] = staged
    problems.extend(proof.problems)
    return pages


def _proved_target(proof: Links, source: str, target: str) -> str:
    return proof.target(target, source)


def _generated(
    root: Path, table: Mapping[str, str], problems: list[str]
) -> dict[str, str]:
    pages: dict[str, str] = {}
    sys.path.insert(0, str(root / "src"))
    try:
        import neolith

        generated, said = api_pages(neolith)
        pages.update(generated)
        problems.extend(said)
    except Exception as error:  # reported, and the rest staged
        problems.append(f"the API reference cannot be generated: {error!r}")
    finally:
        sys.path.remove(str(root / "src"))
    try:
        requirements, said = requirements_page(root / "spec", table)
        pages["reference/requirements.md"] = requirements
        problems.extend(said)
    except Exception as error:  # reported, and the rest staged
        problems.append(f"the requirement index cannot be generated: {error!r}")
    return pages


def stage(
    root: Path = ROOT, out: Path = OUT, extra: Mapping[str, str] | None = None
) -> Result:
    """Write the site's source tree under ``out/src``, and collect its problems.

    Every check runs, whatever the others found, and a failure in one file or
    one step is reported as a problem, not raised. A mirrored file whose
    staged copy differs beyond its links, and a page that holds an email
    address, are left out of the tree; everything else is written.

    Args:
        root: The repository root.
        out: Where the build writes; ``prepare_out`` checks it.
        extra: More pages, by staged path, as site-written pages.

    Returns:
        The staged source directory, with every problem found.

    Raises:
        DocsError: ``out`` is not a safe place to build.
    """
    out = prepare_out(root, out)
    problems: list[str] = []
    source = out / "src"
    if source.exists():
        shutil.rmtree(source)
    shutil.copytree(
        root / "docs" / "site",
        source,
        ignore=shutil.ignore_patterns(
            "conf.py", "_ext", "_templates", "_static", "__pycache__"
        ),
    )
    table = mirror_table(root)
    pages = _mirror(root, table, problems)
    pages.update(_generated(root, table, problems))
    pages.update(extra or {})
    for staged_path, text in pages.items():
        try:
            target = source / staged_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        except Exception as error:  # reported, and the rest staged
            problems.append(f"{staged_path}: cannot be written: {error!r}")
    for page in sorted(source.rglob("*.md")):
        name = page.relative_to(source).as_posix()
        try:
            lines = email_lines(page.read_text(encoding="utf-8"))
        except Exception as error:  # reported, and the page left out
            problems.append(f"{name}: cannot be read: {error!r}; the page is left out")
            page.unlink()
            continue
        if lines:
            where = ", ".join(map(str, lines))
            problems.append(
                f"{name}: an email address on line {where}; the page is left out"
            )
            page.unlink()
    return Result(source, problems)


# Building


def _warnings(path: Path, source: Path) -> list[str]:
    """The warnings Sphinx wrote, one line each, relative to the staged tree."""
    if not path.exists():
        return []
    found: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        if re.search(r"\b(?:WARNING|ERROR|CRITICAL|SEVERE):", line) or not found:
            found.append(line.replace(str(source) + "/", ""))
        else:
            found[-1] += " " + line.strip()
    return found


def build(
    root: Path = ROOT, out: Path = OUT, extra: Mapping[str, str] | None = None
) -> Result:
    """Stage, then build the HTML with Sphinx, collecting every problem.

    Sphinx runs with ``-W -n --keep-going`` whatever staging found, so its
    warnings are reported with staging's. The extension records each
    ``{planned}`` block it writes in ``out/planned.json``.

    Returns:
        The HTML directory, with the problems of staging and every warning.

    Raises:
        DocsError: Sphinx is not installed, or ``out`` is not a safe place.
    """
    try:
        from sphinx.cmd.build import build_main
    except ImportError as error:
        raise DocsError(
            "building needs the docs dependency group, which needs Python 3.13 "
            "or newer: python -m pip install -e . --group docs"
        ) from error
    staged = stage(root, out, extra)
    out = staged.path.parent
    problems = staged.problems
    try:
        problems += fetch_inventories()
    except Exception as error:  # reported, and the build goes on
        problems.append(f"the inventories cannot be fetched: {error!r}")
    html = out / "html"
    if html.exists():
        shutil.rmtree(html)
    warnings = out / "warnings.txt"
    warnings.unlink(missing_ok=True)
    (out / PLANNED_RECORD).unlink(missing_ok=True)
    # Sphinx's own output is kept, and shown only if it failed without a
    # warning; each warning comes from the file -w writes.
    output = io.StringIO()
    status: object = 0
    try:
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            status = build_main(
                [
                    "-b",
                    "dirhtml",
                    "-c",
                    str(root / "docs" / "site"),
                    "-d",
                    str(out / "doctrees"),
                    "-E",
                    "-W",
                    "-n",
                    "--keep-going",
                    "-q",
                    "-w",
                    str(warnings),
                    str(staged.path),
                    str(html),
                ]
            )
    except Exception as error:  # reported with what came before
        problems.append(f"Sphinx raised {error!r}")
    said = _warnings(warnings, staged.path)
    problems.extend(said)
    if status and not said:
        problems.append(f"Sphinx failed with status {status}:\n{output.getvalue()}")
    try:
        problems.extend(copy_files(root, html))
    except Exception as error:  # reported with what came before
        problems.append(f"the files of spec/conformance/ cannot be copied: {error!r}")
    return Result(html, problems)


# Checking the HTML

#: Where the extension records each ``{planned}`` block: page to element ids.
PLANNED_RECORD = "planned.json"
# A URL to another origin.
_FOREIGN_URL = re.compile(r"(?:https?:)?//[^\s\"'<>),]+", re.IGNORECASE)
# A URL that CSS loads, in url(), @import, image-set() or a list of them.
_FOREIGN_CSS = re.compile(
    r"""(?:url\(|@import|image-set\(|,)\s*(?:url\(\s*)?['"]?\s*(?:https?:)?//""",
    re.IGNORECASE,
)
_TEXT_FILES = (".html", ".js", ".css", ".txt", ".json", ".xml", ".svg", ".map")
_VOID = frozenset(
    [
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    ]
)
_BLOCK = frozenset(
    [
        "address",
        "article",
        "aside",
        "blockquote",
        "body",
        "br",
        "dd",
        "details",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "head",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "summary",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "title",
        "tr",
        "ul",
    ]
)
# Attributes whose text a reader sees, or a screen reader reads.
_SEEN_ATTRIBUTES = frozenset(
    {"title", "alt", "aria-label", "aria-description", "placeholder"}
)
# Attributes that hold a URL the page loads or links to.
_URL_ATTRIBUTES = frozenset({"href", "src", "data", "poster", "action", "srcset"})


class _Page(HTMLParser):
    """One page as a reader gets it.

    ``view`` is its whole text with character references decoded, joined
    across inline elements (as in highlighted code) and split at blocks, with
    the attributes a reader sees and the decoded link targets. The text of a
    ``{planned}`` block, known by the element ids the extension recorded, is
    also kept apart.

    Args:
        planned: The ids of this page's ``{planned}`` blocks.
    """

    def __init__(self, planned: Collection[str] = ()) -> None:
        super().__init__(convert_charrefs=True)
        self.planned_ids = set(planned)
        self.raw = ""
        self.ids: set[str] = set()
        self.links: list[str] = []
        self.hrefs: list[str] = []
        self.foreign: list[str] = []
        self.robots: list[str] = []
        self.seen: list[str] = []
        self.main_text: list[str] = []
        self.planned_text: list[str] = []
        self.footer_text: list[str] = []
        self.banner_text: list[str] = []
        self.styles: list[str] = []
        self.has_h1 = False
        self._open = dict.fromkeys(
            ("main", "planned", "footer", "banner", "skip", "style"), 0
        )
        self._stack: list[tuple[str, tuple[str, ...]]] = []

    def _attributes(self, tag: str, values: dict[str, str]) -> None:
        for name, value in values.items():
            if name in _SEEN_ATTRIBUTES or (tag == "meta" and name == "content"):
                self.seen.append(f" {value} ")
            if name == "style":
                self.styles.append(value)
            if name.startswith("xmlns"):
                continue  # a namespace name, not a load
            navigates = (tag in ("a", "area") and name == "href") or (
                tag == "link" and values.get("rel", "") in ("canonical", "alternate")
            )
            urls = (
                [part.split()[0] for part in value.split(",") if part.strip()]
                if name == "srcset"
                else [value]
            )
            if name in _URL_ATTRIBUTES:
                for url in urls:
                    self.hrefs.append(urllib.parse.unquote(url))
                    if not navigates and re.match(r"(?:https?:)?//", url, re.I):
                        self.foreign.append(url)
                    else:
                        self.links.append(url)
            elif not navigates and tag != "meta":
                self.foreign.extend(_FOREIGN_URL.findall(value))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if values.get("id"):
            self.ids.add(values["id"])
        if values.get("name") and tag == "a":
            self.ids.add(values["name"])
        if tag == "meta" and values.get("name", "").lower() == "robots":
            self.robots.append(values.get("content", ""))
        self._attributes(tag, values)
        if tag in _BLOCK:
            self._text(" ")
        if tag in _VOID:
            return
        classes = values.get("class", "").split()
        opened = tuple(
            kind
            for kind, here in (
                ("main", tag == "main"),
                ("planned", values.get("id", "") in self.planned_ids),
                ("footer", tag == "footer"),
                (
                    "banner",
                    any(c.startswith("bd-header-announcement") for c in classes),
                ),
                ("skip", tag in ("script", "style", "template")),
                ("style", tag == "style"),
            )
            if here
        )
        self._stack.append((tag, opened))
        for kind in opened:
            self._open[kind] += 1
        if tag == "h1" and self._open["main"]:
            self.has_h1 = True

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in _BLOCK:
            self._text(" ")
        if not any(name == tag for name, _ in self._stack):
            return
        while self._stack:
            name, opened = self._stack.pop()
            for kind in opened:
                self._open[kind] -= 1
            if name == tag:
                break

    def handle_data(self, data: str) -> None:
        if self._open["style"]:
            self.styles.append(data)
        if self._open["skip"]:
            return
        self._text(data)

    def _text(self, data: str) -> None:
        if self._open["planned"]:
            self.planned_text.append(data)
        else:
            self.seen.append(data)
        if self._open["footer"]:
            self.footer_text.append(data)
        if self._open["banner"]:
            self.banner_text.append(data)
        if self._open["main"]:
            self.main_text.append(data)

    def view(self, *, planned: bool = True) -> str:
        """What a reader gets, with or without the ``{planned}`` blocks."""
        parts = [*self.seen, " ", *(self.planned_text if planned else []), " "]
        return _joined([*parts, " ".join(self.hrefs)])


def people(root: Path) -> list[str]:
    """The people the repository records: authors, copyright holder, committers.

    Returns:
        Each word of three letters or more of their names, and the handle of
        each committer's GitHub address.
    """
    names: list[str] = []
    try:
        with (root / "pyproject.toml").open("rb") as file:
            authors = tomllib.load(file)["project"].get("authors", [])
    except (OSError, tomllib.TOMLDecodeError, KeyError):
        authors = []
    for author in authors:
        for part in re.split(r"\s+and\s+", str(author.get("name", ""))):
            if "contributors" not in part and part.strip():
                names.append(part.strip())
    try:
        licence = (root / "LICENSE").read_text(encoding="utf-8")
    except OSError:
        licence = ""
    for match in re.finditer(r"Copyright \(c\) [\d, -]+(.+)", licence):
        holder = match[1].strip().rstrip(".")
        if "contributors" not in holder:
            names.append(holder)
    try:
        log = subprocess.run(
            ["git", "log", "--format=%an%x00%ae"],  # noqa: S607
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        log = ""
    for line in set(log.splitlines()):
        name, _, address = line.partition("\0")
        names.append(name)
        handle = re.fullmatch(
            r"(?:\d+\+)?([\w.-]+)@users\.noreply\.github\.com", address
        )
        if handle:
            names.append(handle[1])
    words = {
        word for name in names for word in re.split(r"[\s,]+", name) if len(word) > 2
    }
    return sorted(words, key=str.lower)


def _mirrored_files(root: Path) -> set[str]:
    """The built files of the mirrored pages, relative to the site root."""
    files = set()
    for staged in mirror_table(root).values():
        stem = staged[: -len(".md")]
        files.add(stem + ".html" if stem.endswith("index") else stem + "/index.html")
    return files


def _joined(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


def _matches(pattern: re.Pattern[str], text: str) -> list[str]:
    return sorted({found[0] for found in pattern.finditer(text)})


def _entropy(run: str) -> float:
    counts = {char: run.count(char) for char in set(run)}
    return -sum(n / len(run) * math.log2(n / len(run)) for n in counts.values())


def _secrets(texts: Iterable[str], *, seen: bool) -> set[str]:
    """The known token forms in ``texts``, and high-entropy runs if ``seen``."""
    found = {match[0] for text in texts for match in _SECRETS.finditer(text)}
    if seen:
        for text in texts:
            for run in _TOKEN_RUN.findall(text):
                mixed = all(re.search(cls, run) for cls in ("[a-z]", "[A-Z]", "[0-9]"))
                if mixed and _entropy(run) >= 4.2:
                    found.add(run)
    return found


def _planned_record(html: Path) -> dict[str, list[str]]:
    record = html.parent / PLANNED_RECORD
    if not record.exists():
        return {}
    loaded = json.loads(record.read_text(encoding="utf-8"))
    return {str(k): [str(i) for i in v] for k, v in loaded.items()}


def check_html(
    html: Path,
    root: Path = ROOT,
    development: bool = True,
    planned: Mapping[str, Collection[str]] | None = None,
    unreleased: bool | None = None,
) -> list[str]:
    """Check every built file and page against the site rules.

    Every rule reads what a reader gets (``_Page.view``): the whole page, not
    only ``<main>``. A file that cannot be read is a problem, and the others
    are still checked.

    Args:
        html: The built site.
        root: The repository root.
        development: Whether this is a development build, which carries
            ``noindex`` and the banner.
        planned: The ids of the ``{planned}`` blocks on each page; by default,
            what the extension recorded beside ``html``.
        unreleased: Whether the version built is not a release, so pages show
            no install command; by default, ``development``.

    Returns:
        One line per problem.
    """
    from scripts import citations

    if unreleased is None:
        unreleased = development
    problems: list[str] = []
    try:
        records: citations.Records | None = citations.Records(root)
    except Exception as error:  # reported, and the rest checked
        problems.append(f"the citations cannot be read: {error!r}")
        records = None
    if planned is None:
        try:
            planned = _planned_record(html)
        except Exception as error:  # reported, and the rest checked
            problems.append(f"{PLANNED_RECORD} cannot be read: {error!r}")
            planned = {}
    mirrored = _mirrored_files(root)
    names = people(root)
    named = (
        re.compile(r"(?<![\w@])@?(?:" + "|".join(map(re.escape, names)) + r")\b", re.I)
        if names
        else None
    )
    pages: dict[str, _Page] = {}
    for path in sorted(html.rglob("*")):
        if not path.is_file() or path.suffix not in _TEXT_FILES:
            continue
        rel = path.relative_to(html).as_posix()
        try:
            problems.extend(
                _file_problems(path, rel, development, planned, pages, mirrored)
            )
            page = pages.get(rel)
            if page is not None and rel not in mirrored:
                problems.extend(
                    f"{rel}: {said}"
                    for said in _site_problems(page, rel, unreleased, named, records)
                )
        except Exception as error:  # reported, and the rest checked
            problems.append(f"{rel}: cannot be checked: {error!r}")
    for rel, page in pages.items():
        problems.extend(_link_problems(html, rel, page.links, pages))
    return problems


def _file_problems(
    path: Path,
    rel: str,
    development: bool,
    planned: Mapping[str, Collection[str]],
    pages: dict[str, _Page],
    mirrored: Collection[str],
) -> Iterator[str]:
    raw = path.read_text(encoding="utf-8")
    page = _Page(planned.get(rel, ()))
    if path.suffix == ".html":
        page.raw = raw
        page.feed(raw)
        page.close()
    seen = page.view()
    # A run judged by entropy alone counts on pages the site writes; the
    # mirrored specification holds example tokens as test vectors.
    guessed = path.suffix == ".html" and rel not in mirrored
    count = len(_secrets([raw], seen=False) | _secrets([seen], seen=guessed))
    if count:
        yield f"{rel}: holds {count} thing(s) shaped like a secret"
    css = raw if path.suffix == ".css" else "\n".join(page.styles)
    if _FOREIGN_CSS.search(css):
        yield f"{rel}: its CSS loads from another origin"
    if path.suffix != ".html" or rel.startswith("_static/"):
        return
    pages[rel] = page
    addresses = {found[0] for found in _EMAIL.finditer(raw)}
    addresses |= {found[0] for found in _EMAIL.finditer(seen)}
    yield from (f"{rel}: holds the email address {a}" for a in sorted(addresses))
    yield from (
        f"{rel}: links to {h}" for h in page.hrefs if h.lower().startswith("mailto:")
    )
    yield from (f"{rel}: {said}" for said in _page_problems(page, rel, development))


def _site_problems(
    page: _Page,
    rel: str,
    unreleased: bool,
    named: re.Pattern[str] | None,
    records: object,
) -> Iterator[str]:
    """The rules for pages the site writes or generates, on the reader's view."""
    from scripts import citations

    everything = page.view()
    rules = [
        (_PRIVATE, everything + " " + page.raw, "names a private module"),
        (_OFFICIAL, everything, "says official"),
        (_HOW_WRITTEN, everything, "says how the code is written"),
        (
            _PLANNED,
            page.view(planned=False),
            "describes planned behaviour outside a {planned} block",
        ),
    ]
    if unreleased:
        rules.append(
            (_INSTALL, everything, "shows an install command before a release")
        )
    if named is not None:
        rules.append((named, everything, "names a person"))
    for pattern, text, what in rules:
        yield from (f"{what} ({word!r})" for word in _matches(pattern, text))
    if isinstance(records, citations.Records):
        history = rel == "reference/requirements/index.html"
        for found in citations.find(everything):
            if found.kind == citations.REQUIREMENT and found.key in citations.NOT_IDS:
                continue
            if history and found.key in records.withdrawn:
                continue
            said = records.problem(found)
            if said is not None:
                yield said
        if not history:
            for href in page.hrefs:
                anchor = re.fullmatch(r"[a-z]+-\d+", href.partition("#")[2])
                if anchor and anchor[0].upper() in records.withdrawn:
                    yield f"links to withdrawn requirement {anchor[0].upper()}"


def _page_problems(page: _Page, rel: str, development: bool) -> Iterator[str]:
    if FOOTER not in _joined(page.footer_text):
        yield "no footer"
    if development:
        if not any("noindex" in robots.lower() for robots in page.robots):
            yield "no noindex on a development build"
        if BANNER not in _joined(page.banner_text):
            yield "no development banner"
    yield from (
        f"loads {link} from another origin" for link in sorted(set(page.foreign))
    )
    if rel != "search/index.html":
        if not page.has_h1:
            yield "<main> has no heading without JavaScript"
        if len(_joined(page.main_text)) < 40:
            yield "<main> has no text without JavaScript"


def _link_problems(
    html: Path, rel: str, links: list[str], pages: Mapping[str, _Page]
) -> Iterator[str]:
    here = posixpath.dirname(rel)
    for link in links:
        if not link or _SCHEME.match(link) or link.startswith("//"):
            continue
        path, _, fragment = link.partition("#")
        path = urllib.parse.unquote(path.partition("?")[0])
        if path.startswith("/"):
            yield f"{rel}: links to {link}, an absolute path"
            continue
        if not path:
            target = rel
        else:
            joined = posixpath.normpath(posixpath.join(here or ".", path))
            if joined == ".." or joined.startswith("../"):
                yield f"{rel}: links to {link}, outside the site"
                continue
            if path.endswith("/") or not posixpath.splitext(joined)[1]:
                joined = posixpath.join("" if joined == "." else joined, "index.html")
            target = joined
        if not (html / target).is_file():
            yield f"{rel}: links to {link}, which does not exist"
            continue
        page = pages.get(target)
        if (
            fragment
            and page is not None
            and urllib.parse.unquote(fragment) not in page.ids
        ):
            yield f"{rel}: links to {link}, an anchor the page lacks"


def check(
    root: Path = ROOT, out: Path = OUT, extra: Mapping[str, str] | None = None
) -> list[str]:
    """Build the site and check it, reporting every problem of every step.

    Returns:
        One line per problem: staging's, Sphinx's, then the HTML rules'.
    """
    built = build(root, out, extra)
    problems = list(built.problems)
    try:
        version = source_version(root)
    except DocsError as error:
        problems.append(f"{error}; checked as a development build")
        version = ".dev"
    if built.path.is_dir():
        problems.extend(
            check_html(
                built.path,
                root,
                development_version(version),
                unreleased=".dev" in version,
            )
        )
    else:
        problems.append(f"{built.path}: no HTML was built")
    return problems


# Publishing


@dataclass(frozen=True)
class Redirect:
    """One rule of ``_redirects``.

    Attributes:
        source: The public path it matches; a final ``*`` matches the rest.
        destination: Where it leads; ``:splat`` stands for what ``*`` matched.
        code: The status of the redirect.
        line: Its line in the file.
    """

    source: str
    destination: str
    code: int
    line: int


#: The final releases the site publishes: ``X.Y.Z`` in ASCII digits, without
#: leading zeros. A pre-release, a ``.dev``, ``.post`` or local version, and an
#: epoch are not published.
_FINAL = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
#: Where PyPI describes a project, and where it keeps the files.
PYPI_JSON = "https://pypi.org/pypi/{project}/json"
PYPI_FILES = "https://files.pythonhosted.org/"


@dataclass(frozen=True)
class Release:
    """A final release whose documentation the site publishes.

    Attributes:
        version: The release, ``X.Y.Z``.
        url: Its sdist on PyPI.
        sha256: The sdist's digest, as PyPI states it.
    """

    version: str
    url: str
    sha256: str

    @property
    def series(self) -> str:
        """``X.Y``: the path under ``BASE_PATH`` its documentation is served at."""
        return self.version.rpartition(".")[0]


def project_name(root: Path) -> str:
    """The distribution's name, from ``project.name``."""
    with (root / "pyproject.toml").open("rb") as file:
        name = tomllib.load(file)["project"]["name"]
    if not isinstance(name, str):
        raise DocsError("pyproject.toml: project.name is not a string")
    return name


def releases_from(index: object, project: str) -> tuple[list[Release], list[str]]:
    """The releases to publish, from PyPI's JSON description of ``project``.

    For each series ``X.Y``, the newest final release that has files and is
    not yanked, newest series first. A release with no file left, or whose
    every file is yanked, is passed over. The one chosen must have exactly one
    sdist, not yanked, named as PEP 625 names it, at PyPI's address for it
    (``_PYPI_FILE``), with a sha256; if it has not, its series is a problem,
    and no older release stands in for it. Releases older than the one
    chosen are not read.

    Returns:
        The releases, and one line per problem, among them none to publish.
    """
    stem = re.sub(r"[-_.]+", "_", project).lower()
    found = index.get("releases") if isinstance(index, dict) else None
    if not isinstance(found, dict):
        return [], [f"PyPI: no releases in the description of {project}"]
    series: dict[tuple[int, int], list[tuple[int, str, object]]] = {}
    for version, files in found.items():
        matched = _FINAL.fullmatch(str(version))
        if matched is not None:
            major, minor, patch = (int(part) for part in matched.groups())
            series.setdefault((major, minor), []).append((patch, str(version), files))
    releases: list[Release] = []
    problems: list[str] = []
    for key in sorted(series, reverse=True):
        for _, version, files in sorted(series[key], reverse=True):
            entries = files if isinstance(files, list) else [files]
            # True too when no file is left.
            if all(
                isinstance(entry, dict) and entry.get("yanked") is True
                for entry in entries
            ):
                continue
            release, said = _sdist_release(entries, version, stem)
            if release is None:
                problems.append(f"PyPI: {project} {version}: " + ", ".join(said))
            else:
                releases.append(release)
            break
    if not releases and not problems:
        problems.append(f"PyPI: no final release of {project} to publish")
    return releases, problems


#: Where PyPI keeps a file: its blake2b-256 digest in three parts, then its
#: name.
_PYPI_FILE = re.compile(
    re.escape(PYPI_FILES) + r"packages/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{60}/(.+)"
)


def _sdist_release(
    entries: list[object], version: str, stem: str
) -> tuple[Release | None, list[str]]:
    """The release ``version`` from its files on PyPI, or what is wrong."""
    sdists = [
        entry
        for entry in entries
        if isinstance(entry, dict) and entry.get("packagetype") == "sdist"
    ]
    if len(sdists) != 1:
        return None, [f"{len(sdists)} sdists"]
    sdist = sdists[0]
    name = f"{stem}-{version}.tar.gz"
    url = sdist.get("url")
    url = url if isinstance(url, str) else ""
    digests = sdist.get("digests")
    digest = digests.get("sha256") if isinstance(digests, dict) else None
    digest = digest if isinstance(digest, str) else ""
    said = []
    if sdist.get("yanked") is not False:
        said.append("its sdist is yanked or has no yanked flag")
    if sdist.get("filename") != name:
        said.append(f"its sdist is named {sdist.get('filename')!r}, not {name!r}")
    address = _PYPI_FILE.fullmatch(url)
    if address is None or address[1] != name:
        said.append(f"its sdist is at {url!r}, not at PyPI's address for {name}")
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        said.append("its sdist has no sha256")
    if said:
        return None, said
    return Release(version, url, digest), []


def _download(url: str) -> bytes:
    # Some hosts refuse urllib's default User-Agent.
    request = urllib.request.Request(url, headers={"User-Agent": "docs-build"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
        data: bytes = response.read()
    return data


def fetch_releases(project: str) -> tuple[list[Release], list[str]]:
    """The releases to publish, as PyPI describes ``project`` now.

    Returns:
        The releases, and one line per problem (``releases_from``'s too).
    """
    url = PYPI_JSON.format(project=project)
    try:
        index = json.loads(_download(url))
    except (OSError, ValueError) as error:
        return [], [f"PyPI: cannot read {url}: {error}"]
    return releases_from(index, project)


#: The prefixes of the variables a release's build does not inherit: git's,
#: Python's, Django's and this script's own, each of which could make the
#: build read files other than the release's or build as a development one.
_UNINHERITED = ("GIT_", "PYTHON", "DJANGO_", "NEOLITH_")


def _step(args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> list[str]:
    """Run one step of a release's build; its output is a problem if it fails."""
    try:
        done = subprocess.run(  # noqa: S603
            list(args), cwd=cwd, env=dict(env), capture_output=True, text=True
        )
    except OSError as error:
        return [f"cannot run {args[0]}: {error}"]
    if done.returncode == 0:
        return []
    lines = [line for line in (done.stdout + done.stderr).splitlines() if line.strip()]
    return [f"{' '.join(map(str, args[1:3]))} exited {done.returncode}", *lines[-40:]]


#: Where a series' optional constraints file lives, under the repository root:
#: ``<CONSTRAINTS>/<X.Y>.txt``.
CONSTRAINTS = "docs/site/constraints"


def constraints_file(root: Path, release: Release) -> Path | None:
    """The constraints file of ``release``'s series, or None if it has none."""
    path = root / CONSTRAINTS / f"{release.series}.txt"
    return path.resolve() if path.is_file() else None


def release_build(
    release: Release, out: Path, constraints: Path | None = None
) -> tuple[Path | None, Path | None, list[str]]:
    """Build the documentation of ``release`` from its sdist, as a release build.

    The sdist is downloaded into ``out/releases/<version>/`` and its sha256
    compared with PyPI's. It holds every file git tracks at the release's tag
    (``scripts/sdist_check.py``). A venv there gets the release's ``docs``
    group and the Django this interpreter has, and the release's own
    ``scripts/docs.py check`` builds and checks its site. The build inherits
    no variable of ``_UNINHERITED``'s prefixes (``DEVELOPMENT_VARIABLE`` among
    them) and no ``VIRTUAL_ENV``, and sees no git repository around it, so it
    is a release build of the release's files alone, with no inherited
    ``PIP_CONSTRAINT``. Its own pins are the only ones it carries: what they
    and ``.`` depend on floats at every build. When
    an upstream release breaks a series, a ``constraints`` file (see
    ``constraints_file``) is the lever; it is given to pip's install step as
    ``--constraint``, and to no other step. It pins what pip resolves for the
    install, not the build requirements pip installs in isolation to build ``.``.

    Args:
        release: The release to build.
        out: Where to build.
        constraints: A pip constraints file for the install step, if any.

    Returns:
        The HTML, the release's source tree, and one line per problem; the
        HTML is None when any step failed, and the source when it was not
        unpacked.

    Raises:
        DocsError: ``out`` holds a file where the release's directory goes.
    """
    said = f"release {release.version}"
    home = out / "releases" / release.version
    if home.is_symlink() or home.is_file():
        raise DocsError(f"{home}: not a directory")
    if home.exists():
        shutil.rmtree(home)
    home.mkdir(parents=True)
    try:
        data = _download(release.url)
    except OSError as error:
        return None, None, [f"{said}: cannot download {release.url}: {error}"]
    if hashlib.sha256(data).hexdigest() != release.sha256:
        return None, None, [f"{said}: the sdist's sha256 is not the one PyPI states"]
    name = PurePosixPath(urllib.parse.urlsplit(release.url).path).name
    top = name.removesuffix(".tar.gz")
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            # Only files and directories under the one top directory.
            outside = [
                member.name
                for member in archive.getmembers()
                if PurePosixPath(member.name).parts[:1] != (top,)
                or ".." in PurePosixPath(member.name).parts
                or not (member.isfile() or member.isdir())
            ]
            if outside:
                return (
                    None,
                    None,
                    [f"{said}: the sdist holds {outside[0]}, not a file under {top}/"],
                )
            archive.extractall(home, filter="data")
    except (OSError, tarfile.TarError) as error:
        return None, None, [f"{said}: cannot unpack the sdist: {error}"]
    source = home / top
    if not (source / "scripts" / "docs.py").is_file():
        return None, source, [f"{said}: the sdist has no scripts/docs.py"]
    try:
        django = importlib.metadata.version("Django")
    except importlib.metadata.PackageNotFoundError:
        return None, source, [f"{said}: Django is not installed beside this script"]
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(_UNINHERITED) and key != "VIRTUAL_ENV"
    }
    env["GIT_CEILING_DIRECTORIES"] = str(home)
    # Only the series' own constraints file constrains its install.
    env.pop("PIP_CONSTRAINT", None)
    python = home / "venv" / "bin" / "python"
    # An argument, not PIP_CONSTRAINT: pip splits that variable on whitespace,
    # so a checkout path with a space would break the install.
    pinned = ["--constraint", str(constraints.resolve())] if constraints else []
    for args in (
        [sys.executable, "-m", "venv", str(home / "venv")],
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--quiet",
            ".",
            "--group",
            "docs",
            f"Django=={django}",
            *pinned,
        ],
        [str(python), "scripts/docs.py", "check"],
    ):
        problems = _step(args, source, env)
        if problems:
            return None, source, [f"{said}: {line}" for line in problems]
    html = source / "build" / "docs" / "html"
    page = _Page()
    try:
        page.feed((html / "index.html").read_text(encoding="utf-8"))
        page.close()
    except (OSError, UnicodeDecodeError) as error:
        return None, source, [f"{said}: its home page cannot be read: {error}"]
    if any("noindex" in robots.lower() for robots in page.robots) or BANNER in _joined(
        page.banner_text
    ):
        return None, source, [f"{said}: its home page is a development build"]
    return html, source, []


def redirects_file(root: Path, latest: Release) -> str:
    """The ``_redirects`` file: the rules of ``REDIRECTS``, one per line."""
    repository = repo_url(root)
    lines = [
        "# The URL contract (ADR 0024), written by scripts/docs.py publish.",
        f"# Paths are public paths, under the Worker's base path {BASE_PATH}.",
    ]
    lines += [
        f"{source} {destination.format(repository=repository, latest=latest.series)}"
        f" {code}"
        for source, destination, code in REDIRECTS
    ]
    return "\n".join(lines) + "\n"


def versions_file(releases: Sequence[Release]) -> str:
    """``versions.json``: each published version, in pydata-sphinx-theme's form.

    It is the form its version switcher reads: ``dev``, then each release
    series, newest first, the newest marked ``preferred`` and named latest.
    """
    versions: list[dict[str, object]] = [
        {"name": "dev (not released)", "version": DEV, "url": f"{BASE_PATH}/{DEV}/"}
    ]
    for number, release in enumerate(releases):
        entry: dict[str, object] = {
            "name": release.version + (" (latest)" if number == 0 else ""),
            "version": release.version,
            "url": f"{BASE_PATH}/{release.series}/",
        }
        if number == 0:
            entry["preferred"] = True
        versions.append(entry)
    return json.dumps(versions, indent=2) + "\n"


#: The pages ``llms.txt`` lists, under the newest release: title and what
#: each holds. This list is ``main``'s, the pages are the release's: an entry
#: whose page the newest release does not have yet is left out, so a page
#: added on ``main`` (under ``dev/`` only) may be listed here in the same
#: change and shows up in ``llms.txt`` after the next release.
_LLMS_PAGES = (
    ("Docs", "", "Home", "what this version does, and where to read next"),
    ("Docs", "concepts/", "Concepts", "apps, contracts, connectors and modes"),
    ("Docs", "reference/", "API reference", "every name the neolith package exports"),
    (
        "Docs",
        "spec/",
        "Specification",
        "what any implementation does, with an ID for each requirement",
    ),
    ("Docs", "adr/", "Decision records", "why the design is as it is"),
    (
        "Optional",
        "project/",
        "Project",
        "vision, principles, roadmap, open questions and how to contribute",
    ),
    ("Optional", "project/changelog/", "Changelog", "every change, by version"),
)


def llms_file(latest: Release, html: Path | None = None) -> str:
    """``llms.txt``, in the form llmstxt.org describes: the newest release.

    Only the pages of ``_LLMS_PAGES`` that ``html``, the newest release's
    site, has are listed; by default (None), all.
    """
    lines = [
        "# Neolith",
        "",
        "> Neolith lets a Django app run inside a shared process or as its own "
        "service without changing its code. django-neolith is the reference "
        "implementation of its specification.",
        "",
        f"Every page listed here documents release {latest.version}, the newest. "
        f"The development version, built from the main branch of the repository "
        f"and not released, is under {SITE_URL}{DEV}/.",
    ]
    section = ""
    for heading, path, title, holds in _LLMS_PAGES:
        if html is not None and not (html / path / "index.html").is_file():
            continue
        if heading != section:
            lines += ["", f"## {heading}", ""]
            section = heading
        lines.append(f"- [{title}]({SITE_URL}{latest.series}/{path}): {holds}")
    return "\n".join(lines) + "\n"


#: The namespace of a sitemap's elements, as sitemaps.org defines it.
SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"


def indexed_pages(html: Path) -> list[str]:
    """The pages of ``html`` a search engine is to index, by path, sorted.

    Each path is URL-encoded and ends in a slash; the home page's is empty.
    The search page has no content of its own, so it is left out, and so is a
    page whose robots meta says ``noindex``. There are none when ``html`` is
    not a directory.
    """
    found: list[str] = []
    for path in html.rglob("index.html"):
        rel = path.relative_to(html).as_posix()
        if rel == "search/index.html" or not path.is_file():
            continue
        page = _Page()
        page.feed(path.read_text(encoding="utf-8", errors="replace"))
        page.close()
        if not any("noindex" in robots.lower() for robots in page.robots):
            found.append(urllib.parse.quote(rel.removesuffix("index.html")))
    return sorted(found)


def sitemap_file(latest: Release, html: Path | None = None) -> str:
    """``sitemap.xml``, in the form sitemaps.org describes: the newest release.

    It lists the pages of ``indexed_pages`` in ``html``, the newest release's
    site, at their ``X.Y`` address, since ``latest`` redirects; by default
    (None), only the home page, which every release has. It gives no date,
    since the build knows none that is true of one page.
    """
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<urlset xmlns="{SITEMAP_NAMESPACE}">',
    ]
    lines += [
        f"<url><loc>{escape(f'{SITE_URL}{latest.series}/{path}')}</loc></url>"
        for path in ([""] if html is None else indexed_pages(html))
    ]
    return "\n".join([*lines, "</urlset>"]) + "\n"


def not_found_file(latest: Release) -> str:
    """``404.html``: a page that loads nothing, so it reads the same at any depth.

    The Worker serves it for any path under ``BASE_PATH`` with no file, of
    any version, so it carries ``noindex`` but no version's banner.
    """
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>Page not found - Neolith</title>
</head>
<body>
<main>
<h1>Page not found</h1>
<p>No page of the Neolith documentation is at this address. The
<a href="{BASE_PATH}/{latest.series}/">home page of release {latest.version}</a>,
the newest, leads to every part of it. The
<a href="{BASE_PATH}/{DEV}/">development version</a> is not released.</p>
</main>
<footer><p>{FOOTER}</p></footer>
</body>
</html>
"""


def root_files(
    root: Path, releases: Sequence[Release], html: Path | None = None
) -> dict[str, str]:
    """The files at the top of the published site, by name.

    ``html`` is the newest release's site, which ``llms.txt``'s pages must be
    in (see ``llms_file``) and whose pages ``sitemap.xml`` lists (see
    ``sitemap_file``).

    Raises:
        DocsError: ``releases`` is empty.
    """
    if not releases:
        raise DocsError("no release to publish")
    return {
        "_redirects": redirects_file(root, releases[0]),
        "versions.json": versions_file(releases),
        "llms.txt": llms_file(releases[0], html),
        "sitemap.xml": sitemap_file(releases[0], html),
        "404.html": not_found_file(releases[0]),
    }


def redirect_rules(text: str) -> tuple[list[Redirect], list[str]]:
    """Read ``_redirects`` as the Worker does, refusing what this site avoids.

    Each rule is ``source destination code``, with the code 301 or 302. The
    source is a public path under ``BASE_PATH`` that ends in a slash, or in
    ``*``, its only splat, or is another source without its slash; the
    destination is such a path or an ``https``
    URL, and uses ``:splat`` only after a splat. Static rules come first, and
    no source is repeated.

    Returns:
        The rules, and one line per problem.
    """
    rules: list[Redirect] = []
    problems: list[str] = []
    sources: dict[str, int] = {}
    splats = False
    lines = text.splitlines()
    slashed = {fields[0] for fields in map(str.split, lines) if fields}
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        said: list[str] = []
        fields = line.split()
        if len(fields) == 2:
            said.append("no status code")
        elif len(fields) != 3:
            said.append("not source, destination and code")
        source, destination, code = (*fields, "", "")[:3]
        if code and not (code.isdigit() and int(code) in (301, 302)):
            said.append(f"status {code} is not a redirect: use 301 or 302")
        if not (source + "/").startswith(BASE_PATH + "/"):
            said.append(f"{source} is not under {BASE_PATH}/")
        elif "*" in source.removesuffix("*"):
            said.append(f"{source}: a splat only at the end")
        elif not source.endswith(("/", "*")) and source + "/" not in slashed:
            said.append(f"{source} does not end in a slash")
        if not destination.startswith((BASE_PATH + "/", "https://")):
            said.append(
                f"{destination} is neither a path under {BASE_PATH}/ nor a URL "
                "over https"
            )
        if ":splat" in destination and not source.endswith("*"):
            said.append(f"{destination}: :splat without a splat")
        if source.endswith("*"):
            splats = True
        elif splats:
            said.append("a static rule after a splat; static rules come first")
        if source in sources:
            said.append(f"{source} is already a source on line {sources[source]}")
        sources.setdefault(source, number)
        problems += [f"_redirects line {number}: {problem}" for problem in said]
        if not said:
            rules.append(Redirect(source, destination, int(code), number))
    return rules, problems


#: How many redirects ``follow`` takes before it calls the chain a loop.
_HOPS = 5


def follow(rules: Sequence[Redirect], path: str) -> tuple[list[tuple[int, str]], str]:
    """Follow the rules from ``path`` as a browser does.

    Returns:
        Each redirect, as its status and location, and where they end.

    Raises:
        DocsError: The chain is longer than five redirects.
    """
    hops: list[tuple[int, str]] = []
    while not path.startswith("https://"):
        for rule in rules:
            if rule.source.endswith("*"):
                prefix = rule.source.removesuffix("*")
                if path.startswith(prefix):
                    splat = path.removeprefix(prefix)
                    break
            elif path == rule.source:
                splat = ""
                break
        else:
            break
        if len(hops) == _HOPS:
            raise DocsError(f"more than {_HOPS} redirects from {hops[0][1]}")
        path = rule.destination.replace(":splat", splat)
        hops.append((rule.code, path))
    return hops, path


def asset(site: Path, path: str) -> Path | None:
    """The file the Worker serves for the public ``path``, or None.

    A path ending in a slash serves its ``index.html``; any other serves the
    file of that name (a directory gets a redirect to its slash first).
    """
    rel = path.removeprefix(BASE_PATH + "/")
    if rel == path or {".", ".."} & set(rel.split("/")):
        return None
    target = site / rel / "index.html" if rel == "" or rel.endswith("/") else site / rel
    return target if target.is_file() else None


def served(site: Path, path: str) -> Path | None:
    """The page a reader of the public ``path`` gets, or None.

    It is the asset of ``path``; for a path without its slash that has none,
    it is the asset of the path with its slash, to which the Worker's
    ``html_handling = "auto-trailing-slash"`` answers with a 307.
    """
    found = asset(site, path)
    if found is None and not path.endswith("/"):
        found = asset(site, path + "/")
    return found


def old_urls(root: Path) -> list[str]:
    """The URLs the contract keeps: the pages of the site this one replaces.

    Each record, specification and project document of ``root`` is among them
    by its old name, and so is record 0011's name before it was renamed. Each
    is listed with its slash and without it, as the old site answers both.
    ``publish`` passes the newest release's source tree, since ``latest``
    serves its pages: a document added on ``main`` since has no old URL.
    """
    urls = [
        "/neolith/",
        "/neolith/latest/",
        "/neolith/tutorial/",
        "/neolith/how-to/",
        "/neolith/reference/",
        "/neolith/reference/django-host/",
        "/neolith/decisions/",
        "/neolith/spec/",
        "/neolith/decisions/0011-django-ninja-for-contract-endpoints/",
    ]
    for staged in mirror_table(root).values():
        section, _, name = staged.removesuffix(".md").partition("/")
        old = "decisions" if section == "adr" else section
        if name != "index":
            urls.append(f"/neolith/{old}/{name}/")
    return [form for url in urls for form in (url.removesuffix("/"), url)]


#: The files ``root_files`` writes at the top of the site.
ROOT_FILES = ("_redirects", "versions.json", "llms.txt", "sitemap.xml", "404.html")


def root_problems(root: Path, site: Path, latest: Path | None = None) -> list[str]:
    """Check the root files of a published site.

    Args:
        root: The repository root.
        site: The published site.
        latest: The source tree of the newest release, whose pages ``latest``
            serves, so whose documents give ``old_urls``; by default, ``root``.

    Returns:
        One line per problem: a file missing, a bad redirect line, a URL of
        ``old_urls`` or a rule's source that leads to no page, a link of
        ``versions.json``, ``llms.txt`` or ``404.html`` that leads to no page,
        a ``sitemap.xml`` that does not parse, lists no page, or differs from
        the pages it is to list (``_sitemap_problems``),
        no ``noindex`` in ``404.html``, and what the rules of pages the site
        writes refuse in ``404.html`` and ``llms.txt``.
    """
    problems: list[str] = []
    text: dict[str, str] = {}
    home: Path | None = None
    for name in ROOT_FILES:
        try:
            text[name] = (site / name).read_text(encoding="utf-8")
        except FileNotFoundError:
            problems.append(f"{name}: missing")
        except (OSError, UnicodeDecodeError) as error:
            problems.append(f"{name}: cannot be read: {error!r}")
    if "_redirects" in text:
        rules, said = redirect_rules(text["_redirects"])
        problems += said
        starts = [rule.source.removesuffix("*") for rule in rules]
        for url in dict.fromkeys([*old_urls(latest or root), *starts]):
            try:
                _, end = follow(rules, url)
            except DocsError as error:
                problems.append(f"_redirects: {error}")
                continue
            if not end.startswith("https://") and served(site, end) is None:
                problems.append(f"_redirects: {url} leads to {end}, no page")
    if "versions.json" in text:
        urls: list[str] = []
        try:
            versions = _strict_json(text["versions.json"])
            if not isinstance(versions, list):
                raise TypeError("not a list")
            urls = [str(version["url"]) for version in versions]
            (newest,) = [v["url"] for v in versions if v.get("preferred")]
            home = asset(site, str(newest))
        except Exception as error:  # reported, and the rest checked
            problems.append(f"versions.json: cannot be read: {error!r}")
        problems += [
            f"versions.json: {url}, no page" for url in urls if asset(site, url) is None
        ]
    if "llms.txt" in text:
        for link in re.findall(r"\]\(([^)\s]+)\)", text["llms.txt"]):
            path = BASE_PATH + "/" + link.removeprefix(SITE_URL)
            if not link.startswith(SITE_URL) or asset(site, path) is None:
                problems.append(f"llms.txt: links to {link}, no page")
        page = _Page()
        page.feed(escape(text["llms.txt"]))
        page.close()
        problems += _root_site_problems(root, page, "llms.txt")
    if "sitemap.xml" in text:
        release = None if home is None else home.parent
        problems += _sitemap_problems(text["sitemap.xml"], site, release)
    if "404.html" in text:
        pages: dict[str, _Page] = {}
        problems += _file_problems(
            site / "404.html", "404.html", False, {}, pages, frozenset()
        )
        page = pages["404.html"]
        if not any("noindex" in robots.lower() for robots in page.robots):
            problems.append("404.html: no noindex")
        problems += _root_site_problems(root, page, "404.html")
        for href in page.hrefs:
            if not href.startswith("/"):
                problems.append(f"404.html: links to {href}, not a path from the root")
            elif asset(site, href) is None:
                problems.append(f"404.html: links to {href}, no page")
    return problems


def _sitemap_problems(text: str, site: Path, newest: Path | None) -> Iterator[str]:
    """What is wrong with ``sitemap.xml``.

    ``newest`` is the directory of the release ``versions.json`` prefers.
    When that file does not lead to one, ``root_problems`` has said so, and
    the sitemap is not compared with the release's pages (None).
    """
    try:
        # The file this script has just written, not one from outside.
        tree = ET.fromstring(text)  # noqa: S314
    except ET.ParseError as error:
        yield f"sitemap.xml: cannot be read: {error}"
        return
    name = f"{{{SITEMAP_NAMESPACE}}}"
    links = [loc.text or "" for loc in tree.iterfind(f"{name}url/{name}loc")]
    if newest is None:
        pages = None
    else:
        base = f"{SITE_URL}{newest.relative_to(site).as_posix()}/"
        pages = [base + path for path in indexed_pages(newest)]
        if not links:
            yield "sitemap.xml: lists no page"
            return
    for link in links:
        path = BASE_PATH + "/" + urllib.parse.unquote(link.removeprefix(SITE_URL))
        if not link.startswith(SITE_URL) or asset(site, path) is None:
            yield f"sitemap.xml: lists {link}, no page"
        elif pages is not None and link not in pages:
            said = "not a page of the newest release to index"
            yield f"sitemap.xml: lists {link}, {said}"
    for link in pages or []:
        if link not in links:
            yield f"sitemap.xml: leaves out {link}"


def _root_site_problems(root: Path, page: _Page, rel: str) -> list[str]:
    names = people(root)
    named = (
        re.compile(r"(?<![\w@])@?(?:" + "|".join(map(re.escape, names)) + r")\b", re.I)
        if names
        else None
    )
    try:
        before = unreleased(root)
    except DocsError:
        before = True
    return [f"{rel}: {said}" for said in _site_problems(page, rel, before, named, None)]


def publish(
    root: Path = ROOT,
    out: Path = OUT,
    extra: Mapping[str, str] | None = None,
    releases: Sequence[Release] | None = None,
    build_release: Callable[[Release, Path], tuple[Path | None, Path | None, list[str]]]
    | None = None,
) -> Result:
    """Check a development build and the releases, and assemble the site.

    The build is a development build whatever ``__version__`` says: the check
    runs with ``DEVELOPMENT_VARIABLE`` set to "1", and the variable is put
    back after it. Its HTML is copied to ``out/site/dev/`` (without Sphinx's
    ``.buildinfo``). Each release is built with ``build_release`` and its HTML
    copied to ``out/site/<X.Y>/`` the same way. The files of ``root_files``
    are written to ``out/site/``, and ``root_problems`` checks them.

    Args:
        root: The repository root.
        out: Where to build.
        extra: Pages to stage beside the site's, for the tests.
        releases: The releases to publish, newest first; by default, what
            ``fetch_releases`` finds on PyPI.
        build_release: What builds a release's HTML; by default,
            ``release_build`` with the series' ``constraints_file`` of ``root``.

    Returns:
        The site's directory, with the problems of every step.

    Raises:
        DocsError: ``out`` is not a safe place to build.
    """
    out = prepare_out(root, out)
    if build_release is None:

        def build_release(
            release: Release, out: Path
        ) -> tuple[Path | None, Path | None, list[str]]:
            return release_build(release, out, constraints_file(root, release))

    previous = os.environ.get(DEVELOPMENT_VARIABLE)
    os.environ[DEVELOPMENT_VARIABLE] = "1"
    try:
        problems = check(root, out, extra)
    finally:
        if previous is None:
            del os.environ[DEVELOPMENT_VARIABLE]
        else:
            os.environ[DEVELOPMENT_VARIABLE] = previous
    if releases is None:
        releases, said = fetch_releases(project_name(root))
        problems += said
    built: list[tuple[Release, Path | None, Path | None]] = []
    for release in releases:
        html, source, said = build_release(release, out)
        problems += said
        built.append((release, html, source))
    site = out / "site"
    if site.exists():
        shutil.rmtree(site)
    site.mkdir()
    ignore = shutil.ignore_patterns(".buildinfo")
    if (out / "html").is_dir():
        shutil.copytree(out / "html", site / DEV, ignore=ignore)
    for release, html, _ in built:
        if html is not None:
            shutil.copytree(html, site / release.series, ignore=ignore)
    if not releases:
        return Result(site, problems)
    # A newest release that failed to build has no pages: its failure is
    # reported once, not again as each page of llms.txt or as a sitemap
    # that lists none.
    for name, text in root_files(
        root, releases, built[0][1] or out / "no-site"
    ).items():
        (site / name).write_text(text, encoding="utf-8")
    # llms_file leaves out a page the newest release lacks, so a typo in
    # _LLMS_PAGES would pass unseen; a page of the dev build exists, a typo
    # does not.
    # When the dev build made no HTML, check has said so once.
    if (out / "html").is_dir():
        problems += [
            f"llms.txt: {path!r} has no page in the development build"
            for _, path, _, _ in _LLMS_PAGES
            if not (out / "html" / path / "index.html").is_file()
        ]
    problems += root_problems(root, site, built[0][2])
    return Result(site, problems)


def serve(html: Path, port: int) -> None:
    """Serve ``html`` on localhost until interrupted."""
    import functools
    import http.server

    handler = functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(html)
    )
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        print(f"Serving on http://127.0.0.1:{port}/")
        server.serve_forever()


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command; return the exit status: 0 with no problem, else 1."""
    parser = argparse.ArgumentParser(description="Build and check the docs site.")
    parser.add_argument(
        "command", choices=["stage", "build", "check", "serve", "publish"]
    )
    parser.add_argument("--out", type=Path, default=OUT, help="where to build")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    try:
        if args.command == "stage":
            problems = stage(ROOT, args.out).problems
        elif args.command == "build":
            problems = build(ROOT, args.out).problems
        elif args.command == "check":
            problems = check(ROOT, args.out)
        elif args.command == "publish":
            problems = publish(ROOT, args.out).problems
        else:
            result = build(ROOT, args.out)
            for problem in result.problems:
                print(problem, file=sys.stderr)
            serve(result.path, args.port)
            return 0
    except DocsError as error:
        print(error, file=sys.stderr)
        return 1
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"docs: {len(problems)} problem(s)", file=sys.stderr)
        return 1
    print(f"docs: every check passed ({args.command})")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    raise SystemExit(main())
