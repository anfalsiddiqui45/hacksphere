# Flood Relief Camp and Supply Distribution

Reliable, demo-safe planner for HackShpere.

## Problem
The app reads messy multi-channel relief messages from a file and builds a plan using the operation duration stated in the messages for:
- shelter
- food
- transport
- medical
- budget
- volunteer shifts

It supports incremental updates: run the same command later with appended/new messages, and only new messages are processed using content-hash tracking in state.json.

## One-command Run
python run.py messages.txt

No flags, no manual hints.

## Required Environment
- Python 3.11+
- GROQ_API_KEY in .env

Setup:
1. python -m venv .venv
2. source .venv/bin/activate
3. pip install -r requirements.txt
4. cp .env.example .env
5. edit .env and set GROQ_API_KEY

## Architecture (Text Diagram)
messages.txt
-> parse.py
  - tolerant split/extract of id/sender/channel/date/text
  - exact-source content hash per message (line-ending normalized only)
-> state.py
  - load state.json
  - select only unprocessed hashes
-> reader.py (LLM stage, area tag: reading)
  - first run: one batch call for all new messages
  - update: one call per new message
  - pydantic schema validation
  - retry once on validation failure
  - fallback model if primary still invalid
  - unreadable messages remain retryable; missing API keys are reported without a crash
-> resolver.py
  - stale supersession by latest date
  - count conflict resolution with explicit-higher rule or default-higher
  - relative date normalization (tomorrow/kal se)
-> router.py
  - changed fact keys -> impacted areas + dependents
-> planner.py (pure Python)
  - shelter/food/transport/medical/budget/shifts
  - known constraints as data; unknown constraint text is preserved and surfaced for review
-> validator.py (pure Python)
  - hard checks, proposal rejection, unresolved conflict surfacing
-> trace.py
  - per-call trace with real response.usage token counts
  - decision log and run totals
-> ui.py + report.py
  - rich terminal panels/tables
  - report.html (self-contained)
  - plan.json and trace.txt output files

## Model Policy and Why
Primary model:
- openai/gpt-oss-20b
- used for extraction-only reading, configurable through the environment

Fallback model:
- openai/gpt-oss-120b
- tried after the primary fails validation or the API call fails; the reader also retries the primary once without JSON mode

Why this split:
- keeps normal runs fast
- improves robustness for malformed or mixed-language messages

## LLM = Reader, Python = Brain
LLM only extracts structured JSON from raw text.
Python performs all planning math, conflict resolution, constraints, routing, and validation.

Without this split:
- arithmetic and constraints become non-deterministic
- difficult to prove rule compliance in live judging

## Trace Honesty
Every model call records:
- call number
- model name
- area tag
- real input
- real output
- real token counts from response.usage.prompt_tokens / completion_tokens / total_tokens

No token estimation is used.

## Update Flow
Run the same command again after appending messages or using a file with new messages:
- parser computes hashes
- already processed hashes are skipped
- only new message hashes are read
- update mode executes one reader call per new message
- router recomputes only affected areas and dependents
- validator can reject a bad message and keep previous valid plan
- unreadable messages are not marked processed, so a later run can retry them

## Rejection Rule and Priority Rule
If a new message would break constraints, it is rejected and the previous valid plan remains unchanged.

Priority when resources are short:
1. life-saving first (cold-chain medicine, medical)
2. food
3. shelter/bedding
4. comfort items

Restricted fund pools are never crossed.

## Why Each Component Exists and What Breaks Without It
- parse.py: robust extraction from messy input. Without it, format drift breaks ingestion.
- state.py: incremental runs by hash. Without it, duplicate reprocessing and incorrect updates.
- reader.py: structured conversion + schema gate + fallback. Without it, malformed extraction breaks downstream logic.
- resolver.py: stale/conflict handling. Without it, old facts can silently override new facts.
- router.py: selective recompute. Without it, updates become slow and noisy.
- planner.py: deterministic planning arithmetic. Without it, no verifiable plan.
- validator.py: hard safety checks/rejection. Without it, bad updates can corrupt plan validity.
- trace.py: auditability for judging. Without it, no proof of model usage and token honesty.
- ui.py/report.py: operator visibility and hand-in artifacts.

## Outputs
- state.json: persistent state
- plan.json: final plan snapshot
- trace.txt: full trace + decisions
- report.html: human-readable report

`report.html` is self-contained, has tabs for the plan areas, trace, messages, and decisions, and opens automatically when a desktop browser is available. `model_test.py` compares candidate models against `tests/data/roman_urdu_sample.txt` and prints JSON validity, extracted records, and Groq-reported tokens.

## Testing
Tests use files under tests/data, not inline pack literals in app logic.

Run:
pytest -q

The tests assert invariants, not fixed pack numbers:
- shelter allocations never exceed capacities
- budget pools remain separated and non-negative spend entries exist
- transport assignments respect trip capacity math
- doctor windows appear in shifts
- cold-chain cargo uses a generator vehicle when weight is explicitly available
- wrong message is rejected with a specific max-capacity rule
- unseen/new constraint types do not crash planning

## Notes on Performance and Robustness
- model calls use timeout + retries + exponential backoff
- 429/rate-limit and timeout errors are retried
- unreadable messages are surfaced, never silently dropped
- model failure never crashes the run
- token counts remain unknown if the model response does not report usage
