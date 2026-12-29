"""sandbox_execute handler — chain multiple tool calls in one step.

Lets the model emit a batch of sequential tool invocations.
Results from earlier steps are available to later steps via $step_N.field
variable substitution in args values.

Example:
  {"steps": [
    {"tool": "scrape_web_page",    "args": {"page_url": "https://..."}},
    {"tool": "get_keywords",       "args": {"content": "$step_1.result", "top_n": 5, "language_code": "en"}},
    {"tool": "file_save",          "args": {"path": "keywords.txt", "file_content": "$step_2.keywords"}}
  ]}

Returns: {ok, tool, steps: [{step, tool, ok, result...}, ...], final: <last result>}
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional

from src.config_manager import ConfigManager
from src.handlers.handler_registry import HandlerRegistry
from src.handlers.handler_v2 import HandlerV2

logger = logging.getLogger(__name__)

_VAR_RE = re.compile(r"\$step_(\d+)\.(\S+)")


class SandboxExecuteHandler(HandlerV2):
    NAME = "sandbox_execute"

    def __init__(self, config: ConfigManager):
        self.config = config
        self._registry: Optional[HandlerRegistry] = None

    @classmethod
    def name(cls) -> str:
        return cls.NAME

    @classmethod
    def tool_def(cls) -> Dict[str, Any]:
        # NOTE: strict mode is NOT enabled for this tool because the nested
        # `args` property is a free-form pass-through object that cannot
        # satisfy the `additionalProperties: false` requirement.  OpenAI's
        # Responses API refuses to accept the schema with strict=True.
        return {
            "type": "function",
            "name": cls.NAME,
            "description": (
                "Execute a sequence of tool calls in one batch. "
                "Each step specifies a tool name and its arguments. "
                "Use $step_N.field to reference results from earlier steps "
                "(e.g., $step_1.result, $step_2.keywords). "
                "Use this to chain operations without returning to the LLM between each step. "
                "Set continue_on_error=true to keep running even if a step fails "
                "(useful for scraping multiple URLs where some may fail)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "description": "List of tool calls to execute sequentially.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "tool": {
                                    "type": "string",
                                    "description": "Name of the tool to call (e.g., scrape_web_page, get_keywords, file_save, execute_command).",
                                },
                                "args": {
                                    "type": "object",
                                    "description": "Arguments for the tool. Use $step_N.field to reference earlier results.",
                                },
                            },
                            "required": ["tool", "args"],
                            "additionalProperties": False,
                        },
                    },
                    "compact_results": {
                        "type": "boolean",
                        "description": "Return bounded step summaries instead of large raw tool outputs; intermediate full results remain available for $step_N substitution.",
                        "default": False,
                    },
                    "continue_on_error": {
                        "type": "boolean",
                        "description": "If true, continue executing remaining steps even if a step fails. Default false (stop on first error).",
                        "default": False,
                    },
                },
                "required": ["steps"],
                "additionalProperties": False,
            },
        }

    @classmethod
    def result_schema(cls) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "tool": {"type": "string"},
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "step": {"type": "integer"},
                            "tool": {"type": "string"},
                            "ok": {"type": "boolean"},
                            "result": {"type": "object"},
                        },
                    },
                },
                "final": {"type": "object"},
                "error": {"type": "string"},
            },
            "required": ["ok", "tool"],
            "additionalProperties": True,
        }

    @staticmethod
    def _compact(result: Any) -> Dict[str, Any]:
        """Bound tool output without returning verbose stdout or payloads.

        Keep a small set of routing / operation fields; never return arbitrary
        response objects (which might contain secrets or huge subprocess logs).
        """
        if not isinstance(result, dict):
            return {"ok": False, "error": "Unexpected child result type"}
        summary: Dict[str, Any] = {}
        for key in ("ok", "tool", "status", "returncode", "error_code",
                    "duration_seconds", "count", "image_count",
                    "images_rendered", "output", "path", "log_path",
                    "id", "batch", "sha256", "editor_url", "view_url"):
            value = result.get(key)
            if isinstance(value, bool) or isinstance(value, (int, float)):
                summary[key] = value
            elif isinstance(value, str):
                summary[key] = value[:240]
        # Preserve the viewer reference for the common serve_video finale,
        # without returning embedded media bytes or the whole response.
        video = result.get("video")
        if isinstance(video, dict) and isinstance(video.get("url"), str):
            summary["video_url"] = video["url"][:1000]
        failed = (result.get("ok") is not True
                  or result.get("status") in ("error", "failed", "timeout")
                  or result.get("returncode") not in (None, 0))
        summary["ok"] = not failed
        if failed:
            error = result.get("error") or result.get("message") or "Child tool failed"
            summary["error"] = str(error)[:300]
        return summary

    # ------------------------------------------------------------------
    # Variable substitution
    # ------------------------------------------------------------------

    def _resolve_vars(self, value: Any, step_results: Dict[int, Dict[str, Any]]) -> Any:
        """Replace $step_N.field references in a string or recurse into dict/list."""
        if isinstance(value, str):
            def _replace(m: re.Match) -> str:
                step_idx = int(m.group(1))
                field_path = m.group(2)
                step_result = step_results.get(step_idx, {})
                val: Any = step_result
                for part in field_path.split("."):
                    if isinstance(val, dict):
                        val = val.get(part)
                    elif isinstance(val, list):
                        try:
                            val = val[int(part)]
                        except (ValueError, IndexError):
                            return m.group(0)
                    else:
                        return m.group(0)
                if val is None:
                    return ""
                if isinstance(val, (dict, list)):
                    return json.dumps(val, ensure_ascii=False)
                return str(val)

            return _VAR_RE.sub(_replace, value)

        if isinstance(value, dict):
            return {k: self._resolve_vars(v, step_results) for k, v in value.items()}

        if isinstance(value, list):
            return [self._resolve_vars(item, step_results) for item in value]

        return value

    # ------------------------------------------------------------------
    # Execute
    # ------------------------------------------------------------------

    def execute(
        self,
        args: Dict[str, Any],
        *,
        account_name: str = "auto",
        registry: Optional[HandlerRegistry] = None,
        **context: Any,
    ) -> Dict[str, Any]:
        reg: Optional[HandlerRegistry] = registry or self._registry
        if reg is None:
            return {
                "ok": False,
                "tool": self.NAME,
                "error": "No HandlerRegistry available. The sandbox_execute tool must have access to the registry.",
            }

        steps_raw = args.get("steps")
        if not isinstance(steps_raw, list) or len(steps_raw) == 0:
            return {
                "ok": False,
                "tool": self.NAME,
                "error": "steps must be a non-empty array of {tool, args} objects.",
            }

        continue_on_error = bool(args.get("continue_on_error", False))
        compact_results = args.get("compact_results") is True

        # Sandbox child calls bypass the outer tool dispatcher. Enforce the
        # same agent/context eligibility policy here, failing closed when
        # the invoking agent is absent.
        agent = context.get("primary_agent")
        if agent is None:
            return {"ok": False, "tool": self.NAME,
                    "error": "sandbox_execute requires primary_agent for child permissions"}
        resolver = getattr(reg, "eligible_tool_defs", None)
        if callable(resolver):
            definitions = resolver(agent, context.get("context_state"))
            eligible = {d.get("name") for d in definitions if d.get("name")}
        else:
            eligible = set(getattr(agent, "allowed_tools", None) or [])
        eligible.discard(self.NAME)
        eligible.discard("discover_tools")
        eligible.discard("activate_tools")

        step_results: Dict[int, Dict[str, Any]] = {}
        step_outputs: List[Dict[str, Any]] = []
        overall_ok = True

        for i, step in enumerate(steps_raw, start=1):
            if not isinstance(step, dict):
                return {
                    "ok": False,
                    "tool": self.NAME,
                    "error": f"Step {i} is not an object.",
                }

            tool_name = (step.get("tool") or "").strip()
            step_args = step.get("args")
            if not tool_name:
                return {
                    "ok": False,
                    "tool": self.NAME,
                    "error": f"Step {i} has no tool name.",
                }
            if not isinstance(step_args, dict):
                step_args = {}

            if tool_name not in eligible:
                failure = {"ok": False, "tool": tool_name,
                           "error": "Tool not permitted for this agent/context"}
                step_results[i] = failure
                step_outputs.append({"step": i, "tool": tool_name,
                                     "ok": False, "result": failure})
                overall_ok = False
                if not continue_on_error:
                    break
                continue

            # Resolve variables from earlier steps
            resolved_args = self._resolve_vars(step_args, step_results)

            logger.info(
                "sandbox_execute: step %d/%d tool=%s args_keys=%s",
                i,
                len(steps_raw),
                tool_name,
                list(resolved_args.keys()),
            )

            # Try to get the handler
            try:
                handler = reg.create(tool_name, config=self.config)
            except KeyError:
                tool_result = {
                    "ok": False,
                    "tool": tool_name,
                    "error": f"Unknown tool: {tool_name}",
                }
                step_results[i] = tool_result
                step_outputs.append({
                    "step": i,
                    "tool": tool_name,
                    "ok": False,
                    "result": tool_result,
                })
                overall_ok = False
                if not continue_on_error:
                    break
                continue

            try:
                # Only pass account_name — child handlers don't accept registry or extra kwargs
                tool_result = handler.execute(
                    resolved_args,
                    account_name=account_name,
                )
            except Exception as e:
                logger.exception("sandbox_execute: step %d tool=%s failed", i, tool_name)
                tool_result = {
                    "ok": False,
                    "tool": tool_name,
                    "error": f"{type(e).__name__}: {e}",
                }

            step_results[i] = tool_result

            step_ok = (
                isinstance(tool_result, dict)
                and tool_result.get("ok") is True
                and tool_result.get("status") not in ("error", "failed", "timeout")
                and tool_result.get("returncode") in (None, 0)
            )
            if not step_ok:
                overall_ok = False

            # Full child outputs remain internal for subsequent variable
            # substitution, but never need to be sent in full to the LLM.
            visible_result = (self._compact(tool_result)
                              if compact_results else tool_result)
            step_outputs.append({
                "step": i,
                "tool": tool_name,
                "ok": step_ok,
                "result": visible_result,
            })

            if not step_ok and not continue_on_error:
                break

        final = step_outputs[-1].get("result", {}) if step_outputs else {}

        return {
            "ok": overall_ok,
            "tool": self.NAME,
            "steps": step_outputs,
            "final": final,
        }
