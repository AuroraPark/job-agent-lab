# Job Agent Lab

합성 공고에서 필수·우대 요건과 원문 줄 번호를 추출하고, 합성 이력서의 기술 근거와 대조합니다. MCP 도구의 구조화 출력을 검증하고 A2A 분석 결과를 승인·수정·취소하는 흐름을 로컬에서 재현합니다. 점수는 규칙 기반이며 경력·학위 등은 수동 검토 대상으로 남깁니다. 실제 LLM 호출, 외부 저장 및 채용 지원 기능은 없습니다.

## 데모에서 볼 수 있는 흐름

1. 합성 공고에서 필수·우대 요건을 추출하고 원문 줄 번호를 확인합니다.
2. 요건별로 합성 이력서의 기술 근거를 확인합니다.
3. 분석 결과를 승인하거나, 필요한 항목을 수정하거나, 작업을 취소합니다.

## 로컬 데모

Python 3.11, Node.js와 Docker가 필요합니다. 저장소 루트에서 실행하세요.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock
docker build -t job-agent-scorer:phase3 sandbox
bash run-phase3.sh
```

서버 실행 후 별도 터미널에서 `.venv/bin/python demo_phase3.py`를 실행하세요. 브라우저 주소는 `http://127.0.0.1:19302`입니다. 합성 샘플만 사용하세요.

## 테스트 및 평가

```bash
.venv/bin/python -m unittest discover -s tests -v
node --test tests/sse.test.mjs
.venv/bin/python -m evals.run --report /tmp/job-agent-eval.md --json /tmp/job-agent-eval.json
```

일반 eval은 제목 없는 공고의 알려진 누락을 허용하며, `--strict`는 누락 시 실패합니다. 압축률은 원문과 구조화 JSON의 토큰 수 비교값입니다.
