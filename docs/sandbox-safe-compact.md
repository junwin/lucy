# sandbox_execute: child permissions and compact results

The sandbox can reduce model turns by chaining **already permitted** tools. It is
not a way to grant tools to an agent. Each child tool must be eligible under
the invoking agent's `allowed_tools` and active context via the same
`registry.eligible_tool_defs(agent, context_state)` policy used by tool
activation. Requests with no primary agent fail closed. Recursive sandbox
calls and `discover_tools`/`activate_tools` child calls are rejected.
`continue_on_error` does not grant permissions.

The default response remains unchanged for existing clients. Set
`"compact_results": true` to return short step summaries rather than full
child process output. Full results are held in memory **only during the batch**
to support `$step_N.field` substitution. No persistent audit log is added by
this PR; Lucy's existing trace remains the logging mechanism.

Example (illustrative, tools must be allowed):

```json
{
  "compact_results": true,
  "continue_on_error": false,
  "steps": [
    {"tool": "execute_command", "args": {"mode": "process", "executable": "...", "arguments": []}},
    {"tool": "serve_video", "args": {"location": "external", "external_root": "pictures", "path": "..."}}
  ]
}
```

In compact mode the summary preserves small top-level outcome fields and a
`video_url` for `serve_video`, but not stdout, stderr, result payloads or media
bytes. For workflows requiring inspection of intermediate output by the LLM,
use full results or split into separate calls. **Do not** chain potentially
destructive steps after an opaque command when explicit validation/approval is
required.

Pi validation:

```bash
pytest -q tests/test_sandbox_safe_compact.py
pytest -q
```

TODO: benchmark a real storyboard-to-Reel execution against the recorded
12 model calls / ~125K cumulative tokens; this PR alone does not imply any
specific token savings. Local agent tool allowlists remain private.
