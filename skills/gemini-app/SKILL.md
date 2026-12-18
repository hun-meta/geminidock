---
name: gemini-app
description: 따로 떨어진 코드 작성·리팩터링·조사·원인 찾기 작업을 이 Mac의 Gemini 데스크톱 앱(작업 모드)에 맡겨 뒤에서 실행하고, 결과를 받거나 같은 대화에서 추가 요청을 보냅니다.
---

# 이 Mac의 Gemini 앱을 하위 에이전트로 쓰기

기능 구현, 테스트 작성, 코드 리뷰, 저장소 조사처럼 따로 떨어진 일을 이 Mac의 `/Applications/Gemini.app` 작업 모드에 맡길 때 `gemini-app-run`(또는 설정된 `gemini-app` MCP 도구)을 씁니다.

## 쓸 때와 쓰지 않을 때
- **쓸 때**: 대상 폴더가 Gemini 앱에 연결되어 있고(또는 상위 폴더가 이미 연결됨, 예: `~/work`), 프로젝트 폴더 안에서 파일을 읽고 쓰고 로컬 명령을 실행하는 것만으로 끝낼 수 있는 작업.
- **쓰지 않을 때**:
  - 대상 폴더가 연결된 상위 폴더 안에 없을 때(먼저 `gemini-app-run resolve-mount --dir <폴더>`로 확인하거나, 사용자에게 Gemini 앱 「Settings → Tasks → Connected folders」에서 상위 폴더를 추가해 달라고 하세요).
  - 인터넷 연결(`curl`, 패키지 설치, `git push`)이나 이 Mac의 키체인/로그인 상태가 필요한 명령(`gh`, `ssh` 등)이 필요한데, `MAIN-USE.md`대로 `desktop-commander` MCP를 설정하지 않았을 때.

## 작업 지시서(brief.md) 쓰는 법
요구 사항 전체를 임시 `.md` 파일(예: `/tmp/gemini-brief.md`)에 적습니다. 한국어나 영어로 쓰고 다음을 넣으세요.
1. **목표와 배경**: 무엇을 바꾸고 어떤 문제를 푸는지.
2. **범위와 제한**: 바꿔도 되는 파일/폴더, 하면 안 되는 일.
3. **완료 기준**: 어떤 테스트나 점검을 돌려야 하는지, 실제 결과를 제출물에 적으라는 요구.
4. **결과를 남기는 약속**(`gemini-app-run`의 첫 메시지가 자동으로 덧붙이며, 지시서에 다시 적어도 됩니다): 결과는 작업 폴더의 `result.md`에 적고, 모두 끝나면 마지막 줄에 `DONE`을 적습니다.

## 분야 이름(topic) 정하기
새 작업에는 항상 분야 이름을 붙입니다. 대화를 이어 쓸지 새로 만들지를 이 이름으로 정합니다.
- **같은 프로젝트 + 같은 분야**: 전에 쓰던 대화를 이어 씁니다. 앞선 작업이 배경으로 남아 있습니다.
- **분야가 다르거나, 그 대화가 일하는 중이거나, 앞 작업이 제대로 끝나지 않았을 때**: 새 대화를 자동으로 만듭니다.
- 이름은 기능이나 일의 종류로 짧게(30자 이하) 짓습니다(예: `로그인 화면`, `단위 테스트`, `자료 조사`). 띄어쓰기, 대소문자, `-`, `_` 차이는 같은 이름으로 봅니다.
- 처음 맡기는 프로젝트가 아니면 먼저 `gemini-app-run status --dir <프로젝트 폴더>`(MCP는 `status()`)의 「분야별 대화」에서 쓰던 이름을 찾아 그대로 쓰세요. 목적이 다르면 새 이름을 쓰세요.

## 맡기기, 결과 읽기, 추가 요청
1. **새 작업을 맡기고 결과 기다리기**(기본 제한 시간 15분. 종료 코드 0이면 stdout 마지막 줄이 `result.md`의 절대 경로. `--model`로 모델 지정 가능):
   ```bash
   gemini-app-run --dir /path/to/project --topic "로그인 화면" --brief /tmp/gemini-brief.md --timeout 20 [--model Neon]
   ```
   나온 `result.md` 경로를 읽고 결과를 확인하세요. `gemini-app` MCP를 쓴다면 `dispatch(dir, brief_text, topic, timeout_min, model, background, wait_seconds)`를 바로 부르면 됩니다. 오래 걸리는 작업이 `status: "running"`과 `task_id`를 돌려주면 **절대 다시 맡기지 말고**, 나중에 `status(task_id=...)`로 결과를 받으세요.

2. **같은 대화에서 추가 요청하기**(고치기, 테스트 이어서 고치기, 설명 보태기):
   `gemini-app-run status --all`이나 상태 파일에서 그 작업의 `conv_id`를 찾고, 추가 요청을 새 파일에 적어 실행합니다.
   ```bash
   gemini-app-run --dir /path/to/project --conv-id <conv_id> --brief /tmp/followup.md
   ```
   또는 MCP의 `followup(conv_id, dir, text, model, background, wait_seconds)`를 바로 부르세요.

3. **진행 상태를 보거나 ID로 결과 받기**:
   ```bash
   gemini-app-run status --all
   ```
   MCP에서는 `status(task_id="<task_id>")`로 상태와 최신 `result.md`를 바로 받을 수 있습니다.

## 자주 나오는 종료 코드
- `0`: 성공. stdout에 나온 `result.md`를 읽으세요.
- `10`: macOS 손쉬운 사용 권한이 없음. 사용자에게 「시스템 설정 → 개인정보 보호 및 보안 → 손쉬운 사용」에서 터미널과 `gemini-ax-helper`를 켜 달라고 안내하세요.
- `13`: 폴더가 Gemini 앱에 연결되어 있지 않거나 대화를 얻지 못함. 오류 문장을 읽고, 폴더 문제면 사용자에게 앱에서 상위 폴더를 연결해 달라고 안내하세요.
- `16` / `17` / `124`: 대화가 `DONE`을 쓰지 못함 / 사람의 확인을 기다리다 시간 초과 / 전체 시간 초과. 이미 나온 `result.md`로 어디까지 했는지 본 뒤 `--conv-id`로 추가 요청을 보내 이어 가세요.

## 숨은 모니터(`hidden-monitor` 명령이 있는 Mac에서만)

Gemini 앱 창은 사용자 눈에 안 보이는 '숨은 모니터'(가상 모니터)에 있을 수 있습니다. 그래도 맡기기, 추가 요청, 대화 칸 만들기는 똑같이 되고 폴더 고르기 창도 그쪽에만 뜹니다.
사용자가 창을 직접 보고 싶다고 하면 `hidden-monitor show gemini`, 다시 숨기라고 하면 `hidden-monitor park gemini`를 실행하세요. 자세한 내용은 hidden-monitor 스킬에 있습니다.
