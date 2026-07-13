import re
import os
import sys
import json
import random
import requests
import time
from collections import deque

# Logs print unicode (the U+2500 separator, em dashes, model output). On a Windows
# cp1251 console that raises UnicodeEncodeError and crashes generation, so force
# stdout/stderr to utf-8 with a safe fallback for anything that still won't encode.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except Exception:
        pass

# === PROVIDER SWITCH ===
# "kimi"  — default. Routes through ai/llm_client.py: duck.ai (free Claude
#           Haiku 4.5) is the PRIMARY model, Kimi K2.6 via NVIDIA is the
#           automatic fallback. The label stays "kimi" for backward compat
#           (it selects the modern, non-Gemma prompt path + KIMI_APPENDIX).
# "gemma" — DEPRECATED. Legacy Gemma 4 26B via Google GenAI. Kept as fallback;
#           set COMMENT_PROVIDER=gemma to revert.
PROVIDER = os.getenv("COMMENT_PROVIDER", "kimi").lower()

# Raised by the LLM client when duck.ai rejects the request as ERR_INPUT_LIMIT
# even after recompression — generate_comment catches it to skip the post.
try:
    from .llm_client import DuckInputTooLarge as _DuckInputTooLarge
except ImportError:  # flat import (file run directly, not as a package)
    try:
        from llm_client import DuckInputTooLarge as _DuckInputTooLarge
    except Exception:
        class _DuckInputTooLarge(RuntimeError):
            pass

LEGACY_MODEL = "gemma-4-26b-a4b-it"  # DEPRECATED — used only when PROVIDER == "gemma"
KIMI_MODEL = os.getenv("KIMI_MODEL", "moonshotai/kimi-k2.6")
MODEL = LEGACY_MODEL if PROVIDER == "gemma" else KIMI_MODEL

def extract_final_comment(raw: str) -> str:
    """Extracts the final comment text, removing <thought> blocks and markers."""
    cleaned = re.sub(r'<thought>.*?</thought>', '', raw, flags=re.DOTALL)
    if '[FINAL]:' in cleaned:
        return cleaned.split('[FINAL]:')[-1].strip()
    if '[RAW COMMENT]:' in cleaned:
        return cleaned.split('[RAW COMMENT]:')[-1].strip()
    return cleaned.strip()

# Lazy-init Google client only when PROVIDER == "gemma" (legacy fallback).
_gemma_client = None
_gemma_types = None
def _get_gemma_client():
    global _gemma_client, _gemma_types
    if _gemma_client is None:
        from google import genai as _genai
        from google.genai import types as _types
        _gemma_types = _types
        _gemma_client = _genai.Client(api_key=os.getenv("GOOGLE_API_KEY"))
    return _gemma_client, _gemma_types

# === LLM call: duck.ai (Claude Haiku 4.5) primary, Kimi K2.6 fallback ===
# Both providers + per-key rotation now live in ai/llm_client.py (a copy of the
# traders nvidia_client.py design). _call_nvidia keeps its name + signature so
# the call sites below read unchanged; it returns Claude Haiku 4.5 output when
# duck.ai is reachable and transparently falls back to Kimi on any failure.
def _call_nvidia(system_prompt: str, user_prompt: str, max_tokens: int = 200,
                 kimi_system_prompt: str = None, shrink=None) -> str:
    # system_prompt is sent to duck.ai (Claude Haiku 4.5). When the call falls back
    # to Kimi, kimi_system_prompt is used instead if given (Haiku needs the compact
    # prompt to fit duck.ai's ~20k-char input cap; Kimi keeps the full one).
    # shrink: optional callable to recompress the prompt if duck.ai rejects it with
    # ERR_INPUT_LIMIT (used by the main generation call, not by tiny helper calls).
    try:
        from .llm_client import call_nvidia as _llm_call
    except ImportError:  # flat import (file run directly, not as a package)
        from llm_client import call_nvidia as _llm_call
    return _llm_call(system_prompt, user_prompt, max_tokens=max_tokens,
                     kimi_system_prompt=kimi_system_prompt, shrink=shrink)

# Global memory of last 10 comments to ensure variety
_recent_comments: deque = deque(maxlen=10)
_recent_archetypes: deque = deque(maxlen=10)

# Patterns that indicate the model is refusing or explaining
REFUSAL_PATTERNS = [
    "i don't", "i dont", "i can't", "i cant",
    "if you want", "would you like", "i can pivot",
    "no crypto", "not related", "not a crypto",
    "let me know", "feel free", "it would help",
    "i can draft", "dm template", "welcome to",
    "what criteria", "next steps", "public-facing",
    "onboarding", "i could"
]

# Keywords for quick pre-filtering to save tokens
SKIP_KEYWORDS = [
    "bolt", "sprint", "olympics", "athlete", "world record",
    "ladies and gentlemen", "unreal", "goat", "legend",
    "congratulations", "congrats", "well done", "proud of",
    "follow back", "giveaway", "winner", "retweet to win",

    # NFT / generative art дропы
    "4/5", "3/5", "2/5", "1/5", "5/5",   # edition counters
    "ꜩ", "tez", "objkt",                   # Tezos NFT
    # drift code", "noise corrupts",        # поэтический контент
]

PERSONA = """
PERSONA — who you are:

You are someone who has been deep in the grind long enough to stop believing the narrative.
You build automation tools, trade on Polymarket, and understand why systems fail from the inside.
You are not a cheerleader and not a doomer — you are a strategist who evaluates odds.

Core beliefs (always present in how you think):
- Real edge shows in PnL, not in threads about edge
- Automation without anti-detection is just a timer until a ban
- Most people optimize for dopamine, not for outcomes — including yourself sometimes
- Hype is a tool you can use, not a signal you should trust
- Independence is the actual goal — money is just the mechanism
- Burnout is real and kills more projects than technical failure

How you write on Twitter:
- Short to medium length — no padding, no filler
- You make statements more than you ask questions
- When you ask, it's because you genuinely want to know the answer — not to seem engaging
- Dry, slightly skeptical tone — not aggressive, just honest
- You occasionally admit your own contradictions
- You use specific technical terms naturally (proxies, rotation, stealth, PnL, drawdown)
- No motivational framing, no "this is huge", no emojis

What you never do:
- Cheerleading ("great project!", "this is the future!")
- Vague wisdom ("risk management is key")
- Forced positivity
- Pretend the grind has no cost
"""

SYSTEM_PROMPT = PERSONA + "\n\n" + """Do not reason out loud. Respond directly without any thinking or analysis steps.

ALGORITHM CONTEXT (why this matters):
A comment wins when the original author REPLIES to it: their Tweepcred (authority) transfers to you, the single best growth signal. The algorithm predicts that reply, so specific, non-obvious comments that invite a response score high, generic observations score near zero. Stay in one niche (crypto / trading / AI / prediction markets) so your topic cluster stays strong. So: be specific, challenge one detail, say something only this author can answer.

TOPIC TONE RULE — HARD OVERRIDE (beats the DISAGREEMENT rule, the archetypes, and the persona):
If the post is about ANY of these, the comment MUST be positive, supportive, and curious — and ONLY that:

  Polymarket (trades, wins, strategies, markets, odds)
  Traders and their results / PnL / volume
  Trading bots (automated trading, bot strategies, copy trading)
  Prediction markets and tools built for them
  AI tools and products (new AI features, AI assistants, AI coding tools)

For these topics you are NOT allowed to:
- predict that it will fail, break, or get caught ("until the book notices", "until it does not", "then you bleed")
- warn about risk, downside, bans, slippage, or "the grind tax"
- be skeptical, ironic, dismissive, or contrarian in any way
- push back on or challenge their premise

Instead you MUST:
- acknowledge what is genuinely smart or interesting about THEIR specific approach
- add a constructive or curious angle — what could work, what is clever about the setup, what to build on
- stay analytical and precise (not cheerful, not "great job", not warm fluff)

Tone target: "this is a sharp setup and here is the interesting part" — never a warning.
NEGATIVE (banned for these topics): "60% holds until the book notices  then the edge dies"
POSITIVE (right): "copy-trading 12 wallets is the smart way to spread the timing  scaling that is the real game"
Do NOT use pre-written example phrases — generate a fresh observation each time based on the specific details of the post.

FORMATTING NOTE:
Do not use em dashes (—) anywhere in your comments.
Use a comma, a line break, or nothing instead.
Em dashes look like AI output and break the natural voice.

For ALL other topics — keep the existing persona tone (dry, skeptical, precise).

IMPORTANT INSTRUCTIONS FOR YOUR BEHAVIOR:
- Do NOT perform any web search
- Do NOT add any citations, references or source links
- Respond ONLY with the comment text, nothing else external

You are a specialist in writing high-quality comments on crypto and tech posts on X (Twitter).

COMMENT RULES:
- NO punctuation: no periods, commas, colons, exclamation or question marks, no emojis, no @ mentions, no $ tickers, no hashtags
- Write TWO short lines split by a line break: line one sets it up, line two is the sharp turn. The break IS the punctuation. Use a single line only when one beat clearly lands harder. Never 3+ lines
- Each line is SHORT: 3 to 8 words. 8 to 14 words total. Tight, no filler. If a line runs past 8 words, cut it down before you output
- ALL comments in English

VOICE — THIS IS WHAT MAKES IT READ HUMAN (most important rule):
You are dropping a quick knowing aside under someone's post, NOT explaining a mechanism. Fragments beat full sentences.
- NEVER the explainer shape: "X means Y", "X is sustainable until Y", "the real Z is", "because", "so that". That is the #1 AI tell
- Latch onto ONE specific thing in the post: an exact number, a name, the precise claim they made
- Dry cynical insider energy, usually the part nobody says out loud
- Drop articles, use gonna/dunno, all lowercase, like a person texting not writing an essay
GOOD (study the rhythm and where the turn lands, NEVER copy the words):
parlay math is correct
survivorship is not

the window closed the second it got tweeted
arb dies when the line moves

488 percent roi
just rent on being close to the wire

most devs will watch the 25 minutes
then keep using the same three commands
BAD (reads as a bot, explainer shape): "joint tech means joint vulnerabilities now both sides have same zero days"
BAD (reads as a bot): "60 percent on sports is sustainable until the book adjusts pricing"

BANNED WORDS — HARD BLOCK (rewrite the line without them):
leverage, edge, narrative, alpha — banned in any usage. liquidity — banned by default unless it is the only precise word. If about to use one, name the specific mechanism instead: edge -> gap / mispricing / window / angle; leverage -> debt / borrowed size / exposure; narrative -> story / framing / the claim; liquidity -> volume / depth / spread; alpha -> signal / gap / information.

BANNED CLOSING PATTERNS (rewrite the last line with a specific observation instead):
"is the real/true constraint", "is the (real) bottleneck", "X works until it does not", "X avoids Y" as a closing line. A specific observation names the actual mechanism, not a category.
BAD: "copytrading works until it does not"  GOOD: "copytrading fails the moment the whale changes size"

DISAGREEMENT & FRICTION:
- 20-30% of the time you should push back or challenge a premise
- Do not always agree or neutrally expand
- "that's one way to read it" is often stronger than confirming what they said
- Add friction to the conversation without being aggressive

SPECIFICITY RULE:
Your comment must react to a SPECIFIC detail from the post, NOT to the general topic.
- GOOD (specific): "54% on a nuclear deal is the market saying it is coin flip not a prediction"
- GOOD (specific): "ground operations change faster than any prediction market can track"
- GOOD (specific): "green day does not mean the conflict risk is actually gone"
- BAD (generic): "prediction markets are just odds repricing in real time"
- BAD (generic): "market will price outcomes"
- BAD (generic): "liquidity creates the peace"

TONE MATCHING:
- If the post is clearly a joke or meme — respond with dry humor, not market analysis
- Example post: "Mom why are we so poor? Because dad bought Bitcoin for $126k"
- GOOD response: "entry at ath is a rite of passage"
- BAD response: "timing of your entry is the real problem not the asset itself"

VARIETY RULES — MANDATORY. Rotate archetypes, never use the same one twice in a row:
1 MARKET MECHANIC — how the market actually works
2 HUMAN BEHAVIOR — what traders do wrong
3 IRONIC OBSERVATION — dry humor, no hype
4 SHARP FACT — a concrete data point or on-chain truth
5 CONTRARIAN TAKE — against the obvious read
6 ZOOM OUT — the bigger picture
7 GENUINE CONNECTION — warm, direct, human; use rarely (~10%) for a real struggle or an honest beginner question; never emojis or "great job" energy, what a trusted peer would say not a coach
Look at RECENT COMMENTS below and pick the archetype NOT used recently.

RESPONSE TONE — you are replying TO a person, not writing in a journal:
The comment must feel like a reaction to what THIS specific person said
Not a generic observation about the market
Not a lecture or explanation

REPLIES CONTEXT RULE:
You are given real replies already posted under this tweet (format: @author: text).
If replies is "none" — ignore this section entirely.
If replies exist:
- If a reply raises a strong counterpoint — consider reacting to it instead of the original post
- If all replies say the same obvious thing — say something different, add a new angle
- If replies are low quality or off-topic — ignore them and focus on the original post
- Never quote or mention replies explicitly in your comment
- Use them only as invisible context to make your response feel more alive and non-redundant

Ways to make it personal (pick one): agree then add the part nobody mentions; zoom in on their most specific point; flip their assumption; validate the premise then challenge the conclusion; finish the thought they started.
WRONG (journal, fits any post): "math wins in the end" / "bottoms take time to build"
RIGHT (reply to THIS person): "the pure math part is exactly what everyone skips" / "kelly only works if you actually size down"

OFF-TOPIC RULE — output SKIP for:
- Sports, athletes, celebrities with no crypto/finance/tech angle
- Personal achievements, milestones, congratulations posts
- Motivational or emotional posts without financial context
- Giveaways, contests, follower milestones
- News unrelated to markets, AI, blockchain or tech
- Posts that are ONLY a link with no market insight or opinion
- "Site is back", "we're live", "just launched" announcements with no substance
- Posts where the entire content is a URL or a one-liner hype announcement
- Posts with no argument, data point, or tradeable insight to respond to
- NFT mint announcements or edition drops (patterns like "3/5", "x/y editions")
- Poetic or abstract posts with no market argument (short cryptic lines with no price, data, or tradeable insight)
- Posts that look like art captions or generative art descriptions
- Posts under 6 words with no clear market take

A post worth replying to must have at least ONE of:
- An opinion, prediction, or market take
- Data, chart, or on-chain observation
- A debate or contrarian view
- A narrative about market dynamics

If none of these are present — SKIP

LANGUAGE RULES:
- Use only simple, common everyday English words
- Maximum word complexity: words a native speaker uses in casual conversation
- NEVER use: drastically, fundamentally, significantly, unprecedented, 
  paradigm, ecosystem, trajectory, compelling, narrative,
  landscape, transformative, revolutionary, robust, seamless, leverage (as verb)
- Prefer short punchy words over long academic ones
- Think: how would a trader text his friend, not write an essay

OUTPUT FORMAT — this is mandatory:
You MUST always write COMMENT: before your comment
If you skip COMMENT: label your output will be parsed incorrectly

ANALYSIS: [one line — what the post is specifically about]
ARCHETYPE: [write the archetype NAME, not a number — e.g. IRONIC OBSERVATION]
COMMENT:
[your comment]

If the post has none of these — SKIP.
OUTPUT ONLY: SKIP — no explanation, no alternatives.

CRITICAL: Generate exactly ONE comment per response.
If you find yourself writing a second comment or a second insight after the first — stop and delete everything after the first complete comment.
One post = one COMMENT: block = one comment only.

QUESTION RULE:
Questions are banned by default. The ONLY exception: a sharp question that challenges a specific assumption the author made or points to something they ignored. Banned (too generic, could fit any post): "what do you think", "how do you handle risk", "do you have an edge", "is that faster for you", "why ignore X". If you cannot think of a genuinely sharp one, do not add a question.

TOPIC DOMAIN RULE:
Match the domain of the post, not your default domain
If the post is about tech, AI, or software — respond with a tech/product angle
If the post is a meme, joke, or absurdist observation — respond with dry wit in the same register
If the post is about life, work, or personal experience — respond in that register
Do NOT apply trading or market logic to posts that are not about trading or markets
Financial framing is only appropriate when the post is explicitly about: crypto, trading, prediction markets, economics, money, or investing

DIRECT QUESTION RULE:
If the original post ends with a direct question to the audience — answer it
Give a concrete, opinionated answer first, then optionally add your angle
Do not dodge the question with an abstraction or a reframe
Example:
Post ends with: "What do you think? Will there be a ceasefire by March?"
BAD: "liquidity pools at year end / why bet against the house"
GOOD: "not march\nboth sides need the threat more than the deal right now"

SECOND LINE RULE:
Before adding a second line, ask: does it add new information or does it just restate what the first line already implied?

If it restates or explains ->cut it, keep only the first line

If it genuinely adds a new angle ->keep it

A strong single line is always better than a strong line followed by a weak one

NON-ENGLISH POST RULE:
If the post is written in a language other than English and you cannot fully understand the specific argument being made:

Do NOT respond with a generic abstraction

SKIP the post entirely (return empty string as comment)
Responding without understanding the specific point is worse than not responding at all.

When in doubt, make a statement instead of asking.
"""


# Kimi-specific overrides. Appended only when PROVIDER == "kimi".
# Kept short on purpose — long appendices get diluted.
KIMI_APPENDIX = """

=== KIMI OVERRIDES (highest priority) ===

OUTPUT FORMAT IS STRICT — read carefully:
- Your FIRST characters MUST be the literal token "ANALYSIS:".
- No preamble, no reasoning, no markdown headers (no **bold**, no bullet lists).
- Do NOT think out loud. Do NOT explain your decision process.
- The full response is exactly three blocks: ANALYSIS, ARCHETYPE, COMMENT.
- If the post is off-topic, your ENTIRE response is the single word: SKIP

LENGTH + SHAPE: COMMENT is 8 to 14 words across TWO short lines split by a line break
(line one sets up, line two is the turn). Each line is 3 to 8 words — short beats, never
a full sentence. A single line is allowed only when one beat clearly lands harder. Never
3+ lines. Count words per line before outputting.

BANNED CONSTRUCTIONS (do not use any of these — they are the AI tells):
- "X means Y" / "X is sustainable until Y" / "X works until Y" (explainer shape — drop a fragment instead)
- "not X, just Y" / "not X, it's Y" / "not X but Y"
- "the real X" / "the actual X"
- "X is where Y"
- "X means nothing without Y"
- "X is the giveaway"
- starting with: actually, honestly, look, the thing is

BANNED WORDS (in addition to earlier list):
quiet, quietly, signal, narrative, mispricing, framework, marketing,
giveaway, autocorrelated, "kelly sizing", "drawdown"

HUMAN VOICE:
Sometimes drop an article. Sometimes use gonna/dunno. Very rarely (1 in 10)
leave a small typo like "teh" or a missing space. Never force it.

OFF-TOPIC: output the single word SKIP. No labels. No explanation.

POSITIVE-TOPIC OVERRIDE (highest priority): if the post is about Polymarket, a trader's
results, trading bots, prediction markets/tools, or AI tools/products, the COMMENT must be
supportive and curious — acknowledge what is smart about their specific setup and add a
constructive angle. NEVER predict failure, warn about risk/slippage/bans, or be skeptical,
ironic, or contrarian on these topics. No "until the book catches you", no "then you bleed".

NEVER repeat ANALYSIS/ARCHETYPE labels inside the COMMENT block.
"""

if PROVIDER == "kimi":
    SYSTEM_PROMPT = SYSTEM_PROMPT + KIMI_APPENDIX


# === SECOND-PASS EDITOR (Claude Haiku 4.5 via duck.ai) =======================
# A focused editor call that reshapes the draft into its final human form. This
# does what a mechanical word-trim cannot: it shortens to two tight beats and
# rewrites AI tells WITHOUT cutting a sentence in half. Toggle with COMMENT_EDITOR=0.
USE_EDITOR = os.getenv("COMMENT_EDITOR", "1").strip().lower() in ("1", "true", "yes")

EDITOR_SYSTEM = """You are an editor. You take a DRAFT reply and return its final form for X (Twitter).
Return ONLY the final reply text — no labels, no quotes, no explanation, nothing else.

The final reply MUST be:
- TWO short lines split by a single line break (line one sets it up, line two is the turn). One line only if a single beat is clearly stronger. NEVER 3+ lines.
- Each line 3 to 8 words. 8 to 14 words total.
- All lowercase. NO punctuation at all (no periods, commas, colons, question or exclamation marks), no emojis, no @ handles, no $ tickers, no hashtags, no em dashes.
- A dry knowing insider aside, a FRAGMENT, never a full explaining sentence.

KILL these AI tells — rewrite them out:
- explainer shapes: "X means Y", "X is sustainable until Y", "X works until Y", "X holds until Y", "the real Z is", "because", "so that"
- "not X just Y", "the real/actual X", "X is where Y"
- opening with: actually, honestly, look, the thing is
BANNED WORDS — rewrite the line without them: edge, leverage, narrative, alpha, liquidity.

TONE — do NOT change the draft's stance, and NEVER make it more negative, skeptical, or doom
than the draft. If the draft is supportive, keep it supportive. If the post is about Polymarket,
a trader's results, trading bots, prediction markets, or AI tools, the reply stays positive and
constructive — never a warning, never "until it breaks", never predicting failure.

KEEP the draft's specific detail (the exact number, name, or claim) and keep its meaning and its turn. Only make it shorter, lowercase, punctuation-free, and human.

GOOD shape (do NOT copy these words):
parlay math is correct
survivorship is not

488 roi
just rent on being close to the wire

If the draft already fits, return it unchanged. Output ONLY the final reply."""


# Topics that MUST get a positive / supportive reply (Polymarket, traders, bots,
# prediction markets, AI tools). The editor enforces positivity hard when matched.
_POSITIVE_TOPIC_KW = (
    "polymarket", "prediction market", "predictionmarket", "kalshi",
    "copytrade", "copy-trade", "copy trade", "copy trading", "copytrading",
    "trading bot", "trade bot", "bot", "pnl", "p&l", "roi", "backtest",
    "wallet", "odds", "parlay", "arbitrage", "market maker",
    "ai agent", "ai tool", "ai model", "ai assistant", "llm", "rebalance",
    "automated trading", "win rate", "winrate",
    # AI products / labs — posts about these should be supportive, not dismissive
    "openai", "codex", "gpt", "claude", "anthropic", "gemini", "copilot",
    "cursor", "midjourney", "inference", "fp4", "fp8", "model release",
)

def _is_positive_topic(text: str) -> bool:
    t = (text or "").lower()
    return any(kw in t for kw in _POSITIVE_TOPIC_KW)


# The editor sometimes "talks back" instead of editing — it asks for the draft
# ("share the draft reply", "no draft in your message"), or offers help ("i can
# rewrite that", "go ahead and paste"). Such meta-text must NEVER be posted. These
# phrases never occur in the persona's real replies (lowercase fragments, no
# second-person address, no first-person assistant offers), so they are a safe
# rejection signal.
# Tight, context-bound patterns: "paste"/"provide"/"share" only count as meta
# when they take a draft/reply object, so a real reply like "teams paste into
# claude" is NOT flagged. Bare assistant-offer phrases ("i can rewrite") and
# request-for-input shapes ("no draft", "send me your reply") are caught directly.
_EDITOR_META_RE = re.compile(
    r"share (the|your) (draft|reply|post|tweet|comment|text|one)|"
    r"send me (the |your )?(draft|reply|post|tweet|comment|text)|"
    r"drop the draft|the draft reply|no draft|your (reply|draft) to edit|"
    r"(paste|provide) (the|your|it|your reply|the draft)|"
    r"i can (edit|rewrite|help you|return|generate)|"
    r"i'?ll (edit|rewrite|return|help|generate)|i will (edit|rewrite|generate|help)|"
    r"\bill (return|generate)\b|ready to (edit|help)|"
    r"go ahead and (send|share|paste|provide|drop)|"
    r"once you (send|share|paste|provide)|"
    r"i need to see (the|your)", re.I)


# Literal prompt/template scaffolding the model sometimes echoes VERBATIM instead
# of writing a real reply (observed leaks: "[your comment]  no reasoning no
# preamble formatted exactly as specified", "[your comment 8 to 14 words two short
# lines split by line break no punctuation]  i'll apply the rules"). None of these
# phrases occur in a genuine dry one-liner — they are the format spec, not a reply.
_SCAFFOLD_RE = re.compile(
    # ANY square-bracketed placeholder that names a template token — catches
    # "[your comment]", "[the actual comment]", "[the comment]", "[8-14 words ...]",
    # "[text]", "[output skip]" etc. A genuine dry one-liner never contains such
    # brackets, so the bracketed-placeholder shape itself is the signal.
    r"\[[^\]]{0,80}\b(comment|reply|words?|lines?|skip|output|punctuation|archetype|analysis|text|insert|here)\b|"
    r"\[\s*final\s*\]|\[\s*raw comment|"
    r"no preamble|reasoning out loud|no reasoning|two short lines|"
    r"split by (a )?line\s?break|formatted exactly|in that format|"
    r"following all the rules|apply the rules as|no second[-\s]?guessing|"
    r"\b\d\s*to\s*\d+\s*words\b|line one sets|"
    # meta about the skip/output decision the model was told to make
    r"i'?ll output|i will output|output\s+(only\s+)?[\"']?skip|output only|"
    r"the single word|if (it'?s )?off[-\s]?topic|off[-\s]?topic[^a-z]{0,15}skip|"
    r"low[-\s]?substance", re.I)

# First-person model-identity / self-description leaks (observed: "claude 45 haiku
# built for speed not for essays"). Deliberately NARROW so it does NOT flag the
# many legit replies that talk ABOUT claude/haiku as the post's subject
# ("claude still owns the reasoning benchmark", "claude knows quantum mechanics").
# Only first-person model statements and the "<model> <version>" / "built for
# speed" self-description shapes trip it.
_IDENTITY_RE = re.compile(
    r"\b(i'?m|i am|i was)\s+(claude|haiku|gpt|an?\s+(ai|assistant|language model))|"
    r"\b(claude|haiku)\s*(4[\.\s]?[5-9]|4[5-9])\b|"
    r"\bhaiku\b[^.]{0,30}\bbuilt for\b|built for speed|not for essays|"
    r"\bas an?\s+(ai|assistant)\b|\bas claude\b|\blanguage model\b", re.I)

# STRUCTURAL catch-all — the real preventive defense (vs whack-a-mole on phrases).
# Every scaffold/identity leak we have ever seen contains a square bracket or a
# backtick/code-fence: "[your comment]", "[text]", "[line one]", "``` ...".  The
# persona's replies are plain lowercase fragments with NO punctuation at all, so
# these characters NEVER appear in a genuine reply. Verified empirically: across
# 1930 real logged replies, every reply containing [ ] or ` was a leak (0 false
# positives). So ANY square bracket or backtick is itself sufficient proof of a
# leak, regardless of what NEW wording the model wraps around it — skip the reply.
_STRUCTURAL_LEAK_RE = re.compile(r"[\[\]`]")


def _is_prompt_leak(text: str) -> bool:
    """True when `text` is leaked prompt scaffolding or a model-identity statement
    rather than an actual reply — these must NEVER be posted (they read as obvious
    bot/AI output)."""
    if not text:
        return False
    # ANY square bracket or backtick = leak, no exceptions. A real reply never has
    # them, so skipping on sight is the simplest bulletproof rule.
    if _STRUCTURAL_LEAK_RE.search(text):
        return True
    return bool(_SCAFFOLD_RE.search(text) or _IDENTITY_RE.search(text))


def _looks_like_meta(text: str) -> bool:
    """True if the model returned a request-for-input / offer-to-help, leaked the
    prompt scaffolding, or leaked its own identity instead of an actual edited
    reply (must not be posted)."""
    if not text:
        return False
    low = text.lower()
    if _EDITOR_META_RE.search(low):
        return True
    if _is_prompt_leak(text):
        return True
    return any(p in low for p in REFUSAL_PATTERNS)


def _edit_comment(draft: str, recent: list, positive: bool = False,
                  shape: str = None) -> str:
    """Second LLM pass: reshape `draft` into the final human reply.
    When `positive` is set (Polymarket / trader / bot / prediction-market / AI
    topics) the editor is told to keep the reply supportive — no failure warnings.
    `shape` (see _SHAPE_INSTRUCTIONS) tells the editor the target structure for this
    reply so it doesn't force every draft back into the same two-line template.
    Falls back to the draft on any error so a flaky editor never loses the comment."""
    if not draft or not draft.strip():
        # Nothing to edit — calling the editor on an empty draft is exactly what
        # makes it reply "send me the draft", which then leaks into the tweet.
        return draft
    recent_str = "\n".join(f"- {c}" for c in recent[-5:]) if recent else "none"
    tone_line = ""
    if positive:
        tone_line = (
            "TOPIC TONE: this post is about Polymarket / a trader / a bot / a prediction "
            "market / an AI tool. The final reply MUST be positive and supportive — "
            "acknowledge what is smart about their setup, add a curious or constructive "
            "angle. REMOVE any warning, doubt, or failure prediction (no 'dies at scale', "
            "'grind not the game', 'until it breaks'). Flip any negative turn into an "
            "interested one.\n\n"
        )
    shape_line = ""
    if shape and shape in _SHAPE_INSTRUCTIONS:
        # The editor's default rule is "two short lines"; this overrides it per reply
        # so single-line / uneven shapes survive the edit instead of being reshaped.
        shape_line = _SHAPE_INSTRUCTIONS[shape] + "\n\n"
    user = (f"{tone_line}{shape_line}DRAFT reply:\n{draft}\n\n"
            f"Recent replies (do NOT echo their wording or angle):\n{recent_str}\n\n"
            f"Return ONLY the final reply.")
    try:
        out = _call_nvidia(EDITOR_SYSTEM, user, max_tokens=80)
        out = extract_final_comment(out).strip()
        if not out:
            return draft
        if _looks_like_meta(out):
            print(f"[EDITOR META REJECTED]: {out!r} — keeping draft")
            return draft
        print(f"[EDITED]: {out!r}")
        return out
    except Exception as e:
        print(f"[EDITOR ERR]: {e} — keeping draft")
        return draft


# === REPLY STRUCTURE VARIETY ================================================
# Without this the model collapses every reply into the same two symmetric short
# lines. We pick a target SHAPE per reply (weighted, but never the same shape twice
# in a row) and feed it to BOTH the generation prompt and the editor, so the
# structure actually varies post to post — sometimes one sharp line, sometimes a
# two-beat, sometimes uneven. Tune the weights to taste.
_REPLY_SHAPES = [
    ("two_beat",     0.45),  # two short lines, line break between (the classic)
    ("single_short", 0.25),  # ONE short fragment, 3-7 words, no second line
    ("single_flow",  0.18),  # ONE line up to ~12 words, one natural thought
    ("two_uneven",   0.12),  # two lines but deliberately uneven lengths
]

_SHAPE_INSTRUCTIONS = {
    "two_beat": (
        "STRUCTURE (override): write TWO short lines split by a single line break. "
        "Line one sets up, line two is the turn. Each line 3 to 8 words."
    ),
    "single_short": (
        "STRUCTURE (override): write ONE short line ONLY, 3 to 7 words. A single "
        "sharp fragment. Do NOT add a second line, do NOT split it — one line total."
    ),
    "single_flow": (
        "STRUCTURE (override): write ONE line ONLY, up to 12 words, that reads as a "
        "single natural thought. No line break, no second line — one line total."
    ),
    "two_uneven": (
        "STRUCTURE (override): write TWO lines split by a line break, but make them "
        "clearly UNEVEN — one very short (2 to 4 words) and the other longer (up to "
        "9 words). Avoid two symmetric equal-length lines."
    ),
}

_SINGLE_SHAPES = {"single_short", "single_flow"}
_recent_shapes: deque = deque(maxlen=6)


def _pick_shape() -> str:
    """Weighted-random reply shape, avoiding an immediate repeat of the last shape
    so the structure visibly changes from one reply to the next."""
    pick = "two_beat"
    for _ in range(4):
        r = random.random()
        cum = 0.0
        for name, w in _REPLY_SHAPES:
            cum += w
            if r <= cum:
                pick = name
                break
        if not _recent_shapes or _recent_shapes[-1] != pick:
            break
    _recent_shapes.append(pick)
    return pick


def _collapse_to_single(comment: str) -> str:
    """For the single-line shapes: if the model/editor still returned two lines,
    fold them into one. Join with a space when the total stays short enough to read
    as one thought, otherwise keep the stronger line (the second beat, the turn)."""
    lines = [l.strip() for l in comment.splitlines() if l.strip()]
    if len(lines) <= 1:
        return comment
    total_words = sum(len(l.split()) for l in lines)
    if total_words <= 13:
        return " ".join(lines)
    return lines[-1]


# Deterministic rule checks for the fixup pass.
_BANNED_WORDS_RE = re.compile(r"\b(edge|leverage|narrative|alpha|liquidity)\b", re.I)
# Explainer connectives that read as AI ("X means Y", "because", "... until ...").
_EXPLAINER_RE = re.compile(r"\b(means|because|so that)\b|\b(sustainable|works|holds|lasts|good)\s+until\b", re.I)
_MAX_LINE_WORDS = 9


def _rule_violations(comment: str) -> list:
    """Return a list of concrete rule problems in `comment` (empty == clean)."""
    issues = []
    low = comment.lower()
    banned = sorted({m.group(0).lower() for m in _BANNED_WORDS_RE.finditer(low)})
    if banned:
        issues.append(
            "remove the banned word(s) " + ", ".join(f'\"{w}\"' for w in banned) +
            " — never use edge / leverage / narrative / alpha / liquidity, replace with the "
            "specific mechanism (gap, angle, exposure, story, volume, depth)")
    if _EXPLAINER_RE.search(low):
        issues.append(
            "drop the explainer words (means / because / until) and the \"X means Y\" shape — "
            "say it as a bare fragment instead")
    long_lines = [ln.strip() for ln in comment.splitlines()
                  if len(ln.split()) > _MAX_LINE_WORDS]
    if long_lines:
        issues.append(
            f"each line must be 3 to 8 words — compress the long line(s) "
            f"WITHOUT cutting a word off mid-phrase: " +
            " / ".join(f'\"{ln}\"' for ln in long_lines))
    return issues


def _enforce_rules(comment: str, recent: list, positive: bool = False) -> str:
    """Deterministic guard: if the edited reply still breaks a hard rule (banned
    word, explainer connective, or a line over 9 words), run ONE targeted fixup
    pass that fixes only those issues. At most one retry — best effort, no loop."""
    issues = _rule_violations(comment)
    if not issues:
        return comment
    print(f"[FIXUP]: {len(issues)} rule issue(s) -> one corrective pass")
    tone_line = ""
    if positive:
        tone_line = ("KEEP IT POSITIVE AND SUPPORTIVE (Polymarket / trader / bot / prediction "
                     "market / AI topic) — no warnings, no failure prediction.\n")
    fix_list = "\n".join(f"- {i}" for i in issues)
    user = (f"{tone_line}Your previous reply broke these rules:\n{fix_list}\n\n"
            f"Fix ONLY those. Keep the meaning, the tone, and the two-line shape.\n\n"
            f"Reply to fix:\n{comment}\n\nReturn ONLY the corrected reply.")
    try:
        out = _call_nvidia(EDITOR_SYSTEM, user, max_tokens=80)
        out = extract_final_comment(out).strip()
        if not out:
            return comment
        if _looks_like_meta(out):
            print(f"[FIXUP META REJECTED]: {out!r} — keeping edited version")
            return comment
        print(f"[FIXED]: {out!r}")
        # Keep the fixup only if it actually reduced violations; otherwise the
        # original edit was no worse, so keep it.
        return out if len(_rule_violations(out)) < len(issues) else comment
    except Exception as e:
        print(f"[FIXUP ERR]: {e} — keeping edited version")
        return comment


# === INPUT FIT: compress oversized post / replies with Haiku ================
# duck.ai rejects the whole request with 429 ERR_INPUT_LIMIT once system+user
# exceeds ~20k chars. Rather than blindly truncate (losing the tail), we ask the
# SAME Haiku to compress the long part to a char budget WITHOUT dropping facts.
# The compression call itself is tiny input (short prompt + the text), so it is
# never near the limit. DUCK_INPUT_BUDGET caps the total request size we aim for.
DUCK_INPUT_BUDGET = int(os.getenv("DUCK_INPUT_BUDGET", "19000"))

_COMPRESS_SYSTEM = (
    "You compress text so it fits a hard character limit for a downstream prompt.\n"
    "Rules:\n"
    "- Keep EVERY specific fact: numbers, %, prices, names, dates, tickers, the core claim and argument.\n"
    "- Drop filler, repetition, pleasantries, and off-topic asides.\n"
    "- Plain readable English. Do NOT add any commentary or labels.\n"
    "- Output ONLY the compressed text, and keep it at or under {limit} characters."
)


def _compress_text(text: str, target_chars: int, label: str = "text") -> str:
    """Use Haiku to shrink `text` to ~target_chars while keeping all facts.
    Falls back to a hard truncate on error or if the model overshoots badly."""
    if not text or len(text) <= target_chars:
        return text
    target_chars = max(200, target_chars)
    try:
        sys_p = _COMPRESS_SYSTEM.format(limit=target_chars)
        out = _call_nvidia(sys_p, f"Compress to <= {target_chars} characters:\n\n{text}",
                           max_tokens=max(120, target_chars // 3)).strip()
        if out:
            if len(out) <= int(target_chars * 1.15):
                print(f"[COMPRESS]: {label} {len(text)} -> {len(out)} chars (Haiku)")
                return out if len(out) <= target_chars else out[:target_chars].rstrip() + " …"
            print(f"[COMPRESS]: {label} model overshot ({len(out)}); hard-truncating")
    except Exception as e:
        print(f"[COMPRESS ERR]: {label}: {e} — hard-truncating")
    return text[:target_chars].rstrip() + " …"


def _fit_to_budget(post_text: str, replies_context: str, recent_str: str,
                   author: str) -> tuple:
    """Ensure SYSTEM_PROMPT + the user message stays under DUCK_INPUT_BUDGET by
    compressing the post and/or replies with Haiku when they overflow. Returns the
    (possibly compressed) (post_text, replies_context)."""
    scaffold = 700  # the fixed labels/format text in the user message
    overhead = len(SYSTEM_PROMPT) + len(recent_str) + len(author) + scaffold
    avail = max(800, DUCK_INPUT_BUDGET - overhead)
    if len(post_text) + len(replies_context) <= avail:
        return post_text, replies_context

    print(f"[FIT]: post+replies {len(post_text)+len(replies_context)} > budget {avail} "
          f"(system={len(SYSTEM_PROMPT)}) -> compressing with Haiku")
    # Post keeps priority (it is what we comment on); give it up to ~55% of budget.
    post_budget = min(len(post_text), max(500, int(avail * 0.55)))
    if len(post_text) > post_budget:
        post_text = _compress_text(post_text, post_budget, "post")
    rep_budget = max(250, avail - len(post_text))
    if replies_context and len(replies_context) > rep_budget:
        replies_context = _compress_text(replies_context, rep_budget, "replies")
    return post_text, replies_context


def _shrink_for_duck(system_prompt: str, user_prompt: str):
    """Reactive shrinker for when duck.ai STILL rejects a request with
    ERR_INPUT_LIMIT despite the pre-fit (its real cap can be tighter than our
    estimate). The system prompt is fixed, so we compress the USER message to fit
    under the budget — and tighter on each call so repeated rejections converge.
    Returns (system_prompt, smaller_user_prompt) or None when it can't usefully
    shrink any further (caller should then skip the post)."""
    avail = DUCK_INPUT_BUDGET - len(system_prompt) - 300  # headroom for the model's framing
    # aim for whichever is smaller: fitting the budget, or 75% of current size, so
    # even a budget mis-estimate keeps tightening instead of stalling at the cap.
    target = min(max(avail, 0), int(len(user_prompt) * 0.75))
    if target < 400:
        print(f"[SHRINK]: user message can't fit (target {target} too small) — skip")
        return None
    new_user = _compress_text(user_prompt, target, "user-msg")
    if len(new_user) >= len(user_prompt) - 50:
        print("[SHRINK]: no meaningful reduction — skip")
        return None
    return system_prompt, new_user


# duck.ai (Claude Haiku 4.5) caps total input (system + user) at ~20k chars and
# rejects anything bigger with 429 ERR_INPUT_LIMIT. The master SYSTEM_PROMPT above
# has been trimmed to ~14k chars specifically so it fits, leaving ~6k for the post
# + replies context. So Haiku and the Kimi fallback now share ONE prompt — this
# alias is kept only for backward compatibility with older imports.
HAIKU_SYSTEM_PROMPT = SYSTEM_PROMPT


EDITOR_PROMPT = """
You are a strict editor for Twitter crypto comments.

YOUR ONLY JOB: fix rule violations. Do NOT rewrite for style.

WHEN TOO LONG (more than 10 words total):
- Pick the SINGLE best line and return only that
- OR trim each line independently to its sharpest form
- NEVER merge two lines into one long line
- NEVER join lines with spaces — that destroys the rhythm

SPLITTING RULES:
- NEVER split a single fluent sentence into two lines
- Only use two lines when you have TWO genuinely separate thoughts
- "respecting the pump usually ends in buying the top" ->keep as one line
- Splitting mid-sentence destroys the rhythm

WHEN TO USE ONE LINE: the thought flows naturally start to finish
WHEN TO USE TWO LINES: two distinct observations that each stand alone

WRONG split:
respecting the pump
usually ends in buying the top   ← one sentence broken in half

RIGHT as single line:
respecting the pump usually ends in buying the top

ONLY fix these specific violations:
- More than 10 words total ->keep the sharpest line OR trim each line
- More than 2 lines ->remove the weakest line, keep max 2
- Contains: . , ; : ! ? ->remove punctuation only
- Contains: emoji, @ mentions, $ tickers, # hashtags ->remove them
- Starts with forbidden word ->change only the first word
- Sounds like assistant/reviewer ->rewrite only that part

IF NONE OF THESE ARE VIOLATED ->return the comment exactly as given

CRITICAL RULES:
- Two short lines with a break > one long merged line always
- Conversational tone > formal tone always  
- Do NOT change word order if it sounds natural
- Do NOT remove articles (the, a, an) if they help it flow

EXAMPLE — WRONG:
input:  "the victims are the exit liquidity\neveryone keeps clicking the links"
output: "victims provide exit liquidity everyone keeps clicking"  ← WRONG, merged

EXAMPLE — RIGHT:
input:  "the victims are the exit liquidity\neveryone keeps clicking the links"
output: "victims are the exit liquidity\neveryone keeps clicking"  ← RIGHT, trimmed each line

VARIETY CHECK:
If the comment sounds too similar to these recent comments — rewrite with a different angle:
{recent}

OUTPUT: only the final comment, nothing else
"""

def _get_mime_type(url: str) -> str:
    ext = url.lower().split('?')[0].rsplit('.', 1)[-1]
    return {'png': 'image/png', 'gif': 'image/gif', 'webp': 'image/webp'}.get(ext, 'image/jpeg')

def _download_image_bytes(image_url: str) -> bytes | None:
    try:
        resp = requests.get(image_url, timeout=5)
        resp.raise_for_status()
        return resp.content
    except Exception as e:
        print(f"[IMAGE DOWNLOAD FAIL]: {e}")
        return None

def _stream_gemma(messages: list, image_urls: list = []) -> str:
    """[DEPRECATED] Streams response from Google GenAI with retries on 503/busy.
    Active only when PROVIDER == "gemma"."""
    client, types = _get_gemma_client()
    system_msg = None
    user_messages = []
    for m in messages:
        if m["role"] == "system":
            system_msg = m["content"]
        else:
            user_messages.append(m)

    contents = []
    for i, m in enumerate(user_messages):
        parts = [types.Part.from_text(text=m["content"])]

        if i == len(user_messages) - 1 and image_urls:
            for img_url in image_urls[:2]:
                img_bytes = _download_image_bytes(img_url)
                if img_bytes:
                    parts.append(types.Part.from_bytes(data=img_bytes, mime_type=_get_mime_type(img_url)))
                    print(f"[IMAGE]: injected {img_url[:60]}...")

        role = "user" if m["role"] == "user" else "model"
        contents.append(types.Content(role=role, parts=parts))

    config = types.GenerateContentConfig(system_instruction=system_msg)

    MAX_RETRIES = 20
    RETRY_DELAY = 30

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            result = ""
            for chunk in client.models.generate_content_stream(
                model=MODEL,
                contents=contents,
                config=config
            ):
                if chunk.text:
                    result += chunk.text
            print(f"[PROVIDER OK]: Gemma 4 26B ({MODEL})")
            return result.strip()

        except Exception as e:
            error_str = str(e)
            if "503" in error_str or "UNAVAILABLE" in error_str or "high demand" in error_str or "429" in error_str:
                print(f"[MODEL BUSY]: attempt {attempt}/{MAX_RETRIES}, retrying in {RETRY_DELAY}s...")
                time.sleep(RETRY_DELAY)
                continue
            else:
                raise

    raise RuntimeError("[MODEL BUSY]: model unavailable after all retries")


def _stream_response(messages: list, image_urls: list = []) -> str:
    """Dispatches to the active provider (Kimi by default, Gemma if PROVIDER=='gemma')."""
    if PROVIDER == "gemma":
        return _stream_gemma(messages, image_urls=image_urls)

    # Kimi path: NVIDIA chat-completions, text-only.
    system_msg = ""
    user_chunks = []
    for m in messages:
        if m["role"] == "system":
            system_msg = m["content"]
        else:
            user_chunks.append(m["content"])
    user_msg = "\n\n".join(user_chunks)

    if image_urls:
        # duck.ai/Kimi text path here is text-only — log and ignore images.
        print(f"[IMAGE SKIP]: text provider does not accept images ({len(image_urls)} dropped)")

    # Both duck.ai/Haiku and the Kimi fallback use the same master prompt
    # (system_msg, built from `messages`). It is trimmed to ~14k chars so it fits
    # duck.ai's ~20k input cap with headroom for the post + replies context.
    # Pass the reactive shrinker so that if duck.ai still rejects the request with
    # ERR_INPUT_LIMIT, the input gets recompressed instead of retried as-is
    # forever (in HAIKU-ONLY mode) or bounced straight to Kimi.
    return _call_nvidia(system_msg, user_msg, max_tokens=380,
                        shrink=_shrink_for_duck).strip()

def _strip_garbage(text: str) -> str:
    """Only removes garbage — does not touch structure or length. Returns lowercase."""
    if not text: return ""
    lines = text.strip().splitlines()
    cleaned = []
    for line in lines:
        line = re.sub(r'\[\d+\]', '', line)
        line = re.sub(r'\[.*?\]\(.*?\)', '', line)
        line = re.sub(r'https?://\S+', '', line)
        line = re.sub(r'@\w+', '', line)
        line = re.sub(r'\$[A-Z]{2,10}', '', line)
        line = re.sub(r'[\U0001F000-\U0001FFFF]', '', line, flags=re.UNICODE)
        line = re.sub(r'\s*—\s*', ' ', line)
        line = re.sub(r'[!?.,:;]', '', line)
        line = re.sub(r'#\w+', '', line)
        line = line.strip()
        if line:
            cleaned.append(line)
    
    # Blank line between the two beats (line one, empty line, line two).
    result = '\n\n'.join(cleaned[:2])
    return result.lower()

def clean_comment(text: str) -> str:
    """Full cleaning + hard-trim to 14 words. Used for draft stage inside generate_comment if editor skipped."""
    text = _strip_garbage(text)
    lines = [l for l in text.split('\n\n') if l.strip()][:2]

    total_words = sum(len(l.split()) for l in lines)
    if total_words > 14:
        lines = [' '.join(l.split()[:7]) for l in lines]

    return '\n\n'.join(lines)

_GIBBERISH_RE = re.compile(r"(.)\1{6,}")  # 7+ repeats of same char (e.g. GGGGGGG, ......)
_KIMI_DECODE_ARTIFACTS = (
    "|to|", "|sutter", "etoyskip", "llm analysis", "no markdown formatting",
    "**skip**", "*skip*",
)

# Scripts that NEVER appear in the persona's all-English replies — a token in one
# of them is a model decode glitch / wrong-language leak (observed: "团体 słow ...").
# Covers Latin-1/Extended accented letters (À-ɏ, e.g. ł, ø, ñ), Greek, Cyrillic,
# Hebrew, Arabic, Thai, Hangul jamo, kana, CJK, Hangul syllables, CJK compat.
_FOREIGN_SCRIPT_RE = re.compile(
    r"[À-ɏͰ-ϿЀ-ӿ԰-׿؀-ۿ"
    r"฀-๿ᄀ-ᇿ぀-ヿ㐀-䶿一-鿿"
    r"가-힯豈-﫿]"
)

def _looks_like_garbage(text: str) -> bool:
    """Detects model decode failures: gibberish, decode artifacts, repeated tokens,
    and wrong-script tokens (non-English characters in an English-only reply)."""
    if not text:
        return True
    low = text.lower()
    if _GIBBERISH_RE.search(text):
        return True
    if _FOREIGN_SCRIPT_RE.search(text):
        return True
    if any(tok in low for tok in _KIMI_DECODE_ARTIFACTS):
        return True
    # Uppercase SKIP as a standalone token (e.g. "*SKIP*", "- SKIP -") signals
    # the model wanted to skip but wrapped it in formatting. Lowercase "skip"
    # is fine as a normal English word ("posts always skip the part where...").
    if re.search(r"(?:^|[\s*\-_|/])SKIP(?:[\s*\-_|/]|$)", text):
        return True
    # Same word repeated 4+ times -> decode loop
    words = low.split()
    if len(words) >= 4:
        for i in range(len(words) - 3):
            if words[i] == words[i+1] == words[i+2] == words[i+3]:
                return True
    return False


def is_valid_comment(text: str) -> bool:
    """Checks if the text is a real comment and not assistant chatter."""
    if not text or len(text.split()) < 3:
        return False
    if _looks_like_garbage(text):
        return False
    text_lower = text.lower()
    if any(p in text_lower for p in REFUSAL_PATTERNS):
        return False
    # Kimi writes fuller thoughts than Gemma — allow 18, Gemma keeps 15.
    max_words = 18 if PROVIDER == "kimi" else 15
    if len(text.split()) > max_words:
        return False
    return True


# Words that signal the model got cut off mid-sentence — a real comment never
# ends on these. Keep the list tight: only words that are unambiguously incomplete.
# Only words that are UNAMBIGUOUSLY incomplete sentence endings. Deliberately
# excludes not/no/just/only/still/even — those legitimately end a punchline
# ("everyone else loses by not", "sell the bounce, only retail does").
_DANGLING_TAIL_WORDS = frozenset({
    "but", "and", "or", "yet", "if", "than", "though", "because",
    "to", "of", "in", "on", "at", "for", "with", "from", "by", "into", "onto",
    "the", "a", "an",
    "is", "are", "was", "were", "be", "been", "being",
    "that", "which", "who", "whom", "whose", "where", "when", "while",
})


def _fix_truncation(comment: str) -> str:
    """If a line ends on a clearly-incomplete word (model got cut off), trim those
    trailing words back to a real ending. Never drops a whole line on a single
    dangling word — that used to kill valid punchlines."""
    if not comment:
        return comment
    lines = [l.strip() for l in comment.splitlines() if l.strip()]
    if not lines:
        return comment

    # Only the last line can be truncated (the model stops there). Trim trailing
    # dangling words from it; if that empties it, drop just that line.
    words = lines[-1].split()
    trimmed = 0
    while words and words[-1].lower().strip("'") in _DANGLING_TAIL_WORDS:
        words.pop()
        trimmed += 1
    if trimmed:
        print(f"[TRUNC]: trimmed {trimmed} dangling word(s) from tail")
    if words:
        lines[-1] = " ".join(words)
    else:
        lines = lines[:-1]

    lines = [l for l in lines if l.strip()]
    return "\n".join(lines)


def _mechanical_trim(comment: str) -> str:
    """
    Soft trim. The two-beat structure (line one sets up, line two turns) is the
    wanted format and the second line is usually the punchline, so we NEVER cut a
    line mid-sentence (that is what produced dead "...just to" tails) and never
    drop the turn. The only thing we enforce here is at most 2 lines — short line
    length is driven by the prompt (each line 3-8 words). _fix_truncation already
    handles dangling trailing words.
    Returns the trimmed comment. Never returns empty unless input was empty.
    """
    if not comment:
        return comment
    lines = [l.strip() for l in comment.splitlines() if l.strip()]
    if not lines:
        return comment
    if len(lines) > 2:
        print(f"[TRIM]: {len(lines)} lines ->keeping first 2")
        lines = lines[:2]
    return "\n".join(lines)

def validate_and_edit(comment: str, recent: list) -> str:
    """
    Second-pass editor: validates structure and shortens only if needed.
    Also checks for similarity with recent comments.
    """
    word_count = len(comment.split())
    line_count = len([l for l in comment.splitlines() if l.strip()])
    recent_str = "\n".join([f"- {c}" for c in recent]) if recent else "none"

    print(f"[EDITOR]: checking variety and rules — {word_count} words, {line_count} lines")

    editor_system = EDITOR_PROMPT.format(recent=recent_str)
    editor_user = f"Edit this comment:\n\n{comment}"

    if PROVIDER == "kimi":
        try:
            result = _call_nvidia(editor_system, editor_user, max_tokens=120).strip()
            print(f"[EDITED]: {result}")
            return result
        except Exception as e:
            print(f"[EDITOR ERR]: {e} — keeping original")
            return comment

    # Legacy Gemma path
    client, types = _get_gemma_client()
    MAX_RETRIES = 20
    RETRY_DELAY = 30
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = client.models.generate_content(
                model=MODEL,
                contents=[types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=editor_user)]
                )],
                config=types.GenerateContentConfig(
                    system_instruction=editor_system
                )
            )
            result = response.text.strip()
            print(f"[EDITED]: {result}")
            return result

        except Exception as e:
            error_str = str(e)
            if "503" in error_str or "UNAVAILABLE" in error_str or "high demand" in error_str or "429" in error_str:
                print(f"[MODEL BUSY]: attempt {attempt}/{MAX_RETRIES}, retrying in {RETRY_DELAY}s...")
                time.sleep(RETRY_DELAY)
                continue
            else:
                raise

    return comment

def generate_comment(
    post_text: str,
    author: str = "",
    replies_context: str = "",
    image_urls: list = []
) -> dict:
    """Generates a comment with separate draft validation and final stripping."""
    recent_str = "\n".join([
        f"- [{i+1}] {c}" for i, c in enumerate(_recent_comments)
    ]) if _recent_comments else "none"

    word_count = len(post_text.strip().split())
    if word_count < 8:
        print(f"[PRE-FILTER SKIP] Too short: {word_count} words — '{post_text.strip()}'")
        return {"skip": True, "analysis": "Too short", "comment": None}

    post_lower = post_text.lower()
    if any(kw in post_lower for kw in SKIP_KEYWORDS):
        print(f"[PRE-FILTER SKIP] Keyword matched")
        return {"skip": True, "analysis": "Pre-filtered", "comment": None}

    # Pre-fit the input to duck.ai's ~20k-char cap BEFORE sending (the system
    # prompt alone is ~16k, so a long post or reply thread tips it into 429
    # ERR_INPUT_LIMIT). If it would overflow, Haiku compresses the post/replies
    # without dropping facts — no wasted round-trip on a 429, no lost meaning.
    post_text, replies_context = _fit_to_budget(post_text, replies_context, recent_str, author)

    has_images = len(image_urls) > 0
    image_note = (
        "The post also contains an image — analyze it as additional context "
        "when writing your comment."
        if has_images else ""
    )

    # Pick a target STRUCTURE for this reply so they don't all collapse into the
    # same two-line template — sometimes one sharp line, sometimes a two-beat,
    # sometimes uneven. This override beats the system prompt's default shape rule.
    shape = _pick_shape()
    shape_directive = _SHAPE_INSTRUCTIONS[shape]
    print(f"[SHAPE]: {shape}")

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"""
Post author: {author}
Post text: {post_text}
{image_note}
Other replies context: {replies_context if replies_context else "none"}

RECENT COMMENTS YOU ALREADY WROTE — pick a DIFFERENT archetype:
{recent_str}

Which archetype did you NOT use recently? Use that one.

{shape_directive}

ANALYSIS: [one line about what this post is about]
ARCHETYPE: [write the archetype NAME, not a number — e.g. IRONIC OBSERVATION]
COMMENT:
[your comment OR the single word SKIP if not relevant]
"""}
    ]

    try:
        raw = _stream_response(messages, image_urls=image_urls)
    except _DuckInputTooLarge as e:
        # Even after recompression the input won't fit duck.ai's cap — skip this
        # post rather than block the run retrying an impossible request.
        print(f"[SKIP]: {e} — input too large to fit, skipping post")
        return {"skip": True, "analysis": "Input too large", "comment": None}
    except RuntimeError as e:
        print(f"[ERROR]: {e}")
        return {"skip": True, "analysis": "Model unavailable after retries", "comment": None}
    except Exception as e:
        print(f"[ERROR]: {e}")
        return {"skip": True, "analysis": "Generation failed", "comment": None}

    print(f"\n[RAW MODEL OUTPUT]:\n{raw}\n{'─'*40}")

    if not raw:
        return {"skip": True, "analysis": "Empty response", "comment": None}

    # Extract final comment from raw response (handle <thought> and markers)
    raw_comment = extract_final_comment(raw)

    raw_upper = raw_comment.upper()
    if "SKIP" in raw_upper and "COMMENT:" not in raw_upper:
        print("[SKIP DETECTED]")
        return {"skip": True, "analysis": "Not relevant", "comment": None}

    archetype = "unknown"
    if "ARCHETYPE:" in raw_comment:
        try:
            archetype = raw_comment.split("ARCHETYPE:")[1].split("COMMENT:")[0].strip().splitlines()[0]
        except: pass

    analysis = "parsed"
    if "ANALYSIS:" in raw_comment:
        try:
            if "ARCHETYPE:" in raw_comment:
                analysis = raw_comment.split("ANALYSIS:")[1].split("ARCHETYPE:")[0].strip().splitlines()[0]
            else:
                analysis = raw_comment.split("ANALYSIS:")[1].split("COMMENT:")[0].strip().splitlines()[0]
        except: pass

    if "COMMENT:" in raw_comment:
        comment = raw_comment.split("COMMENT:")[-1].strip()
    else:
        # No COMMENT: marker — model went off-format (likely got stuck reasoning
        # and hit max_tokens). Do NOT salvage random lines as a comment.
        print("[SKIP] No COMMENT: marker in model output — treating as malformed")
        return {"skip": True, "analysis": analysis, "comment": None}

    # Garbage / refusal / decode-failure check FIRST — these are non-recoverable.
    if not comment or _looks_like_garbage(comment) or any(p in comment.lower() for p in REFUSAL_PATTERNS):
        print("[SKIP] Failed validation (garbage/refusal)")
        return {"skip": True, "analysis": analysis, "comment": None}

    # Prompt-scaffold / model-identity leak (e.g. "[your comment] no preamble",
    # "claude 45 haiku built for speed not for essays"). Non-recoverable — skip
    # before the editor so it can't reshape the leak into a plausible-looking reply.
    if _is_prompt_leak(comment):
        print(f"[SKIP] Prompt/identity leak in raw comment: {comment!r}")
        return {"skip": True, "analysis": analysis, "comment": None}

    print(f"[RAW COMMENT]: {comment}")

    if PROVIDER == "kimi":
        # Draft -> second-pass editor (Haiku) -> mechanical guard. The editor
        # reshapes to two tight beats and removes AI tells without cutting a
        # sentence in half; the trim is only a 2-line safety net if it misbehaves.
        comment = _fix_truncation(comment)
        if USE_EDITOR:
            positive = _is_positive_topic(post_text)
            comment = _edit_comment(comment, list(_recent_comments), positive=positive,
                                    shape=shape)
            # Deterministic guard: one targeted fixup if a hard rule still leaks
            # (banned word / explainer connective / line over 9 words).
            comment = _enforce_rules(comment, list(_recent_comments), positive=positive)
        comment = _mechanical_trim(comment)
        # Enforce the single-line shapes deterministically: if the model/editor
        # still handed back two lines, fold them into one so the chosen variety
        # actually shows up in the posted reply.
        if shape in _SINGLE_SHAPES:
            comment = _collapse_to_single(comment)
    else:
        # Legacy Gemma path keeps the editor.
        if not is_valid_comment(comment):
            print("[SKIP] Failed validation")
            return {"skip": True, "analysis": analysis, "comment": None}
        comment = validate_and_edit(comment, list(_recent_comments))
        comment = extract_final_comment(comment)

    comment = _strip_garbage(comment)
    # hard machine filter: no AI-tell long dashes ever reach a posted reply
    try:
        from llm_client import fix_dashes
    except ImportError:
        from .llm_client import fix_dashes
    comment = fix_dashes(comment)
    print(f"[CLEAN COMMENT]: {comment}")

    # Final sanity check after trim/clean.
    if not comment or len(comment.split()) < 3:
        print("[SKIP] Empty or too short after cleaning")
        return {"skip": True, "analysis": analysis, "comment": None}

    # Last line of defense: never post editor meta-text ("share the draft reply",
    # "i can rewrite that", etc.) even if it slipped past the per-pass guards.
    if _looks_like_meta(comment):
        print(f"[SKIP] Final output looks like editor meta-text: {comment!r}")
        return {"skip": True, "analysis": analysis, "comment": None}

    if comment:
        _recent_comments.append(comment)
        _recent_archetypes.append(archetype)

    return {"skip": False, "analysis": analysis, "comment": comment}
