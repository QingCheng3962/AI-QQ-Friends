# Changelog

[简体中文](CHANGELOG.md) | **English**

This project follows [Semantic Versioning](https://semver.org/).

## [0.5.0] - 2027-01-02

### Added · Play center (`aafm_qq/play.py`, SQLite `play.db`)

- New **Play** page (NiceGUI) and `play` config section; every command is local rules and never goes through the LLM.
- 16 activities: daily check-in (points + streak bonus), points, profile, daily tasks, points shop, make-up card, double card, fortune, leaderboards, rock-paper-scissors, dice, group red packets, quiz, lucky draw, titles, play help.
- Chatting also earns a little points (daily cap), and task progress is tracked automatically.

### Changed · Group commands now use slash triggers

- Default triggers changed from brackets to slashes: `/点歌` `/好感度` `/签到` `/视频推荐`, plus the play-center commands `/积分` `/我的` `/商店` `/购买` `/补签` `/翻倍卡` `/运势` `/排行榜` `/任务` `/领取` `/猜拳` `/骰子` `/红包` `/抢红包` `/答题` `/答案` `/抽奖` `/称号` `/玩法`.
- Play help has the alias `/帮助` (`play.helpAlias`, equivalent to `/玩法`).
- Rules unchanged: a message must **start with** the trigger, and triggers remain editable in the UI.

### Changed · GUI rewritten on NiceGUI (`aafm_qq/nicegui_app.py`)

- `python main.py` serves the UI at `http://127.0.0.1:8610` in the browser; static assets ship with the package, so no runtime downloads are needed. The old tkinter (`--tk`) and Flet (`--flet`) UIs are still available.
- New launch flags `--port`, `--no-browser`; `run_web.py` serves on a configurable host/port for remote deployment.

### Added · Per-group / per-private-chat config (`aafm_qq/scopes.py`)

- Each group or private chat can override the AI source, prompt, triggers, context, web search and feature switches; anything left unset inherits the global config (stored in git-ignored `scopes.json`).

### Fixed

- Private chats no longer inherit group regex triggers; quote trimming now only strips paired quotes; reply splitting no longer cuts through emoji surrogate pairs.

## [0.1.3] - 2026-10-27

### Added · Quote replies (zero cost, feels human)

- The AI now **quotes the message that triggered it**: the `message_id` is put in the **first element of the message array** (a `reply` segment) right before sending. **No LLM involvement**, no extra tokens — it turns "the bot suddenly blurts something" into a targeted reply.
- Toggle: **AI Config → Reply Rules → quote the trigger message** (`ai.quoteReply`, on by default). Only the first message of a multi-part reply is quoted.
- Engine: `groupMessage` now carries `messageId`; the `sendGroup` command accepts `replyTo`.

### Improved · Context is now token-budgeted

- No longer just "the last N lines": new `ai.contextTokenBudget` (default **1200**, `0` = count only). History is filled newest-first until the budget runs out; a line that does not fit is **trimmed at sentence boundaries** (Chinese ≈ 1 token/char).
- The line cap default goes from 20 to 40 (still a hard cap); the buffer is rebuilt when the setting changes.

### Added · Poke

- Calls OneBot 11 `send_poke`, **never decided by the LLM**:
  - **poke back** when poked (chance + per-group cooldown);
  - **occasionally poke members whose affinity ≥ threshold** (default 60) when they speak (default 15%).
- Per-group cooldown defaults to **120 s** (QQ risk control) with a random 0.6–2 s delay before poking.
- Engine: generic `action` passthrough plus a `poke` event (handles both `notice_type=notify/sub_type=poke` and `notice_type=poke`).
- New **Poke** box on the Interactions tab; that tab is now scrollable.

### Added · Web search (free and custom sources)

- New `aafm_qq/websearch.py`: **DuckDuckGo** and **Bing** (free HTML scraping, no key; DuckDuckGo falls back to Bing), plus a **custom JSON API** (Tavily / Serper / SearXNG).
- New **Web search** box on the AI Config tab: enable, source, *keyword-triggered / every reply*, keywords, result count, timeout, custom URL and key.
- Search runs only when the bot is **actually going to reply**; results are marked "may be stale, reference only" and injected into the prompt with an instruction not to make things up.
- Custom API: a URL containing `{query}` is called with **GET** (SearXNG: `…/search?q={query}&format=json`); otherwise a JSON **POST** (`{"query": ...}`, optional `Authorization: Bearer <key>`).

### Added · Private-chat auto replies

- Private messages are now supported: the engine emits `privateMessage` (friends / temporary sessions); log lines read `[time][私聊：QQ][QQ][nickname]：content` and are saved to their own bucket (`[date][P<QQ>][私聊-nickname][n].log`).
- Private chat replies **by default to every message, without a trigger word** (`ai.privateReplyEnabled` / `ai.privateAlwaysReply`); context (per person), quote replies, web search and output filtering all apply.
- Sending uses OneBot 11 `send_private_msg`; the last line is logged as `Replay[私聊：QQ][bot] -> …` as well.
- **AI Config → Reply Rules** gains “reply in private chat” and “reply to every private message (no trigger word)”.

### Added · Auto-accept friend / group requests

- The engine now emits a `request` event (`request_type = friend | group`, with `sub_type` / `group_id` / `comment` / `flag`).
- A new **Auto-accept** box on the Interactions tab with independent switches: **friend requests**, **invite the bot into a group**, **join requests**, plus “the invite path also respects the group whitelist / ignore list”.
- Approving uses `set_friend_add_request` / `set_group_add_request`; a class that is switched off is **only logged** and left for you to handle manually.
- It **never rejects** anything on its own (no false negatives) — it only approves or leaves it pending.

## [0.1.2] - 2026-10-18

### Added · NetEase member login (song direct links)

- **Interaction → Song request** gains a **NetEase login (member)** box: scan-to-login (the QR code is drawn right in the UI) or paste a cookie and hit verify; on success it is written to and saved as `song.neteaseCookie`.
- Same scheme as the parent project: **search is anonymous** (a logged-in cookie makes NetEase return empty results), and the member `MUSIC_U` cookie is only used to **resolve the playable direct link** — so VIP songs also post a fully playable `custom` card.
- Falls back to a `163` card when not logged in / no direct link is available; "verify" shows the account nickname and probes a member-only song.

### Added · Video recommendations

- The **Misc** tab adds **video recommendations**: a member sends "trigger + 视频推荐" (default `[视频推荐]`) to post a batch of Bilibili videos in the group.
- Five sources (anime ranking / Bilibili home feed / home popular / site ranking / my favorites). The cooldown is **shared across all users** and asking again after it expires fetches a **fresh batch** (recent ids are remembered per source, so repeated requests keep giving new items).
- For the "my favorites" source, **paste the whole Bilibili cookie directly** (or just the `SESSDATA` value), then click "read favorites" to verify and pick a folder; items are sampled by randomly paging the folder.
- The home-feed endpoint warms up by visiting the homepage once to obtain `buvid3` (otherwise `-412 request was banned`); its `ps` may only be 12.

### Added · Daily check-in

- A member sends the "check-in trigger" (default `[签到]`) once per day to gain extra affinity (default +5).
- The check-in bonus **ignores the per-day cap** and records a consecutive-day streak.
- Configurable: on/off, trigger word, amount per check-in.

### Added · Chat logs on disk

- The log page now uses one format: incoming `[date time][group：id][user QQ][user name]：text`, replies `[date time]Replay[group id][bot] -> text`, system `[date time][系统] text`.
- On close, every chat / reply / connection-system line is saved to `logs/[date][group id][group name][save count].log` (connection lines go to `logs/[date][000000][系统][save count].log`).
- Closing the program several times in one day bumps the save count (1, 2, 3 …) without overwriting history; a day rollover while running also saves once.

### Fixed

- **Group messages are logged**: incoming group messages now reach the log page and the saved files (previously there was no branch for them).
- **NetEase song requests**: uses the official endpoint plus the member cookie to resolve a playable direct link, dropping the now-broken third-party fallback (whose `custom` links often failed to play).
- **Engine exiting unexpectedly**: a crashed / killed child process now notifies the UI and flips it to "not connected" instead of keeping the connected state.
- **Reverse mode with multiple connections**: the OneBot reverse listener now sends commands / replies only to the **newest** connection, avoiding duplicates.
- **"@ the sender in replies"** now depends only on its own toggle; it no longer also requires "reply when @-mentioned".
- **A false "restricted" verdict no longer wedges the bot**: consecutive online-check failures are now advisory — it keeps retrying at a low frequency and resumes automatically once back online (previously it permanently stopped auto-reconnect *and* the online check).
- **Affinity display** uses the configured maximum instead of a hard-coded 100 (the query progress bar scales proportionally).
- **Failed LLM requests are no longer hammered**: the cooldown is stamped when the request starts, so an erroring endpoint is not called again for every matching message.
- **The own-account id is fetched right after connecting**, so @-mention detection no longer waits up to ~30s for the first heartbeat.
- **API URL joining** no longer duplicates a path when `baseUrl` already ends in `/v1` or is a full endpoint.
- **Blacklist**: plain QQ numbers (strings) hand-written in `config.json` are no longer silently dropped.
- **Connect tab**: a detected token no longer overwrites a token you typed; **manual send** now reports failure when the engine is not connected.
- **Song requests**: the empty-keyword hint is now also rate-limited to avoid spam.

## [0.1.1] - 2026-10-16

### Added · In-group song requests

- A member sends "trigger word + song name" (default `[点歌] 起风了`) to request a song; the bot searches and posts a **music card**.
- Search order: QQ Music → NetEase Cloud. If neither works it automatically falls back to a publicly streamable alternate source (a `custom` card).
- A message consumed by a song request is **not** handed to the chat AI, so the model does not "answer" the command as well.
- Configurable: on/off, trigger word, platform (`auto`/`qq`/`163`), cooldown seconds, search timeout seconds.

### Added · Affinity

- Every member has a 0–100 affinity score with the bot, which grows when the bot replies to them (with a configurable daily cap).
- The score is injected into the persona prompt so the bot is warmer to people it knows and more polite to strangers (can be turned off).
- Members can send the "query trigger" (default `[好感度]`) to see their score and title: Stranger / Acquainted / Friend / Good friend / Close friend / Heartfelt.
- Optionally persisted to `affinity.json` (already in `.gitignore`), with a one-click reset.

### Changed

- A new **Interactions** tab next to Connect / AI Config / Log, where song requests and affinity are configured.
- Song requests and affinity have their own switches and are **not** affected by the "AI group member switch" at the top.
- Config loading/validation in `config.py` now handles nested dataclasses generically, so an older `config.json` (without `song` / `affinity`) upgrades seamlessly.

### Engineering

- New modules: `aafm_qq/song.py`, `aafm_qq/affinity.py`, `aafm_qq/interactions.py`.
- `bot_engine.js` gains a `sendGroupMusic` command supporting the `qq` / `163` / `custom` music cards, with CQ escaping.

## [0.1.0]

- First release: AI group member (trigger-word replies, @-mention replies, probability replies, context memory, output filtering) and OneBot 11 connectivity (SnowLuma / NapCat).
