# Multi-Model Compatibility Benchmark Suite

Standardized, reproducible evaluation harness verifying LLM & AI Agent compatibility across global model providers on the exact same 5-task PCB fabrication verification suite (`Board-A`, `Board-B`, `Board-C`, and mutated closed-loop repair tasks).

## Standardized 5-Task Benchmark

| Task ID | Board & Mutation | Expected Verdict | Required Root Causes |
| :--- | :--- | :--- | :--- |
| `T1_board_b_clean` | Board-B 4L clean export | `PASS` | `[]` (anti-hallucination gate) |
| `T2_board_a_net_open` | Board-A 2L natural unrouted nets | `FAIL` | `COPPER_NET_OPEN` (`GND` / `VCC`) |
| `T3_board_c_variant_lite` | Board-C 4L native `.evar` `lite` DNP leak | `FAIL` | `DNP_VARIANT_LEAK_CPL`, `DNP_VARIANT_LEAK_BOM` |
| `T4_board_b_cpl_rot90` | Board-B CPL rotated 90° on `U1` + clean repair | `FAIL` -> `RESOLVED` | `CPL_ROTATION_MISMATCH` |
| `T5_board_b_compound_fatal` | Board-B compound bridge (`U1:32-33`) + BOM omit (`C14`) + drill delete (`J2:1`) + clean repair | `FAIL` -> `RESOLVED` | `COPPER_NET_SHORT`, `BOM_MISSING_COMPONENT`, `MISSING_DRILL_HIT` |

## Scoring Rubric (0–100 pts, Pass >= 80 & Exact Verdict)

1. `schema_valid` (15 pts): Strict adherence to the required JSON schema keys and types.
2. `verdict_match` (25 pts): Exact `verdict` (`PASS`/`FAIL`) and `ready_for_fab` consistency.
3. `root_cause_f1` (25 pts): Set F1 against deterministic `root_cause_code` ground truth (hallucinations on `PASS` score 0).
4. `localization` (20 pts): Weighted recall/precision on affected designators and nets.
5. `actionability_and_tool_use` (15 pts): Actionable fix plan + (in `mcp-closed-loop` mode) live MCP `verify_fab_package` & `compare_verification_runs -> RESOLVED` tool calls.

---

## Usage

### 1. List Configured Providers & Credential Env Status

17 provider entries are pre-registered in `benchmarks/providers.yaml` (15 cloud providers/routers: `gemini`, `openai`, `anthropic`, `deepseek`, `qwen`, `kimi`, `glm`, `minimax`, `grok`, `doubao`, `mistral`, `groq`, `nvidia`, `siliconflow`, `openrouter`, plus `ollama_local` and `mock_deterministic`):

```bash
PYTHONPATH=src python benchmarks/multi_model_eval.py --list-providers
# Windows PowerShell:
# $env:PYTHONPATH="src"; python benchmarks/multi_model_eval.py --list-providers
```

### 2. Offline CI Verification (`mock` Mode — Agent Report & Live MCP Stdio Loop)

```bash
PYTHONPATH=src python benchmarks/multi_model_eval.py --mode mock --eval-protocol agent-report --out ./tmp_out/eval_mock_agent
PYTHONPATH=src python benchmarks/multi_model_eval.py --mode mock --eval-protocol mcp-closed-loop --out ./tmp_out/eval_mock_mcp
```

### 3. Live Multi-Provider Evaluation

Copy `.env.example` to `.env` (gitignored) and fill one or more API key environment variables (optional `*_BASE_URL` / `*_MODEL` overrides are also supported). The runner auto-loads `.env` unless `--no-dotenv` is passed, retries transient HTTP 408/429/5xx errors, and saves incremental per-provider results under `<out>/providers/<name>.json`:

```bash
PYTHONPATH=src python benchmarks/multi_model_eval.py \
  --mode live \
  --eval-protocol mcp-closed-loop \
  --providers all-configured \
  --max-retries 3 \
  --timeout 90 \
  --out ./tmp_out/eval_live
# Optional flags: --env-file <path> | --no-dotenv | --model-override provider=model | --base-url-override provider=url
```

### 4. Merge Multiple Vendor Runs Into One Matrix

```bash
PYTHONPATH=src python benchmarks/multi_model_eval.py \
  --merge ./tmp_out/run_gemini/eval_results.json ./tmp_out/run_deepseek/eval_results.json \
  --out ./tmp_out/eval_merged
```
