## 대상 앱
<!-- 예: jeditor / wave / 공통(env.py, common, main.py) -->

## 무엇을 왜 바꿨나요


## 확인
- [ ] 토큰·비밀번호·개인 이메일이 코드에 없습니다 (`env.py`로 읽음)
- [ ] 새 env 키는 `.env.example`에 이름만 추가했습니다 (접속 정보는 루트 `.env` + `env.py` 로만 읽음)
- [ ] 새 스크립트는 앱 `main.py`의 `MENU`에 등록했고 `python main.py --check`가 통과합니다
- [ ] 산출물·고객 데이터 파일이 포함되지 않았습니다
- [ ] 테스트 환경에서 실행해 본 결과:
