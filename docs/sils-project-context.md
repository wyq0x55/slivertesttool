# Reusable SILS project evidence and objective mapping

Keep the Japanese Word extraction independent. Pin the checked objectives, provisional matrix, evidence manifest, code and model with [Stage 2](sils-workflow-matrix.md). This stage only proposes source relationships. It never changes review state, matrix fields, test IDs, runtime capability, Silver files or platform rows.

Use fresh private output directories outside Git. All model calls go through the [independently observed local Pi route](sils-workflow-procedures.md), high effort, zero tools and no provider fallback. The commands here only generate or verify local files. Send each exact prompt in sequence. Keep the original JSON and independent receipt together, including rejected attempts. A valid receipt and a literal identifier match establish provenance and location only.

## 1. Build shared project knowledge

Select source ranges from the pinned project inventory. Start with system entry, task registration, initialization, dispatch, reset, transport adapters and output publication. Include callers and other writers across modules. Use the source-relative names and SHA-256 values from the evidence manifest. Keep this operator selection separate from the model's interpretation. A windows file has this shape.

```json
{"candidate_refs":[{"path":"scheduler.c","sha256":"<file SHA-256>","line_start":1,"line_end":30}]}
```

Use 1–32 distinct windows of at most 80 lines each. The project and map packet payloads are each limited to 48 KiB. Survey additional windows in a fresh request if the first scope misses a dependency. A partial survey stays partial. Pin the actual compile configuration when available. A digest detects changes but cannot resolve macros, linked variants or execution order. Record absent build evidence as a gap.

```powershell
$Base = @('--objectives', $Checked, '--matrix', $Matrix, '--evidence', $Evidence, '--code-root', $Build)
# Add these only when available and use the same choices on all subsequent commands.
# $Base += @('--compile-config', $Compile)
# $Base += @('--deployed-sbs', $Installed, '--registry', $Csv, '--registry-manifest', $Manifest)
$Intake = $Base + @('--windows', $Windows)
python -m sils_workflow.project_context project @Intake --out "$Job/project-request"
# Local Qwen reads project-request/prompt.txt and returns project-reply.json. Save the observer receipt separately.
python -m sils_workflow.project_context project @Intake --request "$Job/project-request" --reply "$Job/project-reply.json" --receipt "$Job/project-wire.json" --out "$Job/project"
$Project = "$Job/project/project.json"
```

The project request omits the individual objective, test ID, expected results and prior answers. The archive stores the original packet, reply and receipt. Eight JSON views share the archive digest and stable 1-based fact IDs.

| View | Questions to verify |
|---|---|
| architecture | Where does startup or dispatch begin? |
| module_map | Which functions implement the modules and how do they interact? |
| task_schedule | Which task calls which function, in which order and on which event? |
| initialization | What setup or reset happens before a stimulus? |
| input_sources | Who produces the value and which boundary does it cross? |
| output_observers | When and where is the result published? |
| state_dependencies | Which latches, guards, previous samples or competing writers affect the path? |
| silver_bindings | Which source bridges need separate typed target and runtime checks? |

An empty view means no cited fact. Review gaps in the archive as well. Views are for inspection. Always reuse the original archive.

## 2. Discover and map one implementation

Use a separate job directory per objective. Reuse the project archive. The index gives Qwen candidate identifiers and positions. A lookup must display actual lines before Qwen can cite them. Follow the [walk protocol](sils-evidence-walk.md) through each new packet, preserving every receipt. Stop on unresolved discovery.

```powershell
$Case = $Base + @('--objective', $Objective, '--project-context', $Project)
python -m sils_workflow.evidence_walk start @Case --out "$CaseJob/r1"
# Repeat next with the latest round and a new directory until a terminal walk.json exists.
python -m sils_workflow.evidence_walk next @Case --previous "$CaseJob/r1" --reply "$CaseJob/reply1.json" --receipt "$CaseJob/wire1.json" --out "$CaseJob/r2"
$Mapping = $Case + @('--walk', $FinishedWalk, '--seed-project')
python -m sils_workflow.project_context map @Mapping --out "$CaseJob/map-request"
# Local Qwen reads map-request/prompt.txt and returns map-reply.json.
python -m sils_workflow.project_context map @Mapping --request "$CaseJob/map-request" --reply "$CaseJob/map-reply.json" --receipt "$CaseJob/map-wire.json" --out "$CaseJob/map"
python -m sils_workflow.local_procedure pack @Mapping --implementation "$CaseJob/map/implementation.json" --out "$CaseJob/design"
```

For a previously completed walk that did not use the index, omit `--seed-project` on map and pack. The original report must still replay under the same scope. Never transfer a response between objectives. A new map response must follow both the project and the walk. A map with no implementation or no project dependency stays available for investigation and cannot be attached.

## 3. Review the whole scenario

Audit each link against its design claim IDs, case code IDs and project fact IDs. Check task entry, initialization order, enabling states, upstream input, target guard, competing updates and the observation clock together. Confirm a differentiating negative scenario from independent design evidence. A missing role remains visible even when another function is located. Preserve a qualitative guard when its scalar rule is absent. Both value and unit must be null in that case.

Use the resulting design in [review](sils-review.md) or [fresh surface and native passes](../.claude/skills/sils-workflow/SKILL.md). Context candidates do not grant a binding, support a numeric expectation or authorize a write. Retain project and map archives alongside the [incremental baseline](sils-incremental.md). Individual and batch review snapshots track the source paths in linked project facts automatically. Record other known callers or build dependencies through the incremental index and pin the same compile configuration. Reuse the shared analysis across matching objectives only. A changed project scope, matrix, compile pin, model, deployment or registry requires renewed context verification. Revisit affected cases, preserving human edits and rechecking common setup before extracting libraries.
