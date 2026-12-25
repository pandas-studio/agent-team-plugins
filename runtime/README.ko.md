# langgraph-conductor

[English](./README.md)

`agent-team-plugins`의 기존 CLI 역할을 사용하면서 LangGraph 1.2 체크포인트,
제한된 재시도, 테스트 게이트, 사람 승인을 추가하는 실행 계층입니다. 공급자 API를 직접
호출하지 않으며 공용 `models.json` registry의 모델 믹싱 규칙을 따릅니다.

이 디렉터리(플러그인 설치 시에는 플러그인 루트)가 `uv` 프로젝트입니다. 명령은 작업할
저장소에서 `--project`로 이 디렉터리를 지정해 실행하세요. `--workspace .`와 기본
`--state-dir .agent-team`이 현재 디렉터리 기준이므로 `status`/`resume`/`approve`도
`run`과 같은 디렉터리에서 실행해야 합니다.

```bash
RUNTIME=/path/to/agent-team-plugins/runtime   # 플러그인 설치 시: ${CLAUDE_PLUGIN_ROOT}
uv sync --project "$RUNTIME" --frozen --python 3.12
uv run --project "$RUNTIME" agent-team-graph run \
  --project-id='demo' --workspace='.' --spec='SPEC.md' \
  --task='첫 번째 수직 슬라이스 구현' --test-command='pytest -q' \
  --allow-path='src' --allow-path='tests' \
  --exclude-path='.reviewer-cache'
```

값은 `--옵션='값'`처럼 `=`로 붙여 쓰세요. 띄어 쓰면 `-`로 시작하는 값을 다른 옵션으로 읽고 코드 2로
끝날 수 있습니다.

플러그인으로 설치했다면(0.1.17부터) 플러그인의 `bin/langgraph-conduct-setup`과
`bin/langgraph-conduct`가 위의 `uv sync`와 `uv run --project … agent-team-graph`를
자기 위치에서 찾은 플러그인 루트로 실행합니다. 현재 디렉터리는 바꾸지 않습니다. 플러그인을
업데이트한 뒤에는 setup을 한 번 다시 실행하세요.

- Claude Code: skill이 `'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct'`처럼 이 플러그인의 절대 경로를
  작은따옴표 한 단어로 씁니다. Claude Code가 skill을 불러올 때 이 토큰을 설치 경로로 바꾸므로, 다른
  설치본이 PATH에 있어도 이 플러그인의 wrapper가 실행됩니다. 설치 경로에 `'`가 있으면 skill은 멈추며,
  0.1.17부터 그런 경로는 지원하지 않습니다.
- Antigravity: PATH에 없으므로 skill이 절대 경로를 작은따옴표 한 단어로 씁니다. 경로 안의 `'`는
  `'\''`로 적습니다.
- 일반 터미널: 어느 host의 `bin/`도 PATH에 없습니다. 위의 `RUNTIME`처럼 경로를 변수에 넣고
  `"$RUNTIME/bin/langgraph-conduct-setup"`처럼 큰따옴표 안에서 변수로 쓰면 경로에 어떤 문자가 있어도
  한 단어로 전달됩니다.

`--allow-path`는 **저장소 루트 기준** 경로이며 반복 지정할 수 있습니다.
`--exclude-path`도 저장소 루트 기준·반복 지정이며, 지정한 경로를 범위 검사와 변경
digest에서 완전히 제외합니다(tracked·untracked 모두). 이는 신뢰할 수 있는 reviewer CLI의 in-repo scratch처럼
증명 대상이 아닌 경로에만 사용하세요. 승인 질문과 영수증의
`excluded_paths_not_attested`에 모든 제외 경로가 표시됩니다.
새 run은 기존 tracked 변경과 untracked 파일이 없는 작업 트리에서 시작합니다.
예제의 `SPEC.md`는 먼저 commit하거나 저장소 밖에 두고 `--spec /절대경로/SPEC.md`로
지정하세요. 기존 변경을 발견하면 경로를 보고하고 모델을 호출하지 않습니다.
`--strict-ignored`에서는 기존 ignored 파일도 검사하며 명시적 제외 경로는 유지합니다.
기존 변경과 모델 설정 오류가 함께 있으면 기존 변경을 먼저 보고해 코드 4로 종료합니다.
작업 트리가 깨끗할 때의 모델 설정 오류는 체크포인트 갱신 전에 코드 2로 반환합니다.

출력된 `thread_id`는 `status`, `resume`, `approve`에서 재사용합니다.

```bash
uv run --project "$RUNTIME" agent-team-graph status --thread-id='demo-abc123'
uv run --project "$RUNTIME" agent-team-graph approve --thread-id='demo-abc123' --decision=approve \
  --reviewed-digest='<status의 reviewed_change_sha256>'
```

승인은 `--reviewed-digest`로 `status`에서 본 `reviewed_change_sha256`을 넘겨야 합니다.
없거나 현재 값과 다르면 체크포인트를 바꾸지 않고 코드 2로 끝나며, 영수증에는
`approved_change_sha256`으로 기록됩니다. 거절(`--decision reject`)에는 digest가 필요 없습니다.
이 바인딩은 CLI가 강제합니다. 그래프를 직접 호출해 `"approve"` 문자열로 재개하면 digest 없이
끝나며, 영수증에 이 필드가 없습니다. 승인 직전 작업 트리 digest 재검사는 모든 경우에 적용됩니다.
0.1.6 이하에서 시작한 run은 파일시스템 기준이 없어 이어갈 수 없습니다. 승인 결정을 이미 기록했거나
영수증을 쓴 뒤 중단된 run이라도 `needs-human`으로 끝나며, 디스크에 남은 옛 영수증은 무효입니다.

## 종료 코드

JSON을 파싱하지 말고 종료 코드로 분기하세요.

| 코드 | 의미 |
| ---- | ---- |
| 0 | 승인됨 — `publish`까지 도달해 승인 영수증을 기록 |
| 2 | 잘못된 입력·허용하지 않는 명령 전이·같은 thread의 명령 실행 중 |
| 3 | 실제 ship 승인 인터럽트에서 대기, `approve` 필요 |
| 4 | 승인 완료·승인 대기가 아닌 결과 (`rejected` / `needs-human` 또는 중단된 `running`) |
| 5 | 알 수 없는 `--thread-id` |

`awaiting_approval`은 실제 체크포인트의 승인 인터럽트를 확인한 값입니다. `running`만으로
승인 대기를 뜻하지 않습니다. `next`와 `errors`로 중단 위치를 확인하세요.
SIGINT/SIGTERM/SIGHUP으로 취소하면 자식 프로세스를 정리한 뒤 각각 130/143/129를 반환합니다.
CLI 시작 시 이미 무시된 signal(예: `nohup` 아래의 SIGHUP)은 계속 무시합니다.

## thread 재사용과 복구

- 종료된 thread에만 새 `run --thread-id`를 허용합니다. 새 run은 리뷰·승인·digest와
  누적 artifact/usage/errors를 초기화하고 새 run ID를 사용합니다. 이전 체크포인트와
  파일은 보존됩니다. 승인 대기는 `approve --decision approve|reject`, 중단은 `resume`으로
  처리합니다. 승인 대기에 대한 `resume`은 코드 3과 승인 명령 안내만 반환합니다.
- 같은 thread의 `run/resume/approve`는 동시에 실행할 수 없습니다. `status` 조회와 승인
  거절은 models.json이 손상되어도 가능합니다. 미등록 thread의 조회·재개·승인은 코드 5입니다.
- 외부 호출 전에 시도를 체크포인트에 저장하고 호출 시작 기록을 원자적으로 생성합니다.
  명시적인 `resume`이 시작될 때 체크포인트가 가리키는 run·시도·역할 하나에 한해서,
  완료 기록·출력 해시·작업 트리 digest가 맞으면 결과를 재사용합니다. 새 run이나 재개 후
  이어지는 다른 호출에서 기존 기록을 만나면 실행을 중단합니다. 시작 기록만
  남았거나 내용이 달라졌으면 재호출하지 않고 사람 확인으로 종료합니다. 강제 종료 직전에
  외부 명령이 실행되었는지는 기록만으로 단정할 수 없습니다. 작업 트리와 남은 프로세스를
  확인하고 정리한 뒤 새 run을 시작하세요. SIGKILL 및 별도 세션으로 이탈한 daemon의 정리는
  자동으로 보장하지 않습니다.
  비 strict 모드에서 게이트 기록을 이미 저장한 뒤 중단됐다면, 재개 시 증명 대상인 필드는
  다시 확인하되 `ignored_paths` 안내 목록은 원래 관찰값을 보존합니다. strict 모드에서는
  ignored 파일 변경도 작업 트리 변경으로 판단해 재사용을 거부합니다.
- 종료된 기록은 어느 버전의 것이든 조회할 수 있습니다. 0.1.6 이하에서 승인 대기 중이던 run은
  승인·거절·재개 모두 `needs-human`으로 끝납니다. 외부 호출 노드에서 중단된 0.1.3 이하
  checkpoint에는 호출 기록이 없으므로 `resume`이 코드 4와 복구 안내를 반환하고 기록을
  보존합니다. 자동으로 옛 노드를 재실행하지 않습니다.
- artifact는 로컬 POSIX 파일시스템의 임시 파일과 hard link로 공개합니다. 같은 내용의
  재기록은 허용하고 다른 내용·symlink·비정규 파일은 거부합니다. 해당 기능을 지원하지
  않는 state-dir은 시작 전에 거부합니다. 구버전이 남긴 부분 파일은 덮어쓰지 않으며,
  새 run으로 복구합니다. CRLF 바이트는 그대로 보존됩니다.
- Python에서 `build_graph`를 직접 쓰면 operator가 확인한 정규 경로를 `artifact_root`로
  넘기세요. macOS의 `/tmp`·`/var`처럼 신뢰하는 시스템 별칭은 먼저 `Path.resolve()`로
  정규화해야 합니다. 저장 계층은 임의의 symlink를 따라가지 않습니다. 재개할 때는 thread의
  단독 실행을 보장한 뒤 `resume_graph(graph, config)`를 사용하세요. 일반 `graph.invoke`
  호출에는 기록 재사용 권한이 없으며, 재개 권한은 체크포인트에 저장되지 않습니다.
  프로세스가 `SIGCHLD`를 무시하게 두거나 실행 중에 바꾸지 마세요. 실패한 명령이 통과한 것처럼
  보일 수 있습니다. 그래프는 각 단계가 시작될 때 이를 확인해 오류를 냅니다. 기본값으로 되돌린 뒤
  `resume_graph`로 이어 가세요. 이미 한 승인은 그대로 유효합니다.

## Git과 상태 디렉터리

`run`이 새로 만드는 상태 디렉터리(기본 `.agent-team`)에는 내용이 `*`인 `.gitignore`가 들어가므로
`git add -A`가 실행 기록을 담지 않습니다(0.1.21부터). 이미 있던 디렉터리는 사용자 파일을 숨길 수 있어
그대로 둡니다. 0.1.20 이하가 만든 `.agent-team`이 `git status`에 보이면 직접 제외하세요.

```bash
printf '\n%s\n' '.agent-team/' >> "$(git rev-parse --git-path info/exclude)"
```

이 파일은 실수로 커밋하는 일만 막습니다. 이미 추적 중인 파일이나 `git add -f`는 막지 못하고,
`git clean -fdx`는 기록까지 지웁니다.

## 안전 경계

- 테스트 명령은 argv로 실행하며 셸 연산자나 `eval`을 지원하지 않습니다.
- base SHA 이후 변경은 반복 지정한 `--allow-path` 안에 있어야 합니다. 경로는
  **저장소 루트 기준**이며, `--workspace`가 하위 디렉터리여도 동일합니다. 변경
  탐지는 run 시작 시 기록한 base manifest(모든 tracked 파일의 mode와 내용 해시)와
  저장소 루트 전체의 실제 파일을 비교하므로 workspace 밖에 생성된 파일도 게이트를
  빠져나가지 못합니다.
- `.gitignore` 대상 파일은 기본적으로 게이트를 실패시키지 않지만(테스트 명령이
  만드는 빌드 산출물과 구분할 수 없기 때문) 게이트 산출물의 `ignored_paths`에
  항상 기록됩니다. `--strict-ignored`를 주면 범위 검사와 내용 증명에 포함됩니다.
  이 모드는 시작 전 검사, 호출 완료 기록, gate/review/승인의 snapshot마다 ignored 파일을
  읽습니다. 복구용 기록 때문에 이전 버전보다 snapshot 횟수가 늘어나므로 `.venv`,
  `node_modules` 같은 대형 트리가 있으면 비용이 파일 수에 선형으로 증가합니다.
  격리된 깨끗한 workspace에서 활성화하고, 신뢰할 수 있는 도구 scratch는 명시적인
  `--exclude-path`로 제한하세요.
- `--allow-path`/`--exclude-path`는 정규화됩니다(`./src` → `src`). 절대 경로, `..`, 저장소
  루트로 해석되는 경로(`.`, `./.`)와 저장소 루트를 가리키는 `--state-dir`는 거부합니다.
  이름이 UTF-8이 아닌 변경 파일은 증명할 수 없으므로 게이트 실패로 처리합니다.
- tracked 경로에 git clean/process 필터(예: git-lfs)가 걸려 있으면 게이트와 승인이 항상
  실패합니다. 필터는 git이 파일을 비교하기 전에 실행되므로 수정 내용이 범위 검사와 digest에서
  사라질 수 있기 때문입니다. 이런 필터가 없는 workspace에서 실행하세요.
- **`.git`이 바꿀 수 있는 것과 없는 것.** 게이트와 digest는 git이 아니라 파일시스템에서
  계산합니다. 기준은 run 시작 시 기록한 base manifest입니다. 작업 트리 밖에 있는 무시
  규칙(`core.excludesFile`, `.git/info/exclude`)도 이때 고정합니다. 따라서 실행 중에
  index·config·ref와 이 두 규칙을 고쳐도 증명 대상은 바뀌지 않습니다. 작업 트리 안의
  `.gitignore`는 고정하지 않습니다. 추적 중이던 `.gitignore`를 고치면 그 수정은 변경으로 잡히지만, 새 규칙이 숨기는 새 파일(새
  `.gitignore` 자신일 수도 있음)은 `ignored_paths`에만 나오고 `--strict-ignored`에서만 증명됩니다. git에게도 변경 경로를
  묻고, 파일시스템과 다르면 fail-closed로 멈춥니다. `info/exclude`로 숨긴 파일, index 조작,
  `core.fileMode=false` 상태의 chmod가 여기에 걸립니다. CRLF 재작성과 대소문자만 바꾼
  이름 변경도 걸리므로 run 중에는 지원하지 않는 변경으로 보세요.
- **남은 `.git` 신뢰:** base manifest는 run 시작 시점의 저장소를 신뢰하므로, 각 run은 확인된
  `.git`에서 시작하세요. reviewer는 git이 그린 diff를 읽는데, 이 표시는 `.git`으로 여전히
  왜곡할 수 있습니다. 알려진 경로(clean/process 필터, assume-unchanged/skip-worktree 항목,
  replace ref, `core.worktree` 전환)는 거부합니다. 그래도 `.git`에 쓸 수 있는 역할은 reviewer가
  증명 대상과 다른 내용을 보게 만들 수 있습니다. coder는 `.git` 쓰기 권한이 없는 sandbox에서
  실행하세요.
- submodule과 중첩 저장소의 내용은 증명하지 않습니다. 그 목록은 run 시작 시 고정되며, 새
  중첩 저장소(도구의 `git init` 포함, 무시된 폴더 안은 `--strict-ignored`에서만)·submodule 이동·gitlink 제거는 fail-closed로 처리합니다.
  `.git`이라는 이름의 파일은 나열되지 않으므로 증명되지 않습니다.
- **신뢰 경계: coder가 state-dir에도 쓸 수 있으면 안 됩니다.** checkpoint와 호출 기록은
  실행 여부와 승인 판단의 근거이며 범위 검사·digest에서 제외됩니다. coder에게 쓰기가 허용된
  workspace 밖에 state-dir을 두고 sandbox에서 쓰기 접근을 막으세요. 경로를 옮기기만 해서는
  같은 사용자 권한으로 실행되는 CLI의 접근이 차단되지 않습니다. 기본 `.agent-team` 경로도
  별도로 보호해야 하며, 이 런타임은 sandbox를 자동으로 구성하지 않습니다.
- 플러그인을 업데이트하기 전에 승인 대기 중인 run을 끝내세요. 버전에 따라 digest 계산이
  달라질 수 있어, 대기 중이던 run은 `needs-human`으로 종료되고 새 run이 필요합니다.
  0.1.6 이하에서 시작한 run은 위의 "thread 재사용과 복구"를 따르며, 어느 경우에도 역할을
  호출하지 않습니다.
- 총 시도는 기본 2회(최대 재시도 1회), 상한은 총 5회입니다. 각 역할의 timeout·nonzero·빈
  답변도 실패한 시도로 셉니다. 성공한 plan/research는 다음 시도에서 재사용합니다.
  모델 CLI 내부 재시도나 실제 청구 횟수의 상한을 뜻하지 않습니다. snapshot 오류나
  결과를 알 수 없는 호출, 사용자 취소는 자동 재시도하지 않습니다.
- timeout은 역할 호출당 `--role-timeout`, 테스트 명령당 `--gate-timeout`(초, 기본 900,
  1–86400)입니다. run 시작 시 체크포인트에 기록되므로 `resume`도 같은 값을 씁니다.
  그래프를 직접 호출할 때 `role_timeout_seconds`를 주지 않으면 주입한 `RoleRunner`의
  `timeout_seconds`가 그대로 적용되고, 직접 만든 runner는 자신의 timeout을 관리합니다.
- 역할과 테스트는 별도 process group으로 실행합니다. timeout/취소 시 TERM 후 2초 유예를
  두고 남은 그룹을 KILL합니다. stdout/stderr는 바이트로 수집한 뒤 UTF-8의 잘못된 바이트를
  대체 문자로 표시합니다. native final-answer가 있는 모델은 그 파일만 답변으로 사용하며,
  stderr 진단을 다음 역할의 답변 입력에 섞지 않습니다.
- 승인은 push/merge 권한이 아니라 로컬 승인 영수증만 생성합니다. 영수증의
  `change_sha256`은 base manifest 대비 **바뀐 모든 경로의 mode와 내용 해시**(`changes`,
  삭제는 `null`)를 덮으며, 신규 파일도 포함합니다. `attestation`은 형식
  (`fs-manifest-v1`), `submodule_paths_not_attested`는 증명하지 않은 submodule 경로입니다.
- gate와 reviewer가 확정한 `reviewed_change_sha256`을 승인 질문에 표시하고 승인 직전
  다시 계산합니다. 승인 대기 중 파일이 바뀌면 영수증 생성을 차단하고 `needs-human`으로
  종료합니다. reviewer 실행 전 drift와 reviewer 자체 mutation은 별도 산출물로
  구분하며 reviewer 역할은 read-only입니다. snapshot 도중 파일 삭제나 안전하지 않은
  경로를 만나도 실행을 crash시키지 않고 fail-closed로 기록합니다.
- `base_sha`와 변경 내용은 digest에 포함되지만 영수증의 `head_sha`는 실행 시점 정보일
  뿐 증명 대상이 아닙니다. 따라서 동일한 변경 내용을 commit해 HEAD만 이동해도 digest는
  유지되며 `head_sha_attested: false`로 명시됩니다.
- 리뷰 판정은 `VERDICT: <값>` 형식의 줄만 인정합니다. 인용문이나 코드 블록에
  들어 있는 맨 `SHIP`으로는 승인되지 않습니다.
- 산출물은 run별 immutable 경로에 저장하며 `latest` 링크를 만들지 않습니다.
- 코더 역할은 `claude-write`(= `claude --permission-mode acceptEdits`)에
  바인딩됩니다. 일반 `claude -p`는 파일을 쓸 수 없어 코더가 무동작이 됩니다.
