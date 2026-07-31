# Prompt Templates / Triggers

When the user says a trigger phrase below, execute the defined workflow immediately without asking for clarification (unless a required variable is missing).

Copy this file to the appropriate location for your AI IDE or agent:

| IDE / Agent | Location |
|-------------|----------|
| **Kiro** | `~/.kiro/steering/prompt-templates.md` |
| **Claude (claude.ai Projects)** | Paste into Project Instructions |
| **Claude API / custom agent** | Include as a `system` message block |
| **Amazon Q Developer** | `.amazonq/instructions.md` in your repo |
| **GitHub Copilot** | `.github/copilot-instructions.md` |
| **GitLab Duo** | `.gitlab/duo/instructions.md` |
| **Cursor** | `.cursorrules` |
| **Windsurf** | `.windsurfrules` |
| **Claude Desktop (MCP)** | Add to system prompt in `claude_desktop_config.json` |

> **Claude-specific note:** Claude Projects let you paste instructions that persist across every conversation in that project. For API/agentic use, include this file's content in your `system` prompt. Claude will honor trigger phrases the same way — just start a message with the trigger phrase and it executes the workflow.

Customize the ARNs, log groups, and workflows for your environment.

---

## `show prompts` / `list triggers`
List all triggers in this file with their syntax and a one-line description.

---

## `mem update`
Save session findings to `global_brain.db`:
1. Check for existing rows with same scope+tags (avoid duplicates — mark old stale first)
2. Insert new row with confirmed facts from this session
3. Auto-run `rag_sync.py sync` + `rag_sync.py summarize` + `ddb_sync.py push`
4. Append to `session.log`

---

## `sf-health`
Check AWS Step Functions for FAILED executions.

**Customize the ARNs below for your environment.**

Example ARNs (replace with your own):
```
arn:aws:states:<region>:<account-id>:stateMachine:<your-state-machine-name>
```

Steps:
1. List executions with status `FAILED` for each configured state machine (last 24h)
2. Report execution name, start time, error, and cause for each failure
3. If failures found, start investigation flow — check CloudWatch logs for the failed execution

---

## `lambda-health [function-name] [hours]`
**Example:** `lambda-health event-processor-function 6`

Check a Lambda function for recent errors.
Default: last 1 hour. Omit function name to check all functions in memory's known scope.

Steps:
1. Query CloudWatch Logs Insights on `/aws/lambda/<function-name>`:
   ```
   fields @timestamp, @message
   | filter @message like /ERROR|WARN|Task timed out/
   | sort @timestamp desc
   | limit 20
   ```
2. Check CloudWatch metrics: `Errors`, `Throttles`, `Duration` for the time window
3. Report: error count, throttle count, p99 duration, sample error messages
4. If errors found → show the most recent full error message + stack trace

**Customize:** Add your common function names to the trigger for quick lookup without typing the full name.

---

## `apigw-health [api-name-or-id] [stage] [hours]`
**Example:** `apigw-health my-api prod 2`

Check API Gateway for elevated 4xx/5xx error rates.
Default stage: `prod`. Default window: last 1 hour.

Steps:
1. Get API ID if name provided: `aws apigateway get-rest-apis` — find by name
2. Check CloudWatch metrics for the stage:
   - `4XXError` count and rate
   - `5XXError` count and rate
   - `Latency` p99
   - `Count` (total requests)
3. Check access logs if configured: `/aws/apigateway/<api-id>/<stage>`
   ```
   fields @timestamp, status, resourcePath, httpMethod, responseLength
   | filter status >= 400
   | sort @timestamp desc
   | limit 20
   ```
4. Report: total requests, 4xx rate, 5xx rate, p99 latency, top failing endpoints
5. If 5xx rate > 1% → flag as actionable and surface sample error details

---

## `start <TICKET-ID>`
**Example:** `start PROJ-838`

New feature / bug fix workflow:
1. Fetch Jira ticket — read summary, description, acceptance criteria
2. Load relevant scope(s) from memory (FTS on ticket title + component keywords)
3. Identify the repo — check current branch, fetch origin, compare with master
4. Read spec/README if present; sync to `~/.ai-memory-vault/specs/` if not already there
5. Present a numbered implementation plan with files to change, approach, and test strategy
6. **STOP and wait for explicit "go" / "yes" / "start" before writing any code**
7. After implementation: run tests, fix failures, then present result

---

## `investigate <id> <date> <context>`
**Example:** `investigate TXN-4821 Jul28 user-john123`

Generic investigation workflow for a production failure or anomaly:
1. Load memory: FTS on `<id>` and `<context>` — surface any prior findings
2. Check relevant CloudWatch logs for the time window around `<date>`
3. Check relevant data stores (DDB, RDS, S3) for the affected record
4. Report: root cause hypothesis, component that failed, recommended fix
5. Prompt user to run `mem update` if new finding confirmed

Required: `<id>` (ticket, transaction, or entity ID), `<date>`, `<context>` (user/worker/entity reference)
