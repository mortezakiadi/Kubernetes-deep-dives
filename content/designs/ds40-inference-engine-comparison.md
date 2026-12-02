---
id: design-engine-comparison
title: "Design 40: Running and comparing multiple inference engines fairly"
short: "Comparing inference engines"
---
This design answers one question: *which inference engine should serve this model, for our traffic, on our hardware, and how do we know the comparison was fair?* Design 21 tunes one engine; Design 22 measures one deployment and keeps its baselines. Here the engine itself is the variable. vLLM, SGLang and TensorRT-LLM each release every few weeks, each wins somebody's benchmark, and each makes different trade-offs. A platform that can run all of them side by side, under the same conditions, turns "engine X is 29% faster" from a migration ticket into a measurement.

The short version: *one deployment contract rendered into each engine's flags, checks that the engines really serve the same model, the same workloads and the same tuning budget for each, and decisions made per model at the SLO, not per engine on a leaderboard*. A model profile describes what to serve: weights, precision, parallelism, context length and caching. Adapters turn it into each engine's launch configuration, behind the same OpenAI-compatible endpoint and metrics. Before any performance number counts, the engines must agree on tokenization, chat templates and output quality. Each engine gets the same tuning budget on our own traffic shapes, runs are interleaved and repeated, and results are reported as goodput and cost per million tokens at the SLO. Operational factors (cold start, memory headroom, features, maintenance status) sit next to performance in the scorecard, and the comparison reruns when engines release.

### The use case and requirements

**Scenario.** A widely shared benchmark showed one engine about 29% faster than another on an 8B model with short prompts. Within a week there were two internal comparisons with opposite conclusions. One team ran both engines with default settings on random prompts. The other tuned its preferred engine for two days and ran the alternative with defaults. Our actual workload was a 32B model in FP8 on two H100s, with 6,000-token RAG prompts and agent sessions sharing long prefixes. Neither comparison resembled it, and one of them, it later turned out, had been sending shorter prompts to one engine than to the other.

![Which engine, measured fairly](diagrams/designs/concepts/ds40-c1.svg)

**What the platform must deliver.**

- **Several engines, one contract:** vLLM, SGLang and TensorRT-LLM (and new candidates) deployed from one model profile, behind the same API, gateway and metrics.
- **Same model, verified:** identical weights, numerics, tokenization and chat templates, checked mechanically before results count.
- **Quality parity:** an engine that is faster but less accurate doesn't win; quality differences are tested on the same prompts.
- **Our workloads:** our traffic shapes and SLOs, not generic short-prompt benchmarks (Design 22).
- **Equal effort:** the same tuning budget for every engine, and results reported for defaults and tuned settings.
- **Honest numbers:** repeated, interleaved runs with intervals; differences smaller than the noise are reported as ties.
- **Decisions, not leaderboards:** a per-model recommendation with cost at the SLO, operational factors and the cost of switching.
- **Kept current:** comparisons rerun when an engine releases a new version.

**Out of scope:** tuning a single engine in depth (Design 21) and benchmark mechanics such as open-loop load and percentiles (Design 22). This design reuses both.

### One deployment contract, many engines

**Scenario.** Every engine had its own Helm chart, written by whoever tried it first. The vLLM chart reserved 90% of GPU memory for the KV cache, the SGLang chart 85%, and nobody had noticed that this alone changed batch sizes.

![Deployment contract](diagrams/designs/concepts/ds40-c2.svg)

![One deployment contract, many engines](diagrams/designs/ds40-1.svg)

**What the picture shows.** A model profile that says *what* to serve, and engine adapters that say *how*.

- **Model profile:** weights (by digest), precision and quantization recipe, tensor parallelism, maximum context, KV cache memory share, prefix caching on or off, served model name.
- **Adapters:** per engine, code that turns the profile into launch flags or configuration files. vLLM and SGLang take parallelism as command-line flags; TensorRT-LLM reads its settings from an engine configuration file.
- **Same front door:** every engine serves the OpenAI-compatible API behind the same gateway, so clients, routing and benchmarks don't change between engines.
- **Same metrics:** engine metrics are mapped to common names (queue length, running requests, KV cache usage, tokens per second), next to DCGM GPU metrics (Design 24).
- **Deployment paths:** plain Deployments for single-node comparisons; for multi-node and disaggregated setups, NVIDIA Dynamo's DynamoGraphDeployment can run vLLM, SGLang or TensorRT-LLM workers, and KServe's LLMInferenceService builds on llm-d.

**The code.** Rendering one profile for three engines (Python). Flag names are for the engine versions we pinned; adapters are versioned with them.

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class ModelProfile:
    model: str                 # local path of the weights, by digest
    served_name: str
    tp: int
    max_len: int
    kv_mem_fraction: float     # share of GPU memory for weights + KV cache
    quantization: str          # "fp8" here: the same pre-quantized checkpoint for all engines
    prefix_caching: bool

def render(p: ModelProfile, engine: str) -> dict:
    if engine == "vllm":
        args = ["vllm", "serve", p.model, "--served-model-name", p.served_name,
                "--tensor-parallel-size", str(p.tp), "--max-model-len", str(p.max_len),
                "--gpu-memory-utilization", str(p.kv_mem_fraction)]
        args += ["--enable-prefix-caching"] if p.prefix_caching else ["--no-enable-prefix-caching"]
        return {"args": args}
    if engine == "sglang":
        args = ["python3", "-m", "sglang.launch_server", "--model-path", p.model, "--served-model-name", p.served_name,
                "--tp", str(p.tp), "--context-length", str(p.max_len), "--mem-fraction-static", str(p.kv_mem_fraction)]
        return {"args": args + ([] if p.prefix_caching else ["--disable-radix-cache"])}
    if engine == "trtllm":
        options = {"tensor_parallel_size": p.tp, "max_seq_len": p.max_len,
                   "kv_cache_config": {"free_gpu_memory_fraction": p.kv_mem_fraction,             #!
                                       "enable_block_reuse": p.prefix_caching}}
        return {"args": ["trtllm-serve", p.model, "--extra_llm_api_options", "/config/llm_api.yaml"],
                "config": options}
    raise ValueError(engine)

prof = ModelProfile("/models/sha256-5e1f/qwen-32b-fp8", "qwen-32b", 2, 16384, 0.88, "fp8", True)
for e in ("vllm", "sglang", "trtllm"):
    print(e, render(prof, e))
```

**Going deeper.**

- **The contract is the comparison:** any setting not in the profile is an engine default, and defaults differ. Settings that matter for fairness (memory share, context, caching) live in the profile, not in charts.
- **Adapters break on upgrades:** engines rename flags. Adapters are tested on every engine release by launching a small model and checking the rendered settings took effect (from the engine's own startup log and metrics).

### What "the same model" means

**Scenario.** One engine was 9% faster on the RAG workload. A token count check showed its prompts were 11% shorter: its chat template had silently dropped the system prompt.

![Parity checks](diagrams/designs/concepts/ds40-c3.svg)

![What "the same model" means](diagrams/designs/ds40-2.svg)

**What the picture shows.** Checks that run before any performance result is accepted.

- **Weights:** every engine loads the same checkpoint digest. Engines that convert or compile weights record the source digest and the conversion tool version.
- **Numerics:** the same precision and quantization recipe. "FP8" can mean different scaling schemes; engines load the same pre-quantized checkpoint or use the same calibration, never their own defaults.
- **Tokenization and template:** 1,000 sample conversations are sent to each engine's tokenize endpoint (or counted from usage fields). Token counts must match exactly, and the rendered chat template is compared character by character.
- **Sampling:** identical parameters, sent explicitly in each request; engine-side defaults for temperature, top-p and maximum tokens are never relied on.
- **Hardware:** same GPU model, driver, CUDA and firmware, the same node pool, and GPU clock policy recorded.

**The code.** Token-count parity across engines for the same conversations (Python).

```python
def parity(counts: dict[str, list[int]], reference: str) -> dict[str, dict]:
    """counts: engine -> prompt token counts for the same conversations, in the same order."""
    ref = counts[reference]
    report = {}
    for engine, c in counts.items():
        diffs = [a - b for a, b in zip(c, ref)]
        mismatched = sum(d != 0 for d in diffs)
        report[engine] = {"mismatched": mismatched, "share": round(mismatched / len(ref), 3),
                          "token_ratio": round(sum(c) / sum(ref), 3)}                       #!
    return report

ref = [6120, 5980, 6410, 5820, 6240]                 # RAG conversations, prompt tokens
counts = {"engine-a": ref, "engine-b": ref,
          "engine-c": [n - 670 for n in ref]}           # 670 tokens missing each time: the system prompt
print(parity(counts, "engine-a"))
```

**Going deeper.**

- **Two kinds of comparison:** a *matched* comparison uses identical settings everywhere and isolates the engine. A *best-effort* comparison lets each engine use its best parallelism and features, which is what production would do. Reports say which one they are.
- **Same tokens, not same text:** latency per output token only means something if output token counts are counted the same way. Benchmarks use the engine's reported usage, checked against our tokenizer.

### Output quality before speed

**Scenario.** One engine's FP8 path was the fastest on every workload, and 2.2 points worse on the math slice of our evaluation suite. It had computed its own quantization scales instead of using the checkpoint's.

![Quality gate](diagrams/designs/concepts/ds40-c4.svg)

![Output quality before speed](diagrams/designs/ds40-3.svg)

**What the picture shows.** A quality gate that every engine and configuration passes before its performance counts.

- **Same prompts, both engines:** a fixed set from the fast evaluation tier (Design 33): about 2,400 items across coding, math, tool use, long context and structured output.
- **Paired test:** each item is graded for both the reference engine and the candidate. Only items where they disagree carry information; an exact McNemar test says whether the difference is real.
- **Structured output and tool calls:** parse rates for JSON and tool calls are checked separately; an engine whose grammar backend fails 1% of tool calls can't serve agents, however fast it is.
- **Greedy agreement:** with greedy decoding, outputs across engines differ slightly because of kernel numerics. The share of identical outputs is tracked; a sudden drop after an upgrade means something changed.

**The code.** Paired comparison of correctness with an exact McNemar test (Python).

```python
from math import comb

def mcnemar_exact(ref_ok: list[bool], cand_ok: list[bool]) -> dict:
    b = sum(r and not c for r, c in zip(ref_ok, cand_ok))     # reference right, candidate wrong
    c = sum(c and not r for r, c in zip(ref_ok, cand_ok))     # candidate right, reference wrong
    n = b + c
    k = min(b, c)
    p = min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2 ** n) if n else 1.0     #!
    delta = (c - b) / len(ref_ok) * 100
    return {"ref_only": b, "cand_only": c, "delta_points": round(delta, 2), "p_value": round(p, 5)}

ref = [True] * 432 + [False] * 168                      # math slice, 600 items: reference 72% correct
cand = list(ref)
for i in range(15): cand[i] = False                     # 15 items only the reference gets right
for i in range(432, 434): cand[i] = True                # 2 items only the candidate gets right
print(mcnemar_exact(ref, cand))
```

**Going deeper.**

- **Quality gates use the strictest workload:** small numerical differences show up first in long reasoning and math. The gate always includes them, even when comparing for a chat product.
- **Fix, don't exclude:** the FP8 problem was fixed by loading the checkpoint's scales; the engine then passed. Excluding it would have recorded the wrong reason.

### Workloads that look like ours

**Scenario.** The public benchmark used 8B, short prompts and no shared prefixes. Our three busiest workloads had nothing in common with it, and engines ranked differently on each.

![Workloads](diagrams/designs/concepts/ds40-c5.svg)

![Workloads that look like ours](diagrams/designs/ds40-4.svg)

**What the picture shows.** Each comparison runs a small set of workloads taken from production traffic shapes (Design 22).

- **Chat:** about 1,200 input and 350 output tokens, interactive SLO (TTFT p95 under 1 s, TPOT p95 under 50 ms).
- **RAG:** about 6,000 input and 300 output tokens; prefill-heavy, TTFT p95 under 2 s.
- **Agentic:** multi-turn sessions of about 20 turns sharing an 8,000-token prefix; prefix caching and cache-aware behavior dominate.
- **Batch:** offline throughput with no latency SLO, scored on cost per million tokens.
- **Weights:** results are combined using each workload's share of our traffic for this model (here chat 45%, RAG 25%, agentic 30%).
- **One client for all engines:** the load generator is the same for every engine, so client behavior can't differ. Inference Perf from kubernetes-sigs is model-server-agnostic and collects server-side metrics from vLLM, SGLang and TGI; NVIDIA's AIPerf, the successor to GenAI-Perf, is an alternative.

**The YAML.** One workload run as a Kubernetes Job with Inference Perf. The config keys mirror the tool's CLI options; the gateway routes to the engine under test.

```yaml
apiVersion: v1
kind: ConfigMap
metadata: { name: rag-6k, namespace: engine-compare }
data:
  config.yml: |
    server:
      type: vllm                         # metrics adapter; vllm | sglang | ...
      base_url: http://gw.engine-compare.svc:8000
    api:
      streaming: true
    data:
      type: shared_prefix                # replaced by our captured RAG shape in practice
    load:
      type: poisson                      # open loop (Design 22)
      stages:
      - { rate: 2, duration: 300 }
      - { rate: 4, duration: 300 }
      - { rate: 6, duration: 300 }
      - { rate: 8, duration: 300 }
---
apiVersion: batch/v1
kind: Job
metadata:
  name: perf-rag-6k-engine-b-r3
  namespace: engine-compare
  labels: { compare/run: qwen32b-2026-11, compare/engine: engine-b, compare/workload: rag-6k, compare/repeat: "3" }   #!
spec:
  backoffLimit: 0
  template:
    spec:
      restartPolicy: Never
      nodeSelector: { node-pool: loadgen }     # never on the GPU nodes under test
      containers:
      - name: inference-perf
        image: quay.io/inference-perf/inference-perf:v0.5.0
        args: ["--config_file", "/cfg/config.yml"]
        volumeMounts: [{ name: cfg, mountPath: /cfg }]
      volumes: [{ name: cfg, configMap: { name: rag-6k } }]
```

**Going deeper.**

- **Real prompts beat synthetic ones:** synthetic prompts of the right length miss prefix sharing, which can change rankings. Captured, scrubbed prompt shapes with their prefix structure are used whenever possible.
- **Reasoning models change the metrics:** with long hidden reasoning, time to first visible output and time to first token differ. Both are reported, and SLOs say which one users feel.

### Equal tuning budget

**Scenario.** Every comparison anyone had seen was "tuned engine vs default engine". The vendor-tuned configuration for one engine had taken an expert a week; the other engine ran as shipped.

![Tuning budget](diagrams/designs/concepts/ds40-c6.svg)

![Equal tuning budget](diagrams/designs/ds40-5.svg)

**What the picture shows.** Each engine gets the same number of tuning trials, on the same workload, judged by the same objective.

- **Engine-specific knobs, shared objective:** each adapter declares its tunable settings (maximum batched tokens, maximum running requests, chunked-prefill size, scheduling policy, CUDA graph sizes). The objective is the same for all: goodput at the workload's SLO.
- **Same budget:** 40 trials per engine and workload, each a short sweep. Search is random plus a local refinement around the best trials.
- **Defaults are reported too:** "out of the box" matters for teams that won't tune. Reports show default and tuned results side by side.
- **The result:** on RAG, default settings put the engines 20% apart; after tuning, the spread shrank to about 11%, and every engine gained at least 35% over its defaults.

**The code.** A budgeted search per engine against the same objective, with a simulated objective for illustration (Python).

```python
import random

def tune(space: dict[str, list], objective, budget: int = 40, seed: int = 0) -> tuple[dict, float, float]:
    """Random search with local refinement. Returns (best config, best score, default score)."""
    rng = random.Random(seed)
    default = {k: v[0] for k, v in space.items()}                # first value = engine default
    best, best_score = default, objective(default)
    default_score = best_score
    for t in range(budget - 1):
        if t < budget // 2:
            cand = {k: rng.choice(v) for k, v in space.items()}
        else:                                                    # refine: change one knob of the best
            cand = dict(best); k = rng.choice(list(space)); cand[k] = rng.choice(space[k])        #!
        score = objective(cand)
        if score > best_score:
            best, best_score = cand, score
    return best, round(best_score, 2), round(default_score, 2)

space = {"max_num_batched_tokens": [2048, 4096, 8192, 16384], "max_num_seqs": [256, 128, 64, 384],
         "long_prefill_threshold": [0, 2048, 4096]}
def goodput(c):            # stand-in for "run a short sweep, return goodput at SLO (req/s per GPU)"
    return 0.55 + 0.12 * (c["max_num_batched_tokens"] >= 8192) + 0.08 * (c["max_num_seqs"] in (64, 128)) + 0.05 * (c["long_prefill_threshold"] == 2048)
print(tune(space, goodput))
```

**Going deeper.**

- **Tune on one seed, report on another:** the best of 40 noisy trials is optimistic. The chosen configuration is rerun from scratch with new seeds, and only that rerun is reported.
- **Budgets are in GPU-hours too:** one engine's trials can be slower (a compile step per trial). The budget is trials *and* GPU-hours; an engine that can't finish its trials gets what it finished, and the report says so.

### Goodput and cost at the SLO

**Scenario.** One engine had the highest peak throughput and the worst p95 TTFT above 60% load. The comparison table reported peak throughput, so it won.

![Goodput at the SLO](diagrams/designs/concepts/ds40-c7.svg)

![Goodput and cost at the SLO](diagrams/designs/ds40-6.svg)

**What the picture shows.** Results read at the SLO, not at the peak.

- **Sweeps:** each engine runs the same open-loop request rates for each workload, with repeats.
- **Goodput:** the highest request rate at which p95 TTFT and p95 TPOT both meet the workload's SLO, per GPU.
- **Cost per million tokens:** GPU-hour price divided by tokens served per hour at that rate. It's the number the product team pays.
- **Weighted across workloads:** combined with the traffic mix, which gives one cost per model and engine.
- **The example:** engine A has the best goodput on chat and RAG by a few percent, engine B on the agentic workload by 19% (prefix reuse). Weighted by our traffic mix, B has the lowest cost per request, A is 2.7% higher (inside the noise) and C about 10% higher.

**The code.** Goodput at the SLO from a sweep, and cost per million output tokens (Python).

```python
def goodput_at_slo(sweep: list[dict], ttft_p95_ms: float, tpot_p95_ms: float) -> dict | None:
    """sweep: [{"rate": req/s, "ttft_p95": ms, "tpot_p95": ms, "out_tok_s": tokens/s}] for one engine and workload."""
    ok = [r for r in sweep if r["ttft_p95"] <= ttft_p95_ms and r["tpot_p95"] <= tpot_p95_ms]
    return max(ok, key=lambda r: r["rate"]) if ok else None

def usd_per_m_tokens(out_tok_s: float, gpus: int, usd_per_gpu_hour: float) -> float:
    return round(gpus * usd_per_gpu_hour / (out_tok_s * 3600 / 1e6), 2)                   #!

sweep_a = [{"rate": 2, "ttft_p95": 610, "tpot_p95": 31, "out_tok_s": 700}, {"rate": 4, "ttft_p95": 820, "tpot_p95": 38, "out_tok_s": 1390},
           {"rate": 6, "ttft_p95": 970, "tpot_p95": 46, "out_tok_s": 2080}, {"rate": 8, "ttft_p95": 2400, "tpot_p95": 61, "out_tok_s": 2600}]
best = goodput_at_slo(sweep_a, ttft_p95_ms=1000, tpot_p95_ms=50)
print(best["rate"], "req/s on 2 GPUs →", usd_per_m_tokens(best["out_tok_s"], 2, 2.40), "USD per 1M output tokens")
```

**Going deeper.**

- **Peak throughput is a batch number:** it's right for the batch workload and wrong for interactive ones. Every report shows which number decided which workload.
- **Price the GPUs we actually pay for:** cost uses our internal GPU-hour rate (Design 25), which for reserved capacity can differ a lot from list prices.

### Repeatable runs and fair noise

**Scenario.** Engine B won on Monday and engine A on Tuesday. Each engine had been run once, on different nodes, one after the other, while another team's job shared the network.

![Repeatable runs](diagrams/designs/concepts/ds40-c8.svg)

![Repeatable runs and fair noise](diagrams/designs/ds40-7.svg)

**What the picture shows.** Runs scheduled so that noise affects every engine equally.

- **Interleaved:** repeats are run in rotated order (A B C, B C A, C A B, ...), so time-of-day effects and slow drifts spread across engines.
- **Same nodes:** all engines run on the same reserved nodes, one at a time, with exclusive access; GPU clocks, temperature and power are recorded with each run.
- **Fresh start:** each run starts a new pod, warms up with a fixed request set, then measures. Caches from a previous engine never carry over.
- **Repeats and intervals:** five repeats per engine and workload. Differences are reported with an interval; run-to-run noise here is about ±3%, so anything inside that is a tie. In the example below, engine A's chat goodput is 3.1% above engine B's, with an interval from 0 to 5.5%: reported as a tie.

**The code.** A rotated schedule and the interval for a difference between two engines (Python).

```python
import statistics as st, random

def rotated_schedule(engines: list[str], repeats: int) -> list[str]:
    order = []
    for r in range(repeats):
        k = r % len(engines)
        order += engines[k:] + engines[:k]                                                   #!
    return order

def diff_interval(a: list[float], b: list[float], n_boot: int = 5000, seed: int = 0) -> tuple[float, float, float]:
    rng = random.Random(seed)
    est = st.median(b) / st.median(a) - 1
    boots = sorted(st.median(rng.choices(b, k=len(b))) / st.median(rng.choices(a, k=len(a))) - 1 for _ in range(n_boot))
    return round(est * 100, 1), round(boots[int(.025 * n_boot)] * 100, 1), round(boots[int(.975 * n_boot)] * 100, 1)

print(rotated_schedule(["A", "B", "C"], 5))
engine_b = [1.31, 1.27, 1.33, 1.29, 1.30]     # chat goodput, req/s per GPU, five repeats
engine_a = [1.33, 1.36, 1.30, 1.35, 1.34]
print(diff_interval(engine_b, engine_a))      # A relative to B, in percent
```

**Going deeper.**

- **Swap nodes too:** for best-effort comparisons on multi-node setups, engines rotate across node pairs as well, so one engine never gets the pair with the better network path.
- **Record everything that could explain a difference:** driver, firmware, image digest, adapter version, GPU clocks and the profile go into the run's fingerprint (Design 22).

### Beyond throughput: operating the engine

**Scenario.** The winning engine on goodput needed 14 minutes to build its engine for each new model version and parallelism setting. Autoscaling from zero, which one product depended on, would have taken a quarter of an hour.

![Scorecard](diagrams/designs/concepts/ds40-c9.svg)

![Beyond throughput: operating the engine](diagrams/designs/ds40-8.svg)

**What the picture shows.** A scorecard with performance next to the things operators live with.

- **Cold start:** time from pod start to first token, with and without cached artifacts (compiled engines, CUDA graphs).
- **Memory headroom:** KV cache capacity at the profile's settings; how many concurrent long contexts fit before preemption.
- **Overload behavior:** a two-hour soak at 120% of goodput: does latency degrade smoothly, do requests fail, does the server recover?
- **Features we need:** structured outputs, tool-call parsing, LoRA adapters, speculative decoding, prefix-aware routing support, disaggregated serving, metrics coverage.
- **Project health:** release cadence, open critical bugs, and maintenance status. Hugging Face's TGI, for example, has been in maintenance mode since December 2025, which matters for anything that will run for years.
- **Weights per product:** each product weights the scorecard differently; an internal batch pipeline doesn't care about cold start, an autoscaled API does.

**The code.** A weighted scorecard with hard requirements (Python).

```python
def score(engines: dict[str, dict], weights: dict[str, float], required: list[str]) -> list[tuple]:
    """engines: name -> {criterion: 0..1 normalized score, feature: bool}. Hard requirements filter first."""
    out = []
    for name, e in engines.items():
        missing = [r for r in required if not e.get(r, False)]
        if missing:
            out.append((name, None, f"missing: {missing}")); continue
        total = sum(w * e[c] for c, w in weights.items()) / sum(weights.values())             #!
        out.append((name, round(total, 3), ""))
    return sorted(out, key=lambda t: -(t[1] or -1))

engines = {"A": {"goodput": 1.00, "cold_start": 0.85, "overload": 0.80, "health": 0.9, "tool_calls": True, "lora": True},
           "B": {"goodput": 0.96, "cold_start": 0.80, "overload": 0.90, "health": 0.9, "tool_calls": True, "lora": True},
           "C": {"goodput": 0.89, "cold_start": 0.20, "overload": 0.85, "health": 0.8, "tool_calls": True, "lora": False}}
print(score(engines, {"goodput": 0.5, "cold_start": 0.2, "overload": 0.2, "health": 0.1}, required=["tool_calls"]))
print(score(engines, {"goodput": 0.5, "cold_start": 0.2, "overload": 0.2, "health": 0.1}, required=["tool_calls", "lora"]))
```

**Going deeper.**

- **Hard requirements first:** a missing feature isn't a lower score, it's a disqualification for that product. Scoring only ranks what's left.
- **Cached artifacts change the picture:** compiled engines and CUDA graph caches stored with the model (Design 20 covers fast loading) can turn a 14-minute cold start into two minutes, but only for configurations built in advance.

### The comparison platform on Kubernetes

**Scenario.** Each comparison was a week of one engineer's time: deploying engines by hand, launching benchmarks from a laptop, pasting results into a spreadsheet. Nobody could rerun last quarter's comparison because nobody knew exactly what had been run.

![Comparison platform](diagrams/designs/concepts/ds40-c10.svg)

![The comparison platform on Kubernetes](diagrams/designs/ds40-9.svg)

**What the picture shows.** Comparisons as declared, repeatable runs.

- **ComparisonRun:** a resource naming the model profile, the engines and their versions, the workloads, the tuning budget, repeats and the node pool.
- **Orchestrator:** for each engine in rotated order, deploys it from the profile, runs the parity and quality gates, tunes within budget, runs the workloads, collects client and server metrics, and tears it down.
- **Reserved nodes:** a dedicated node pool admitted through Kueue as one workload, so nothing else shares the GPUs during a run (Design 17).
- **Shared model cache:** weights and compiled artifacts on a shared volume, so download time isn't measured as engine time.
- **Results store:** every run with its fingerprint, raw results and report; old comparisons rerun with one command.

**The YAML.** A comparison declared as a resource (our own API).

```yaml
apiVersion: compare.example.com/v1
kind: ComparisonRun
metadata: { name: qwen32b-fp8-2026-11, namespace: engine-compare }
spec:
  profile: qwen-32b-fp8-tp2                    # ModelProfile: weights digest, tp, context, KV share, caching
  engines:
  - { name: vllm, image: "vllm/vllm-openai@sha256:3f1c…", adapter: vllm-v4 }
  - { name: sglang, image: "lmsysorg/sglang@sha256:9a02…", adapter: sglang-v3 }
  - { name: trtllm, image: "nvcr.io/nvidia/tensorrt-llm/release@sha256:c71e…", adapter: trtllm-v2 }
  gates:
    tokenParity: { samples: 1000, maxMismatch: 0 }
    quality: { suite: fast-tier-2400, maxDropPoints: 1.0, alpha: 0.01 }     #!
  workloads:
  - { name: chat, shape: chat-1200-350, slo: { ttftP95Ms: 1000, tpotP95Ms: 50 }, weight: 0.45 }
  - { name: rag, shape: rag-6000-300, slo: { ttftP95Ms: 2000, tpotP95Ms: 50 }, weight: 0.25 }
  - { name: agentic, shape: agent-8k-prefix-20turn, slo: { ttftP95Ms: 1500, tpotP95Ms: 50 }, weight: 0.30 }
  tuning: { trialsPerEngine: 40, gpuHoursPerEngine: 60 }
  repeats: 5
  nodes: { pool: compare-h100, exclusive: true, count: 1 }
  pricing: { usdPerGpuHour: 2.40 }
```

**Going deeper.**

- **The run is the record:** the ComparisonRun, its fingerprints and its results answer "what exactly did we compare?" a year later.
- **Small models first:** adapters and gates run on a small model every night. Full comparisons on large models run when an engine releases or a decision is due.

### Deciding, switching and staying current

**Scenario.** After a comparison, one model moved to engine B. Three months later, engine A's new release closed the gap on prefix-heavy traffic. The monthly rerun showed it; the team decided not to switch back, because the remaining difference was inside the noise and switching cost two weeks.

![Decisions](diagrams/designs/concepts/ds40-c11.svg)

![Deciding, switching and staying current](diagrams/designs/ds40-10.svg)

**What the picture shows.** How results become decisions, and how decisions are kept honest.

- **Per model, not per company:** each model gets its own recommendation. A fleet can run two engines when the gains are real; it costs operational knowledge, which the scorecard counts.
- **Decision record:** the comparison run, the scorecard, the winner's margin with its interval, the switching cost, and the conditions that would reopen the decision.
- **Shadow and canary:** before switching, the new engine receives mirrored production traffic, then a small share of real traffic through the gateway (Design 22). Production goodput and quality must confirm the offline comparison.
- **Reruns on release:** a new engine version triggers a nightly small-model check and a monthly full comparison for models where the last margin was small.
- **Switch only for a margin:** a change of engine needs a weighted cost advantage above 10% (or a required feature), because switching and running two engines have real costs.

**Going deeper.**

- **Engines converge:** popular optimizations spread between engines within a few releases. Decisions based on a 5% lead age quickly; decisions based on a missing feature or a 30% lead on a workload last longer.
- **Abstraction keeps options open:** because every engine sits behind the same API, gateway and metrics, a switch is a deployment change, not a client migration. That's what makes rerunning comparisons worth it.

### Rollout plan, trade-offs and open questions

**Rollout.**

![Rollout plan](diagrams/designs/concepts/ds40-c12.svg)

- **Phase 1, contract and adapters (weeks 1–4):** model profiles, adapters for vLLM, SGLang and TensorRT-LLM, the shared gateway and metric mapping, nightly adapter tests on a small model.
- **Phase 2, gates (weeks 3–7):** token and template parity, quality gate with paired tests, tool-call and structured-output checks.
- **Phase 3, workloads and tuning (weeks 6–11):** captured workload shapes, one load generator for all engines, budgeted tuning, goodput and cost at the SLO, rotated repeats with intervals.
- **Phase 4, platform and decisions (weeks 10–16):** ComparisonRun resource and orchestrator, reserved node pool, results store, scorecards per product, decision records, release-triggered reruns.

**Trade-offs we accepted.**

- **Comparisons cost GPUs:** a full three-engine comparison on a 32B model takes about 200 GPU-hours. It's run when a decision is due, not continuously.
- **Matched settings can understate an engine:** forcing identical settings hides an engine's best configuration. Best-effort comparisons exist for that, and reports label which is which.
- **Adapters lag releases:** a new engine feature isn't compared until its adapter supports it.
- **Anonymized results internally too:** reports lead with A, B and C until the decision review, to reduce preference for a familiar engine.

**Open questions.**

- **Comparing whole stacks:** engines are increasingly bundled with routers, KV cache layers and disaggregation (llm-d, Dynamo). Should the unit of comparison be the engine or the stack?
- **Non-NVIDIA accelerators:** the same contract could compare engines across hardware. How do we keep numerics comparable when kernels differ completely?
- **Quality drift between engines:** small numerical differences are usually harmless. Which evaluation would catch the rare case where they aren't?
- **Sharing results:** can we publish workload shapes and methods (without data) so engine developers can reproduce our findings?
