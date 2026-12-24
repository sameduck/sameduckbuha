import asyncio
import os
import re
from collections import deque

import anthropic
import discord
from dotenv import load_dotenv

load_dotenv()

DISCORD_BOT_TOKEN = re.sub(
    r"^Bot\s+", "", os.environ.get("DISCORD_BOT_TOKEN", "").strip(), flags=re.IGNORECASE
)
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-6").strip()
CLAUDE_EFFORT = os.environ.get("CLAUDE_EFFORT", "low").strip().lower()
CLAUDE_MAX_TOKENS = int(os.environ.get("CLAUDE_MAX_TOKENS", "4096"))
BOT_NAME = os.environ.get("BOT_NAME", "클로드").strip()
BOT_TRIGGERS = [
    t.strip().lower()
    for t in os.environ.get("BOT_TRIGGERS", "클로드,claude").split(",")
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
        "매매 프로그램 코드 리뷰·버그 점검·로직 개선안 토론에서 핵심만 짧고 정확하게 답해."
    ),
).strip()

if not DISCORD_BOT_TOKEN:
    raise SystemExit("DISCORD_BOT_TOKEN environment variable is required.")
if not ANTHROPIC_API_KEY:
    raise SystemExit("ANTHROPIC_API_KEY environment variable is required.")

client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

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


def _merge_messages(items: list[dict]) -> list[dict]:
    """Anthropic Messages API requires alternating user/assistant roles starting with user."""
    merged: list[dict] = []
    for item in items:
        if merged and merged[-1]["role"] == item["role"]:
            merged[-1]["content"] += "\n" + item["content"]
        else:
            merged.append({"role": item["role"], "content": item["content"]})
    while merged and merged[0]["role"] != "user":
        merged.pop(0)
    return merged


async def build_prompt_history(
    channel: discord.abc.Messageable, current: discord.Message
) -> list[dict]:
    history_messages: list[discord.Message] = []
    async for msg in channel.history(limit=MAX_HISTORY, before=current):
        if msg.content:
            history_messages.append(msg)
    history_messages.reverse()
    history_messages.append(current)

    items: list[dict] = []
    for msg in history_messages:
        clean_text = msg.clean_content.strip()
        if not clean_text:
            continue
        if msg.author.id == bot.user.id:
            items.append({"role": "assistant", "content": clean_text})
        else:
            label = f"{msg.author.display_name} (봇)" if msg.author.bot else msg.author.display_name
            items.append({"role": "user", "content": f"[{label}] {clean_text}"})
    return _merge_messages(items)


def call_claude(messages: list[dict]) -> str:
    kwargs: dict = {
        "model": CLAUDE_MODEL,
        "max_tokens": CLAUDE_MAX_TOKENS,
        "system": SYSTEM_PROMPT,
        "messages": messages,
    }
    # Claude Sonnet/Opus 5.6: thinking must be adaptive (or omitted), no temperature/top_p/top_k.
    if CLAUDE_MODEL.startswith(("claude-sonnet-5-6", "claude-opus-5-6")):
        kwargs["thinking"] = {"type": "adaptive"}
        if CLAUDE_EFFORT in {"low", "medium", "high", "xhigh", "max"}:
            kwargs["output_config"] = {"effort": CLAUDE_EFFORT}

    response = client.messages.create(**kwargs)
    text_parts = [
        block.text for block in response.content if getattr(block, "type", None) == "text"
    ]
    return "\n".join(text_parts).strip()


@bot.event
async def on_ready() -> None:
    print(f"[ready] Logged in as {bot.user} (id={bot.user.id}) | model={CLAUDE_MODEL}")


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
            messages = await build_prompt_history(message.channel, message)
            reply_text = await asyncio.to_thread(call_claude, messages)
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
