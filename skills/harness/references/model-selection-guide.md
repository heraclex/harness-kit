# Claude Model Selection Guide

Select each agent's model using four criteria: **task complexity, expected duration, required autonomy, and latency sensitivity**. Specify the model in agent frontmatter (`model:`), `Agent` call parameters, or `Workflow` `opts.model`, and document the rationale in a comment.

## Quick Reference

| Model | Criteria | Typical Tasks |
|---|---|---|
| **`fable`** | Top-tier autonomous planner/executor for open-ended, multi-step, long-horizon goals | Strategic orchestration, open-ended product/research synthesis, complex multi-phase execution |
| **`opus`** | Deep, scoped reasoning and precision analysis/implementation | Architecture & design, complex coding, deep debugging, cross-verification, research critique |
| **`sonnet`** | Balanced general-purpose model for clear procedures and fast execution | Routine coding/tests, log parsing, format conversion, static checks, deployment scripts, summarization |
| **`haiku`** | Fast, low-cost model for narrow, low-risk work | Formatting, simple mechanical checks, triage and routine QA that does not independently judge correctness |

## 1. Fable

**Role:** Long-horizon autonomous planning and execution on complex, under-specified goals.

**Best suited for:**
- Multi-stage pipelines where earlier findings reshape later plans (market research -> competitive analysis -> strategy -> final report).
- Synthesizing large, conflicting document sets into coherent strategy.
- Turning vague ideas ("something like X") into concrete specs and deliverables.
- Problems requiring deep reasoning *plus* sustained planning and coordination.

## 2. Opus

**Role:** High-depth reasoning and precision engineering on well-scoped problems.

**Best suited for:**
- Deep comparative analysis and root-cause investigation.
- Reading dense specs, RFCs, or research papers to verify logic and uncover flaws.
- Multi-file feature engineering, tricky refactors, and test creation.
- Adversarial verification and design critique.

## 3. Sonnet

**Role:** Fast, cost-effective execution for well-defined everyday work.

**Best suited for:**
- Default choice whenever model selection is uncertain.
- Standard coding, unit tests, refactoring, and straightforward documentation.
- Log parsing, structured extraction, lint/static checks, and repetitive collection sweeps.

## 4. Haiku

**Role:** Fast, inexpensive assistance for narrow, low-risk tasks with clear answers.

**Best suited for:**
- Formatting, simple mechanical checks and routine QA triage.
- Repetitive classification or extraction where mistakes are easy to detect.

Do not use Haiku as the sole independent reviewer for correctness, security,
architecture or other high-impact decisions. Escalate those to a stronger tier.

## Choosing Between Fable and Opus

- **Fable:** Plans the whole trajectory and adapts across many autonomous steps.
- **Opus:** Digs deeply into one clearly bounded hard problem.

For example, use **Opus** to critically audit one architecture RFC, and **Fable** to review dozens of sources, formulate a research strategy, and drive the whole deliverable to completion.

## Harness Rules

1. **Judge by the work, not prestige.** Never assign `fable` or `opus` just because an agent sounds "senior."
2. **Ban unjustified blanket pinning.** Assigning `opus` or `fable` to every agent wastes budget and latency.
3. **Separate coordinator and worker tiers.** Using `fable` for the lead orchestrator does not mean collectors or formatters need `fable`—give each worker the tier its own task demands.
4. **Vary models per Workflow phase.** Pass `opts.model` inside `Workflow` scripts: `sonnet` for bulk collection/normalization, `opus` for deep verification/judging/design, and `fable` only where long-horizon autonomous planning is required.
