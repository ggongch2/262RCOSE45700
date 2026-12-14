# P1. 강남역 자율주행차 승하차(PUDO) 지점 도출

실전SW프로젝트 (카카오모빌리티 × 고려대). 강남역 반경 500m의 도로변 후보를 지도 데이터로 판정하고, 운영자가 근거를 검토해 승인·반려하는 v0 프로토타입입니다.

## 빠른 시작: 담당자 화면 켜기

처음 한 번은 1~4단계를 모두 하고, 그다음부터는 5단계만 하면 됩니다. 명령은 모두 **저장소 폴더**(`pyproject.toml`이 있는 곳)에서 실행합니다. Windows PowerShell 기준이며, macOS·Linux는 괄호 안의 명령을 씁니다.

**1. 코드 받기**

```powershell
git pull
```

**2. 데이터 넣기**

팀 드라이브의 `PUDO_data_YYYYMMDD.zip`을 저장소 폴더에 두고 압축을 풉니다. 저장소 폴더 바로 아래에 `data\` 폴더가 생겨야 합니다(`PUDO_data_...\data\`처럼 한 단계 더 들어가면 안 됩니다). 공유 묶음에는 수집한 원본만 들어 있고, 후보와 측정값은 4·5단계에서 만듭니다.

추가 데이터가 별도 파일로 제공되면 기존 `data/` 폴더에 아래 경로대로 넣습니다. 기존 지도와 시설 레이어도 함께 필요합니다.

| 데이터 | 저장 위치 | 사용처 |
|---|---|---|
| 1:1000 수치지형도 | `data/map1000/<도엽>/` | 승하차 후보 생성, H1 교차점, 교차로 이름, 도로 중심선 기준 같은 쪽 판별 |
| 서울시 버스정류소 위치정보 | `data/seoul_bus_stops.geojson` | H3 거리 판정과 정류장 이름 추천에 같은 목록 사용 |
| 도로명주소 전자지도 (강남구·서초구, EPSG:5179) | `data/raw/juso/` 아래에 지역별 압축 해제 | `TL_SPBD_ENTRC` 출입구, `TL_SPBD_BULD` 건물명·번호·외곽, `TL_SPRD_MANAGE` 도로명. SHP와 DBF 파일을 원래 폴더 구조대로 유지 |
| 소상공인시장진흥공단 서울 상가정보 | `data/raw/sbiz/소상공인시장진흥공단_상가(상권)정보_서울_*.csv` | 같은 도로 쪽 25m 이내 상가 이름 추천 (선택) |
| VWorld 장소 (은행·관공서·사옥) | `data/raw/vworld_place/vworld_places_gangnam.json` | POI명 추천: 도로 쪽 건물에 든 은행 지점·관공서·사옥 이름. `python -m pudo download`가 VWorld 키로 수집 (선택) |
| 카카오 가능 지점 (로드뷰 검증) | `data/kakao_ok_points.geojson` | 화면의 "카카오 가능 지점" 레이어로 겹쳐 보기만 함. 판정에는 안 씀 (선택). 고치면 서버만 다시 켜면 됨 |
| OSM 지하철 출구 | `data/osm_poi_gangnam.json` | 지하철 출구 위치·번호 추천 (선택). 없으면 `python -m pudo download --poi-only`로 수집 |

새 데이터를 넣었으면 4단계부터 실행합니다. 자료별 출처와 세부 조건은 [데이터 출처](docs/data-sources.md)를 참고하세요.

**3. 설치 (처음 한 번)**

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1          # (macOS·Linux: source .venv/bin/activate)
python -m pip install -e .
```

- 성공하면 프롬프트 앞에 `(.venv)`가 붙습니다. **터미널을 새로 열 때마다 `.venv\Scripts\Activate.ps1`을 다시 실행**해야 합니다. 이걸 빼먹으면 `No module named 'numpy'` 같은 오류가 납니다.
- `Activate.ps1`이 "스크립트를 실행할 수 없습니다"로 막히면 `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`를 한 번 실행한 뒤 다시 시도합니다.
- Python 3.11 이상이 필요합니다(`python --version`).

**4. 후보 만들기 (데이터를 새로 받았을 때 한 번)**

```powershell
python -m pudo candidates
python -m pudo check              # data\ 파일이 모두 "있음"인지 확인
```

**5. 화면 켜기**

```powershell
python -m pudo serve
```

브라우저가 `http://127.0.0.1:8000`으로 자동으로 열립니다. 처음 켤 때(후보를 새로 만든 뒤 포함)는 후보별 측정값을 계산하느라 30초쯤 걸립니다. 끌 때는 터미널에서 `Ctrl+C`를 누릅니다. 이 주소는 자기 컴퓨터에서만 열립니다.

### 화면에서 하는 일

- **적용 규칙**: 체크를 끄면 그 규칙(교차로, 횡단보도, 어린이보호구역, 보도 등)을 빼고 다시 판정합니다. 끈 규칙 때문에 막혀 있던 곳은 굵은 테두리 초록 점으로 표시되고, 판정 필터의 "규칙 해제로 가능이 된 곳"으로 모아 볼 수 있습니다.
- **기준값 바꾸기**: 펼쳐서 거리 기준(횡단보도 10m, 소화전 5m, 통과 폭 5.5m 등)을 바꾸면 Python이 바로 다시 판정합니다. 바꾼 칸은 파란 테두리로 표시되고, "기본값으로"로 되돌립니다.
- **현재 조건 HTML 저장**: 지금 조건의 결과를 서버 없이 열리는 파일 하나로 내려받습니다. 결과를 팀원이나 멘토에게 보낼 때 씁니다.
- 지도의 점을 누르면 항목별 값·기준·결과와 불가·확인 사유가 나옵니다. 승인·반려·메모는 그 브라우저에 저장되고 "GeoJSON 내보내기"로 파일에 담깁니다.

- **POI명 설정**에서 같은 도로 쪽의 기준점을 최대 5개까지 볼 수 있습니다. 후보를 선택하면 지도에 기준점과 연결 구간이 표시됩니다. 실제 출입구를 로드뷰에서 확인하고 **이름 저장**을 누르면 지도에서 표시되는 이름이 바뀝니다. 후보가 없는 곳은 지점 코드를 쓰거나, 같은 보도에서 접근할 수 있음을 직접 확인한 기준점의 이름을 입력할 수 있습니다. 이름은 브라우저에 저장되고 GeoJSON과 현재 조건 HTML에도 담깁니다.
- POI 후보는 지하철 출구, 버스정류장, 건물·시설, 상가, 도로명주소, 교차로, 소화전·횡단보도 순으로 추천합니다. 같은 유형에서는 가까운 기준점이 먼저 나오며, 상가 이름을 저장하려면 이 도로 쪽에서 간판이나 출입구를 확인해야 합니다.

`web/pudo_v0_standalone.html`(또는 저장한 결과 HTML)을 그냥 열면 서버 없이 결과를 볼 수 있습니다. 이때는 규칙 켜고 끄기만 되고 기준값은 바꿀 수 없습니다.

## 개발 환경

설치는 위 3단계와 같습니다. `python -m pudo check`는 API 키 설정 여부와 필요한 파일의 존재 여부만 출력합니다. 키 값은 출력하지 않고, 외부 API를 호출하지 않습니다. 테스트는 `python -m unittest discover -s tests`로 실행합니다.

### API 키

API 키는 데이터를 새로 수집할 때(`python -m pudo download`, `streetview`, `mapillary`)만 필요합니다. 화면을 켜고 판정하는 데는 필요 없습니다. 

```dotenv
google_api=...
mapillary_api=MLY|...
vworld_api=...
data_go_kr_api=...
```

| 서비스 | 환경변수 이름 | 기존 env 이름 |
|---|---|---|
| Google Street View | `GOOGLE_MAPS_KEY` | `google_api` |
| Mapillary | `MLY_TOKEN` | `mapillary_api` |
| VWorld | `VWORLD_API_KEY` | `vworld_api` |
| 공공데이터포털 (어린이보호구역 표준데이터) | `DATA_GO_KR_API_KEY` | `data_go_kr_api` |

VWorld 키는 지도 다운로드에, 공공데이터포털 키(일반 인증키 Decoding)는 어린이보호구역 지정 시설과 경찰청 보호구역 경계 수집에 사용합니다. 공공데이터포털 키가 없으면 해당 파일만 건너뜁니다. 팀 드라이브의 데이터 묶음을 쓰면 키 없이 판정까지 실행할 수 있습니다.

### 지도 데이터 준비

루트 `env`에 VWorld 키를 넣은 뒤 다음 명령으로 지도 입력을 준비합니다. 

```bash
python -m pudo download
```

OSM 도로망, VWorld 도시계획시설 도로·표준노드와 정밀도로지도를 수집합니다. `env`에 공공데이터포털 키(`data_go_kr_api`)가 있으면 어린이보호구역 지정 시설 목록과 경찰청 보호구역 경계(강남구·서초구)도 받습니다. OSM은 후보 생성 대상 차도만 남기며 보행로 접속부를 차량 교차로에 포함하지 않습니다. 시설·규제 레이어는 저장소 `data_preview/gangnam_preview.html`에 내장된 기존 스냅샷을 복원합니다. 시설 레이어는 이번 실행에서 최신 API로 갱신한 데이터가 아닙니다. 어린이보호구역 구간 복원에 쓰는 서울시 T-GIS 안전표지(OA-15540)와 노면 문자표시(OA-15535)는 서울 열린데이터광장에서 키 없이 원본 shp를 받아 강남역 주변만 WGS84로 변환해 저장합니다. 수집 시점·출처·건수·파일 해시는 `data/download_manifest.json`에 기록합니다. 이미 존재하는 파일은 유지하고, `--refresh`를 명시하면 다시 수집합니다. 

```text
data/
├── osm_roads_gangnam.json
├── layers_gangnam.json
├── vworld_moct_nodes_gangnam.geojson
├── hdmap/
│   ├── lt_l_a2link.geojson
│   └── lt_l_b2surfacelinemark.geojson
└── tgis/
    ├── A064_P_signs.geojson
    └── A054_P_text_marks.geojson
```

후보 생성에는 `data/map1000/`(1:1000 수치지형도, 사람이 내려받은 자료라 공유 zip으로 받음)이 필요하며, 그 도로중심선과 차도 끝으로 후보를 만듭니다. 판정에는 후보 파일, 시설 레이어가 필요하고 (도로는 1:1000, OSM 도로망은 후보의 일방통행 진행 방향에만 씀), 정밀도로지도와 거리뷰 메타데이터는 있으면 함께 사용합니다.

과거 거리뷰 메타데이터는 후보 ID와 조회 좌표가 모두 맞을 때만 연결합니다.

## 실행

```bash
python -m pudo candidates   # → data/candidates_v1.geojson
python -m pudo prepare      # 준비: 후보별 측정값 → data/prepared/ (판정 없음)
python -m pudo pipeline     # 기본 조건 판정 → data/pudo_v0.geojson, web/pudo_v0_data.js, 단독 데모 HTML
python -m pudo serve        # 담당자 화면: 조건을 바꿔 가며 판정 (127.0.0.1 전용)
python -m pudo evaluate     # 정답 지점(카카오 가능 지점)과 판정 비교 (성능 평가)
```

처리는 세 단계로 나뉩니다. **수집**(`download`)은 원본을 받고, **준비**(`candidates`, `prepare`)는 후보 위치와 후보별 측정값(시설까지 거리, 보호구역 안/밖, 차로·폭 등)을 구하며, **판정**(`pipeline`)은 측정값에 기준값(`pudo/config.py`의 `TH`)과 규칙을 적용합니다. 준비는 기준값을 쓰지 않고, 데이터에 없는 값은 가정하지 않고 모름으로 둡니다. `pipeline`·`server`는 측정값이 없거나, 입력보다 오래되었거나, 측정 코드가 바뀌었을 때 준비를 다시 하며 이때 후보 목록(`candidates_v1.geojson`)도 새로 만듭니다.

사진 판독 결과가 있으면 `--photo-results`로 함께 넣습니다. 파일은 [`schemas/photo-observations.v1.schema.json`](schemas/photo-observations.v1.schema.json) 형식을 따라야 하며, 파이프라인은 모델을 호출하지 않고 이 파일만 읽습니다. 관측값은 신뢰도가 `--photo-min-confidence`(기본 0.8, 임시 운영값) 이상일 때만 판정에 반영합니다.

```bash
python -m pudo pipeline --photo-results photo_results.json
```

데이터가 없으면 누락된 파일과 복원 방법을 안내합니다. 아래 명령은 외부 API를 호출하므로 필요한 작업에서만 실행합니다.

```bash
python -m pudo streetview data/candidates_v1.geojson
python -m pudo streetview --demo
python -m pudo mapillary
```

Google은 기본적으로 메타데이터만 조회합니다. 이미지를 요청하려면 `--fetch-images`를 명시합니다. 결과는 기본적으로 저장소의 `sv_out/`에 저장하며 `--out`으로 변경할 수 있습니다. Mapillary의 `--out`은 GeoJSON 파일 경로를 받습니다.

### 성능 평가

`python -m pudo evaluate`는 `data/kakao_ok_points.geojson`(카카오에서 승하차 가능으로 뽑아 로드뷰로 검증한 지점, 팀 드라이브)을 정답으로 두고 기본 조건 판정과 비교합니다. 정답 지점마다 점 7m·선 5m 안의 후보를 좌표로 다시 찾으므로, 후보를 새로 만들어 ID가 바뀌어도 평가할 수 있습니다. 분석 구역(반경 500m) 밖 지점은 따로 셉니다.

- 가능으로 찾은 지점 비율, 가능 또는 확인 필요(운영자 검토로 찾을 수 있음) 비율
- 사용자가 로드뷰로 가능 확인한 후보(`user_check`)의 판정 분포
- 불가 지점을 막은 규칙, 규칙을 하나씩 더 끄면 바뀌는 결과

```bash
python -m pudo evaluate                          # 보고서를 화면에 출력
python -m pudo evaluate --rules-off H5 --out eval.md   # H5를 끈 조건으로 평가하고 Markdown 저장
python -m pudo evaluate --reference my_points.geojson  # 같은 형식의 다른 정답 파일
```

### 로드뷰 정차 판독 (선택, GPU 필요)

`python -m pudo serve --vlm`으로 켜면 후보 상세 화면에 「정차 판독」 버튼이 생깁니다. 누르면 그 후보의 카카오 로드뷰를 도로 정면으로 캡처하고, Qwen3.5-9B(4bit)가 사진을 보고 네 항목에 답한 뒤 Python이 순서대로 판정합니다 (`pudo/vlm/`).

1. 보도: 차도 옆에 사람이 설 보도 바닥이 있는가
2. 연석에 붙은 고정 장애물: 연석을 따라 이어진 화단·난간·벽·가드레일이 승객을 막는가 (보도 뒤 건물 쪽 시설, 이동식 바리케이드·콘은 제외)
3. 주차장 입구: 후보 앞이 차량 출입구인가
4. 연석 앞 차선: 황색 실선·복선이면 불가 (사진 색 측정이 분명하면 모델 답보다 우선)

결과는 가능 / 불가 / 판단 불가이며, GIS 판정은 바꾸지 않고 상세 화면에 따로 보여 줍니다. 판독 1회는 약 30초입니다 (Tesla T4, 서버를 켠 뒤 첫 판독은 모델 로딩 시간이 더해짐).

`--vlm` 없이 실행하면 아래 준비물이 필요 없고 화면도 지금과 같습니다.

- GPU (CUDA), 로컬 모델 폴더 `models/Qwen3.5-9B` (자동 다운로드하지 않음. 다른 위치면 `--vlm-model` 또는 `PUDO_VLM_MODEL_PATH`)
- `.env`의 `KAKAO_MAPS_JS_KEY` (카카오 지도 JavaScript 키)
- 추가 패키지: `python -m pip install -r requirements-vlm.txt` 후 `python -m playwright install chromium` (torch는 CUDA 빌드를 먼저 설치)

```bash
python -m pudo serve --vlm --no-browser                     # 정차 판독 켜기
python -m pudo serve --vlm --save-diagnostics               # 모델에 넣은 사진·원본 응답도 저장
```

판독 기록은 `runtime/vlm/`(git 제외)에 쌓입니다: `results/`(1회 1파일), `qwen_results.json`(후보별 최신 결과), `logs/`.

기존 `python scripts/make_candidates.py`, `python scripts/pipeline_v0.py`, `python scripts/streetview_fetch.py`, `python scripts/mapillary_coverage.py` 명령도 유지됩니다.

## 구조

```text
pudo/             Python 구현
  config.py       경로, API 키 로딩, 판정 임계값 TH
  geo.py          공통 좌표 변환·거리 계산
  download.py     OSM·VWorld 지도 수집, 시설 스냅샷 복원
  candidates.py   도로변 후보 생성 (1:1000 차도 끝, 일방 진행 방향만 OSM)
  datasets.py     준비 입력 로딩 (지도·후보·거리뷰 메타데이터 → MapData)
  zones.py        어린이보호구역 구간 복원
  measure.py      준비: 후보별 측정값 (지리 계산, 기준값 미사용)
  rules.py        판정: 측정값 + 기준값 + 규칙 → 가능/확인 필요/불가
  vision.py       사진 판독 결과 검증과 판정 병합 (모델 호출 없음)
  export.py       GeoJSON·웹 파일 저장과 요약
  pipeline.py     측정값 로딩(필요하면 준비) → 판정 → 출력
  evaluate.py     정답 지점(카카오 가능 지점)으로 판정 성능 평가
  server.py       담당자 화면 로컬 서버 (화면의 조건 → rules.py 판정 → 결과)
  streetview.py   Google 거리뷰 조회
  mapillary.py    Mapillary 커버리지 조사
  __main__.py     통합 CLI
scripts/          기존 실행 명령을 유지하는 진입점
web/              운영자 화면 및 데이터 내장 데모
data_preview/     원본 지도 레이어 확인 화면
sv_out/           커버리지 조사 결과 및 검토 자료
data/             원본·중간 지도 데이터 (Git 제외)
docs/             기획안 및 데이터 기술 스펙
schemas/          사진 판독 결과 입력 JSON Schema
tests/            설정 및 실행 회귀 검증
```

자세한 범위와 판단 기준은 [전체 기획안](docs/기획안_초안_P1_PUDO.md), 데이터 구성은 [데이터 기술 스펙](docs/기획안_⑤_데이터기술스펙.md)을 참고하세요.

실제 파일의 필드·좌표 순서·결측값·모드별 출력과 통합되지 않은 단계는 [현재 파이프라인 데이터 계약](docs/pipeline-schema.md)에 정리했습니다. 현재 v0의 단계 간 연결은 검증했으며 전 단계 공통 스키마의 런타임 검증은 아직 없습니다.

## 현재 구현 범위와 검증

지도 기반 후보 생성·판정, 운영자 검토, GeoJSON 내보내기가 구현되어 있습니다. 사진 판독 결과를 받아 판정에 합치는 입력 계약도 구현되어 있습니다. 사진에서 이 결과를 만드는 VLM 판독 단계는 후속 작업입니다. 정답셋 평가는 카카오 가능 지점 기준으로 `python -m pudo evaluate`에서 합니다(위 [성능 평가](#성능-평가)). 

교차로(H1)는 도로교통법 제32조 1·2호대로 교차로 안과 교차로 가장자리 5m를 금지하며, 교차로 면은 1:1000 도로선·차도 폭과 표준노드링크 교차로 점으로 만든 근사값입니다. 안전지대(H7)는 정밀도로지도와 1:1000 안전지대 면을 함께 봅니다. 어린이보호구역(H6, 제32조 8호)은 경찰청 보호구역 경계(`data/child_zones_police.json`)로 판정하며, 경계 7m 안과 T-GIS 표지와 어긋나는 곳은 확인 필요로 둡니다. 경계 파일이 없으면 T-GIS 표지(시작·해제)와 노면 문자표시로 도로 구간을 복원한 추정값을, T-GIS 파일도 없으면 학교 반경 300m 규칙을 씁니다. 공공데이터포털 어린이보호구역 지정 시설 목록이 있으면 시설 주변 도로를 표지 근거 없는 지정 시설 주변으로 보고 확인 필요로 둡니다. 규제선(H5)은 그 지점을 덮는 가장 최신 자료 하나(정밀도로지도 → 2023 서울시 차선 목록 → 2021 서울시 선 순서)로 판단합니다. 택시승강장(H8)은 서울시 택시승차대 목록(`data/taxi_stands.xlsx`)의 승차대에서 같은 쪽 도로를 따라 택시 1대(6m) 안을 불가, 2대(12m) 안을 확인 필요로 둡니다(정차 구간 길이는 자료에 없음). 이면도로(H9)는 멘토링 피드백(자율주행은 대로변만 운행, 이면도로는 폭과 상관없이 제외)에 따라 1:1000 도로명이 '길'(도로명주소법 시행령 제6조의 대로·로가 아닌 도로)이면 불가, 도로명이 없으면 확인 필요로 둡니다. 카카오 가능 지점 중 테헤란로8길 4곳도 이 규칙으로 불가가 되므로, 화면에서 H9를 끄고 비교할 수 있습니다. 통과 폭(P1)은 1:1000 수치지형도(`data/map1000/`)의 차도 폭(도로폭 − 보도 폭)을 먼저 보고(일방 5.5m, 양방 8.5m 이상), 차도 폭을 모를 때만 차로 수(편도 2차로 이상·일방통행)로 판단하며, 없는 곳은 정밀도로지도·OSM 차로 수와 지적도 폭·도시계획시설 도로 등급의 법정 최소 폭을 씁니다. 보도(A1)는 1:1000 보도 면을 근거로 보여 주되 확정은 사진(로드뷰)으로 합니다. 보호구역 구간 안은 항상 불가입니다. 차로 수와 보도는 자료가 없으면 가정하지 않고 모름(확인 필요)으로 둡니다. 임계값은 `pudo/config.py`의 `TH`에서 관리합니다.

```bash
python -m unittest discover -s tests -v
```

## 데이터 출처와 라이선스

| 데이터 | 제공 | 라이선스 |
|---|---|---|
| 횡단보도 · 버스정류소 · 소방용수시설 · 교통안전시설(규제선·표지·노면 문자표시) | 서울 열린데이터광장 (서울특별시) | 공공누리 1유형 (출처 표시) |
| 어린이보호구역 표준데이터 | 공공데이터포털 | 공공누리 (출처 표시) |
| 도로망 | © OpenStreetMap contributors | ODbL |
| 연속지적도 · 정밀도로지도 | 국토교통부 VWorld, 국토지리정보원 | 공공누리 1유형 (출처 표시) |
| [상가(상권)정보 · 서울](https://www.data.go.kr/data/15083033/fileData.do) | 소상공인시장진흥공단 (공공데이터포털) | 이용허락범위 제한 없음 |
| 거리뷰 메타데이터 | Google Maps Platform | 파노라마 ID만 저장. 촬영일·파노라마 좌표는 저장하지 않음 |
| 거리뷰 메타데이터 | Mapillary | CC BY-SA |

