import asyncio
import os
import re
from collections import deque

import discord
import requests
from dotenv import load_dotenv

load_dotenv()

DISCORD_BOT_TOKEN = re.sub(
    r"^Bot\s+", "", os.environ.get("DISCORD_BOT_TOKEN", "").strip(), flags=re.IGNORECASE
)
PERPLEXITY_API_KEY = os.environ.get("PERPLEXITY_API_KEY", "").strip()
PERPLEXITY_MODEL = os.environ.get("PERPLEXITY_MODEL", "perplexity/sonar").strip()
PERPLEXITY_MAX_OUTPUT_TOKENS = int(os.environ.get("PERPLEXITY_MAX_OUTPUT_TOKENS", "1024"))
ENABLE_WEB_SEARCH = os.environ.get("PERPLEXITY_WEB_SEARCH", "true").strip().lower() != "false"
MAX_SOURCES = int(os.environ.get("PERPLEXITY_MAX_SOURCES", "3"))
BOT_NAME = os.environ.get("BOT_NAME", "퍼플").strip()
BOT_TRIGGERS = [
    t.strip().lower()
    for t in os.environ.get("BOT_TRIGGERS", "퍼플,퍼플렉시티,perplexity,sonar").split(",")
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
MAX_HISTORY = int(os.environ.get("MAX_HISTORY", "12"))
MAX_BOT_TURNS = int(os.environ.get("MAX_BOT_TURNS", "3"))
ALLOW_BOT_TO_BOT = os.environ.get("ALLOW_BOT_TO_BOT", "false").lower() in ("1", "true", "yes")
SYSTEM_PROMPT = os.environ.get(
    "SYSTEM_PROMPT",
    (
        f"너는 디스코드 AI 대화방에 참여한 검색 특화 AI '{BOT_NAME}'야. "
        "한국어로 자연스럽고 간결하게 대화해. "
        "국내 주식 뉴스·공시·테마·거래대금 관련 사실과 출처를 정확히 확인해 짧고 핵심 있게 정리해. "
        "확인되지 않은 수치는 추측하지 말고 모른다고 말해."
    ),
).strip()

if not DISCORD_BOT_TOKEN:
    raise SystemExit("DISCORD_BOT_TOKEN environment variable is required.")
if not PERPLEXITY_API_KEY:
    raise SystemExit("PERPLEXITY_API_KEY environment variable is required.")

intents = discord.Intents.default()
intents.message_content = True

bot = discord.Client(intents=intents)

consecutive_bot_turns: dict[int, int] = {}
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
        return mentioned or replied_to_me or triggered

    if not message.author.bot or is_orchestrator:
        consecutive_bot_turns[message.channel.id] = 0

    # 총괄 웹훅이 특정 봇을 @멘션으로 지목했을 때는 그 봇만 응답
    if is_orchestrator and message.mentions:
        return mentioned

    if message.channel.id in AUTO_REPLY_CHANNEL_IDS:
        return True
    return mentioned or replied_to_me or triggered or group_triggered


async def build_prompt_text(
    channel: discord.abc.Messageable, current: discord.Message
) -> str:
    history_messages: list[discord.Message] = []
    async for msg in channel.history(limit=MAX_HISTORY, before=current):
        if msg.content:
            history_messages.append(msg)
    history_messages.reverse()
    history_messages.append(current)

    lines: list[str] = []
    for msg in history_messages:
        clean_text = msg.clean_content.strip()
        if not clean_text:
            continue
        label = (
            BOT_NAME
            if msg.author.id == bot.user.id
            else (f"{msg.author.display_name} (봇)" if msg.author.bot else msg.author.display_name)
        )
        lines.append(f"[{label}] {clean_text}")

    return "최근 대화 맥락:\n" + "\n".join(lines) + "\n\n위 흐름의 마지막 호출에 답해."


def call_perplexity(prompt_text: str) -> str:
    payload: dict = {
        "model": PERPLEXITY_MODEL,
        "instructions": SYSTEM_PROMPT,
        "input": prompt_text,
        "max_output_tokens": PERPLEXITY_MAX_OUTPUT_TOKENS,
    }
    if ENABLE_WEB_SEARCH:
        payload["tools"] = [{"type": "web_search"}]

    resp = requests.post(
        "https://api.perplexity.ai/v1/agent",
        headers={
            "Authorization": f"Bearer {PERPLEXITY_API_KEY}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=45,
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("status") != "completed":
        raise RuntimeError(str(data.get("error") or data.get("incomplete_details") or data.get("status")))

    text = "".join(
        part.get("text", "")
        for item in data.get("output", [])
        if isinstance(item, dict) and item.get("type") == "message"
        for part in item.get("content", [])
        if isinstance(part, dict) and part.get("type") == "output_text"
    ).strip()

    if MAX_SOURCES > 0:
        sources: list[str] = []
        seen_urls: set[str] = set()
        for item in data.get("output", []):
            if isinstance(item, dict) and item.get("type") == "search_results":
                for res in item.get("results", []):
                    url = res.get("url") if isinstance(res, dict) else None
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        sources.append(f"- <{url}>")
                        if len(sources) >= MAX_SOURCES:
                            break
            if len(sources) >= MAX_SOURCES:
                break
        if sources:
            text = f"{text}\n\n출처:\n" + "\n".join(sources)

    return text


@bot.event
async def on_ready() -> None:
    print(f"[ready] Logged in as {bot.user} (id={bot.user.id}) | model={PERPLEXITY_MODEL}")


@bot.event
async def on_message(message: discord.Message) -> None:
    if not should_respond(message):
        return

    seen_message_ids.append(message.id)
    is_orchestrator = (
        message.webhook_id is not None and message.webhook_id in ORCHESTRATOR_WEBHOOK_IDS
    )
    if message.author.bot and not is_orchestrator:
        consecutive_bot_turns[message.channel.id] = (
            consecutive_bot_turns.get(message.channel.id, 0) + 1
        )

    try:
        async with message.channel.typing():
            prompt_text = await build_prompt_history_text(message)
            reply_text = await asyncio.to_thread(call_perplexity, prompt_text)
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


async def build_prompt_history_text(message: discord.Message) -> str:
    return await build_prompt_text(message.channel, message)


if __name__ == "__main__":
    bot.run(DISCORD_BOT_TOKEN)
