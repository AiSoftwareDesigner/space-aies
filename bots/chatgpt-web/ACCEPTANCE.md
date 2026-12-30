# chatgptweb acceptance (功能 / 性能 / 稳定性 / 健壮性)

Last updated: 2026-10-28 (Asia/Shanghai). Measured in Slack `#test-chatgpt-20261027` (`C0EXAMPLE007`) against bot `U0EXAMPLE009` (`chatgpt-web1`).

## Dimensions

| Dimension | What it means | Gate |
|-----------|---------------|------|
| **功能** | Short @mention yields a final Slack answer (or clear error notice), not mute | Final answer or explicit Slack error within cap |
| **性能** | Mention → final answer latency | See hard gates below |
| **稳定性** | Warm reuse of same browser/session does not regress vs cold | Warm P50/P95 gates; sticky `/c/` kept when present |
| **健壮性** | Never leave the user with progress-only updates forever | Any turn that only shows progress bars with **no final answer and no clear Slack error** = **FAIL** |

## Performance hard gates (short questions)

Protocol: 3 sequential short prompts (`PONG` / `回复1` / `说ok`), Q1 = cold (browser/session not warm or post-restart), Q2–Q3 = warm if same session reused. Cap a trial at **180s**; progress-only past cap = 健壮性 FAIL.

| Mode | P50 (mention→final) | P95 (mention→final) |
|------|---------------------|---------------------|
| **Cold** (cold mention→final) | ≤ **45s** | ≤ **90s** |
| **Warm** | ≤ **25s** | ≤ **45s** |

Breakdown to log (see `web.py` `phase` / `phase_done` lines in `apps/<app>/relay.log`):

- **cold** — `open()` / compose hydration (incl. sticky wait)
- **fill** — compose `fill()` / InputEvent
- **send** — send_ready poll + click
- **wait** — `wait_done` until final assistant HTML stable
- **total** — ask() wall time (browser-side; Slack mention→final adds queue + Slack post)

## 健壮性 FAIL conditions

- Progress / captain bars update, but **no** final answer and **no** clear Slack error notice within the 180s cap.
- Silent drop (mention accepted, nothing posted).
- Empty `ok` text treated as error (relay already fails over).

## Latency hardening notes (2026-10-28)

Cut / tightened fake-wait pads in `web.py` (keep real fill path + sticky hydration):

- Removed fixed post-fill `sleep(0.35)`; send_ready poll **8s→3s**; button wait **5s→2s** (skip if already ready).
- Sticky compose hydration cap **20s→12s**; sticky message-count wait **5s→2s**.
- `open()` INPUT first-wait **25s→12s**; compose re-find **10s→8s**.
- `wait_done` poll interval **1.5s→0.6s**; send-noop early abort **45s→20s**.
- Short-prompt `fill()` timeout floor lowered (was flat 18s).
- `Page.goto` default timeout **60s→25s** (`CHATGPTWEB_GOTO_TIMEOUT_MS`; fail/retry faster on cold hang).
- Dropped think-mode fixed `sleep(0.3)`; Control+Enter settle **0.5s→0.15s**.

**Kept (not fake):** sticky hydration loop (prevents sticky `/c/` loss), fill()/InputEvent path (Gemini peer fill landing), relay retry `sleep(2)` on exception, full turn timeout (`CHATGPTWEB_TIMEOUT`, default 180s).

## How to re-measure

1. Ensure `openab-chatgptweb@chatgpt-web1` is up; note restart time if cold.
2. In `C0EXAMPLE007`, @mention bot with three short prompts sequentially.
3. Correlate Slack message `ts` with `relay.log` `mention` / `phase_done` / `ts=... state=ok` lines.
4. Compute P50/P95 on the sample (state n); compare to gates above.

## Measured results (2026-10-28 Asia/Shanghai)

Channel `#test-chatgpt-20261027` (`C0EXAMPLE007`), bot `U0EXAMPLE009`, sticky thread after Q1, acct=`acct2`. Service restart **10:04:23 CST** (latency cuts live except `Page.goto` 25s which landed in file at ~10:06 — process still used 60s goto on Q1).

| Run | Mode | t0→t_final (CST) | Total s | cold | fill | send | wait | ask total | Final answer | vs gates |
|-----|------|------------------|---------|------|------|------|------|-----------|--------------|----------|
| Q1 `PONG` | **cold** | 10:04:40.675 → 10:06:14.060 | **93.38** | 4.25 | 1.27 | 0.12 | 14.78 | 20.48 | yes | **FAIL** cold P50≤45 / P95≤90 (60s goto timeout then retry) |
| Q2 `回复1` | **warm** sticky | 10:09:50.387 → 10:10:29.068 | **38.68** | 0.10 | 1.69 | 0.41 | 14.01 | 16.28 | yes | **FAIL** warm P50≤25 (≤45 P95-ok as single) |
| Q3 `说ok` | **warm** sticky | 10:10:34.628 → 10:10:57.142 | **22.51** | 0.03 | 2.18 | 0.42 | 7.38 | 10.05 | yes | **PASS** warm ≤25 |

**Sample percentiles (mention→final wall, n as stated):**

| Cohort | n | P50 | P95 | Gate |
|--------|---|-----|-----|------|
| Cold | 1 | 93.38s | 93.38s | FAIL (≤45 / ≤90) |
| Warm | 2 | 30.60s | 37.87s | FAIL P50≤25; PASS P95≤45 |
| All | 3 | 38.68s | 87.91s | — |
| Ask-only warm (browser `phase_done`) | 2 | 13.17s | 15.97s | under warm wall gates |

健壮性: all 3 runs posted a final Slack answer (not progress-only) → **PASS**.

Blockers / notes: Q1 wall dominated by first `Page.goto` hanging ~60s (default still live until next service restart picks up `CHATGPTWEB_GOTO_TIMEOUT_MS=25000`). Q2 Slack ingest/queue overhead ~7–13s before ask. Interfering other-channel mention cleared before Q2. Codex/ms*/geminiweb untouched.

### Post-restart remeasure (goto 25s live)

Service `openab-chatgptweb@chatgpt-web1` restarted **2026-10-28 10:12:44 CST**, Main PID **1682106** (was 1674992). `CHATGPTWEB_GOTO_TIMEOUT_MS` default 25000 now loaded.

| Run | Mode | t0→t_final (CST) | Total s | cold | fill | send | wait | ask total | Final | vs gates |
|-----|------|------------------|---------|------|------|------|------|-----------|-------|----------|
| Q4 `PONG2` ts `1793153575.541959`→`1793153657.659129` | **cold** (post-restart) | 10:12:55.542 → 10:14:17.659 | **82.12** | 4.98* | 1.54* | 0.59* | 11.38* | 18.55* (ok acct2) | yes | **FAIL** cold P50≤45; **PASS** P95≤90 |
| Q5 `说ok` (sticky reply) `1793153668.913719`→`1793153684.827949` | **warm** sticky acct2 | 10:14:28.914 → 10:14:44.828 | **15.91** | 0.10 | 1.73 | 0.45 | 5.49 | 7.81 | yes | **PASS** warm ≤25 |

\*Successful attempt phases after **acct3** first try: `phase_done … wait=42.76s total=49.10s st=timeout` (send-noop recovery) → failover → acct2 ok. Wall includes failover; ask-ok alone 18.55s would pass cold P50.

No 60s goto hang observed on this cold path (goto 25s cut active). Remaining cold wall driver: account failover after send-noop timeout on acct3.


### Noop / failover cuts (2026-10-28 ~10:16–10:21 CST)

**Code**
- `web.py` `CHATGPTWEB_NOOP_SECS` default **20→12** (tried 8 then 6; 6 false-killed live streams). Early-abort only when **no new bubble and stop button not visible** (streaming in progress keeps waiting).
- Send-noop **resend+second-wait disabled by default** (opt-in `CHATGPTWEB_NOOP_RESEND=1`). Doomed-account waste target ≤~cold/fill/send+noop (~14s), was ~49s (20+20 resend).
- `gpool.py` `PENALTY_HANG` **3→8** so recent timeouts demote on cold pick.
- `relay.py` account error cascade limit **2→3**.

**Service:** restarted **10:19:21 CST**, Main PID **1688099**.

| Run | Mode | Total s | cold | fill | send | wait | ask | Final | vs gates |
|-----|------|--------:|-----:|-----:|-----:|-----:|----:|-------|----------|
| Q6 `PONG5` `1793153971.680469`→`1793154026.290519` | **cold** | **54.61** | 4.29 | 1.30 | 0.61 | 28.28 | 34.53 | yes (acct3 first try) | **FAIL** P50≤45; **PASS** P95≤90 |
| Q7 `说ok` `1793154046.433189`→`1793154071.990199` | **warm** sticky acct3 | **25.56** | 0.02 | 1.72 | 0.39 | 13.39 | 15.56 | yes | **FAIL** warm P50≤25 by 0.6s; PASS P95≤45 |

Earlier mid-cut trials: Q4 cold 82s (pre-cut); Q3 after short-resend 57s; Q4-skip-resend noop=6 both accts false-timeout → Slack error 41s (健壮性 ok, 功能 fail).

Remaining cold gap: real ChatGPT `wait` (~28s on fat ~5k prompt) + Slack ingest delay (~15s t0→mention log on this run), not fake sleeps. Doomed-failover path now ≪20s when true noop.


### Short-ask prompt slim + text-only ingest cut (2026-10-28 ~10:25 CST)

**Root cause of ~5k cold prompt for `PONG*`:** cold `fresh_prefix` stacked `files.SYSTEM` (~991) + full `TEAM_RULES` Slack format section (`format_rules` ~2106) + `get_rules`/onboarding (~1282) + always-on `tool_hint` (~391) + `FMT_REMINDER` (~254). User text was &lt;1%. Not sticky hydrate body dump (history was small); sticky `/c/` path unchanged for real chats.

**Code (`relay.py`)**
- `is_short_ask()` (default ≤80 chars after stripping `@mentions`, excludes file/tool-ish text): slim path.
- Short path: `SHORT_SYSTEM` only (no TEAM_RULES / memory.seed paste); `build_prompt(..., rules=SHORT_RULES, max_chars=800)`; **no** `tool_hint`; `SHORT_FMT` instead of full `FMT_REMINDER`; skip `conversations.replies` + name fan-out (sticky URL still used when present).
- Text-only events (`files` absent): skip `voice_stt` / `slack_attachment` enrich (they each probed `conversations.replies` via proxy — multi-second ingest).
- Short asks: skip “收到，正在处理” receipt + captain progress spam (eyes reaction kept).

**Service:** restarted **10:25:15 CST**, Main PID **1694042**, connected 10:25:21.

| Run | Mode | t0→t_final (CST) | Total s | cold | fill | send | wait | ask | prompt chars | Final | vs gates |
|-----|------|------------------|--------:|-----:|-----:|-----:|-----:|----:|-------------:|-------|----------|
| Q8 `PONG8` `1793154332.998649`→`1793154352.549349` | **cold** | 10:25:32.999 → 10:25:52.549 | **19.55** | 3.05 | 0.12 | 0.72 | 9.40 | 13.33 | **177** (was ~5128) | yes acct3 | **PASS** cold P50≤45 / P95≤90 |
| Q9 `说ok` sticky `1793154405.077749`→`1793154433.382119` | **warm** | 10:26:45.078 → 10:27:13.382 | **28.30** | 0.07 | 0.12 | 0.31 | 24.80 | 25.34 | **118** | yes sticky `/c/` | **FAIL** warm P50≤25; PASS P95≤45 |

Ingest: cold t0→mention log **~0.5s** (was ~15s on Q6) after skipping text-only file probes.

**Cold ≤45: HIT** on this remasure (19.55s). Remaining warm miss is **ChatGPT model `wait` 24.8s on a truly short prompt (118 chars / ~290 UTF-8 bytes estimated)** — not fat prompt, not fake sleeps, sticky reuse ok (`fresh=False`, `same=True`). Model latency variance: cold wait was only 9.4s on 177 chars.


### Warm remasure n=3 sticky (2026-10-28 ~10:28–10:29 CST)

No restart (PID **1694042** still). Sticky thread `1793154332.998649` / conv `https://chatgpt.com/c/6ae15d27-6c08-83ec-b28d-abdd95620a6f` acct3. Short-ask slim live; all prompts **&lt;300 chars**.

| Run | Mode | t0→t_final (CST) | Total s | cold | fill | send | wait | ask | prompt chars | Final | vs ≤25 |
|-----|------|------------------|--------:|-----:|-----:|-----:|-----:|----:|-------------:|-------|--------|
| W1 `说ok` `1793154515.936619`→`1793154528.212559` | warm sticky | 10:28:35.937 → 10:28:48.213 | **12.28** | 0.02 | 0.15 | 0.30 | 7.28 | 7.77 | 118 | yes | **PASS** |
| W2 `回复1` `1793154533.509449`→`1793154545.987269` | warm sticky | 10:28:53.509 → 10:29:05.987 | **12.48** | 0.02 | 0.15 | 0.32 | 6.06 | 6.58 | 118 | yes | **PASS** |
| W3 `PONG` `1793154547.875759`→`1793154556.653049` | warm sticky | 10:29:07.876 → 10:29:16.653 | **8.78** | 0.02 | 0.16 | 0.36 | 5.46 | 6.02 | 119 | yes | **PASS** |

**Warm percentiles (mention→final wall, nearest-rank):**

| Cohort | n | samples (s) | P50 | P95 | Gate ≤25 / ≤45 |
|--------|---|-------------|----:|----:|----------------|
| This remasure only | 3 | 8.78, 12.28, 12.48 | **12.28** | **12.48** | **PASS / PASS** |
| + prior Q9 | 4 | 8.78, 12.28, 12.48, 28.30 | **12.28** (median 12.38) | **28.30** | **PASS / PASS** |

健壮性: all 3 posted final answers → **PASS**. No service restart. Q9’s 28.30s outlier was model `wait` 24.8s on 118-char prompt; this n=3 batch wait was 5.5–7.3s on the same slim size — model variance, not fake waits. **No further fake-wait cuts needed** for warm P50/P95 on short asks.
