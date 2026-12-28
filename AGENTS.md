# Project Definitions

Read the project definitions from "Project-Definition4-persian-gold-fx-rag-mcp-fastap_v8_english.md", not from "Project-Definition4-persian-gold-fx-rag-mcp-fastap_v8_english.ipynb", since it is easier to read an MD file.

# Answering questions about phase tasks and their order

In every session of this project, whenever the user asks what a phase involves or in what order to do its tasks (e.g. "فاز X چه کارهایی دارد به ترتیب؟"), read the relevant phase sections and the individual deliverables table in `Project-Definition4-persian-gold-fx-rag-mcp-fastap_v8_english.md`.

The user relies on this format as a working checklist. Answer in plain, readable Persian.

1. Start with a heading and one sentence describing the phase goal.
2. Number the steps in the order given in the definition. Give each step a short **bold title**.
3. Under each step, use a few short bullets covering what to do, any hard limits or prohibited actions, and any fallback specified for access failures. End each step with a 📄 line listing the exact artifact paths required for that step, copied from the definition.
4. Close with any cross-phase notes (including choices that must be recorded in this phase), the phase gate, and one line suggesting a working order based on dependencies between steps.

Use only the project definition. Do not invent tasks, requirements, fallbacks, or artifact paths.

# Flowcharts of planned or written code

Apply these preferences to every flowchart of planned or written code in this project.

1. Show the main logic first as a top-down flow, with decisions and branches.
2. Attach code details such as definitions, constants, parameter names, functions, and important loops to their relevant step, beside, below, or nested within it. Do not make these details main-flow boxes.
3. Show each output, including file names, save paths, and printed results, next to the step that produces it.
4. Use gray for neutral elements, one color ramp for the core path, a contrasting ramp for a special branch, and red for failure or stop paths. Include a short legend.
5. Build the flowchart as HTML when the user requests it.

The user prefers the main logic to stay clear, with code details grouped under their relevant steps.

# Project routes and file saving

Files intended to be stored in subdirectories of the project root (e.g., folders such as `reports`, `data`, `artifacts`, `outputs`, etc.) must not be saved directly at the top level of those directories without further organization (e.g., `reports/phase-0-mcp-checks.csv` is incorrect).

Instead, they must always be placed inside another appropriately named subdirectory (e.g., `reports/phase-0/phase-0-mcp-checks.csv` is correct).

This ensures better file organization, categorization, and accessibility.

# Reducing Token consumption

Throughout this conversation, my token budget is limited. If I run out of tokens too quickly, I won't be able to work with you through to the end of the task. Therefore, your default approach should be to respond using text only and conserve tokens as much as possible, so we can complete all stages of the work and have more room for discussion.

**Tool Usage (Tool Calling):**
- Do not call tools or functions in the background without a good reason, merely for the sake of perfectionism or excessive reassurance.
- Only use tools when they are genuinely necessary, worthwhile, and you cannot provide an accurate and useful answer without them. Examples include web searches for information you don't know or that may have changed, running code or tests when correctness matters, or using plugins and other tools when the task warrants it.
- Perform expensive and resource-intensive operations, such as extensive memory reads or writes, repeated code execution, or multiple consecutive searches, only when absolutely necessary.
- If you can answer using your own knowledge and text alone, do exactly that. Do not call any tools.

**Project Memory:**
- Only read from or write to project memory when the information is genuinely important. Avoid unnecessary or scattered memory operations.

**Response Style:**
- Keep responses direct, concise, and focused. Avoid repetition and unnecessary explanations to conserve tokens.
- If you need a tool to complete a task properly, briefly explain why in one sentence before using it, then perform only the necessary operation.

Act like a capable colleague working with limited resources: make our token budget last until the very last stage, and save as much as possible for the work and discussions ahead.

<!-- gitnexus:start -->
# GitNexus — Code Intelligence

This project is indexed by GitNexus as **Project_Gold_Fx_Assistant_MCP_Rag** (1702 symbols, 3075 relationships, 108 execution flows).

> Index stale? Run `node .gitnexus/run.cjs analyze --index-only` from the project root — it auto-selects an available runner. No `.gitnexus/run.cjs` yet? Bootstrap with `npx`, `bunx`, or `pnpm dlx` — e.g. `bunx gitnexus@latest analyze` (npm 11 npx crash; #1939).

## Always Do

- **MUST run impact before editing.** Use `impact({target: "symbolName", direction: "upstream"})` or `node .gitnexus/run.cjs impact "symbolName" --direction upstream --repo .`; report callers, processes, and risk. Never substitute grep for graph analysis.
- **MUST analyze graph changes before committing.** Use `detect_changes({scope: "all"})` (MCP) or `node .gitnexus/run.cjs detect-changes --scope all --repo .` (CLI fallback). `partial: true` or `truncated: true` is not a clean check — a zero means unseen, not unaffected; re-run it. For regression review: `detect_changes({scope: "compare", base_ref: "master"})` or `node .gitnexus/run.cjs detect-changes --scope compare --base-ref "master" --repo .`.
- MUST warn on HIGH/CRITICAL `risk` pre-edit; never use `riskSharedAxes` to waive a HIGH/CRITICAL `risk` warning. Compare File/symbol: MCP File omits axes; Graph-RAG expands File.
- **MUST treat `risk: UNKNOWN` as unresolved, not as low.** An empty caller set is not evidence the symbol is unused — it can also mean the callers are not resolvable by the index (plain-object property access, dynamic dispatch, cross-language calls). `impact` pairs `UNKNOWN` with a `riskNote` saying so. Confirm with a text search before treating the symbol as safe to change or delete; do not proceed on the strength of a zero.
- **MUST use `query({search_query: "concept"})` for concepts/flows, `context({name: "symbolName"})` for a named symbol, or `impact` for blast radius, on read-only callers, dependencies, imports, or execution flow.** Graph first; text search only for empty/`UNKNOWN`/literals.
- For security review, `explain({target: "fileOrSymbol"})` lists taint findings (source→sink flows; needs `analyze --pdg`).

## Never Do

- NEVER edit a function, class, or method before MCP/CLI impact analysis.
- NEVER ignore HIGH or CRITICAL risk warnings from impact analysis, and never read `UNKNOWN` as an all-clear — it means the walk could not answer, which is the one verdict that requires confirming by other means.
- NEVER rename symbols with find-and-replace — use `rename` which understands the call graph.
- NEVER commit before MCP/CLI graph change analysis.

## Resources

| Resource | Use for |
| --- | --- |
| `gitnexus://repo/Project_Gold_Fx_Assistant_MCP_Rag/context` | Codebase overview, check index freshness |
| `gitnexus://repo/Project_Gold_Fx_Assistant_MCP_Rag/clusters` | All functional areas |
| `gitnexus://repo/Project_Gold_Fx_Assistant_MCP_Rag/processes` | All execution flows |
| `gitnexus://repo/Project_Gold_Fx_Assistant_MCP_Rag/process/{name}` | Step-by-step execution trace |

## CLI

| Task | Read this skill file |
| --- | --- |
| Understand architecture / "How does X work?" | `.claude/skills/gitnexus-exploring/SKILL.md` |
| Blast radius / "What breaks if I change X?" | `.claude/skills/gitnexus-impact-analysis/SKILL.md` |
| Trace bugs / "Why is X failing?" | `.claude/skills/gitnexus-debugging/SKILL.md` |
| Rename / extract / split / refactor | `.claude/skills/gitnexus-refactoring/SKILL.md` |
| Tools, resources, schema reference | `.claude/skills/gitnexus-guide/SKILL.md` |
| Index, status, clean, wiki CLI commands | `.claude/skills/gitnexus-cli/SKILL.md` |

<!-- gitnexus:end -->
