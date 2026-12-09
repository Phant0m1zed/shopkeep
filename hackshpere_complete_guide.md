# HackShpere Round 2: Complete Guide

Agentic order-taking and shop operations system for a kiryana / wholesale store.
Everything we discussed, in one place: the brief, decisions, stack, voice/STT plan, accuracy strategy, features, standing out, build order and gotchas.

---

## Table of contents

1. What we're building
2. Requirements summary
3. Scoring and rules
4. Decisions made (channels, WhatsApp, Twilio)
5. Tech stack
6. Voice, handwriting and accuracy plan
7. Code modules (deterministic)
8. Worked example and sample data
9. Full feature list
10. How to stand out
11. Pages to build
12. 3-hour build order
13. Gotchas and rules
14. Q&A prep
15. Pre-submission checklist

---

## 1. What we're building

A WhatsApp-style order bot plus an owner dashboard.

- **Customer side:** sends text, voice notes or handwritten list photos. The system understands them, checks stock, price and credit, asks one clear question at a time, confirms the order, and allows edits afterwards.
- **Owner side:** a live board (new, needs clarification, packed, delivered), low-stock alerts, daily sales summary, and a "needs your decision" queue with one-tap approve / correct.

**Golden rule: AI for language, code for money.**

- AI: transcription, reading handwriting, extraction, phrasing.
- Code: stock, prices, discounts, credit, totals, risk checks, order state.

**Core rule from the brief:** ask one clear question at a time, and never guess on money-affecting details.

**The flow:**
1. Message arrives (text, voice or photo)
2. AI turns it into structured items (item, quantity, unit, brand, confidence)
3. Code converts units (dedh = 1.5, paao = 250 g, darjan = 12)
4. Code matches items to the catalog, using the customer's history
5. Code checks stock, price, bulk discount, credit limit and risk
6. Ask the customer one question if anything is unclear, otherwise confirm
7. Owner sees it on the dashboard; invoice and ledger are generated

---

## 2. Requirements summary

| # | Area | What it means |
|---|------|---------------|
| 1 | Multi-input | Text, voice (Urdu / English / Roman Urdu) and handwritten photos become JSON: `item, quantity, unit, brand, confidence` |
| 2 | Customer memory | Past orders, usual brands, credit balance. Resolve "same as last time" with a confirmation |
| 3 | Smart matching | Fuzzy + semantic. Rank by history. Ask only when the choice changes price |
| 4 | Stock and pricing | Live stock, substitutes with exact price diff, bulk discounts, daily prices, credit limits |
| 5 | Post-confirm edits | Update affected lines only, recalc, adjust stock, highlighted v2. If packed: warn owner, don't edit |
| 6 | Risk guardrails | Quantity sanity, unit conflicts, duplicates (2 min), new number + big credit, complaints to owner |
| 7 | Owner dashboard | Live board, low-stock, daily summary, decision queue, learning from corrections |
| 8 | Outputs | EN/UR PDF invoice, WhatsApp confirmation, stock update, sales and credit ledger |

Engineering rules from the brief:
- **No hardcoded test answers.** Catalog, stock, customers and messages come from files / streams.
- **Bring your own model access.** Cloud APIs or local models; keep latency fast.
- **Code for math, models for language.**
- **Traceability.** Log pipeline steps, extracted JSON, risk flags and token counts in an inspectable trace view.

---

## 3. Scoring and rules

| Area | Marks | Breakdown |
|------|-------|-----------|
| Multi-input and extraction | 20 | Voice 6, handwriting 6, clean JSON 4, local units 4 |
| Memory and smart matching | 15 | "Same as last time" 6, ranking and asking only when price differs 6, persisted corrections 3 |
| Stock, pricing, order edits | 20 | Stock and substitute diff 6, discounts / daily prices / credit in code 6, only affected lines + highlighted diffs 5, packed-order block 3 |
| Risk and anomaly guardrails | 20 | Quantity sanity 4, unit conflicts 4, duplicates 4, new-number credit 4, complaints and one question at a time 4 |
| Dashboard and outputs | 15 | Board, alerts, summary, decision queue 8; PDF, WhatsApp text, stock, ledger 7 |
| Presentation and understanding | 10 | 3-minute live demo 4; drawn member explains architecture and failure modes 6 |

**Tie-breaks, in order:** Risk Guardrails, then Live Stock and Order Edits, then Multi-Input Extraction.

**Disqualification:**
- Hardcoding test messages or invoices in source code
- Modifying code after the freeze
- Fabricating extraction or token logs

**The live evaluation run** (unseen inputs):
1. Mixed-language voice note and handwritten list photo from existing customers, with local units and a "same as last time" reference
2. Out-of-stock item requiring a substitute calculation, then a post-confirmation edit (one before packing, one after packed)
3. Risky batch: unrealistic household quantity, duplicate within 2 minutes, large credit request from a new number, a complaint
4. Export final EN/UR PDF invoice, WhatsApp confirmation, updated stock sheet, daily sales and credit ledger

**Judge visit:** 3-minute live demo of customer chat and owner dashboard (no slides). Two judges inspect the PDF, ledger and logs, and draw one team member by lot for two technical questions.

**Other notes:**
- At judging, new catalog prices, stock and messages are supplied.
- A volunteer verifies `git status` is clean and `git log -1` matches your submitted hash.
- The brief's schedule is inconsistent (10:00 PM to 1:00 PM, submission 1:00 to 1:15, freeze 1:25). Confirm the real times with the organizers.

---

## 4. Decisions made

### Real WhatsApp: dropped
- Not required by the brief; no marks for it.
- **Twilio:** signing up showed "Trials are unavailable in Pakistan"; the alternative is a paid account. Not worth it.
- **Meta's own test number:** needs a developer account, an app and a token that expires every 24 hours. Too fragile for 3 hours.
- Unofficial libraries (whatsapp-web.js, Baileys) break WhatsApp's terms and risk bans. Avoid.

### Main demo: chat simulator
- One `/ingest` endpoint takes `phone` plus `text`, `audio` or `image`.
- A "send as" dropdown switches customer numbers, which makes existing-customer, new-number and duplicate tests easy.
- If a judge asks about WhatsApp: "The endpoint is channel-agnostic; a webhook plugs into it."

### Optional bonus: Telegram
- Free, no verification, no card. Create a bot with @BotFather (`/newbot`) and get a token (about 5 minutes).
- Supports text, voice notes (.ogg) and photos.
- Long polling (`python-telegram-bot`) means no ngrok and no public URL.
- Needs a Telegram-ID-to-phone-number mapping table, since the tests use phone numbers.
- Do it only after the core works. Drop it if not working after 20 minutes.

### Skip Slack
No phone numbers, no natural voice notes, doesn't fit the scenario, and setup is fiddlier.

---

## 5. Tech stack

| Layer | Choice | Why |
|-------|--------|-----|
| Backend | Flask | Already chosen, sufficient |
| Database | SQLite | Zero setup, easy for judges to inspect |
| AI | Gemini Flash-class model | Takes audio, images and text in one API |
| Backup STT | Groq Whisper (free tier) | Fallback for Urdu audio |
| Matching | rapidfuzz + alias table | Fast, deterministic |
| Validation | Pydantic | Bad AI output never reaches the UI |
| Frontend | Jinja + Tailwind + Alpine.js + htmx | Polished look, low setup risk |
| Motion | GSAP or AutoAnimate | A few good animations |
| Live updates | htmx polling (2s) or SSE | Simplest real-time |
| PDF | WeasyPrint (fallback: ReportLab + arabic-reshaper + python-bidi) | Urdu support |
| Exports | Python csv / pandas | Ledger and stock sheet |

Check which model names your free tier offers in AI Studio. A Flash-class model fits live judging.

**If you know React well:** React (Vite) + Tailwind + shadcn/ui + Framer Motion with Flask as a JSON API (flask-cors) has a higher ceiling but more setup. For 3 hours, the Jinja + Tailwind + Alpine + htmx route is the safer pick.

### Token savings (honest version)
You can't shrink the document, but you can avoid waste:
- Regex for easy fields (numbers, units); the AI only handles hard parts
- Strip headers, footers and junk before sending
- Skip irrelevant chunks
- Cache results by file hash
- Compact JSON output (short keys, max token limit)
- Small model first, stronger model only for low-confidence items
- Show a tokens-used counter in the UI

---

## 6. Voice, handwriting and accuracy plan

### You don't need a separate STT system
Gemini accepts audio and images directly, so one API can listen to the voice note and extract items.

**Plan A: Gemini handles audio**
- Send the audio with the extraction prompt and JSON schema.
- Ask for transcript, detected language and items in one response. The trace view still shows the transcript as its own field.
- An LLM usually copes with mixed Urdu / Roman Urdu / English better than pure STT, because it knows what a kiryana order looks like.
- Give it your catalog item names and aliases as hints (brands like Olper's and Tarang).

**Plan B: Groq Whisper (backup)**
- Real free tier, no card: `whisper-large-v3` and `whisper-large-v3-turbo`.
- Free limits: 20 requests/minute, 2,000/day, 7,200 audio seconds/hour. Free-tier file limit is 25 MB, far above a voice note.
- OpenAI-compatible endpoint (`https://api.groq.com/openai/v1`).
- Pass `language="ur"` and put catalog words in the `prompt` field to guide spelling. Then run normal text extraction.
- Whisper's Urdu is generally weaker than its English, and Roman Urdu with English words is tricky. Treat as a fallback, not the main path.

**Handwritten photos:** send the image straight to Gemini. No separate OCR step.

### Test first (first 10 minutes of the build)
Record 3-4 voice notes: the Sample Customer sentence, a Roman-Urdu-only one, a noisy one, and one with "paao bhar cheeni". Run them through Gemini and Groq. Whichever is more accurate is your main path; if close, keep Gemini (one fewer API key).

Also test:
- Browser mic recording usually gives `.webm`. Check Gemini accepts it; otherwise convert with ffmpeg.
- A real handwritten list photo.

### Accuracy: be honest, then engineer around it
No STT or OCR is 100% accurate on mixed Urdu / Roman Urdu / English. What you can build is a system where a wrong transcript cannot cause a wrong order:

1. **Confirm before committing.** Show the parsed order back: "I heard: 2 kg chawal, 1.5 dozen anday. Correct?" Once the customer says yes, a human has checked it. This is one clear question, consistent with the brief.
2. **Catalog hints** in the prompt, so the model matches known names instead of inventing spellings.
3. **Code for numbers.** Quantities and units are converted by deterministic code; the AI never does arithmetic.
4. **Confidence gate.** Below threshold, ask about that item instead of guessing.
5. **Validate against reality.** Reject unknown items, implausible quantities, unit conflicts.
6. **Cross-check two models** only when the first pass has low confidence (it costs tokens).
7. **Owner fallback.** Anything unresolved goes to the decision queue. If the API fails or returns junk, queue the message instead of crashing.

**What to tell judges** if asked whether transcription is 100% accurate: "No STT is. So we never trust it blindly. Every order is confirmed with the customer, low-confidence items trigger a question, and all money math is deterministic code."

---

## 7. Code modules (deterministic, no AI)

| Module | Job |
|--------|-----|
| `units.py` | dedh = 1.5, paao = 250 g, darjan = 12, adha, sawa, dhai; dozen to pieces |
| `catalog.py` | Load catalog, stock and bulk rules from CSV / JSON (flexible loader; judges bring new data) |
| `matcher.py` | Alias lookup, fuzzy match, rank by customer history |
| `pricing.py` | Daily price, bulk discount, totals. Integers or `Decimal`, never floats |
| `stock.py` | Check, reserve, adjust, substitutes with price diff |
| `risk.py` | Quantity sanity, unit conflicts, duplicates (hash + 2-minute window), new number + credit, complaints |
| `orders.py` | State machine (new, needs clarification, confirmed, packed, delivered) + versions and diffs |
| `learning.py` | Store owner corrections, apply them next time |
| `extract.py` | Gemini calls, schema, Pydantic validation, retry once |
| `trace.py` | Log every step, JSON, flags, real token counts, latency |

**Database tables:** `catalog`, `customers`, `orders`, `order_items`, `order_versions`, `messages`, `owner_queue`, `learned_prefs`, `trace_logs`

**One question at a time:** run all checks, collect issues in a list, ask only about the first. After the answer, re-run the checks and ask the next.

---

## 8. Worked example and sample data

Sample Customer (+92-300-0000001), household. Credit limit Rs 5,000, balance Rs 1,200. Last order (3 days ago): 2 kg Super Kernel Basmati (RICE-01), 1 pack Olper's Milk (MILK-01).

He says: *"2 kg chawal, dedh dozen anday, aur wohi doodh jo pichli baar liya tha."*

| Line | Logic | Amount |
|------|-------|--------|
| Rice | History says RICE-01, so no question. 2 x 320 | Rs 640 |
| Eggs | dedh dozen = 1.5 dozen. 1.5 x 360 | Rs 540 |
| Milk | "Same milk" = Olper's, but stock is 0. Offer Tarang at 270 (Rs 20 cheaper) and ask | Rs 270 |
| Credit | 1,200 + 1,450 = 2,650, under the 5,000 limit | OK |

Edits:
1. "Make the rice 5 kg and remove the eggs": update only those lines, issue a highlighted v2.
2. After the owner marks it packed, "Deliver tomorrow instead": warn the owner, no silent edit.

### Sample catalog

| SKU | Item | Aliases | Unit | Price (Rs) | Bulk rule | Stock |
|-----|------|---------|------|-----------|-----------|-------|
| RICE-01 | Super Kernel Basmati Rice | chawal, basmati | kg | 320 | 10+ kg: 300/kg | 45 kg |
| RICE-02 | Sella Rice | chawal, sella | kg | 270 | 10+ kg: 255/kg | 30 kg |
| MILK-01 | Olper's Milk (1L Pack) | doodh, olpers | pack | 290 | 12+ packs: 280/pack | 0 |
| MILK-02 | Tarang Tea Whitener (1L) | doodh, tarang | pack | 270 | 12+ packs: 260/pack | 24 |
| EGG-01 | Farm Fresh Eggs | anday, egg | dozen | 360 | none (Rs 30/egg) | 15 dozen |
| SUG-01 | White Refined Sugar | cheeni, sugar | kg | 155 | 25+ kg: 148/kg | 120 kg |

### Sample risk tests
- (a) Household customer: "500 kg cheeni bhej dein" asks "did you mean 5 kg?"
- (b) Same order twice within 90 seconds: flag as duplicate
- (c) New number asks for a Rs 18,000 order on credit: queue for owner approval
- (d) "Kal wale anday kharab niklay thay": route the complaint to the owner

Seed these from files (CSV / JSON), never inside logic.

---

## 9. Full feature list

Legend: **[must]** in the brief, **[strong]** cheap and gains marks, **[extra]** only if time allows.

### Input and extraction
- [must] Text, voice and handwritten photo to one JSON shape: item, quantity, unit, brand, confidence
- [must] Unit normalization in code (dedh, paao, darjan, adha, sawa, dhai)
- [must] Mixed Roman Urdu / Urdu script / English
- [strong] Store the raw transcript / OCR text beside the JSON
- [strong] "I heard: ... Correct?" confirm-back step
- [strong] Per-item confidence; low confidence triggers a question
- [strong] Pydantic validation, retry once, then fall back to the owner
- [strong] Regex for easy fields to save tokens
- [extra] Cache by file hash

### Customer memory
- [must] Past orders, usual brands, credit balance
- [must] "Same as last time" / "the usual" with confirmation: "Last time: 2 kg Super Kernel rice, 1 Olper's milk. Same?"
- [must] Rank ambiguous items by history
- [strong] Customer type (household vs wholesale) sets the sanity limits
- [strong] Typical order size per customer
- [strong] New-number detection with stricter credit rules

### Item matching
- [must] Alias table plus fuzzy matching
- [must] Ask only when the choice changes price
- [strong] Show the top 2-3 candidates with prices
- [strong] Unknown item: "We don't carry this. Did you mean X?" or route to the owner

### Stock and pricing (code only)
- [must] Live stock check before confirming
- [must] Substitutes with the exact price difference: "Olper's is out. Tarang is Rs 20 cheaper. OK?"
- [must] Bulk discounts, daily prices, credit limits
- [strong] Partial stock: "Only 8 kg available, want 8 now?"
- [strong] Reserve stock on confirm, release on cancel
- [strong] Discount line visible on the invoice
- [strong] Integer rupees or Decimal everywhere

### Order edits
- [must] Change quantity, remove or add a line, change delivery
- [must] Update only affected lines, recalc, adjust stock
- [must] Highlighted v2 with a v1 vs v2 diff
- [must] Packed orders: warn the owner, no silent edit
- [strong] Version history per order
- [strong] Re-check the credit limit after edits

### Risk and anomaly
- [must] Quantity sanity (500 kg sugar for a household)
- [must] Unit conflicts ("2 anday" vs "2 dozen anday")
- [must] Duplicate within 2 minutes
- [must] Large credit from a new number goes to owner approval
- [must] Complaints and out-of-scope go to the owner
- [must] One question at a time
- [strong] Thresholds in a config file
- [strong] Plain-language risk flags on the order card
- [strong] Split mixed order + complaint messages

### Owner dashboard
- [must] Live board with four statuses
- [must] Low-stock alerts
- [must] Daily sales summary
- [must] Decision queue with one-tap approve / correct
- [must] Bot learns from corrections
- [strong] Toast on learning: "Learned: Sample Customer's 'chawal' means Sella"
- [strong] One-tap mark packed / delivered
- [strong] Order detail: original message, transcript, items, flags, versions
- [strong] Outstanding credit per customer
- [extra] Search and filter orders

### Outputs
- [must] EN/UR PDF invoice
- [must] WhatsApp-style confirmation text
- [must] Updated stock sheet
- [must] Daily sales and credit ledger
- [strong] Invoice shows v2 changes highlighted
- [strong] CSV exports

### Trace and transparency
- [must] Log pipeline steps, extracted JSON, risk flags, token counts
- [must] Real token counts from the API response only
- [strong] Latency per step
- [strong] Trace view filterable by order

### Reliability
- [strong] AI failure fallback: queue for the owner instead of crashing
- [strong] Everything loaded from files, nothing hardcoded
- [strong] Reload catalog and stock without restarting
- [strong] Clear UI errors, never a stack trace

### Skip
Real WhatsApp, login / accounts, multi-store, payment gateways, delivery routing, analytics beyond the daily summary.

---

## 10. How to stand out

Most teams will get the happy path working. The marks and tie-breaks are in the edge cases.

1. **Be rock solid on risk and edits.** They decide tie-breaks. Make all four risky cases and the packed-order case work every time.
2. **Build a clean trace view.** It proves nothing is hardcoded and the token counts are real.
3. **Highlighted invoice diffs.** Green for changed, red strikethrough for removed.
4. **Make learning visible.** Show the toast, then show it applied on the next order.
5. **Ask exactly one question at a time.**
6. **Confirm-back on voice and photos.** It turns an imperfect STT into a safe system.
7. **Polish the dashboard and chat.** Dark theme, one accent colour, one font (Inter or Geist), animated cards, skeleton loaders, toasts. Pick 3 or 4 animations and do them well.
8. **Split-screen idea (if time):** original message or document on one side, extracted items on the other.
9. **Prepare for Q&A** (section 14).

---

## 11. Pages to build

1. **Customer chat simulator:** WhatsApp-style bubbles, "send as" phone dropdown, mic recording, photo upload, typing and progress states.
2. **Owner dashboard:** kanban board, low-stock alerts, decision queue with one-tap buttons, daily summary.
3. **Trace view:** steps, extracted JSON, risk flags, token counts, latency.

Optional live progress steps ("Reading, Cleaning, Extracting, Verifying") can be streamed from Flask with Server-Sent Events.

---

## 12. 3-hour build order

| Time | Task |
|------|------|
| 0:00-0:10 | Test voice and photo with real recordings (Gemini vs Groq) |
| 0:10-0:30 | Project setup, DB, catalog and customer loaders |
| 0:30-1:15 | Deterministic core: units, matching, pricing, stock, risk, order state machine. Test with plain text |
| 1:15-1:55 | AI layer: text, then voice, then photo. Confirm-back step. Trace logging |
| 1:55-2:30 | Dashboard, chat UI, edit and packed flow |
| 2:30-3:00 | PDF, exports, end-to-end test of the 4 sample scenarios, cleanup, commit |

If time is short, protect this order: deterministic core and risk rules, then extraction, then dashboard and trace view, then PDF and exports, then [extra] items.

(When the real topic and times are confirmed, adjust to the actual clock.)

---

## 13. Gotchas and rules

- **Urdu in PDF:** needs right-to-left shaping and a proper font (Noto Nastaliq or Noto Naskh). WeasyPrint handles it if it installs (needs Pango). If not, use ReportLab with `arabic-reshaper` and `python-bidi`. Test in the first hour and download the font in advance in case of bad wifi.
- **API keys** go in `.env`, never committed. Confirm `git status` is clean before submission.
- **No hardcoded test data** in logic. Sample messages may live in a separate test file.
- **Money:** integers or `Decimal`, never floats.
- **Real token counts only.** Fabricated logs mean disqualification.
- **Fallback for demo failures:** keep pre-saved sample output in case the AI API or wifi fails, but never present it as live.
- **Don't try anything new or risky in the last hour.** Commit often.
- **Demo only what actually works.**
- **No commits after the freeze.**

---

## 14. Q&A prep (everyone must be able to answer)

- Why does code, not AI, handle money?
- How does the pipeline work end to end? (input, extraction, units, matching, checks, question, confirm)
- How does duplicate detection work? (normalized item list + sender + 2-minute window)
- What happens if the AI returns bad JSON? (Pydantic validation, one retry, owner fallback)
- What if the transcript is wrong? (confirm-back, confidence gate, validation against catalog)
- How do you avoid silent edits on packed orders? (state check, owner alert instead)
- How does the system learn from corrections? (`learned_prefs`, applied in matching)
- How are token counts logged? (from the API response, per step, in the trace)
- What are the failure modes? (API down, bad audio, unknown item, credit overflow) and what happens in each?
- How would WhatsApp plug in? (webhook calling the same `/ingest` function)

---

## 15. Pre-submission checklist

- [ ] All 4 test sequences run end to end with unseen data
- [ ] Catalog, stock, customers and messages load from files
- [ ] No hardcoded test messages or invoices anywhere
- [ ] PDF invoice (English and Urdu) opens and renders Urdu correctly
- [ ] WhatsApp confirmation text, stock sheet and ledger export work
- [ ] Trace view shows real steps, JSON, flags and token counts
- [ ] Packed-order edit produces an owner alert, not a silent change
- [ ] `.env` and secrets are not in git; `git status` is clean
- [ ] Final commit pushed; repo link and commit hash submitted before the deadline
- [ ] Every team member can explain the architecture and edge-case rules
