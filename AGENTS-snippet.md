## Gemini 앱을 하위 에이전트로 쓰기(gemini-app-run)

따로 떨어진 코딩, 테스트, 원인 찾기 작업을 이 Mac의 `/Applications/Gemini.app`(작업 모드)에 맡길 때:

1. **맡기기 전에 폴더 연결 확인**:
   `gemini-app-run resolve-mount --dir <프로젝트 폴더>`
   연결되어 있지 않으면 억지로 맡기지 말고, 사용자에게 Gemini 앱 「Settings → Tasks → Connected folders」에서 상위 폴더를 추가해 달라고 하거나 `gemini-app-run prepare-pool --dir <상위 폴더> --count 2`를 실행하세요.

2. **작업 지시서를 쓰고 맡기기**:
   목표, 바꿔도 되는 범위, 하면 안 되는 일, 확인 명령을 한국어나 영어로 `/tmp/gemini-brief.md`에 적고 실행합니다.
   `gemini-app-run --dir <프로젝트 폴더> --topic "<작업 분야>" --brief /tmp/gemini-brief.md --timeout 20`
   같은 프로젝트에서 분야 이름이 같으면 그 대화를 이어 쓰고, 다르면 새 대화를 자동으로 만듭니다(쓰던 이름은 `gemini-app-run status --dir <프로젝트 폴더>`의 「분야별 대화」에서 확인).
   0으로 끝나면 stdout에 `result.md`의 절대 경로가 나오니 그 파일을 읽으세요(`gemini-app` MCP가 설정되어 있으면 `dispatch` / `followup` / `status`를 바로 불러도 됩니다).

3. **같은 대화에서 추가 요청**:
   `gemini-app-run status --all`에서 `conv_id`를 찾고, 추가 요청을 `/tmp/followup.md`에 적은 뒤 실행합니다.
   `gemini-app-run --dir <프로젝트 폴더> --conv-id <conv_id> --brief /tmp/followup.md`

4. **주의**: 인터넷 연결이나 이 Mac의 키체인 명령이 필요하면 먼저 `MAIN-USE.md`대로 `desktop-commander` MCP를 설정하세요. 그렇지 않으면 이 Mac 안에서 파일을 읽고 쓰고 오프라인 테스트를 하는 작업만 맡기세요.
