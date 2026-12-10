# 출처 표기

- `engine_v29.py`: v29.0 (Case 113) 국내 1분봉 백테스트 엔진 `src/v29.py` 의 **무수정 사본**
  (출처: v29-domestic3 v1 hybrid-backtest 라운드 2 ZIP, sha256 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`).
  그 엔진은 원작자 v29 봇의 규칙을 다시 작성한 것이며(파일 1~2행 주석에 원작자 저장소와 커밋 표기), 원작자 코드를 복사하지 않았다고 적혀 있다.
  원작자 [pipios4006-boop](https://github.com/pipios4006-boop)의 [pipiosToss_bot](https://github.com/pipios4006-boop/pipiosToss_bot) 저장소를 참고했다.
  엔진 2행에 명시된 [기준 커밋](https://github.com/pipios4006-boop/pipiosToss_bot/commit/23a16d5fe35bd40163e478d378aa61ab342787bc)의 [라이선스](https://github.com/pipios4006-boop/pipiosToss_bot/blob/23a16d5fe35bd40163e478d378aa61ab342787bc/LICENSE)는 GNU Affero General Public License v3.0이다.
  Kiwoom v29 Live의 라이선스 전문은 저장소의 [LICENSE](../LICENSE)에 있다.
- 텔레그램 메뉴(`telegram_bot.py`): 원작자 `tg_ui_plugin.py` 의 **메뉴 구조(버튼 이름·배치)만** 승인 시안 문구대로 따랐다.
  원작자 파일은 보지 못했고 코드를 가져오지 않았다.
- 키움 호출 패턴(`kiwoom_client.py`): 같은 저장소의 매직스플릿 `kiwoom.py`·`bot_office/kiwoom_minute_probe.py` 를 참고했다.
  그대로 옮긴 부분은 REPORT.md §11 목록 참고.
