# CAELab Prep

**지금부터 개발할 일은 [Prep 실행 순서](docs/execution-stages.md#execution-order)를 먼저 읽으세요.** 첫 표시 갱신부터 기존 메시 작업·성능·8방식 비교·메셔·재료 적용·Windows·전체 인수까지 순서를 정했습니다. [두 제품의 전체 작업표](https://github.com/pikachu444/caelab-workbench/blob/main/docs/specs/cae-research/IMPLEMENTATION_TASKS_ko.md#whole-backlog)에는 첫 파일·선행·완료 후 다음 작업이 있습니다.

여러 CAE 프로그램에서 재사용할 **공용 개발 자산과 기반**을 개발합니다. 문서·명령·선택·Undo·저장, 단위 입력과 공학 위젯, 디자인 자산·앱 셸·실행형 갤러리를 함께 관리합니다.

## 저장소 역할과 소유 범위 (2026-12-14 통합 방향)

| 저장소 | 정식 소유 범위 (목표 구조) | 현재 단계 / 상태 |
|---|---|---|
| [caelab-mesher](https://github.com/pikachu444/caelab-mesher) | Qt·Radioss 비의존 독립 CAD 메셔 백엔드 (`STEP`/`BREP`/`IGES` → `MSH 4.1`/`2.2`, 보고서 JSON, INP 등) | **Phase 1–3 + GEN-07/08 + #24 완료 (`c80320a`)** (공개 `caelab-mesher` 패키지) |
| **caelab-prep** (이 저장소) | **단일 정식 공용 CAE 코어**, OpenRadioss/OpenCourant 데스크톱 전처리 앱, 8개 프로그램 방식 GUI, **메시 채택·솔버 게이트·Undo 계층** | **UI-1~UI-3 + Track 2 완료** (HyperMesh형 78% 3D 뷰포트·3D 마이크로패널·상세 메시 옵션·`tet_optimizer` 품질 개선·8모드 리본·CalculiX `.inp`·`general_mesher`) |
| [caelab-workbench](https://github.com/pikachu444/caelab-workbench) | 프로젝트·솔버 실행·결과 허브, 전문가 자문, MDO 스튜디오, Windows 통합 배포 묶음 | **Stage 7 예정** (Prep/메셔 통합 배포 허브) |
| [REA-BeidPrep](https://github.com/pikachu444/REA-BeidPrep) | 원제품 동등성 비교·평가 기준 저장소 (`docs/reconstruction`, `scripts/evaluation`, 벤치마크 근거) | **Stage 1 출처 감사 완료** (Stage 3~6 이후 비교 기준 저장소로 전환) |

첫 적용 앱은 **OpenRadioss / OpenCourant용 독립 데스크톱 전처리기**입니다. RAD를 열어 모델과 조건을 편집하고 `.caeprep` 작업문서를 저장하거나 Starter/Engine 입력을 내보냅니다. CAD 원본은 FreeCAD 같은 CAD 도구가 소유하며, Workbench에서 시작한 솔버 실행과 결과 관리는 [CAELab Workbench](https://github.com/pikachu444/caelab-workbench)가 담당합니다.

![실제 Windows Prep 창에서 연 beam·shell·tet 입력](docs/native-windows/2026-11-02-node-move/beam_shell_tet/windows-observed.png)

2026-11-02 게시 코드 `adc9161`에서 저장된 절점 이동 모델을 다시 연 실제 Windows Qt/VTK 앱의 클라이언트 영역입니다. 합성 이미지가 아니며, 제한된 입력 열기·좌표 이동·저장/재열기 흐름의 [화면과 확인 범위](docs/usage.md#node-move-images)를 구분해 안내합니다.

## 재료 연구 기능과 연결하는 개발 작업

시험자료로 구한 계수와 곡선을 열린 Prep 모델에 반영하는 방법은 [구현 작업 안내](docs/material-research-implementation-handoff.md)에 정리했습니다. 기존 편집·저장 기능과 앞으로 추가할 적용 기능을 구분합니다.

전체 기능의 진행상태와 Workbench 담당 개발은 [사용자용 설명](https://github.com/pikachu444/caelab-workbench/blob/main/docs/specs/cae-research/USER_PROGRESS_ko.md)과 [개발 작업표](https://github.com/pikachu444/caelab-workbench/blob/main/docs/specs/cae-research/IMPLEMENTATION_TASKS_ko.md)에서 확인할 수 있습니다.

## 현재 사용할 수 있는 기능

Python 백엔드와 `MeshCandidateDialog`(`CAELab 메시 V3`)에서 STEP/BREP의 곡률 적응 tet, 준비된 곡선 블록의 Hex8/Hex20, 회전형 단차 하우징의 자동 분할 및 V3 Zone Hex/Wedge/Tet 메셔를 사용할 수 있습니다. V3.0은 `Pyramid5`·옥트리 없는 컨포멀/타이드(`TieSurface` `/INTER/TYPE2`·`*TIE`) 생성, 솔버 적합성 게이트 및 `PrepSession` 혼합 요소 채택(`BRICK`/`TETRA4`/`TETRA10`/`SHELL`/`SH3N`)을 지원합니다(CalculiX 전용 `Wedge6` 후보는 3D 미리보기 및 내보내기만 허용). 지원 CAD 조건과 실제 솔버의 요소별 판정은 [메셔 API 사용법](docs/usage.md#cad-mesher-backend)에 있습니다.

별도의 V3 Python API에서 STEP 메시와 솔버 입력을 생성할 수 있습니다. Case 2·3·6·7·8A·8B 검증 결과, 블라인드 CAD 34종 무충돌 게이트, `V3.1+` 확장 로드맵(저장소 통합 계획에 따라 독립 메셔는 `caelab-mesher`로 분리하고 `REA-BeidPrep`은 비교 기준 저장소로 전환하며, 1단계 출처 확인을 통과한 전처리 기능만 본 저장소로 통합)을 문서화했습니다. [V3 측정 결과](docs/mesher-v3-architecture-and-benchmarks.md#v30-stop-line-and-v31-roadmap) · [호출 방법](docs/usage.md#mesher-v3)

| 작업 | 지원 범위 |
|---|---|
| RAD 편집 | INCLUDE 원문 보존, LAW1 재료·shell/solid 단면·PART 관계의 지원 필드 생성·수정 |
| 조건과 케이스 | 곡선, 집합, BCS, CLOAD, INIVEL/TRA, 제한된 INTER/TYPE7, 영속 해석 케이스와 시간·출력 설정 |
| CAD·메시 | Gmsh tri3/tet4와 명시 planar quad/sweep hex8 recipe의 공통 후보 검토·채택·Undo·저장, quad/hex 분할 수·sweep layers 및 [단일 patch의 새 형상 recipe](docs/usage.md#recipe-geometry-fork) 편집과 [채택 recipe 동봉·새 후보 재생성](docs/usage.md#project-recipes), MSH 2.2/4.1 ASCII 가져오기와 [준비된 straight Tet10 opt-in](docs/usage.md#prepared-tet10), 지원 조건 안의 [CAD 후보 검토 교체](docs/usage.md#cad-replacement)·준비된 메시 교체·대상 재연결 |
| 메시 수정 | 닫힌 native 범위의 절점 이동·[연결 셸 모핑](docs/usage.md#shell-node-morph)·[명시 merge](docs/usage.md#node-merge)·[셸 반전](docs/usage.md#shell-normal-flip)·[요소 삭제/새 고립 절점 처리](docs/usage.md#element-deletion)·[요소 PART 소유 이동](docs/usage.md#element-part-ownership), stale 집합의 검토와 [명시 Drop](docs/usage.md#mesh-target-drop). 실제 OS/VTK·물리 응답 확인 범위는 현재 상태에서 구분 |
| 기하 검토 | [제한된 원통 홀·원통/원뿔 blend 후보](docs/usage.md#geometry-features)의 독립 검사, 후보 반경·재료 방향의 접선 증거와 읽기 전용 wireframe 선택. 지원 형상군과 실제 3D 확인 범위는 사용법·현재 상태에서 구분 |
| 문서 | Undo/Redo, `.caeprep` 저장·재열기, RAD 및 Starter/Engine 내보내기 |
| 공용 GUI | 같은 문서·명령을 사용하는 8개 프로그램별 표현, 단위 숫자·벡터·표·곡선 입력, 재료/곡선 갤러리와 부품 카탈로그 |
| 자동화 | 독립 CLI, 열린 GUI에 접속하는 live 제어와 선택 설치 MCP adapter |

Python API에는 [meshing criteria JSON과 최소-edge 감사](docs/usage.md#meshing-criteria)가 있습니다. 독립 minimum을 SDK에 전달하고 실제 출력의 지원 선형 edge를 검사합니다. 일반 형상의 특징 인식·washer ring·fillet 억제·batch/자동 cleanup은 후속입니다.

main에는 **절대좌표 절점 이동의 첫 구현**도 있습니다. 요소 품질과 영향 대상을 미리 검토하고 한 Undo로 적용합니다. 영향 집합을 명시적으로 재검토하기 전에는 native 출력을 막습니다. 다중 자원별 검토 의존성을 보존하며, 하중 시간함수와 작용점 모멘트의 실제 평가는 별도로 확인해야 합니다. 일반 메시 편집 전체의 완료본은 아닙니다.

**Mesh → Move nodes / shell morph…**에서 선택 절점을 같은 변위로 이동하고 연결된 셸 주변을 Rings/Distance·Dome/Cone·Fade로 감쇠시키는 [모핑](docs/usage.md#shell-node-morph)을 사용할 수 있습니다. 분리 메시와 공유 PART·비셸 경계를 보존하고 변경 좌표·품질 검토 후 한 Undo로 적용합니다. 공개 동작을 참고한 자체 구현이며, 원제품 알고리즘 복원이나 Windows 드래그 동등성을 뜻하지 않습니다.

집합 편집의 선택적 **Preview change…**는 명시 절점·요소 멤버의 출처와 변경 전후 조건 대상을 검토한 뒤 한 Undo로 적용합니다. 지원 native 참조 범위에서 하중 계수·접촉의 두 역할·초기속도 중복 대상을 표시합니다. 물리 응답이나 유효 초기상태를 계산하지 않으며, 전체 part 재배정 기능의 완료를 뜻하지 않습니다. 기존 직접 Apply와 새 검토 경로의 [사용 범위](docs/usage.md#group-member-review)를 구분합니다.

**Mesh → Merge nodes with tolerance…**는 제거할 절점과 keeper를 출처별로 직접 고르고 허용 오차·경계 허용·품질·조건 영향을 검토해 한 Undo로 적용합니다. keeper 좌표를 유지하며 영향받은 집합과 그 조건은 명시 재연결 전까지 stale로 남겨 native 출력을 막습니다. 근접 절점의 자동 용접이나 물리 보존을 보장하지 않습니다. 중복 집합 축약 등 [첫 지원 범위와 제한](docs/usage.md#node-merge)을 확인하세요.

재연결에서 같은 현재 절점으로 모이는 링크는 **Allow repeated node targets to form one set → Preview final mapping**으로 원 링크·최종 집합과 조건 계수를 검토한 후보만 적용합니다. 다른 stale 그룹은 자동 승인하지 않습니다.

전체 Radioss 카드, 모든 요소·재료법칙, 일반 재메시의 자동 조건 복구, 임의 all-hex·중립면 생성과 Windows 설치형 배포는 지원 완료 범위가 아닙니다. 8개 표현의 존재는 원제품 전체 기능·품질과의 동등성 검증을 뜻하지 않습니다. 선택적 SolidCraft 준비 adapter는 외부 CAD를 실행하지 않으며 실제 design→STEP 생성 관계는 미확인입니다.

## Windows에서 시작하기

저장소 폴더에서 **`CAELab_Prep_Install_And_Run.bat`를 더블클릭**하세요. 처음 실행할 때 `uv` 또는 Python 3.11~3.13으로 `.venv`를 만들고 GUI·CAD 의존성을 설치한 뒤 Prep을 엽니다. 다음 실행부터는 설치 설정이 같고 환경이 정상이면 기존 환경을 사용합니다. [Python 다운로드](https://www.python.org/downloads/)

PowerShell에서 `./CAELab_Prep_Install_And_Run.bat -CreateShortcut`을 실행하면 바탕 화면에 **CAELab Prep** 바로가기도 생깁니다. `-InstallOnly`는 설치만, `-DryRun`은 실행 계획 확인만 합니다. `-ForceReinstall`은 의존성을 다시 설치하고 `-Console`은 실행 출력을 볼 수 있는 콘솔을 엽니다.

### 수동/개발자 설치

Stage 3B 이후 아래 설치 명령은 Git으로 `caelab-mesher`의 고정 버전(`c80320a`)도 함께 가져옵니다. 기존 환경에서는 같은 명령으로 의존성을 갱신하세요. 별도 메셔 저장소를 복제할 필요는 없습니다.

Python 3.11 이상과 Git을 설치한 뒤 저장소를 엽니다. PowerShell에서 실행합니다. 기존 가상환경이 있다면 새로 만들지 말고 [설치 가이드](docs/usage.md#install-windows)에 따라 환경을 선택하세요.

```powershell
git clone https://github.com/pikachu444/caelab-prep.git
cd caelab-prep
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[gui,cad]"
.\.venv\Scripts\caelab-prep.exe gui
```

처음에는 **File → Open Radioss deck…**으로 RAD를 열거나 **File → New model…**에서 명시적인 단위를 선택합니다. **Save project**는 편집 원본 `.caeprep`를 저장합니다. 솔버 입력은 별도의 **Export Radioss deck…** 또는 **Export Starter and Engine…**으로 작성합니다. Prep 설치에 솔버 EXE는 포함되지 않으며 덱을 열거나 편집하는 데 솔버 설치는 필요하지 않습니다.

## 사용 안내

- [설치·Windows 실행·MODEL/FORM/TEXT 편집·저장·CLI](docs/usage.md)
- [열린 GUI의 live 제어](docs/live-control.md), [MCP 클라이언트 연결](docs/mcp-client.md)
- [8개 프로그램별 표현의 근거와 차이](docs/ui-reference-variants.md)
- [Windows 확인 범위와 실행 기록](docs/native-windows-validation.md)
- [외부 라이브러리와 배포 조건](THIRD_PARTY.md)

## 개발 자료

[제품 목표](DESIGN.md#delivery-goals), [현재 코드 구조](ARCHITECTURE.md), [남은 작업과 완료 기준](CURRENT_STATE.md#remaining-work), [Workbench 소비자 경계](docs/workbench-reuse-plan.md)를 따릅니다. 공용 자산과 갤러리는 정식 개발 산출물이며 다른 제품이 생길 때까지 개발을 미루지 않습니다.

[공용 기반 실행 계획](docs/shared-cae-foundation-plan.md), [GUI 비교 자료](docs/benchmarks/2026-10-30/README.md), [솔버 입력 자산](docs/solver-input-assets/2026-10-30/README.md), [메셔 실증 범위](docs/mesher-feasibility-roadmap.md)는 개발 근거입니다. 사용자 설치·실행 절차는 위 사용 가이드를 이용하세요.

## 라이선스

CAELab Prep은 [Apache License 2.0](LICENSE)으로 배포합니다([NOTICE](NOTICE)). Gmsh·PySide6·VTK 등 외부 구성 요소는 각자의 라이선스를 따르며 [제3자 고지](THIRD_PARTY.md)에 정리합니다.
