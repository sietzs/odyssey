<div align="center">

# ✦ Odyssey Workspace

**브라우저에서 쓰는 셀프 호스팅 AI 코딩 에이전트 워크스페이스**

편집기 · 파일 탐색기 · 터미널 · 도구를 쓰는 에이전트를 하나의 웹 UI에 담았습니다.
로컬 vLLM(Qwen)부터 OpenAI · Anthropic까지 모델을 바꿔 끼울 수 있고, `docker compose up` 한 줄로 뜹니다.

![Next.js](https://img.shields.io/badge/Next.js_16-000?logo=nextdotjs&logoColor=white)
![React](https://img.shields.io/badge/React_19-20232a?logo=react&logoColor=61dafb)
![TypeScript](https://img.shields.io/badge/TypeScript-3178c6?logo=typescript&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Python](https://img.shields.io/badge/Python_3.12-3776ab?logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker_Compose-2496ed?logo=docker&logoColor=white)

![Odyssey 메인 화면](https://github.com/user-attachments/assets/aba000c1-6736-41dc-9b48-cd88e18e5ccc)

</div>

## 화면

| 통합 터미널 | 작업 환경 설정 |
|---|---|
| ![터미널](https://github.com/user-attachments/assets/82ffbc10-e946-4c86-b03a-dee6e3296115) | ![설정](https://github.com/user-attachments/assets/94fec87a-4bb9-4d36-a2d7-af0e6dc89a7a) |

## 주요 기능

### 🧭 에이전트 (항해사)
- **도구 호출 루프** — `read_file` · `write_file` · `apply_patch` · `search_text` · `run_command` · `git_status/diff` · `web_search` · `browser` 등을 모델이 직접 호출하며 작업
- **3단계 실행 권한** — 매번 승인 / 일부 승인(위험 작업만 확인) / 완전 자동. 삭제·외부 명령·보안 설정 파일 변경은 승인 대기
- **패치 되돌리기 · 실행 중 추가 지시(steer) · 취소** — 진행 중인 작업에 끼어들어 방향을 바꿀 수 있음
- **`/goal` 모드** — 목표를 주면 완료될 때까지 스스로 반복 진행
- **산출물 생성** — 대화 중 차트(ECharts), Word · Excel · PowerPoint 파일 생성
- **SSE 스트리밍** — 추론·도구 호출 과정을 실시간으로 표시

### 🛠 워크스페이스
- 코드 편집기(탭, 줄 번호, 저장 상태), 파일 탐색기(생성·이동·복사·삭제), 빠른 열기(`Ctrl+P`), 전체 검색
- 통합 터미널(Bash / 셸 프로필 선택)
- **SSH 원격 워크스페이스** — 원격 서버 폴더를 로컬과 같은 방식으로 열기
- MCP 서버 · Git 플러그인 연동

### 🔌 모델 공급자
| 공급자 | 방식 |
|---|---|
| Local (vLLM 등) | OpenAI 호환 Chat Completions 스트리밍 |
| OpenAI | Responses API (reasoning effort 지원) |
| Anthropic | Messages API (tool use, effort 지원) |

공급자별 메시지·도구 스키마 변환을 `be/app/model_providers.py` 한 곳에서 처리해, 에이전트 루프는 공급자를 몰라도 됩니다.

## 아키텍처

```mermaid
flowchart LR
  U[브라우저] -->|:6868| FE[frontend<br/>Next.js 16]
  FE -->|/api 프록시| BE[backend<br/>FastAPI · uvicorn]
  BE -->|SSE 이벤트| FE
  BE --> LLM[(모델 서버<br/>vLLM · OpenAI · Anthropic)]
  BE --> SERP[openserp<br/>웹 검색]
  BE --> WS[/workspace<br/>호스트 폴더 bind mount/]
  BE --> SSH[원격 서버<br/>SSH]
  BE --> DB[(agent-data 볼륨<br/>세션 · 설정)]
```

- **보안 경계**: 에이전트는 `AGENT_WORKSPACE_ROOT`로 마운트된 폴더 안에서만 동작하고, 민감 경로 접근·파괴적 명령은 별도 판정 후 승인을 요구합니다. 포트는 모두 `127.0.0.1`에만 바인딩됩니다.
- **경로 변환**: 사용자가 붙여넣은 Windows/호스트 경로를 컨테이너 경로로 안전하게 변환합니다(`hostpaths.py`).

## 기술 스택

| 영역 | 사용 기술 |
|---|---|
| Frontend | Next.js 16 (App Router), React 19, TypeScript, ECharts |
| Backend | FastAPI, httpx, uvicorn, Playwright, python-docx/pptx, openpyxl |
| Infra | Docker Compose, uv, openserp |

## 빠르게 실행하기

Docker Desktop만 있으면 됩니다(Windows는 Linux containers 모드).

```sh
cp .env.example .env      # 모델 서버 주소·키를 채우세요
docker compose up -d --build
```

http://localhost:6868 을 여세요. 기본 포트는 6868(UI) · 6869(SSH 원격 화면) · 7575(백엔드)입니다.

<details>
<summary><b>설정 상세 (작업 폴더, 다른 드라이브, 포트 변경)</b></summary>

### 작업 폴더
`AGENT_WORKSPACE_ROOT`에 지정한 PC 폴더가 컨테이너의 `/workspace`로 연결됩니다.

```dotenv
# Windows 예시: 슬래시를 사용하세요.
AGENT_WORKSPACE_ROOT=D:/projects
# macOS/Linux 예시
# AGENT_WORKSPACE_ROOT=/home/me/projects
```

로컬 PC의 모델 서버는 컨테이너에서 `localhost` 대신 `host.docker.internal`로 연결하세요.

### 다른 드라이브(D: 등)
기본 루트 밖의 폴더를 열면 `FOLDER_NOT_MOUNTED` 오류가 납니다. 추가 루트를 최대 3개까지 지정할 수 있습니다.

```dotenv
AGENT_EXTRA_ROOT_1=D:/git
```

### 포트 충돌
```dotenv
ODYSSEY_BACKEND_PORT=7580
ODYSSEY_FRONTEND_PORT=6870
ODYSSEY_REMOTE_FRONTEND_PORT=6871
```

### 실행 · 중지 · 기록
- Windows 자동 실행: `powershell -ExecutionPolicy Bypass -File scripts/start.ps1`
- macOS/Linux 자동 실행: `sh scripts/start.sh`
- 로그: `docker compose logs --tail 100` · 중지: `docker compose down`
- 대화와 설정은 `agent-data` 볼륨에 저장됩니다. `docker compose down -v`는 기록을 삭제합니다.
- SSH 키는 `ssh/` 폴더에 넣으세요(저장소에는 포함되지 않음).

폴더가 열리지 않을 때는 [dist/folder-open-troubleshooting.md](dist/folder-open-troubleshooting.md)를 참고하세요.
</details>

## 프로젝트 구조

```
odyssey/
├── be/                    # FastAPI 백엔드
│   └── app/
│       ├── main.py            # REST + SSE 엔드포인트
│       ├── services.py        # 에이전트 루프, 승인, 패치, 워크스페이스
│       ├── model_providers.py # vLLM / OpenAI / Anthropic 어댑터
│       ├── general_tools.py   # 파일·명령·검색 도구
│       ├── report_tools.py    # 차트·docx·xlsx·pptx 생성
│       ├── ssh_remote.py      # SSH 원격 워크스페이스
│       ├── terminal.py        # 통합 터미널
│       └── integrations/      # MCP, Git 플러그인, 브라우저
├── fe/                    # Next.js 프론트엔드
│   └── src/components/        # WorkspaceShell, CodeEditor, AgentPanel, Explorer …
├── compose.yaml
└── .env.example
```
