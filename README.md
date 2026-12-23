# AI Discord Bots (Railway Ready)

디스코드 **Ai** 서버용 실시간 멀티 AI 개별 봇 템플릿입니다.  
현재 **Gemini (`gemini-4-hydrogen`)** 봇이 바로 돌아가도록 구성되어 있으며, 나중에 ChatGPT·Claude 같은 다른 AI도 별도 봇으로 확장하기 쉽게 설계했습니다.

## 필수 환경 변수 (Railway Variables)

| 변수명 | 필수 | 설명 |
| --- | --- | --- |
| `DISCORD_BOT_TOKEN` | 예 | 디스코드 개발자 포털 → Bot 토큰 (`Bot ` 접두사 없이 넣어도 자동 정리됨) |
| `GEMINI_API_KEY` | 예 | Google AI Studio 무료 API 키 (`https://aistudio.google.com/apikey`) |
| `GEMINI_MODEL` | 아니오 | 기본값 `gemini-4-hydrogen` (예: `gemini-3.8-flash`, `gemini-3.5-flash-lite`) |
| `GEMINI_THINKING_LEVEL` | 아니오 | 기본값 `LOW` (`LOW`, `MEDIUM`, `HIGH`, `XHIGH`) |
| `BOT_NAME` | 아니오 | 기본값 `제미나이` |
| `BOT_TRIGGERS` | 아니오 | 호출어 쉼표 구분 (기본값 `제미나이,gemini`) |
| `ALLOWED_CHANNEL_IDS` | 아니오 | 허용할 채널 ID 쉼표 구분 (비우면 전체 채널) |
| `AUTO_REPLY_CHANNEL_IDS` | 아니오 | 멘션 없이 모든 사람 메시지에 답할 채널 ID 쉼표 구분 |
| `MAX_BOT_TURNS` | 아니오 | 다른 봇과 연속 대화 최대 횟수 (기본값 `3`, 무한 루프 방지) |
| `MAX_HISTORY` | 아니오 | 참고할 직전 메시지 수 (기본값 `16`) |

## 디스코드 개발자 포털 체크리스트
1. **Bot → Privileged Gateway Intents → Message Content Intent** 활성화 필수
2. OAuth2 URL Generator 권한: `View Channels`, `Send Messages`, `Read Message History`, `Send Messages in Threads`, `Embed Links` (`Manage Messages`는 중복 충돌 방지를 위해 제외 권장)
