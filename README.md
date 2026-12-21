# PCF_STRESS_ANALYSIS

PCF(Piping Component File) 기반 배관응력해석 프로그램과, ISO 도면 PDF를 PCF로 바꾸는 변환기입니다.

## 내려받기

실행 파일은 [Releases](https://github.com/qune2002AI/PCF_STRESS_ANALYSIS/releases)에 있습니다. 설치 없이 바로 실행됩니다.

| 파일 | 내용 |
|---|---|
| `PCF-Stress_Analysis.exe` | 배관응력해석 프로그램 (PCF 열기 → 아이소 도면, 서포트 편집, ASME B31.3 결과) |
| `ISO2PCF.exe` | ISO 도면 PDF → PCF 변환기. 더블클릭하면 창, 인수를 주면 명령줄로 동작 |
| `PCF.7z` | 프로젝트 전체 압축본 |

## 주요 기능

### 응력해석 (`PCF-Stress_Analysis.exe`)
- PCF 읽기: PIPE, ELBOW, TEE, FLANGE, VALVE, SUPPORT 등
- 선형 정적해석과 ASME B31.3 응력 검토 (지속·팽창·임시 하중)
- 고정 등각(아이소) 화면에 응력 색상, 변위 표시
- 서포트 위치 끌어 옮기기와 종류 변경 후 재해석
- 밸브 무게, 스프링 행거, MDMT, 노즐 하중 표
- CAESAR II 입력 리스트(PDF) → PCF 가져오기 (`stress/caesar_import.py`)

### ISO PDF → PCF 변환 (`ISO2PCF.exe`)
- 벡터 PDF 도면에서 배관 경로, 치수, 노드 번호(버블), 서포트, 밸브를 읽어 PCF 작성
- 두 가지 도면 방식을 자동 판별: 굵은 선으로 그린 배관 / 가는 선과 용접점으로 그린 배관
- 치수가 없는 짧은 구간은 도면 축척으로 추정하고, 변환 결과에 메모로 표시
- 밸브 면간거리가 없으면 카탈로그 값 사용 (GATE, GLOBE, CHECK, BALL, BUTTERFLY)

```powershell
.\ISO2PCF.exe "도면.pdf" -o 출력.pcf --gap 3 --valve-class 300
```

| 옵션 | 설명 |
|---|---|
| `-o` | 출력 PCF 경로. 라인이 여러 개면 `이름-1.pcf`, `이름-2.pcf`로 나눠 저장 |
| `--gap` | 가이드·스토퍼 간격 (mm) |
| `--valve-type`, `--valve-class` | 치수 없는 밸브에 쓸 카탈로그 종류와 Class |
| `--anchors` | 앵커 위치: `start`(기본), `both`, `end`, `none` |
| `--ref` | 비교용 PCF. 구간별로 일치 여부를 출력 |

제한: 스캔(이미지) PDF는 읽지 못합니다. 제어밸브, 스트레이너, 리듀서, 구경 변화는 아직 인식하지 않으므로 변환 결과는 해석 전에 도면과 대조해야 합니다.

## 소스에서 실행

Python 3.11 이상. 응력해석 엔진은 표준 라이브러리만 쓰고, PDF 변환기는 `pymupdf`, `numpy`가 필요합니다.

```powershell
python -m stress.desktop --pcf stress\samples\HOS-80A.pcf
```
```powershell
python -m stress stress\samples\L-bend.pcf --conditions stress\samples\conditions.json
```
```powershell
python -m stress.iso2pcf "도면.pdf" -o 출력.pcf
```
```powershell
python -m stress.selftest
```

## 빌드

```powershell
.\build.cmd
```
`dist\PCF-Stress_Analysis.exe`가 만들어집니다. 변환기는 `iso2pcf_app.py`를 PyInstaller로 묶습니다(`stress\iso_digits.json` 포함).

## 폴더 구성

| 경로 | 내용 |
|---|---|
| `stress/` | 해석 엔진, PCF 읽기, 데스크톱·웹 화면, PDF 변환기 |
| `stress/samples/` | 예제 PCF와 해석 조건 |
| `stress/data/` | 재료 허용응력 표 |
| `tools/` | 예제 생성 스크립트 |
| `iso2pcf_app.py` | ISO2PCF.exe 진입점 |

> ## 후원
> 이 프로젝트가 도움이 되었다면 [GitHub Sponsors](https://github.com/sponsors/qune2002AI)로 응원해 주세요. 후원금은 도면 인식 범위 확대(제어밸브·리듀서·스캔 PDF 등)와 해석 기능 개선에 씁니다.
