#!/bin/sh
# Refresh the hashed requirements files in .github/locks, from the repository
# root:  python -m pip install --group lock && scripts/lock.sh
# uv (pinned in the lock group of pyproject.toml) resolves for every platform
# at once, so one file serves x86-64 and arm64 Linux. A release younger than
# COOLDOWN_DAYS (7) is never picked, so a lock refresh does not take a package
# in its first week; a package the file already pins keeps its pin unless
# pyproject.toml asks for another version (delete a file to re-resolve it).
# Review the diff, then commit it with the change that
# asked for it.
set -eu
days="${COOLDOWN_DAYS:-7}"
cutoff=$(python -c "import datetime as d, sys; print((d.datetime.now(d.timezone.utc) - d.timedelta(days=int(sys.argv[1]))).strftime('%Y-%m-%d'))" "$days")
compile() {
    out="$1"
    shift
    uv pip compile --universal --generate-hashes --exclude-newer "$cutoff" \
        --no-header "$@" -o "$out"
    {
        echo "# Made by scripts/lock.sh with uv: $* (releases up to $cutoff)."
        echo "# Install with: python -m pip install --require-hashes -r $out"
        cat "$out"
    } >"$out.tmp"
    mv "$out.tmp" "$out"
}
# The docs site: the runtime dependencies, the docs group, Django 5.2 and the
# build backend the project installs with, on Python 3.13 or newer (Sphinx 9.2 needs it).
compile .github/locks/docs.txt pyproject.toml .github/locks/docs.in --group docs \
    -c .github/locks/docs-constraints.in --python-version 3.13
# The lint job: ruff, mypy and the stubs, and everything mypy reads (the
# runtime dependencies, the test group and Django 5.2), on the Python mypy
# checks for (python_version in pyproject.toml).
compile .github/locks/lint.txt pyproject.toml .github/locks/lint.in \
    --group lint --group test --python-version 3.12
# The audit tool of the scheduled workflow: the audit group alone, without the
# project's own dependencies, which that workflow installs fresh.
compile .github/locks/audit.txt --group audit --python-version 3.12
# The build tools, on the oldest Python CI and the release use.
compile .github/locks/build-tools.txt .github/locks/build-tools.in \
    --python-version 3.12
