# 폴더가 안 열릴 때 확인 순서

`odyssey` 폴더(= `compose.yaml`이 있는 곳)에서 PowerShell로 실행합니다.
위에서부터 순서대로 하고, **처음으로 이상이 나온 단계에서 멈춰서** 그 출력만 가져오면 됩니다.

> 이 문서의 명령어는 이 PC에서 컨테이너를 올리지 않아 직접 실행해 보지 못했습니다.
> 오류 코드·경로 변환 규칙은 소스(`be/app/services.py`, `be/app/main.py`)에서 확인한 내용입니다.

## 0. 어떤 화면에서 어떤 메시지가 나왔는지 먼저 적기

| 동작 | 화면 문구 / 오류 코드 | 가야 할 단계 |
|---|---|---|
| 폴더 선택창에서 폴더를 골랐는데 실패 | `선택한 폴더를 Docker에 연결된 경로에서 찾지 못했습니다` (`FOLDER_NOT_MOUNTED`) | 3, 4, 5 |
| 절대 경로를 입력했는데 실패 | `Docker에 연결되지 않은 경로입니다` (`WORKSPACE_DENIED`, 403) | 3, 4, 5 |
| 절대 경로를 입력했는데 실패 | `폴더를 찾을 수 없습니다` (`INVALID_WORKSPACE`, 422) | 3, 6 |
| 폴더 선택창 자체가 안 뜸 | `Chrome 또는 Edge에서 localhost 주소로 접속해 ...` (`BROWSER_FOLDER_PICKER_REQUIRED`) | 7 |
| 폴더 선택기를 열 수 없음 | `Windows 폴더 선택기를 열 수 없습니다` (`FOLDER_PICKER_UNAVAILABLE`) | 7 |
| 원격(SSH) 폴더 목록 실패 | `폴더 목록을 읽을 수 없습니다` (`FOLDER_UNAVAILABLE`) | SSH 설정 확인 |
| 파일 우클릭 "폴더 위치 보기" 실패 | 오류 모달 | 8 |
| 화면 전체가 안 뜸 / 연결 오류 | `백엔드 꺼짐` 등 | 1, 2 |

## 1. 컨테이너가 떠 있는지

```powershell
docker compose ps
```
- `backend`, `frontend`가 `Up ... (healthy)`여야 합니다.
- `Exited`, `Restarting`, `unhealthy`면 2번으로.

## 2. 백엔드 로그

```powershell
docker compose logs --tail 100 backend
docker compose logs --tail 50 frontend
```
- 오류 코드(`WORKSPACE_DENIED` 등)나 Python traceback이 보이면 그 줄을 가져오세요.

## 3. 컨테이너 안에 실제로 적용된 경로 설정 (가장 중요)

```powershell
docker compose exec backend env | Select-String "AGENT_(ALLOWED_ROOT|WORKSPACE_HOST_ROOT|EXTRA|CONTAINER)"
```
확인할 것:
- `AGENT_WORKSPACE_HOST_ROOT` = PC에서 연결한 폴더 (예: `C:\Users\이름`)
- `AGENT_ALLOWED_ROOT` = `/workspace`
- 다른 드라이브를 연결했다면 `AGENT_EXTRA_MOUNT_1` = `/mnt/extra1`
- `AGENT_CONTAINER=1`

앱이 읽은 값을 그대로 보려면:
```powershell
docker compose exec backend python -c "from app.config import load_settings as l; s=l(); print('allowed_root =', s.allowed_root); print('host_root    =', s.workspace_host_root); print('extra_roots  =', s.extra_roots)"
```

## 4. 열려는 폴더가 컨테이너 안에 보이는지

PC 경로가 `C:\Users\이름\Documents\proj`이고 `AGENT_WORKSPACE_ROOT`가 `C:\Users\이름`이면, 컨테이너 안 경로는 `/workspace/Documents/proj`입니다.

```powershell
docker compose exec backend ls -la /workspace
docker compose exec backend ls -la /workspace/Documents/proj
```
- 목록에 안 나오면: 그 폴더는 연결된 범위 밖입니다 → 5번.
- 나오는데 앱에서만 실패하면 → 6번.

다른 드라이브(`AGENT_EXTRA_ROOT_1=D:/`)라면:
```powershell
docker compose exec backend ls -la /mnt/extra1
```

## 5. `.env` 확인 (키 값은 출력하지 않도록 필터)

```powershell
Select-String -Path .env -Pattern "^(AGENT_WORKSPACE_ROOT|AGENT_EXTRA_ROOT_[123]|ODYSSEY_)"
```
- 폴더가 `AGENT_WORKSPACE_ROOT` **아래**여야 합니다. 기본값은 사용자 홈입니다.
- 그 밖의 드라이브/폴더는 `.env`에 추가합니다. **슬래시(/)** 를 쓰세요.
  ```dotenv
  AGENT_EXTRA_ROOT_1=D:/
  ```
- 수정했으면 **반드시 다시 올립니다**:
  ```powershell
  docker compose up -d
  ```
  (`.env`만 고치고 재시작하지 않으면 컨테이너 설정은 그대로입니다. 3번으로 다시 확인.)

## 6. 마운트 자체 확인

```powershell
docker compose config | Select-String "source:|target:"
```
- `source:`가 PC의 실제 경로, `target: /workspace`(그리고 `/mnt/extra1~3`)로 연결돼 있어야 합니다.
- 주의: `docker compose config` 전체 출력에는 `.env`의 API 키가 들어가므로 위처럼 필터해서 보세요.

Docker Desktop이 해당 드라이브를 공유하는지:
```powershell
docker run --rm -v D:/:/t alpine ls /t
```
- 오류가 나면 Docker Desktop → Settings → Resources → File sharing에서 드라이브를 허용해야 합니다.
- Docker Desktop이 **Linux containers** 모드여야 합니다.

## 7. 폴더 선택창이 안 뜰 때

- 주소가 `http://localhost:6868` 이어야 합니다. `127.0.0.1`이나 IP 주소로 접속하면 브라우저 폴더 선택 API가 막힐 수 있습니다.
- 브라우저는 **Chrome 또는 Edge**.
- 대안: "절대 경로"로 직접 입력 (Windows는 `C:\Users\이름\Documents\proj` 형식도, 따옴표가 붙은 경로도 됩니다).

## 8. "폴더 위치 보기"(탐색기)가 안 될 때

- Chrome/Edge: 먼저 "탐색기로 열기"에서 그 작업 폴더를 한 번 선택해야 위치를 볼 수 있습니다. 안 하면 안내 모달이 뜹니다.
- 그 외 브라우저: 서버 쪽 탐색기 실행으로 넘어가는데, **Docker(Linux 컨테이너)에서는 지원되지 않아** `Reveal in Explorer is only available on Windows` 오류 모달이 뜹니다. 정상 동작입니다.

## 9. 가져올 것

문제가 계속되면 아래 출력을 복사해 오세요 (API 키는 포함되지 않습니다).

```powershell
docker compose ps
docker compose logs --tail 100 backend
docker compose exec backend env | Select-String "AGENT_(ALLOWED_ROOT|WORKSPACE_HOST_ROOT|EXTRA|CONTAINER)"
Select-String -Path .env -Pattern "^(AGENT_WORKSPACE_ROOT|AGENT_EXTRA_ROOT_[123]|ODYSSEY_)"
docker compose exec backend ls -la /workspace
```
그리고 실패했을 때 화면에 나온 **문구 그대로**와, 열려고 한 **PC 폴더 경로**.
