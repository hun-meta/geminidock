---
name: colab-gpu
description: 공식 google-colab-cli(화면 없는 GPU 모드)와 googlecolab/colab-mcp(브라우저 Notebook 모드)로 Python 데이터 분석, GPU/TPU 모델 학습·미세 조정·평가, 대량 ASR/OCR, 음성·영상 처리 작업을 Google Colab에서 실행합니다.
---

# Google Colab을 화면 없는 GPU 작업기로 쓰기(`colab-mcp` + `colab` CLI)

무거운 Python 스크립트, PyTorch/JAX 실험, 데이터 분석, 대량 미디어 처리, NVIDIA GPU / TPU가 필요한 작업을 Google Colab에서 돌려야 할 때는 **화면 없는 GPU 모드**(뒤에서만 실행, 브라우저 안 뜸)를 먼저 씁니다. 사용자가 웹에서 `.ipynb`를 직접 보며 편집하길 분명히 원할 때만 브라우저 모드를 씁니다.

## 쓸 수 있는 범위와 지켜야 할 선

- **쓸 때**:
  - 클라우드 GPU(`T4` / `L4` / `G4` / `A100` / `H100`)나 TPU(`V5E1` / `V6E1`)가 필요한 학습, 미세 조정, 추론 평가, 벤치마크
  - 큰 데이터 처리, 대량 OCR / 음성 받아쓰기 / 음성·영상 변환
  - 세션을 유지하며 하는 디버깅이나 한 번 돌리는 일괄 처리 스크립트
- **하면 안 되는 일(Google Colab 약관 위반, 계정이 정지될 수 있음)**:
  - Colab에 외부로 열린 LLM API 중계 서버를 계속 띄우지 마세요(예: ngrok / cloudflared로 Ollama / vLLM을 밖에 공개).
  - 유휴 연결 끊김을 피하는 유지 스크립트(keep-alive / 자동 클릭)를 만들지 마세요.

## 방식 1: 화면 없는 GPU 모드(기본, 창이 뜨지 않음)

### 1. 로그인과 남은 컴퓨팅 단위 확인
먼저 `colab_headless_status`를 부릅니다(또는 터미널에서 `colab whoami` / `colab sessions` / `colab usage`).
- `authenticated`가 `false`면, 사용자에게 터미널에서 `colab whoami`를 한 번 실행하고 나온 Google 인증 링크에서 로그인한 뒤 인증 코드를 터미널에 붙여 넣어 달라고 안내하세요(시스템 키체인에 저장되어 그다음부터는 로그인이 필요 없음).

### 2. 한 번 돌리는 작업(권장, 끝나면 자동 반납되어 컴퓨팅 단위가 새지 않음)
`colab_gpu_run`을 부릅니다(내부는 `colab run`).
- `code`(Python 코드)나 `script_path`(이 Mac의 `.py` 절대 경로)를 주고, 필요하면 `gpu`를 정합니다(예: `"T4"` / `"L4"` / `"A100"`. 무료 계정은 `"T4"`를 먼저 쓰거나 빼고 CPU 사용).
- 기본은 `keep=false`라 실행이 끝나면 클라우드 VM이 자동으로 반납됩니다.

### 3. 여러 단계로 하거나 GPU 메모리 상태를 유지할 때(유지되는 세션)
여러 번 고쳐 돌리거나, 패키지를 설치하거나, 불러온 모델 가중치를 유지해야 할 때:
1. `colab_session_new(session="gpu1", gpu="T4")`(`session` 이름을 꼭 정하세요).
2. 패키지 설치나 데이터 전송이 필요하면 `colab_file_op(session="gpu1", action="install", packages=["transformers"])` 또는 `action="upload"` / `"download"` / `"ls"`.
3. `colab_session_exec(session="gpu1", code=...)` 또는 `file_path=...`(같은 커널의 import와 변수가 호출 사이에 유지되고, 작업 폴더는 `/content`).
4. **작업이 끝나면 반드시 `colab_session_stop(session="gpu1")`을 불러**(또는 `all=true`) 클라우드 VM을 반납하세요. 컴퓨팅 단위가 계속 쓰이는 것을 막습니다.

> **자주 생기는 문제**:
> - `colab_session_new`가 `400`을 돌려줌: 이 Google 계정이 그 GPU를 쓸 수 없음(예: 무료 계정으로 A100/H100 요청). `gpu="T4"`로 바꾸거나 `gpu`를 빼고 CPU를 쓰세요.
> - `401` / `403`: `colab whoami`로 로그인 상태와 Scope를 확인하세요(`colab auth`와 헷갈리지 마세요. 그건 클라우드 VM에 GCP 인증 정보를 넣는 명령입니다).

## 방식 2: 브라우저 Notebook 모드(웹에서 `.ipynb`를 보며 편집할 때만)

1. `colab_status`로 브라우저 연결을 확인하고, 연결되어 있지 않으면 `colab_connect`를 부르세요(브라우저 허용 화면이 열리고 최대 60초 기다림).
2. `colab_list_tools`로 쓸 수 있는 도구를 보고 `colab_call_tool(name=..., arguments=...)`로 Cell을 다룹니다(예: `add_code_cell`, `run_code_cell`, `get_cells`).
