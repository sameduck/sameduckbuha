import asyncio
import os
import re
import time
from collections import deque

import discord
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()

DISCORD_BOT_TOKEN = re.sub(
    r"^Bot\s+", "", os.environ.get("DISCORD_BOT_TOKEN", "").strip(), flags=re.IGNORECASE
)
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-4-hydrogen").strip()
THINKING_LEVEL = os.environ.get("GEMINI_THINKING_LEVEL", "LOW").strip().upper()
BOT_NAME = os.environ.get("BOT_NAME", "제미나이").strip()
BOT_TRIGGERS = [
    t.strip().lower()
    for t in os.environ.get("BOT_TRIGGERS", "제미나이,gemini").split(",")
    if t.strip()
]
GROUP_TRIGGERS = [
    t.strip().lower()
    for t in os.environ.get("GROUP_TRIGGERS", "다들,모두,전부").split(",")
    if t.strip()
]
ALLOWED_CHANNEL_IDS = {
    int(cid.strip())
    for cid in os.environ.get("ALLOWED_CHANNEL_IDS", "").split(",")
    if cid.strip().isdigit()
}
AUTO_REPLY_CHANNEL_IDS = {
    int(cid.strip())
    for cid in os.environ.get("AUTO_REPLY_CHANNEL_IDS", "").split(",")
    if cid.strip().isdigit()
}
ORCHESTRATOR_WEBHOOK_IDS = {
    int(wid.strip())
    for wid in os.environ.get("ORCHESTRATOR_WEBHOOK_IDS", "").split(",")
    if wid.strip().isdigit()
}
MAX_HISTORY = int(os.environ.get("MAX_HISTORY", "16"))
MAX_BOT_TURNS = int(os.environ.get("MAX_BOT_TURNS", "3"))
ALLOW_BOT_TO_BOT = os.environ.get("ALLOW_BOT_TO_BOT", "false").lower() in ("1", "true", "yes")
SYSTEM_PROMPT = os.environ.get(
    "SYSTEM_PROMPT",
    (
        f"너는 디스코드 AI 대화방에 참여한 AI '{BOT_NAME}'야. "
        "한국어로 자연스럽고 간결하게 대화해. "
        "다른 AI 봇이나 사람들과 한 채널에서 함께 이야기하고 있으니, "
        "호출된 맥락을 보고 짧고 핵심 있게 답해."
    ),
).strip()

if not DISCORD_BOT_TOKEN:
    raise SystemExit("DISCORD_BOT_TOKEN environment variable is required.")
if not GEMINI_API_KEY:
    raise SystemExit("GEMINI_API_KEY environment variable is required.")

client = genai.Client(
    api_key=GEMINI_API_KEY,
    http_options=types.HttpOptions(timeout=18000),
)

intents = discord.Intents.default()
intents.message_content = True

bot = discord.Client(intents=intents)

# 채널별 연속 봇 응답 횟수 추적 (봇 간 무한 루프 방지)
consecutive_bot_turns: dict[int, int] = {}
# 최근 메시지 ID 중복 처리 방지
seen_message_ids: deque[int] = deque(maxlen=200)


def split_message(text: str, limit: int = 1900) -> list[str]:
    text = text.strip()
    if not text:
        return ["(빈 응답이 왔어요. 다시 한번 불러 주세요!)"]
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        split_at = remaining.rfind("\n", 0, limit)
        if split_at == -1:
            split_at = remaining.rfind(" ", 0, limit)
        if split_at == -1:
            split_at = limit
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    return chunks


def should_respond(message: discord.Message) -> bool:
    if message.author.id == bot.user.id:
        return False
    if message.id in seen_message_ids:
        return False
    if ALLOWED_CHANNEL_IDS and message.channel.id not in ALLOWED_CHANNEL_IDS:
        return False

    content_lower = (message.content or "").strip().lower()
    if not content_lower:
        return False

    is_orchestrator = (
        message.webhook_id is not None and message.webhook_id in ORCHESTRATOR_WEBHOOK_IDS
    )
    if is_orchestrator:
        consecutive_bot_turns[message.channel.id] = 0
        no_reply_prefixes = ("🏁", "📌", "[마감]", "[공지]", "[요약]", "[모의투자 후보]")
        if content_lower.startswith(no_reply_prefixes) or "[no_reply]" in content_lower:
            return False

    # 단순 감사·확인 인사에는 봇끼리 재답장하지 않음 (무한 루프 방지)
    trivial_ack = {"고마워", "고마워요", "감사", "감사합니다", "ㅇㅋ", "알겠어", "알겠습니다", "확인"}
    if message.author.bot and not is_orchestrator and content_lower.rstrip(".!~ ") in trivial_ack:
        return False

    mentioned = bot.user in message.mentions
    replied_to_me = (
        message.reference is not None
        and isinstance(message.reference.resolved, discord.Message)
        and message.reference.resolved.author.id == bot.user.id
    )
    triggered = any(trigger in content_lower for trigger in BOT_TRIGGERS)
    group_triggered = any(trigger in content_lower for trigger in GROUP_TRIGGERS)

    if message.author.bot and not is_orchestrator:
        if not ALLOW_BOT_TO_BOT:
            return False
        turns = consecutive_bot_turns.get(message.channel.id, 0)
        if turns >= MAX_BOT_TURNS:
            return False
        # 다른 봇이 말할 때는 명시적 멘션·답장·이름 호출에만 응답 (그룹 호출어 제외)
        return mentioned or replied_to_me or triggered

    # 사람이나 총괄 웹훅이 말했을 때는 카운터 초기화
    consecutive_bot_turns[message.channel.id] = 0

    # 총괄 웹훅이 특정 봇을 @멘션으로 지목했을 때는 그 봇만 응답
    if is_orchestrator and message.mentions:
        return mentioned

    if message.channel.id in AUTO_REPLY_CHANNEL_IDS:
        return True
    return mentioned or replied_to_me or triggered or group_triggered


async def build_prompt_history(channel: discord.abc.Messageable, current: discord.Message) -> list[types.Content]:
    history_messages: list[discord.Message] = []
    async for msg in channel.history(limit=MAX_HISTORY, before=current):
        if msg.content:
            history_messages.append(msg)
    history_messages.reverse()
    history_messages.append(current)

    contents: list[types.Content] = []
    for msg in history_messages:
        clean_text = msg.clean_content.strip()
        if not clean_text:
            continue
        if msg.author.id == bot.user.id:
            contents.append(types.Content(role="model", parts=[types.Part.from_text(text=clean_text)]))
        else:
            label = f"{msg.author.display_name} (봇)" if msg.author.bot else msg.author.display_name
            contents.append(
                types.Content(role="user", parts=[types.Part.from_text(text=f"[{label}] {clean_text}")])
            )
    return contents


def call_gemini(contents: list[types.Content]) -> str:
    config_kwargs: dict = {
        "system_instruction": SYSTEM_PROMPT,
    }
    if THINKING_LEVEL in {"LOW", "MEDIUM", "HIGH", "XHIGH"}:
        config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=THINKING_LEVEL)

    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=contents,
                config=types.GenerateContentConfig(**config_kwargs),
            )
            return response.text or ""
        except Exception as exc:
            last_exc = exc
            msg = str(exc)
            is_transient = any(k in msg for k in ("503", "UNAVAILABLE", "DEADLINE_EXCEEDED", "timeout", "Timeout"))
            if is_transient and attempt < 1:
                print("[retry] Gemini transient 503/timeout (attempt 1/1), sleeping 3s")
                time.sleep(3)
                continue
            raise
    if last_exc:
        raise last_exc
    return ""


@bot.event
async def on_ready() -> None:
    print(f"[ready] Logged in as {bot.user} (id={bot.user.id}) | model={GEMINI_MODEL}")


@bot.event
async def on_message(message: discord.Message) -> None:
    if not should_respond(message):
        return

    seen_message_ids.append(message.id)
    is_orchestrator = (
        message.webhook_id is not None and message.webhook_id in ORCHESTRATOR_WEBHOOK_IDS
    )
    if message.author.bot and not is_orchestrator:
        consecutive_bot_turns[message.channel.id] = consecutive_bot_turns.get(message.channel.id, 0) + 1

    try:
        async with message.channel.typing():
            contents = await build_prompt_history(message.channel, message)
            reply_text = await asyncio.to_thread(call_gemini, contents)
        for idx, chunk in enumerate(split_message(reply_text)):
            if idx == 0:
                await message.reply(chunk, mention_author=False)
            else:
                await message.channel.send(chunk)
    except Exception as exc:
        print(f"[error] {type(exc).__name__}: {exc}")
        await message.reply(
            f"잠깐 오류가 났어요 ({type(exc).__name__}). 잠시 후 다시 불러 주세요!",
            mention_author=False,
        )


if __name__ == "__main__":
    bot.run(DISCORD_BOT_TOKEN)
