#!/bin/sh
set -eu

app_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$app_root"
python - "$1" <<'PY'
import re
import sys

from sqlalchemy import text

from src.models.database import engine

expected = sys.argv[1]
if not re.fullmatch(r"trademeup_test_[A-Za-z0-9]+", expected):
    raise SystemExit("Invalid test database name.")
with engine.connect() as connection:
    if connection.scalar(text("SELECT current_database()")) != expected:
        raise SystemExit("Refusing to run tests outside the temporary database.")
PY

python -m alembic upgrade head >&2
python scripts/db/init_database.py >&2

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
ln -s "$app_root/config" "$scratch/config"
export PYTHONPATH="$app_root${PYTHONPATH:+:$PYTHONPATH}"
cd "$scratch"

status=0
python -m pytest "$app_root/tests" -q --tb=short --color=no -p no:cacheprovider \
    -o junit_family=xunit1 --junitxml=report.xml >&2 || status=$?
[ -s report.xml ] || exit 1
cat report.xml
exit "$status"
