#!/usr/bin/env bash
# options_scenario 를 별도 저장소 구조로 내보낸다 (git 히스토리 없이 현재 파일만).
#
# 사용법:  bash options_scenario/export_standalone.sh <새 저장소 폴더>
#
# 만들어지는 구조:
#   <폴더>/
#     pyproject.toml          ← 이 스크립트가 생성 (pip install -e . 로 설치, options-scenario 명령)
#     requirements.txt
#     README.md
#     .gitignore              ← 이 스크립트가 생성
#     options_scenario/       ← 파이썬 패키지 (소스 + tests/)
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${1:?새 저장소를 만들 폴더 경로를 인자로 주세요}"

if [ -e "$DEST" ] && [ -n "$(ls -A "$DEST" 2>/dev/null)" ]; then
    echo "[오류] 이미 비어 있지 않은 폴더입니다: $DEST" >&2
    exit 1
fi

MODULES=(__init__ __main__ analysis bs cli data market_calendar report)
TESTS=(__init__ test_analysis test_bs test_calendar test_data)

mkdir -p "$DEST/options_scenario/tests"
for m in "${MODULES[@]}"; do cp "$SRC/$m.py" "$DEST/options_scenario/"; done
for t in "${TESTS[@]}"; do cp "$SRC/tests/$t.py" "$DEST/options_scenario/tests/"; done
cp "$SRC/README.md" "$DEST/README.md"
cp "$SRC/requirements.txt" "$DEST/requirements.txt"

cat > "$DEST/pyproject.toml" <<'EOF'
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "options-scenario"
version = "0.1.0"
description = "US stock option scenario analyzer (comparison/calculation tool, not trading advice)"
readme = "README.md"
requires-python = ">=3.10"
dependencies = ["yfinance>=0.2.50", "pandas>=2.0", "numpy>=1.24"]

[project.optional-dependencies]
test = ["pytest>=7.0"]

[project.scripts]
options-scenario = "options_scenario.cli:main"

[tool.setuptools.packages.find]
include = ["options_scenario*"]

[tool.pytest.ini_options]
testpaths = ["options_scenario/tests"]
EOF

cat > "$DEST/.gitignore" <<'EOF'
.venv/
__pycache__/
*.pyc
.pytest_cache/
*.egg-info/
build/
dist/
# 결과 CSV
output/
EOF

if command -v git >/dev/null 2>&1; then
    git -C "$DEST" init -q
    git -C "$DEST" checkout -q -b main 2>/dev/null || true
fi

echo "내보내기 완료: $DEST"
echo "다음 단계:"
echo "  cd \"$DEST\""
echo "  python3 -m venv .venv && source .venv/bin/activate"
echo "  pip install -e \".[test]\" && pytest -q"
echo "  git add -A && git commit -m \"Initial import of options_scenario\""
