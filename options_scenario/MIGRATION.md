# options_scenario 를 별도 저장소로 옮기기

`options_scenario/` 는 comfyui 의 다른 파일을 하나도 import 하지 않는 독립 패키지라, 파일만 옮기면 됩니다.
새 저장소에서는 `pyproject.toml` 로 설치하고 `options-scenario` 명령으로 실행합니다.

## 1. 옮길 파일 목록

| comfyui 안 위치 | 새 저장소 위치 | 비고 |
|---|---|---|
| `options_scenario/__init__.py` | `options_scenario/__init__.py` | |
| `options_scenario/__main__.py` | `options_scenario/__main__.py` | `python -m options_scenario` 진입점 |
| `options_scenario/cli.py` | `options_scenario/cli.py` | 명령줄 인자·출력 |
| `options_scenario/analysis.py` | `options_scenario/analysis.py` | 필터·시나리오·본전·스큐 계산 |
| `options_scenario/bs.py` | `options_scenario/bs.py` | 블랙-숄즈, IV 역산 |
| `options_scenario/market_calendar.py` | `options_scenario/market_calendar.py` | NYSE 달력, 거래일 시간 |
| `options_scenario/data.py` | `options_scenario/data.py` | yfinance 조회 |
| `options_scenario/report.py` | `options_scenario/report.py` | 표 출력 |
| `options_scenario/tests/*.py` (5개) | `options_scenario/tests/*.py` | `__init__`, `test_analysis`, `test_bs`, `test_calendar`, `test_data` |
| `options_scenario/README.md` | `README.md` (루트) | |
| `options_scenario/requirements.txt` | `requirements.txt` (루트) | |
| — | `pyproject.toml` (루트, 새로 생성) | 패키지 정보, 의존성, `options-scenario` 명령 |
| — | `.gitignore` (루트, 새로 생성) | `.venv/`, `output/`, 캐시 |

**옮기지 않는 것:** `MIGRATION.md`(이 문서), `export_standalone.sh`(내보내기 도구), `.venv/`, `output/`, `__pycache__/`.

패키지 폴더 이름 `options_scenario/` 는 그대로 둡니다. 테스트와 모듈이 `from options_scenario import ...` 로 서로를 부르기 때문입니다.

## 2-A. 방법 A: 스크립트로 내보내기 (간단, 히스토리 없음)

comfyui 루트에서:

```bash
bash options_scenario/export_standalone.sh ~/options-scenario
cd ~/options-scenario
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[test]"
pytest -q                                   # 전부 통과하는지 확인
options-scenario NVDA call 175 2027-01-08   # 실행 확인
git add -A && git commit -m "Initial import of options_scenario"
```

스크립트는 위 표대로 파일을 복사하고, `pyproject.toml`·`.gitignore` 를 만들고, `git init` 까지 합니다.
대상 폴더가 비어 있지 않으면 아무것도 하지 않고 멈춥니다.

## 2-B. 방법 B: git 히스토리까지 가져가기

`git filter-repo`(별도 설치: `pip install git-filter-repo`)로 이 폴더의 커밋만 남깁니다.
**반드시 새로 clone 한 사본에서** 하세요. filter-repo 는 저장소를 되돌릴 수 없게 다시 씁니다.

```bash
git clone --branch ccr-303e3181-abin8p --single-branch <comfyui 저장소 URL> options-scenario
cd options-scenario
git filter-repo --path options_scenario/          # options_scenario/ 관련 커밋만 남김
git branch -m main

# 루트 파일 배치: README/requirements 를 루트로, 내보내기 도구는 삭제
git mv options_scenario/README.md README.md
git mv options_scenario/requirements.txt requirements.txt
git rm -q options_scenario/MIGRATION.md options_scenario/export_standalone.sh

# pyproject.toml, .gitignore 는 방법 A 스크립트로 임시 폴더에 만든 것을 복사
bash <comfyui 경로>/options_scenario/export_standalone.sh /tmp/opt-export
cp /tmp/opt-export/pyproject.toml /tmp/opt-export/.gitignore .
git add -A && git commit -m "Restructure as standalone package"
```

## 3. GitHub 에 올리기

GitHub 에서 빈 저장소(README 없이)를 만든 뒤:

```bash
git remote add origin git@github.com:<계정>/options-scenario.git
git push -u origin main
```

## 4. comfyui 쪽 정리 (옮긴 뒤 선택)

```bash
git rm -r options_scenario
# .gitignore 에서 options_scenario 용으로 추가한 줄 삭제: "output/", ".pytest_cache/", ".venv/"
```

## 참고

- Python 3.10 이상. `zoneinfo` 는 리눅스의 시스템 시간대 DB(`tzdata`)를 씁니다. 대부분 기본 설치돼 있고,
  없다는 오류가 나면 `sudo apt install tzdata` 또는 `pip install tzdata`.
- 설치 없이 `python3 -m options_scenario ...` 로도 계속 실행할 수 있습니다 (새 저장소 루트에서, 의존성은 `pip install -r requirements.txt`).
