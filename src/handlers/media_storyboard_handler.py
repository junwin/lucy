"""Lucy tool façade for a reusable media storyboard, not specific to gptChum."""
from src.handlers.handler_v2 import HandlerV2
from src.media_storyboard import MediaStoryboardService, StoryboardError


class MediaStoryboardHandler(HandlerV2):
    NAME = "media_storyboard"

    def __init__(self, config):
        self.config = config

    @classmethod
    def name(cls):
        return cls.NAME

    @classmethod
    def tool_def(cls):
        return {
            "type": "function", "name": cls.NAME,
            "description": (
                "Create or retrieve an account-owned media storyboard from an "
                "approved prepared batch, list existing storyboards, or read "
                "a saved selection. Return the exact editor_url to the user. "
                "The editor provides thumbnail ordering and image exclusion; "
                "do not claim edits are saved until the user saves the page. "
                "A storyboard does not publish media or create a Reel."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["create", "list", "get"]},
                    "batch": {"type": ["string", "null"]},
                    "storyboard_id": {"type": ["string", "null"]},
                },
                "required": ["action", "batch", "storyboard_id"],
                "additionalProperties": False,
            },
            "strict": True,
        }

    @classmethod
    def result_schema(cls):
        return {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "tool": {"type": "string"},
                "action": {"type": "string"},
                "data": {"type": ["object", "null"]},
                "error": {"type": ["string", "null"]},
            },
            "required": ["ok", "tool", "action", "data", "error"],
            "additionalProperties": False,
        }

    def execute(self, args, *, account_name="auto", **context):
        action = args.get("action")
        try:
            if not account_name or account_name == "auto":
                raise StoryboardError("Authenticated account is required")
            service = MediaStoryboardService(self.config)
            if action == "create":
                data = service.create(account_name, args.get("batch"))
            elif action == "list":
                data = service.list(account_name)
            elif action == "get":
                data = service.get(args.get("storyboard_id"), account_name)
            else:
                raise StoryboardError("Unknown storyboard action")
            return {"ok": True, "tool": self.NAME, "action": action,
                    "data": data, "error": None}
        except (ValueError, OSError) as error:
            return {"ok": False, "tool": self.NAME, "action": action,
                    "data": None, "error": str(error)}
